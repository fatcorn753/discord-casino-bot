"""Activity 向けソロ 5 ゲーム（BJ・ルーレット・スロット・チンチロ・パチンコ）の実行・セッション管理。"""

import asyncio
import logging
import random
from dataclasses import dataclass
from typing import Any

from cogs.activity.schemas import serialize_settlement, serialize_skin
from cogs.casino import pachinko as play_pa
from cogs.casino.common import BeginFailure, CasinoDeps, GameContext, begin_context
from cogs.shared.messages import format_failure
from domain.games import blackjack as bj_rules
from domain.games import chinchiro as ch_rules
from domain.games import pachinko as pa_rules
from domain.games import roulette as ro_rules
from domain.games import rtplevel
from domain.games import slot as sl_rules

_log = logging.getLogger(__name__)
SOLO_TIMEOUT_SECONDS = 120.0
WHEEL_ORDER: tuple[int, ...] = (
    0,
    32,
    15,
    19,
    4,
    21,
    2,
    25,
    17,
    34,
    6,
    27,
    13,
    36,
    11,
    30,
    8,
    23,
    10,
    5,
    24,
    16,
    33,
    1,
    20,
    14,
    31,
    9,
    22,
    18,
    29,
    7,
    28,
    12,
    35,
    3,
    26,
)
_SLOT_SWAP_KEYS = ("🍒", "🍋", "🍇", "🔔", "💎", "7️⃣")


@dataclass
class _BlackjackSession:
    ctx: GameContext
    game: bj_rules.Game
    base_bet: int
    timeout_task: asyncio.Task[None] | None = None


@dataclass
class _ChinchiroSession:
    ctx: GameContext
    dealer_rolls: list[tuple[tuple[int, ...], ch_rules.Hand]]
    player_rolls: list[tuple[tuple[int, ...], ch_rules.Hand]]
    timeout_task: asyncio.Task[None] | None = None


def _bj_card(card: tuple[str, str]) -> dict[str, str]:
    return {"rank": card[0], "suit": card[1]}


def _bj_payload(
    session: _BlackjackSession,
    *,
    reveal: bool,
    outcome: str | None = None,
    settlement: dict[str, Any] | None = None,
) -> dict[str, Any]:
    g = session.game
    dealer_cards = [_bj_card(c) for c in g.dealer] if reveal else [_bj_card(g.dealer[0]), {"rank": "?", "suit": "?"}]
    dealer_value = bj_rules.value(g.dealer) if reveal else bj_rules.value([g.dealer[0]])
    player_value = bj_rules.value(g.player)
    return {
        "game": "blackjack",
        "bet": session.ctx.bet,
        "base_bet": session.base_bet,
        "doubled": g.doubled,
        "finished": g.finished,
        "can_double": (not g.finished) and len(g.player) == 2 and (not g.doubled),
        "player": [_bj_card(c) for c in g.player],
        "player_value": player_value,
        "dealer": dealer_cards,
        "dealer_value": dealer_value,
        "outcome": outcome,
        "skin": serialize_skin(session.ctx.skin),
        "settlement": settlement,
    }


def _roll_item(dice: tuple[int, ...], hand: ch_rules.Hand) -> dict[str, Any]:
    return {"dice": list(dice), "kind": hand.kind, "value": hand.value, "name": hand.name}


def _ch_payload(
    session: _ChinchiroSession,
    *,
    finished: bool,
    outcome: str | None = None,
    multiplier: int = 0,
    settlement: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "game": "chinchiro",
        "bet": session.ctx.bet,
        "max_rolls": ch_rules.MAX_ROLLS,
        "finished": finished,
        "dealer_rolls": [_roll_item(d, h) for d, h in session.dealer_rolls],
        "player_rolls": [_roll_item(d, h) for d, h in session.player_rolls],
        "outcome": outcome,
        "multiplier": multiplier,
        "skin": serialize_skin(session.ctx.skin),
        "settlement": settlement,
    }


