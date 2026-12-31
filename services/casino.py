"""カジノゲームのユースケース調整（開始検証・escrow預かり・RTP/イベント計算・精算・通知・成績記録）。"""

import datetime
import logging
import random
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from domain import events as events_mod
from domain import skins
from domain.errors import Notice
from domain.games import jackpot
from domain.games.pachinko import SetResult
from domain.games.rtplevel import DEFAULT_RTP_POLICY, IRtpPolicy
from domain.ports.clock import IClock
from domain.ports.contracts import PlayRecord
from domain.ports.repos import (
    IEscrowRepo,
    IEventRepo,
    INoticeRepo,
    IPachinkoRepo,
    IRecordRepo,
    IRtpRepo,
    IShopRepo,
    IWalletRepo,
)
from domain.ports.session import ISessionGuard

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class BeginGameResult:
    ok: bool
    reason_kind: str = ""  # "session" | "min_bet" | "balance_factor" | "balance" | "place_bet"
    reason: str = ""
    balance: int = 0
    escrow_id: int = 0
    skin: skins.Skin | None = None


@dataclass(frozen=True)
class SettleGameResult:
    duplicate: bool
    net: int = 0
    penalty_taken: int = 0
    insured_refund: int = 0
    event_bonus: int = 0
    event_loss_cut: int = 0  # 突発イベントの負け分軽減額（#337）
    event_cap: int = 0  # 適用された 1 回絶対上限（表示用）
    rtp_shift: int = 0
    notices: tuple[Notice, ...] = ()
    events: PlayRecord | None = None
    jackpot_won: int = 0  # 共有ジャックポットを当てた額（当たらなければ 0）
    jackpot_pool: int = 0  # 精算のあとの、ジャックポットの積み立て


