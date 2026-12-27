"""黒服狙撃（`/カジノ 黒服狙撃`）の試合進行エンジン。Discord UI の描画には依存しない。"""

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from cogs.casino.common import BeginFailure, CasinoDeps, GameContext, begin_context
from cogs.shared.tasks import spawn_guarded_task
from domain.games import manhunt as rules

_log = logging.getLogger(__name__)
RNG = random.SystemRandom()

GAME = "黒服狙撃"

STAGE_LOBBY = "lobby"
STAGE_AWAITING_HIDER = "awaiting_hider"
STAGE_PLAYING = "playing"
STAGE_FOLDED = "folded"
STAGE_DONE = "done"
STAGE_FAILED = "failed"

Listener = Callable[["ManhuntMatch"], Awaitable[None]]


@dataclass(frozen=True)
class PlayerResult:
    """決着したプレイヤー 1 人分の精算結果。"""

    user_id: int
    name: str
    role: str
    stake: int
    net: int
    won: bool
    notices: list[str] = field(default_factory=list)


class ManhuntMatch:
    """1 試合の募集・役職割り当て・タイマー進行・賭け金精算を調停する。"""

    def __init__(
        self,
        deps: CasinoDeps,
        guild_id: int,
        bet: int,
        host_id: int,
        closes_at: float,
        preferred_role: str = "random",
        join_seconds: int | None = None,
    ) -> None:
        self.deps = deps
        self.guild_id = guild_id
        self.base_bet = bet
        self.host_id = host_id
        self.closes_at = closes_at
        self.preferred_role = (
            preferred_role if preferred_role in ("random", rules.ROLE_GUARD, rules.ROLE_HIDER) else "random"
        )
        self.join_seconds = join_seconds or rules.JOIN_SECONDS
        self.channel_id = 0
        self.skin: Any = None
        self.seats: dict[int, GameContext] = {}
        self.role_of: dict[int, str] = {}
        self.user_of: dict[str, int] = {}
        self.game: rules.ManhuntGame | None = None
        self.stage: str = STAGE_LOBBY
        self.hider_ready: bool = False
        self.phase_deadline: float | None = None
        self.guard_started_at: float | None = None
        self.status_line: str = ""
        self.results: list[PlayerResult] = []
        self.listeners: list[Listener] = []
        self._lock = asyncio.Lock()
        self._lobby_task: asyncio.Task[None] | None = None
        self._phase_task: asyncio.Task[None] | None = None

    def now_ts(self) -> float:
        """IClock 経由の現在 UNIX 秒を返す。"""
        return self.deps.casino.clock.now().timestamp()

    @property
    def started(self) -> bool:
        return self.stage != STAGE_LOBBY

    @property
    def finished(self) -> bool:
        return self.stage in (STAGE_FOLDED, STAGE_DONE, STAGE_FAILED)

    @property
    def current_stake(self) -> int:
        rate = self.game.bet_rate if self.game is not None else 1
        return self.base_bet * rate

    @property
    def guard_id(self) -> int | None:
        return self.user_of.get(rules.ROLE_GUARD)

    @property
    def hider_id(self) -> int | None:
        return self.user_of.get(rules.ROLE_HIDER)

    def name_of(self, uid: int) -> str:
        ctx = self.seats.get(uid)
        return ctx.name if ctx and ctx.name else f"<@{uid}>"

    def live_guard_clock(self) -> float:
        """表示用の現在残り持ち時間（黒服フェーズ中は経過時間を差し引く）。"""
        if self.game is None:
            return float(rules.GUARD_CLOCK_SECONDS)
        if self.stage != STAGE_PLAYING or self.game.phase != rules.PHASE_GUARD or self.guard_started_at is None:
            return self.game.guard_clock
        elapsed = max(0.0, self.now_ts() - self.guard_started_at)
        return max(0.0, self.game.guard_clock - elapsed)

    async def _notify(self) -> None:
        for listener in list(self.listeners):
            try:
                await listener(self)
            except Exception:
                _log.exception("黒服狙撃の表示更新に失敗")

    def _cancel_task(self, task: asyncio.Task[None] | None) -> None:
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    def _cancel_timers(self) -> None:
        self._cancel_task(self._lobby_task)
        self._cancel_task(self._phase_task)
        self._lobby_task = None
        self._phase_task = None

    # --------------------------- 募集 --------------------------- #
    def seat_host(self, ctx: GameContext) -> None:
        self.seats[ctx.user_id] = ctx
        self.skin = ctx.skin

    def schedule_lobby_timeout(self) -> None:
        async def auto_close() -> None:
            await asyncio.sleep(self.join_seconds)
            await self.fold_lobby_timeout()

        self._lobby_task = spawn_guarded_task(auto_close(), label="黒服狙撃の募集締切タイマー")

    async def fold_lobby_timeout(self) -> None:
        async with self._lock:
            if self.started:
                return
            self._abort_all_locked(
                "対戦相手が集まらなかったため、募集を取り消しました（賭け金は返金しました）。", STAGE_FOLDED
            )
        await self._notify()

    async def cancel_lobby(self, user_id: int) -> str | None:
        async with self._lock:
            if self.started:
                return "すでに対戦が始まっています。"
            if user_id != self.host_id:
                return "募集を取り消せるのは募集主だけです。"
            self._abort_all_locked("募集主が募集を取り消しました（賭け金は返金しました）。", STAGE_FOLDED)
            self._cancel_timers()
        await self._notify()
        return None

    def _assign_roles(self, host_id: int, joiner_id: int) -> None:
        if self.preferred_role == rules.ROLE_GUARD:
            guard_uid, hider_uid = host_id, joiner_id
        elif self.preferred_role == rules.ROLE_HIDER:
            guard_uid, hider_uid = joiner_id, host_id
        elif RNG.random() < 0.5:
            guard_uid, hider_uid = host_id, joiner_id
        else:
            guard_uid, hider_uid = joiner_id, host_id
        self.role_of = {guard_uid: rules.ROLE_GUARD, hider_uid: rules.ROLE_HIDER}
        self.user_of = {rules.ROLE_GUARD: guard_uid, rules.ROLE_HIDER: hider_uid}

    async def join(self, user_id: int, name: str) -> tuple[str | BeginFailure | None, str | None]:
        """2 人目のプレイヤーが参加する。`(失敗理由, 参加者の役職)` を返す。"""
        async with self._lock:
            if self.started:
                return "すでに対戦が始まっています。", None
            if user_id in self.seats:
                return "すでに参加しています。", None
            got = begin_context(self.deps, self.guild_id, user_id, name, self.base_bet, GAME)
            if isinstance(got, BeginFailure):
                return got, None
            self.seats[user_id] = got
            self._assign_roles(self.host_id, user_id)
            self.game = rules.ManhuntGame(RNG)
            self.stage = STAGE_AWAITING_HIDER
            self.status_line = (
                f"マッチング成立！ 潜伏者は「🎭 潜伏者パネル」を開いてゲームを開始してください"
                f"（{rules.HIDER_READY_SECONDS}秒以内に自動で開始します）。"
            )
            self._cancel_task(self._lobby_task)
            self._lobby_task = None
            self._arm_hider_ready_timer_locked()
            assigned = self.role_of[user_id]
        await self._notify()
        return None, assigned

    def _arm_hider_ready_timer_locked(self) -> None:
        self._cancel_task(self._phase_task)
        self.phase_deadline = self.now_ts() + rules.HIDER_READY_SECONDS

        async def auto_begin() -> None:
            await asyncio.sleep(rules.HIDER_READY_SECONDS)
            await self._begin_play_from_awaiting()

        self._phase_task = spawn_guarded_task(auto_begin(), label="黒服狙撃の自動開始タイマー")

    async def _begin_play_from_awaiting(self) -> None:
        async with self._lock:
            if self.stage != STAGE_AWAITING_HIDER or self.game is None:
                return
            self.stage = STAGE_PLAYING
            self.status_line = (
                f"ターン {self.game.turn} 開始！ 潜伏者は {rules.MOVE_SECONDS}秒以内に移動先を選択してください。"
            )
            self._arm_phase_timer_locked()
        await self._notify()

    async def mark_hider_ready(self, user_id: int) -> str | None:
        """潜伏者が秘匿パネルを開いた合図で、第 1 ターンを開始する。"""
        changed = False
        async with self._lock:
            if user_id != self.hider_id:
                return "潜伏者専用の操作です。"
            if self.finished:
                return "この試合はすでに決着しています。"
            self.hider_ready = True
            if self.stage == STAGE_AWAITING_HIDER and self.game is not None:
                self.stage = STAGE_PLAYING
                self.status_line = (
                    f"ターン {self.game.turn} 開始！ 潜伏者は {rules.MOVE_SECONDS}秒以内に移動先を選択してください。"
                )
                self._arm_phase_timer_locked()
                changed = True
        if changed:
            await self._notify()
        return None

    # --------------------------- フェーズ進行とタイマー --------------------------- #
    def _arm_phase_timer_locked(self) -> None:
        self._cancel_task(self._phase_task)
        self._phase_task = None
        if self.stage != STAGE_PLAYING or self.game is None or self.game.finished:
            self.phase_deadline = None
            return
        turn = self.game.turn
        phase = self.game.phase
        if phase == rules.PHASE_RAISE_RESPONSE:
            self._spawn_timer_locked(rules.RAISE_RESPONSE_SECONDS, lambda: self._on_raise_response_timeout(turn))
        elif phase == rules.PHASE_MOVE:
            self._spawn_timer_locked(rules.MOVE_SECONDS, lambda: self._on_move_timeout(turn))
        elif phase == rules.PHASE_GUARD:
            rem = max(0.05, self.game.guard_clock)
            self.guard_started_at = self.now_ts()
            self._spawn_timer_locked(rem, lambda: self._on_guard_timeout(turn))

    def _spawn_timer_locked(self, delay: float, callback: Callable[[], Awaitable[None]]) -> None:
        self.phase_deadline = self.now_ts() + delay

        async def runner() -> None:
            await asyncio.sleep(delay)
            await callback()

        self._phase_task = spawn_guarded_task(runner(), label="黒服狙撃のフェーズタイマー")

    async def _on_raise_response_timeout(self, turn: int) -> None:
        async with self._lock:
            if self.stage != STAGE_PLAYING or self.game is None:
                return
            if self.game.turn != turn or self.game.phase != rules.PHASE_RAISE_RESPONSE:
                return
            if self.game.raise_by is None:
                return
            responder_role = self.game.other_role(self.game.raise_by)
            self.game.respond_raise(responder_role, False)
            self.status_line = (
                f"⏱️ レイズ返答の時間切れ（{self.name_of(self.user_of[responder_role])} がフォールド扱い）"
            )
            self._settle_locked()
            self._cancel_timers()
        await self._notify()

    async def _on_move_timeout(self, turn: int) -> None:
        async with self._lock:
            if self.stage != STAGE_PLAYING or self.game is None:
                return
            if self.game.turn != turn or self.game.phase != rules.PHASE_MOVE:
                return
            self._apply_moves_locked(rules.MOVE_STAY, auto=True)
        await self._notify()

    async def _on_guard_timeout(self, turn: int) -> None:
        async with self._lock:
            if self.stage != STAGE_PLAYING or self.game is None:
                return
            if self.game.turn != turn or self.game.phase != rules.PHASE_GUARD:
                return
            if self._sync_guard_clock_locked(force_expire=True):
                self._cancel_timers()
            else:
                return
        await self._notify()

    def _sync_guard_clock_locked(self, *, force_expire: bool = False) -> bool:
        if self.game is None or self.guard_started_at is None:
            return False
        elapsed = max(0.0, self.now_ts() - self.guard_started_at)
        if force_expire:
            elapsed = max(elapsed, self.game.guard_clock)
        self.guard_started_at = self.now_ts()
        expired = self.game.consume_guard_clock(elapsed)
        if expired:
            self.guard_started_at = None
            self.status_line = "⏱️ 黒服の持ち時間が尽きました！ 潜伏者の勝利！"
            self._settle_locked()
            return True
        return False

    # --------------------------- プレイヤー操作 --------------------------- #
    def _both_can_afford(self, extra: int) -> bool:
        return all(self.deps.casino.balance_of(self.guild_id, uid) >= extra for uid in self.seats)

    async def reserve_double_bet(self, user_id: int) -> str | None:
        """次ターンの倍プッシュを事前予約する。潜伏者の予約はターン切替まで非公開とする。"""
        async with self._lock:
            if self.stage != STAGE_PLAYING or self.game is None:
                return "現在は操作できません。"
            role = self.role_of.get(user_id)
            if role is None:
                return "この試合の参加者ではありません。"
            extra = self.base_bet * self.game.bet_rate
            if not self._both_can_afford(extra):
                return (
                    f"両者のうち手持ちが {extra:,} ペリカに満たないプレイヤーがいるため、倍プッシュを予約できません。"
                )
            res = self.game.reserve_double_bet(role)
            if not res.ok:
                return res.reason
            if role == rules.ROLE_GUARD:
                self.status_line = f"💰 **{self.name_of(user_id)}** が次ターンの倍プッシュ（**{self.game.bet_rate * 2}倍**）を予約しました。"
        await self._notify()
        return None

    async def respond_raise(self, user_id: int, call: bool) -> str | None:
        async with self._lock:
            if self.stage != STAGE_PLAYING or self.game is None:
                return "現在は操作できません。"
            role = self.role_of.get(user_id)
            if role is None:
                return "この試合の参加者ではありません。"
            if not call:
                res = self.game.respond_raise(role, False)
                if not res.ok:
                    return res.reason
                self.status_line = f"🏳️ **{self.name_of(user_id)}** がフォールドしました！"
                self._settle_locked()
                self._cancel_timers()
            else:
                err = self._execute_call_locked(user_id, role)
                if err is not None:
                    return err
        await self._notify()
        return None

    def _charge_both_escrows_locked(self, extra: int) -> str | None:
        if not self._both_can_afford(extra):
            return "どちらかの残高が不足しているためコールできません（フォールドしてください）。"
        guard_ctx = self.seats[self.user_of[rules.ROLE_GUARD]]
        hider_ctx = self.seats[self.user_of[rules.ROLE_HIDER]]
        if not self.deps.casino.add_to_escrow(self.guild_id, guard_ctx.escrow_id, extra):
            return "賭け金の追加預かりに失敗しました。"
        if not self.deps.casino.add_to_escrow(self.guild_id, hider_ctx.escrow_id, extra):
            self._abort_all_locked("賭け金の追加預かりに失敗したため、試合を中断して返金しました。", STAGE_FAILED)
            self._cancel_timers()
            return "ABORTED"
        guard_ctx.bet = self.deps.casino.escrow_amount(self.guild_id, guard_ctx.escrow_id) or (guard_ctx.bet + extra)
        hider_ctx.bet = self.deps.casino.escrow_amount(self.guild_id, hider_ctx.escrow_id) or (hider_ctx.bet + extra)
        return None

    def _execute_call_locked(self, user_id: int, role: str) -> str | None:
        assert self.game is not None
        if self.game.phase != rules.PHASE_RAISE_RESPONSE or self.game.raise_by is None:
            return "レイズ返答待ちではありません。"
        if role != self.game.other_role(self.game.raise_by):
            return "レイズに返答できるのは相手プレイヤーのみです。"
        extra = self.base_bet * self.game.bet_rate
        err = self._charge_both_escrows_locked(extra)
        if err == "ABORTED":
            return None
        if err is not None:
            return err
        self.game.respond_raise(role, True)
        self.status_line = (
            f"✅ **{self.name_of(user_id)}** がコール！ 賭け金レートが **{self.game.bet_rate}倍** に上昇！"
        )
        self._arm_phase_timer_locked()
        return None

    async def submit_hider_move(self, user_id: int, move: str) -> str | None:
        async with self._lock:
            if self.stage != STAGE_PLAYING or self.game is None:
                return "現在は操作できません。"
            if self.role_of.get(user_id) != rules.ROLE_HIDER:
                return "移動できるのは潜伏者だけです。"
            if self.game.phase != rules.PHASE_MOVE:
                return "現在は移動フェーズではありません。"
            self._apply_moves_locked(move, auto=False)
        await self._notify()
        return None

    def _apply_moves_locked(self, move: str, *, auto: bool) -> None:
        assert self.game is not None
        rec = self.game.resolve_moves(move, RNG)
        if rec.quota_announced:
            self.status_line = "🚨 **ノルマ達成！** 潜伏者がバーストを2回発生させました！ 最終ターン終了まで生存すれば潜伏者の勝利です。"
        elif auto:
            self.status_line = f"⏱️ ターン {rec.turn}：潜伏者は時間切れのため留まりました。黒服フェーズへ移行します。"
        else:
            self.status_line = f"ターン {rec.turn} 集計完了！ 黒服フェーズへ移行します。"
        self._arm_phase_timer_locked()

    async def modify_capacity(self, user_id: int, room_id: str, delta: int) -> str | None:
        async with self._lock:
            if self.stage != STAGE_PLAYING or self.game is None:
                return "現在は操作できません。"
            if self.role_of.get(user_id) != rules.ROLE_GUARD:
                return "定員操作ができるのは黒服だけです。"
            if self._sync_guard_clock_locked():
                self._cancel_timers()
            else:
                res = self.game.modify_capacity(room_id, delta)
                if not res.ok:
                    return res.reason
                sign = "+1" if delta > 0 else "-1"
                self.status_line = (
                    f"🔧 黒服が次ターンの **{rules.short_room(room_id)}** の定員を **{sign}** 操作しました。"
                )
        await self._notify()
        return None

    async def shoot_unit(self, user_id: int, unit_id: str) -> str | None:
        async with self._lock:
            if self.stage != STAGE_PLAYING or self.game is None:
                return "現在は操作できません。"
            if self.role_of.get(user_id) != rules.ROLE_GUARD:
                return "狙撃ができるのは黒服だけです。"
            if self._sync_guard_clock_locked():
                self._cancel_timers()
            else:
                shot = self.game.shoot_unit(unit_id)
                if not shot.ok:
                    return shot.reason
                if shot.hit:
                    self.guard_started_at = None
                    self.status_line = f"💥 **命中！** `{unit_id}` が潜伏者でした！ 黒服の勝利！"
                    self._settle_locked()
                    self._cancel_timers()
                elif self.game.finished:
                    self.guard_started_at = None
                    self.status_line = f"💨 **外れ…！** `{unit_id}` は NPC で残弾が尽きました！ 潜伏者の勝利！"
                    self._settle_locked()
                    self._cancel_timers()
                else:
                    self.status_line = f"💨 **外れ…！** `{unit_id}` は NPC でした（残弾 {shot.remaining_bullets} 発）。"
        await self._notify()
        return None

    async def end_turn(self, user_id: int) -> str | None:
        async with self._lock:
            if self.stage != STAGE_PLAYING or self.game is None:
                return "現在は操作できません。"
            if self.role_of.get(user_id) != rules.ROLE_GUARD:
                return "ターン終了できるのは黒服だけです。"
            if self._sync_guard_clock_locked():
                self._cancel_timers()
            elif self.game.phase != rules.PHASE_GUARD:
                return "いまは黒服フェーズではありません。"
            else:
                err = self._advance_turn_locked()
                if err is not None:
                    return err
        await self._notify()
        return None

    def _advance_turn_locked(self) -> str | None:
        assert self.game is not None
        self.guard_started_at = None
        if self.game.turn >= rules.MAX_TURNS:
            res = self.game.end_guard_turn(RNG)
            if not res.ok:
                return res.reason
            self.status_line = "🏁 最終ターン終了！"
            self._settle_locked()
            self._cancel_timers()
            return None
        pending = set(self.game.raise_reservations)
        extra = self.base_bet * self.game.bet_rate
        if len(pending) == 2:
            err = self._charge_both_escrows_locked(extra)
            if err == "ABORTED":
                return None
            allow = err is None
            self.game.end_guard_turn(RNG, allow_raise=allow)
            if allow:
                self.status_line = (
                    f"🔥🔥 **相打ち倍プッシュ成立！** 双方が予約していたため自動で **{self.game.bet_rate}倍** に上昇！"
                )
            else:
                self.status_line = f"ターン {self.game.turn}：残高不足のため倍プッシュ予約は不発。移動フェーズへ"
        elif len(pending) == 1 and self._both_can_afford(extra):
            self.game.end_guard_turn(RNG, allow_raise=True)
            raiser_uid = self.user_of[self.game.raise_by or rules.ROLE_GUARD]
            self.status_line = f"💰 **{self.name_of(raiser_uid)}** の倍プッシュ予約が発動！（**{self.game.bet_rate * 2}倍**）相手の返答待ち"
        else:
            self.game.end_guard_turn(RNG, allow_raise=False)
            note = "残高不足のため倍プッシュ予約は不発。" if pending else ""
            self.status_line = (
                f"ターン {self.game.turn}：{note}移動フェーズ（{rules.MOVE_SECONDS}秒以内に移動先を選択）"
            )
        self._arm_phase_timer_locked()
        return None

    # --------------------------- 精算・後処理 --------------------------- #
    def _settle_locked(self) -> None:
        assert self.game is not None
        stake = self.current_stake
        win_payout, lose_payout = rules.pvp_payouts(
            stake,
            winner=self.game.winner,
            end_reason=self.game.end_reason,
            hider_reward_score=self.game.hider_reward_score,
        )
        winner_role = self.game.winner
        results: list[PlayerResult] = []
        try:
            for role in (rules.ROLE_GUARD, rules.ROLE_HIDER):
                uid = self.user_of[role]
                ctx = self.seats[uid]
                won = role == winner_role
                sniped = won and role == rules.ROLE_GUARD and self.game.end_reason == rules.END_SNIPED
                tags = {"sniped"} if sniped else set()
                net = ctx.settle(win_payout if won else lose_payout, rtp_done=True, tags=tags, pvp=True)
                results.append(PlayerResult(uid, self.name_of(uid), role, stake, net, won, list(ctx.notices)))
            results.sort(key=lambda r: (not r.won, r.role))
            self.results = results
            self.stage = STAGE_DONE
            self.phase_deadline = None
            self.guard_started_at = None
        except Exception:
            _log.exception("黒服狙撃の精算に失敗")
            self._abort_all_locked("精算に失敗したため、預かっていた賭け金をお返ししています。", STAGE_FAILED)

    def _abort_all_locked(self, reason: str, stage: str) -> None:
        for ctx in self.seats.values():
            ctx.abort()
        self.stage = stage
        self.status_line = reason
        self.phase_deadline = None
        self.guard_started_at = None

    def close(self) -> None:
        """タイマータスクを停止する（テストやクリーンアップ用。預かり金は動かさない）。"""
        self._cancel_timers()


# ----------------------- チャンネルごとの試合台帳 ----------------------- #
_MATCHES: dict[tuple[int, int], ManhuntMatch] = {}


def prune_finished() -> None:
    """決着済みの試合を台帳から外す（メモリの蓄積を防ぐ）。

    決着した試合はすぐには外さず、どこかで次の試合が登録されるまで台帳に残す
    （決着直後の結果照会のため）。登録時と cog_unload 時に呼ぶ。
    """
    for key in [k for k, match in _MATCHES.items() if match.finished]:
        del _MATCHES[key]


def register(match: ManhuntMatch, channel_id: int) -> None:
    prune_finished()
    match.channel_id = channel_id
    _MATCHES[(match.guild_id, channel_id)] = match


def match_at(guild_id: int, channel_id: int) -> ManhuntMatch | None:
    return _MATCHES.get((guild_id, channel_id))


def cancel_all_matches() -> None:
    """cog_unload 用: 台帳にある全試合のタイマーを止め、台帳を空にする（預かり金は動かさない）。"""
    for match in list(_MATCHES.values()):
        match.close()
    _MATCHES.clear()