class SoloGameManager:
    """ソロ 5 ゲームの状態・精算・タイムアウトを調停する（SQLite escrow / Sessions 完全共有）。"""

    def __init__(
        self,
        deps: CasinoDeps,
        *,
        rng: random.Random | None = None,
        timeout_seconds: float = SOLO_TIMEOUT_SECONDS,
    ) -> None:
        self._deps = deps
        self._rng = rng or random.SystemRandom()
        self._timeout_seconds = timeout_seconds
        self._bj_sessions: dict[int, _BlackjackSession] = {}
        self._ch_sessions: dict[int, _ChinchiroSession] = {}
        self._lock = asyncio.Lock()

    def _cancel_task(self, task: asyncio.Task[None] | None) -> None:
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    def close(self) -> None:
        """進行中ソロゲームの自動精算タイマーを停止する（預かり金は動かさない）。"""
        for s in self._bj_sessions.values():
            self._cancel_task(s.timeout_task)
        for s in self._ch_sessions.values():
            self._cancel_task(s.timeout_task)
        self._bj_sessions.clear()
        self._ch_sessions.clear()

    def active_state(self, user_id: int) -> dict[str, Any] | None:
        """再読込・再オープン時に復元できる進行中ソロ状態を返す。"""
        bj = self._bj_sessions.get(user_id)
        if bj is not None and not bj.game.finished:
            return _bj_payload(bj, reveal=False)
        ch = self._ch_sessions.get(user_id)
        if ch is not None and not ch.ctx.done:
            return _ch_payload(ch, finished=False)
        return None

    # ---------------------------- ブラックジャック ---------------------------- #
    def _settle_bj(self, session: _BlackjackSession) -> dict[str, Any]:
        self._cancel_task(session.timeout_task)
        session.timeout_task = None
        outcome = session.game.result()
        payout = bj_rules.payout(outcome, session.ctx.bet)
        # ミッションの判定に使う印。チャット版（cogs/casino/blackjack.py）とそろえる
        tags = set()
        if outcome in ("win", "blackjack") and session.game.doubled:
            tags.add("double_win")
        if outcome == "blackjack":
            tags.add("natural")
        net = session.ctx.settle(payout, tags=tags)
        settlement = serialize_settlement(session.ctx, payout, net, teiai_svc=self._deps.teiai)
        self._bj_sessions.pop(session.ctx.user_id, None)
        return _bj_payload(session, reveal=True, outcome=outcome, settlement=settlement)

    def _arm_bj_timeout(self, session: _BlackjackSession) -> None:
        self._cancel_task(session.timeout_task)
        uid = session.ctx.user_id

        async def _auto_stand() -> None:
            await asyncio.sleep(self._timeout_seconds)
            async with self._lock:
                cur = self._bj_sessions.get(uid)
                if cur is None or cur is not session or cur.ctx.done:
                    return
                cur.game.stand()
                self._settle_bj(cur)

        session.timeout_task = asyncio.get_running_loop().create_task(_auto_stand())

    async def bj_start(self, guild_id: int, user_id: int, name: str, bet: int) -> tuple[bool, dict[str, Any]]:
        got = begin_context(self._deps, guild_id, user_id, name, bet, "ブラックジャック")
        if isinstance(got, BeginFailure):
            return False, {"title": got.title, "error": got.text}
        try:
            game = bj_rules.Game(self._rng)
            session = _BlackjackSession(ctx=got, game=game, base_bet=bet)
            async with self._lock:
                if game.finished:
                    return True, self._settle_bj(session)
                self._bj_sessions[user_id] = session
                self._arm_bj_timeout(session)
                return True, _bj_payload(session, reveal=False)
        except Exception:
            got.abort()
            raise

    async def bj_hit(self, guild_id: int, user_id: int) -> tuple[bool, dict[str, Any]]:
        async with self._lock:
            session = self._bj_sessions.get(user_id)
            if session is None or session.ctx.guild_id != guild_id or session.game.finished:
                return False, {"title": "対局がありません", "error": "進行中のブラックジャックがありません。"}
            session.game.hit()
            if session.game.finished:
                return True, self._settle_bj(session)
            self._arm_bj_timeout(session)
            return True, _bj_payload(session, reveal=False)

    async def bj_stand(self, guild_id: int, user_id: int) -> tuple[bool, dict[str, Any]]:
        async with self._lock:
            session = self._bj_sessions.get(user_id)
            if session is None or session.ctx.guild_id != guild_id or session.game.finished:
                return False, {"title": "対局がありません", "error": "進行中のブラックジャックがありません。"}
            session.game.stand()
            return True, self._settle_bj(session)

    async def bj_double(
        self, guild_id: int, user_id: int, *, credit_confirmed: bool = False
    ) -> tuple[bool, dict[str, Any]]:
        async with self._lock:
            session = self._bj_sessions.get(user_id)
            if session is None or session.ctx.guild_id != guild_id or session.game.finished:
                return False, {"title": "対局がありません", "error": "進行中のブラックジャックがありません。"}
            if len(session.game.player) != 2 or session.game.doubled:
                return False, {"title": "ダブルできません", "error": "ダブルは最初の2枚のときだけ選べます。"}
            casino = session.ctx.casino
            eid = session.ctx.escrow_id
            if not casino.add_to_escrow(guild_id, eid, session.ctx.bet):
                need = session.ctx.bet - casino.balance_of(guild_id, user_id)
                can, why = self._deps.teiai.can_borrow_for_bet(guild_id, user_id, need)
                if not can:
                    return False, {"title": "ダブルできません", "error": f"ペリカが足りません。{format_failure(why)}"}
                if not credit_confirmed:
                    return True, {
                        "needs_credit_confirm": True,
                        "need_amount": need,
                        "game": "blackjack",
                    }
                if not casino.add_to_escrow(guild_id, eid, session.ctx.bet, credit=True):
                    return False, {"title": "ダブルできません", "error": "帝愛から借りられませんでした。"}
            session.ctx.bet = casino.escrow_amount(guild_id, eid)
            session.game.double()
            return True, self._settle_bj(session)

    # ------------------------------ ルーレット ------------------------------ #
    async def roulette_spin(
        self, guild_id: int, user_id: int, name: str, bet: int, kind: str, number: int | None = None
    ) -> tuple[bool, dict[str, Any]]:
        if kind not in ro_rules.BETS:
            return False, {"title": "賭け方が不正です", "error": "有効な賭け方を指定してください。"}
        if kind == "number" and (number is None or not 0 <= number <= 36):
            return False, {"title": "数字が必要です", "error": "0〜36 の数字を指定してください。"}
        if kind != "number" and number is not None:
            return False, {"title": "数字は不要です", "error": "数字指定はストレート賭けのときだけです。"}
        got = begin_context(self._deps, guild_id, user_id, name, bet, "ルーレット")
        if isinstance(got, BeginFailure):
            return False, {"title": got.title, "error": got.text}
        try:
            result = ro_rules.spin(self._rng)
            payout = ro_rules.payout(kind, bet, result, number)
            tags = {"roulette_number"} if kind == "number" and payout > 0 else set()
            net = got.settle(payout, rtp_kind=kind, tags=tags)
            return True, {
                "game": "roulette",
                "bet": bet,
                "kind": kind,
                "number": number,
                "result": result,
                "color": ro_rules.color_of(result),
                "pocket_index": WHEEL_ORDER.index(result),
                "won": ro_rules.wins(kind, result, number),
                "skin": serialize_skin(got.skin),
                "settlement": serialize_settlement(got, payout, net, teiai_svc=self._deps.teiai),
            }
        except Exception:
            got.abort()
            raise

    # ------------------------------- スロット ------------------------------- #
    async def slot_spin(self, guild_id: int, user_id: int, name: str, bet: int) -> tuple[bool, dict[str, Any]]:
        got = begin_context(self._deps, guild_id, user_id, name, bet, "スロット")
        if isinstance(got, BeginFailure):
            return False, {"title": got.title, "error": got.text}
        try:
            grid = sl_rules.spin(self._rng)
            payout = int(bet * sl_rules.multiplier(grid))
            tags = {"slot_bell"} if sl_rules.has_high_line(grid) else set()
            net = got.settle(payout, tags=tags)
            swap = (got.skin.reel_symbols if got.skin else None) or {}
            display_grid = [swap.get(sym, sym) for sym in grid]
            hits = sl_rules.hits(grid)
            hit_names = {h.name for h in hits}
            winning_lines = [{"name": ln, "indices": list(idxs)} for ln, idxs in sl_rules.LINES if ln in hit_names]
            symbol_map = {s: swap.get(s, s) for s in _SLOT_SWAP_KEYS if swap.get(s, s) != s}
            return True, {
                "game": "slot",
                "bet": bet,
                "grid": list(grid),
                "display_grid": display_grid,
                "symbol_map": symbol_map,
                "hits": [{"name": h.name, "symbol": swap.get(h.symbol, h.symbol), "mult": h.mult} for h in hits],
                "winning_lines": winning_lines,
                "label": sl_rules.label(grid),
                "jackpot": sl_rules.is_jackpot(grid),
                "skin": serialize_skin(got.skin),
                "settlement": serialize_settlement(got, payout, net, teiai_svc=self._deps.teiai),
            }
        except Exception:
            got.abort()
            raise

    # ----------------------------- チンチロ（ソロ） ----------------------------- #
    def _settle_ch(self, session: _ChinchiroSession) -> dict[str, Any]:
        self._cancel_task(session.timeout_task)
        session.timeout_task = None
        player = session.player_rolls[-1][1] if session.player_rolls else ch_rules.Hand(ch_rules.MENASHI)
        dealer = session.dealer_rolls[-1][1]
        outcome = ch_rules.compare(player, dealer)
        payout, extra = ch_rules.payout(session.ctx.bet, outcome)
        zorome = outcome.result == "win" and player.kind in (ch_rules.PINZORO, ch_rules.ARASHI)
        net = session.ctx.settle(payout, penalty=extra, tags={"zorome"} if zorome else set())
        settlement = serialize_settlement(session.ctx, payout, net, teiai_svc=self._deps.teiai)
        self._ch_sessions.pop(session.ctx.user_id, None)
        return _ch_payload(
            session,
            finished=True,
            outcome=outcome.result,
            multiplier=outcome.multiplier,
            settlement=settlement,
        )

    def _arm_ch_timeout(self, session: _ChinchiroSession) -> None:
        self._cancel_task(session.timeout_task)
        uid = session.ctx.user_id

        async def _auto_roll() -> None:
            await asyncio.sleep(self._timeout_seconds)
            async with self._lock:
                cur = self._ch_sessions.get(uid)
                if cur is None or cur is not session or cur.ctx.done:
                    return
                while len(cur.player_rolls) < ch_rules.MAX_ROLLS:
                    dice = ch_rules.roll_dice(self._rng)
                    hand = ch_rules.classify(dice)
                    cur.player_rolls.append((dice, hand))
                    if hand.kind != ch_rules.MENASHI:
                        break
                self._settle_ch(cur)

        session.timeout_task = asyncio.get_running_loop().create_task(_auto_roll())

    async def ch_start(self, guild_id: int, user_id: int, name: str, bet: int) -> tuple[bool, dict[str, Any]]:
        got = begin_context(self._deps, guild_id, user_id, name, bet, "チンチロ")
        if isinstance(got, BeginFailure):
            return False, {"title": got.title, "error": got.text}
        try:
            dealer_rolls = ch_rules.play_hand(self._rng)
            session = _ChinchiroSession(ctx=got, dealer_rolls=dealer_rolls, player_rolls=[])
            async with self._lock:
                self._ch_sessions[user_id] = session
                self._arm_ch_timeout(session)
                return True, _ch_payload(session, finished=False)
        except Exception:
            got.abort()
            raise

    async def ch_roll(self, guild_id: int, user_id: int) -> tuple[bool, dict[str, Any]]:
        async with self._lock:
            session = self._ch_sessions.get(user_id)
            if session is None or session.ctx.guild_id != guild_id or session.ctx.done:
                return False, {"title": "対局がありません", "error": "進行中のチンチロがありません。"}
            dice = ch_rules.roll_dice(self._rng)
            hand = ch_rules.classify(dice)
            session.player_rolls.append((dice, hand))
            if hand.kind != ch_rules.MENASHI or len(session.player_rolls) >= ch_rules.MAX_ROLLS:
                return True, self._settle_ch(session)
            self._arm_ch_timeout(session)
            return True, _ch_payload(session, finished=False)

    # ------------------------------- パチンコ ------------------------------- #
    async def pachinko_play(
        self, guild_id: int, user_id: int, name: str, bet: int, sets: int = 1
    ) -> tuple[bool, dict[str, Any]]:
        sets_count = max(1, min(int(sets), pa_rules.MAX_SETS))
        total = bet * sets_count
        got = begin_context(self._deps, guild_id, user_id, name, total, "パチンコ")
        if isinstance(got, BeginFailure):
            return False, {"title": got.title, "error": got.text}
        try:
            results = [pa_rules.roll_set(self._rng) for _ in range(sets_count)]
            level = got.casino.rtp_level(guild_id, "パチンコ")
            raw = [bet * r.mult for r in results]
            adjusted = [rtplevel.adjust("パチンコ", level, bet, p) for p in raw]
            got.rtp_shift = sum(adjusted) - sum(raw)
            net = got.settle(
                sum(adjusted),
                rtp_done=True,
                tags={"pachinko_chain3"} if any(r.chains >= 3 for r in results) else set(),
                event_payouts=tuple((bet, p) for p in adjusted),
            )
            for r in results:
                try:
                    got.casino.record_pachinko_set(guild_id, user_id, bet, pa_rules.BALLS_PER_SET, r)
                except Exception as exc:
                    _log.warning("パチンコ統計の記録に失敗: %r", exc)
            frames = (
                play_pa.single_frames(self._rng, results[0], got.skin)
                if sets_count == 1
                else play_pa.multi_frames(self._rng, results, got.skin)
            )
            pushed = play_pa.skin_frames(play_pa.extra_frames(got.skin, "pushed")[:1], got.skin)
            return True, {
                "game": "pachinko",
                "per_bet": bet,
                "sets_count": sets_count,
                "top_mult": play_pa.top_round(results),
                "max_chains": max((r.chains for r in results), default=0),
                "results": [
                    {
                        "starts": r.starts,
                        "mult": r.mult,
                        "chains": r.chains,
                        "rounds": [x for s in r.spins for x in s.rounds],
                    }
                    for r in results
                ],
                "frames": [{"text": f.text, "mood": f.mood, "push": f.push} for f in frames],
                "pushed_text": pushed[0].text if pushed else "",
                "legend": play_pa.pachinko_legend(got.skin),
                "skin": serialize_skin(got.skin),
                "settlement": serialize_settlement(got, sum(raw), net, teiai_svc=self._deps.teiai),
            }
        except Exception:
            got.abort()
            raise
