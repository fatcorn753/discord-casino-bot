"""黒札（`/カジノ 黒札`）の試合進行エンジン。Discord UI の描画には依存しない。"""

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from cogs.casino.common import BeginFailure, CasinoDeps, GameContext, begin_context
from domain.games import kurofuda as rules

_log = logging.getLogger(__name__)
RNG = random.SystemRandom()

GAME = "黒札"

STAGE_LOBBY = "lobby"
STAGE_PLAYING = "playing"
STAGE_FOLDED = "folded"
STAGE_DONE = "done"
STAGE_FAILED = "failed"

Listener = Callable[["KurofudaMatch"], Awaitable[None]]


@dataclass(frozen=True)
class PlayerResult:
    """決着したプレイヤー 1 人分の精算結果。"""

    user_id: int
    name: str
    payout: int
    net: int
    won: bool
    notices: list[str] = field(default_factory=list)


class KurofudaMatch:
    """1on1 黒札の募集・手番タイマー・ロック制御・エスクロー精算を調停する。"""

    def __init__(
        self,
        deps: CasinoDeps,
        guild_id: int,
        bet: int,
        host_id: int,
        join_seconds: int | None = None,
        *,
        turn_seconds: float | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self.deps = deps
        self.guild_id = guild_id
        self.bet = bet
        self.host_id = host_id
        self.join_seconds = join_seconds or rules.JOIN_SECONDS
        self.turn_seconds = float(turn_seconds if turn_seconds is not None else rules.TURN_SECONDS)
        self._rng = rng or RNG
        self.closes_at = self.now_ts() + self.join_seconds
        self.skin = None

        self.seats: dict[int, GameContext] = {}
        self.game: rules.KurofudaGame | None = None
        self.stage: str = STAGE_LOBBY
        self.turn_deadline: float | None = None
        self.status_line: str = ""
        self.results: list[PlayerResult] = []
        self.listeners: list[Listener] = []
        self._lock = asyncio.Lock()
        self._lobby_task: asyncio.Task[None] | None = None
        self._turn_task: asyncio.Task[None] | None = None

    def now_ts(self) -> float:
        """IClock 経由の現在 UNIX 秒を返す。"""
        return self.deps.casino.clock.now().timestamp()

    def is_finished(self) -> bool:
        return self.stage in (STAGE_FOLDED, STAGE_DONE, STAGE_FAILED)

    def name_of(self, uid: int) -> str:
        ctx = self.seats.get(uid)
        return ctx.name if ctx and ctx.name else f"<@{uid}>"

    def seat_host(self, ctx: GameContext) -> None:
        self.seats[ctx.user_id] = ctx
        self.skin = ctx.skin

    def add_listener(self, fn: Listener) -> None:
        self.listeners.append(fn)

    async def _notify(self) -> None:
        for fn in list(self.listeners):
            try:
                await fn(self)
            except Exception:
                _log.exception("黒札の画面更新に失敗")

    def _cancel_task(self, task: asyncio.Task[None] | None) -> None:
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    def _cancel_timers(self) -> None:
        self._cancel_task(self._lobby_task)
        self._cancel_task(self._turn_task)
        self._lobby_task = None
        self._turn_task = None

    def schedule_lobby_timeout(self) -> None:
        async def _auto_close() -> None:
            await asyncio.sleep(self.join_seconds)
            await self.fold_lobby_timeout()

        self._lobby_task = asyncio.get_running_loop().create_task(_auto_close())

    def _schedule_turn_timer(self) -> None:
        self._cancel_task(self._turn_task)
        self._turn_task = None
        if self.stage != STAGE_PLAYING or self.game is None or self.game.is_finished():
            self.turn_deadline = None
            return
        expected_turn = self.game.turn
        expected_phase = self.game.phase
        loser_uid = self.game.active_uid
        self.turn_deadline = self.now_ts() + self.turn_seconds

        async def _auto_timeout() -> None:
            await asyncio.sleep(self.turn_seconds)
            await self.expire_turn(expected_turn, expected_phase, loser_uid)

        self._turn_task = asyncio.get_running_loop().create_task(_auto_timeout())

    def _abort_all_locked(self) -> None:
        for ctx in self.seats.values():
            ctx.abort()

    def _settle_locked(self) -> None:
        """決着したゲームを精算し、結果を results に格納する。"""
        assert self.game is not None
        self._cancel_timers()
        self.turn_deadline = None
        self.stage = STAGE_DONE
        winner_uid = self.game.winner_uid
        if winner_uid is None:
            self._abort_all_locked()
            self.results = [
                PlayerResult(uid, self.name_of(uid), self.bet, 0, False, list(ctx.notices))
                for uid, ctx in self.seats.items()
            ]
            return
        payout = rules.pvp_payout(self.bet)
        results: list[PlayerResult] = []
        for uid, ctx in self.seats.items():
            won = uid == winner_uid
            got = payout if won else 0
            tags = {"interrogation_hit"} if uid in self.game.interrogation_hits else set()
            net = ctx.settle(got, tags=tags)
            results.append(PlayerResult(uid, self.name_of(uid), got, net, won, list(ctx.notices)))
        self.results = results

    async def fold_lobby_timeout(self) -> None:
        async with self._lock:
            if self.stage != STAGE_LOBBY:
                return
            self.stage = STAGE_FOLDED
            self.status_line = "対戦相手が集まらなかったため募集を終了し、賭け金を全額返金しました。"
            self._abort_all_locked()
        await self._notify()

    async def cancel(self, uid: int) -> tuple[bool, str]:
        async with self._lock:
            if self.stage != STAGE_LOBBY:
                return False, "すでに対戦が始まっているためキャンセルできません。"
            if uid != self.host_id:
                return False, "キャンセルできるのは募集主だけです。"
            self.stage = STAGE_FOLDED
            self.status_line = "募集をキャンセルし、賭け金を全額返金しました。"
            self._abort_all_locked()
        self._cancel_timers()
        await self._notify()
        return True, ""

    async def join(self, user_id: int, name: str) -> str | None:
        """対戦相手として参加し、そのまま開始する。参加不可なら理由を返す。"""
        async with self._lock:
            if self.stage != STAGE_LOBBY:
                return "この募集はすでに締め切られました。"
            if user_id in self.seats:
                return "自分の募集には参加できません。"
            if len(self.seats) >= 2:
                return "すでに満席です。"
            got = begin_context(self.deps, self.guild_id, user_id, name, self.bet, GAME)
            if isinstance(got, BeginFailure):
                return got.text or got.title
            self.seats[user_id] = got
            self.game = rules.KurofudaGame(self.host_id, user_id, rng=self._rng)
            self.stage = STAGE_PLAYING
            self.status_line = f"対戦開始！先手は **{self.name_of(self.game.active_uid)}** です。"
            self._cancel_task(self._lobby_task)
            self._lobby_task = None
            if self.game.is_finished():
                self._settle_locked()
            else:
                self._schedule_turn_timer()
        await self._notify()
        return None

    async def expire_turn(self, expected_turn: int, expected_phase: str, loser_uid: int) -> None:
        async with self._lock:
            if self.stage != STAGE_PLAYING or self.game is None or self.game.is_finished():
                return
            if self.game.turn != expected_turn or self.game.phase != expected_phase:
                return
            if self.game.active_uid != loser_uid:
                return
            self.game.forfeit(loser_uid, reason=rules.END_TIMEOUT, label=f"{self.name_of(loser_uid)} の時間切れ")
            self.status_line = f"⏱️ **{self.name_of(loser_uid)}** が時間切れのため敗北しました。"
            self._settle_locked()
        await self._notify()

    async def _run_action(
        self,
        uid: int,
        action: Callable[[rules.KurofudaGame], rules.KurofudaActionResult],
    ) -> rules.KurofudaActionResult:
        async with self._lock:
            if self.stage != STAGE_PLAYING or self.game is None or self.game.is_finished():
                return rules.KurofudaActionResult(False, error="この勝負はすでに終了しています。")
            if uid not in self.seats:
                return rules.KurofudaActionResult(False, error="この対戦の参加者ではありません。")
            res = action(self.game)
            if not res.ok:
                return res
            self.status_line = res.message
            if self.game.is_finished():
                self._settle_locked()
            else:
                self._schedule_turn_timer()
        await self._notify()
        return res

    async def play_card(self, uid: int, hand_index: int) -> rules.KurofudaActionResult:
        return await self._run_action(uid, lambda g: g.play_card(uid, hand_index))

    async def guess_blacksuit(self, uid: int, rank: int) -> rules.KurofudaActionResult:
        return await self._run_action(uid, lambda g: g.guess_blacksuit(uid, rank))

    async def pick_collector_target(self, uid: int, choice_index: int) -> rules.KurofudaActionResult:
        return await self._run_action(uid, lambda g: g.pick_collector_target(uid, choice_index))

    async def pick_purge_target(self, uid: int, choice_index: int) -> rules.KurofudaActionResult:
        return await self._run_action(uid, lambda g: g.pick_purge_target(uid, choice_index))

    async def pick_strategist_card(self, uid: int, choice_index: int) -> rules.KurofudaActionResult:
        return await self._run_action(uid, lambda g: g.pick_strategist_card(uid, choice_index))

    async def forfeit(self, uid: int) -> rules.KurofudaActionResult:
        async with self._lock:
            if self.stage != STAGE_PLAYING or self.game is None or self.game.is_finished():
                return rules.KurofudaActionResult(False, error="この勝負はすでに終了しています。")
            if uid not in self.seats:
                return rules.KurofudaActionResult(False, error="この対戦の参加者ではありません。")
            self.game.forfeit(uid, reason=rules.END_FORFEIT, label=f"{self.name_of(uid)} の降参")
            self.status_line = f"🏳️ **{self.name_of(uid)}** が降参しました。"
            self._settle_locked()
        await self._notify()
        return rules.KurofudaActionResult(True, message=self.status_line)

    async def fail_and_refund(self, reason: str) -> None:
        async with self._lock:
            if self.is_finished():
                return
            self._cancel_timers()
            self.stage = STAGE_FAILED
            self.status_line = reason
            self._abort_all_locked()
        await self._notify()