class CasinoService:
    """カジノ 1 プレイの開始〜精算〜中断のアプリケーションサービス。"""

    def __init__(
        self,
        wallet: IWalletRepo,
        escrow: IEscrowRepo,
        shop: IShopRepo,
        rtp: IRtpRepo,
        events: IEventRepo,
        notices: INoticeRepo,
        records: IRecordRepo,
        sessions: ISessionGuard,
        clock: IClock,
        rtp_policy: IRtpPolicy = DEFAULT_RTP_POLICY,
        pachinko: IPachinkoRepo | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self._wallet = wallet
        self._escrow = escrow
        self._shop = shop
        self._rtp = rtp
        self._events = events
        self._notices = notices
        self._records = records
        self.sessions = sessions
        self.clock = clock
        self._rtp_policy = rtp_policy
        self._pachinko = pachinko
        self._rng = rng or random.Random()  # ジャックポットの抽選

    def begin_game(
        self,
        guild_id: int,
        user_id: int,
        bet: int,
        game: str,
        balance_factor: int = 1,
    ) -> BeginGameResult:
        """排他セッションを取得し、賭け金を検証して預かる。失敗時はセッションを解放して返す。"""
        wallet = self._wallet.for_guild(guild_id)
        escrow_repo = self._escrow.for_guild(guild_id)
        shop_repo = self._shop.for_guild(guild_id)
        reason = self.sessions.try_start(user_id, label=game)
        if reason:
            return BeginGameResult(False, reason_kind="session", reason=reason)
        escrow_id: int | None = None
        started = False
        try:
            if bet < self._rtp_policy.min_bet:
                return BeginGameResult(False, reason_kind="min_bet")
            balance = wallet.balance(user_id)
            if balance < bet * balance_factor:
                kind = "balance_factor" if (balance_factor > 1 and balance >= bet) else "balance"
                return BeginGameResult(False, reason_kind=kind, balance=balance)
            escrow_id = escrow_repo.place_bet(user_id, bet, game)
            if escrow_id is None:
                return BeginGameResult(False, reason_kind="place_bet", balance=wallet.balance(user_id))
            skin = skins.skin_for(shop_repo.get_profile(user_id), game, self.clock.now())
            started = True
            return BeginGameResult(True, escrow_id=escrow_id, skin=skin, balance=balance)
        finally:
            if not started:
                # 預かりに成功したあとの失敗（スキン取得など）でも、預かり金の返金とセッションの解放を必ず行う
                if escrow_id is not None:
                    try:
                        escrow_repo.refund(escrow_id)
                    except Exception:
                        _log.exception("ゲーム開始失敗時の預かり金の返金に失敗: escrow=%s", escrow_id)
                self.sessions.end(user_id)

    def settle_game(
        self,
        guild_id: int,
        user_id: int,
        escrow_id: int,
        game: str,
        bet: int,
        payout: int,
        *,
        penalty: int = 0,
        keep_session: bool = False,
        tags: Iterable[str] = (),
        rtp_kind: str | None = None,
        rtp_done: bool = False,
        event_payouts: Sequence[tuple[int, int]] | None = None,
        jackpot_bet: int | None = None,
        pvp: bool = False,
        now: datetime.datetime | None = None,
    ) -> SettleGameResult:
        """RTP・突発イベント補正を適用して預かり金を精算し、通知とミッション/連勝記録を更新する。

        jackpot_bet は、ジャックポットの抽選に使う額（省略時は bet）。預けた額と実際に失う額が違うゲームで渡す。
        pvp は、ペリカが参加者の間で動くゲーム（抽選の期待値を場代より小さく抑える）。
        """
        rtp_repo = self._rtp.for_guild(guild_id)
        escrow_repo = self._escrow.for_guild(guild_id)
        event_repo = self._events.for_guild(guild_id)
        notice_repo = self._notices.for_guild(guild_id)
        record_repo = self._records.for_guild(guild_id)
        current_now = self.clock.now() if now is None else now
        try:
            rtp_shift = 0
            level = rtp_repo.rtp_level_get(game)
            if level != self._rtp_policy.default_level and not rtp_done:
                adjusted = self._rtp_policy.adjust(game, level, escrow_repo.escrow_amount(escrow_id), payout, rtp_kind)
                rtp_shift, payout = adjusted - payout, adjusted
            event_bonus = 0
            event_loss_cut = 0
            event_cap = 0
            boost, _event_key = events_mod.best_event(
                game,
                events_mod.active(guild_id, current_now),
                event_repo.manual_event_get(current_now.timestamp()),
                rtp_kind=rtp_kind,
            )
            if boost:
                if event_payouts is not None:
                    win_total = 0
                    for item_bet, item_payout in event_payouts:
                        adj_i, win_i, loss_i, _ = events_mod.event_adjustment(
                            game, item_bet, item_payout, boost=boost, rtp_kind=rtp_kind
                        )
                        event_bonus += adj_i
                        win_total += win_i
                        event_loss_cut += loss_i
                    c_pos, c_neg = events_mod.caps_for(game, rtp_kind, boost=boost)
                    n_sets = max(1, len(event_payouts))
                    event_cap = (c_pos * n_sets) if win_total > 0 else ((c_neg * n_sets) if event_loss_cut > 0 else 0)
                else:
                    event_bonus, _win_bonus, event_loss_cut, event_cap = events_mod.event_adjustment(
                        game, bet, payout, penalty=penalty, boost=boost, rtp_kind=rtp_kind
                    )
                payout += event_bonus
            result = escrow_repo.settle_with_penalty(escrow_id, payout, game, penalty)
        except Exception:
            # RTP・イベント計算や精算そのものが失敗しても、セッションは必ず解放する（再起動までロックさせない）。
            # 預かり金はここでは返金せず、呼び出し側の abort()・再精算・起動時の一括返金に委ねる（二重払いを防ぐ）。
            self.sessions.end(user_id)
            raise
        if not keep_session:
            self.sessions.end(user_id)
        if result is None:
            _log.warning("精算済みの預かり金を再度精算しようとしました（%s, escrow=%s）", game, escrow_id)
            return SettleGameResult(
                duplicate=True,
                event_bonus=event_bonus,
                event_loss_cut=event_loss_cut,
                event_cap=event_cap,
                rtp_shift=rtp_shift,
            )
        net, penalty_taken, insured_refund = result
        notices = tuple(notice_repo.take_notices(user_id))
        ev_result: PlayRecord | None = None
        try:
            ev_result = record_repo.record_play(user_id, game, bet, net, current_now.date(), tags)
        except Exception:
            _log.exception("連勝・ミッションの記録に失敗: %s", game)
        won, pool = self._draw_jackpot(escrow_repo, user_id, bet if jackpot_bet is None else jackpot_bet, pvp)
        return SettleGameResult(
            duplicate=False,
            net=net,
            penalty_taken=penalty_taken,
            insured_refund=insured_refund,
            event_bonus=event_bonus,
            event_loss_cut=event_loss_cut,
            event_cap=event_cap,
            rtp_shift=rtp_shift,
            notices=notices,
            events=ev_result,
            jackpot_won=won,
            jackpot_pool=pool,
        )

    def _draw_jackpot(self, escrow_repo: IEscrowRepo, user_id: int, bet: int, pvp: bool = False) -> tuple[int, int]:
        """共有ジャックポットの抽選。(当てた額, 抽選のあとの積み立て)。失敗しても、精算そのものは済んでいる。"""
        try:
            pool = escrow_repo.jackpot_pool()
            if jackpot.draw(self._rng, bet, pool, pvp=pvp):
                return escrow_repo.jackpot_claim(user_id), escrow_repo.jackpot_pool()
            return 0, pool
        except Exception:
            _log.exception("ジャックポットの抽選に失敗")
            return 0, 0

    def abort_game(self, guild_id: int, user_id: int, escrow_id: int) -> None:
        escrow_repo = self._escrow.for_guild(guild_id)
        try:
            escrow_repo.refund(escrow_id)
        finally:
            self.sessions.end(user_id)

    # ------------------------------ ゲーム中の参照・追加の賭け ------------------------------ #
    def balance_of(self, guild_id: int, user_id: int) -> int:
        return self._wallet.for_guild(guild_id).balance(user_id)

    def jackpot_pool(self, guild_id: int) -> int:
        """サーバー共通ジャックポットの現在積立額。"""
        return self._escrow.for_guild(guild_id).jackpot_pool()

    def escrow_amount(self, guild_id: int, escrow_id: int) -> int:
        return self._escrow.for_guild(guild_id).escrow_amount(escrow_id)

    def add_to_escrow(self, guild_id: int, escrow_id: int, extra: int, credit: bool = False) -> bool:
        """預かり金を足す（ブラックジャックのダブル）。credit なら足りない分を帝愛から借りる。"""
        return self._escrow.for_guild(guild_id).add_to_escrow(escrow_id, extra, credit=credit)

    def rtp_level(self, guild_id: int, game: str) -> int:
        return self._rtp.for_guild(guild_id).rtp_level_get(game)

    def rtp_levels(self, guild_id: int) -> dict[str, int]:
        return self._rtp.for_guild(guild_id).rtp_levels()

    def record_pachinko_set(self, guild_id: int, user_id: int, bet: int, balls: int, result: SetResult) -> None:
        """パチンコの統計用の記録（記録先が無い構成では何もしない）。"""
        if self._pachinko is not None:
            self._pachinko.for_guild(guild_id).pachinko_record_set(user_id, bet, balls, result)
