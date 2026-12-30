"""Activity 向け Eカード対局エンジン（Discord UI 非依存・AI / PvP 両対応・厳格な秘匿性保証）。"""

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from cogs.casino.common import BeginFailure, CasinoDeps, GameContext, begin_context
from domain.games import ecard as rules

_log = logging.getLogger(__name__)
GAME_NAME = "Eカード"
TURN_TIMEOUT_SECONDS = 120.0

STAGE_LOBBY = "lobby"
STAGE_PLAYING = "playing"
STAGE_DONE = "done"
STAGE_FOLDED = "folded"

Listener = Callable[["ECardRoomEngine"], Awaitable[None]]


@dataclass(frozen=True)
class ECardPlayerResult:
    """決着時のプレイヤー 1 人分の精算結果。"""

    user_id: int
    name: str
    payout: int
    net: int
    won: bool
    notices: list[str] = field(default_factory=list)


class ECardRoomEngine:
    """Eカードの募集・進行・利根川時計・AI応答・タイムアウト・精算を調停する。"""

    def __init__(
        self,
        deps: CasinoDeps,
        guild_id: int,
        host_ctx: GameContext,
        *,
        host_side: str = rules.SIDE_SLAVE,
        vs_ai: bool = False,
        join_seconds: float = float(rules.LOBBY_SECONDS),
        turn_seconds: float = TURN_TIMEOUT_SECONDS,
        ai_delay: float = 0.45,
        rng: random.Random | None = None,
    ) -> None:
        self.deps = deps
        self.guild_id = guild_id
        self.bet = host_ctx.bet
        self.host_id = host_ctx.user_id
        self.host_side = host_side if host_side in (rules.SIDE_SLAVE, rules.SIDE_EMPEROR) else rules.SIDE_SLAVE
        self.join_seconds = join_seconds
        self.turn_seconds = turn_seconds
        self.ai_delay = ai_delay
        self._rng = rng or random.SystemRandom()
        self.closes_at = self.deps.casino.clock.now_ts() + join_seconds

        self.seats: dict[int, GameContext] = {host_ctx.user_id: host_ctx}
        self.guest_id: int | None = None
        self.match: rules.ECardMatch | None = None
        self.stage: str = STAGE_LOBBY
        self.quote: str = ""
        self.status_line: str = "対戦相手を待っています…"
        self.turn_deadline: float | None = None
        self.watch_peeked_card: str | None = None
        self.watch_peeked_turn: int | None = None
        self.last_reveal: dict[str, str | int] | None = None
        self.results: list[ECardPlayerResult] = []
        self._listeners: list[Listener] = []
        self._lock = asyncio.Lock()
        self._lobby_task: asyncio.Task[None] | None = None
        self._turn_task: asyncio.Task[None] | None = None
        self._ai_task: asyncio.Task[None] | None = None
        self._start_vs_ai_requested = vs_ai

    def add_listener(self, fn: Listener) -> None:
        self._listeners.append(fn)

    def name_of(self, uid: int) -> str:
        if uid == rules.TONEGAWA_UID:
            return rules.TONEGAWA_NAME
        ctx = self.seats.get(uid)
        return ctx.name if ctx and ctx.name else f"User {uid}"

    def _pick_quote(self, key: str) -> str:
        lines = rules.TONEGAWA_LINES[key]
        return lines[self._rng.randrange(len(lines))]

    async def _notify(self) -> None:
        for fn in list(self._listeners):
            try:
                await fn(self)
            except Exception:
                _log.exception("Eカード Activity の状態通知に失敗")

    def _cancel_task(self, task: asyncio.Task[None] | None) -> None:
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    def close(self) -> None:
        self._cancel_task(self._lobby_task)
        self._cancel_task(self._turn_task)
        self._cancel_task(self._ai_task)
        self._lobby_task = None
        self._turn_task = None
        self._ai_task = None

    async def boot(self) -> None:
        """初期モードに応じて即 AI 開始またはロビー受付タイマーを開始する。"""
        if self._start_vs_ai_requested and self.bet <= rules.AI_MAX_BET:
            await self.start_ai()
            return
        self._schedule_lobby_timeout()

    def _schedule_lobby_timeout(self) -> None:
        self._cancel_task(self._lobby_task)

        async def _timeout() -> None:
            await asyncio.sleep(self.join_seconds)
            await self._on_lobby_timeout()

        self._lobby_task = asyncio.get_running_loop().create_task(_timeout())

    async def _on_lobby_timeout(self) -> None:
        if self.stage != STAGE_LOBBY:
            return
        if self.bet <= rules.AI_MAX_BET:
            await self.start_ai()
            return
        async with self._lock:
            if self.stage != STAGE_LOBBY:
                return
            self.stage = STAGE_FOLDED
            self.status_line = "対戦相手が集まらなかったため、賭け金を全額返金しました。"
            self._abort_all_locked()
        await self._notify()

    def _abort_all_locked(self) -> None:
        for ctx in self.seats.values():
            ctx.abort()

    def _schedule_turn_or_ai_locked(self) -> None:
        self._cancel_task(self._turn_task)
        self._cancel_task(self._ai_task)
        self.turn_deadline = None
        if self.stage != STAGE_PLAYING or self.match is None or self.match.finished:
            return
        expected = self.match.current.expected_uid
        if expected is None:
            return
        if expected == rules.TONEGAWA_UID:
            self._ai_task = asyncio.get_running_loop().create_task(self._run_ai_turn())
            return
        rnd = self.match.current
        self.turn_deadline = self.deps.casino.clock.now_ts() + self.turn_seconds
        snap = (self.match.round_num, rnd.turn, expected)

        async def _timeout() -> None:
            await asyncio.sleep(self.turn_seconds)
            await self._on_turn_timeout(*snap)

        self._turn_task = asyncio.get_running_loop().create_task(_timeout())

    async def start_ai(self, uid: int | None = None) -> str | None:
        """利根川 AI 戦を即座に開始する。"""
        async with self._lock:
            if self.stage != STAGE_LOBBY:
                return "すでに開始されています。"
            if uid is not None and uid != self.host_id:
                return "AI 戦を開始できるのは主催者のみです。"
            if self.bet > rules.AI_MAX_BET:
                return f"利根川 AI 戦の賭け金上限は {rules.AI_MAX_BET:,} ペリカです。"
            self._cancel_task(self._lobby_task)
            self.guest_id = rules.TONEGAWA_UID
            self.match = rules.ECardMatch(
                host_uid=self.host_id,
                guest_uid=rules.TONEGAWA_UID,
                vs_ai=True,
                host_initial_side=self.host_side,
            )
            self.stage = STAGE_PLAYING
            ai_first = self.match.current.first_uid == rules.TONEGAWA_UID
            self.quote = self._pick_quote("ai_first" if ai_first else "player_first")
            self.status_line = f"{rules.TONEGAWA_NAME} と開戦しました。"
            self._schedule_turn_or_ai_locked()
        await self._notify()
        return None

    async def join(self, user_id: int, name: str) -> str | None:
        """PvP 対人戦へ参加して第1戦を開始する。"""
        async with self._lock:
            if self.stage != STAGE_LOBBY:
                return "この募集はすでに締め切られました。"
            if user_id in self.seats:
                return "すでに参加しています。"
            got = begin_context(self.deps, self.guild_id, user_id, name, self.bet, GAME_NAME)
            if isinstance(got, BeginFailure):
                return got.text or got.title
            self.seats[user_id] = got
            self.guest_id = user_id
            self._cancel_task(self._lobby_task)
            self.match = rules.ECardMatch(
                host_uid=self.host_id,
                guest_uid=user_id,
                vs_ai=False,
                host_initial_side=rules.SIDE_EMPEROR,
            )
            self.stage = STAGE_PLAYING
            self.status_line = f"{name} が参加！ 第1戦（全2戦交代）を開始します。"
            self._schedule_turn_or_ai_locked()
        await self._notify()
        return None

    async def cancel(self, uid: int) -> str | None:
        """開始前の募集をキャンセルし、全額返金する。"""
        async with self._lock:
            if self.stage != STAGE_LOBBY:
                return "すでに対戦が始まっているためキャンセルできません。"
            if uid != self.host_id:
                return "キャンセルできるのは主催者だけです。"
            self.stage = STAGE_FOLDED
            self.status_line = "募集をキャンセルし、賭け金を全額返金しました。"
            self._abort_all_locked()
        self.close()
        await self._notify()
        return None

    async def use_watch(self, uid: int) -> str | None:
        """奴隷側が「利根川の時計」を発動して皇帝側の伏せ札を覗き見る。"""
        async with self._lock:
            if self.stage != STAGE_PLAYING or self.match is None:
                return "現在は時計を使えません。"
            rnd = self.match.current
            peeked = rnd.use_watch(uid)
            if peeked is None:
                return "いまは「利根川の時計」を使えません。"
            self.watch_peeked_card = peeked
            self.watch_peeked_turn = rnd.turn
            self.status_line = "⌚ 利根川の時計を発動しました（伏せ札を奴隷側だけに開示）。"
        await self._notify()
        return None

    async def pick(self, uid: int, card: str) -> str | None:
        """カードを伏せる（emperor / slave / citizen）。両者揃えばターンを解決する。"""
        async with self._lock:
            if self.stage != STAGE_PLAYING or self.match is None or self.match.finished:
                return "この勝負はすでに終了しています。"
            if uid not in self.seats:
                return "この対戦の参加者ではありません。"
            rnd = self.match.current
            if not rnd.can_play(uid, card):
                return "そのカードは現在出せません。"
            _ok, resolved = rnd.submit(uid, card)
            if resolved is not None:
                self._handle_resolved_turn_locked(resolved)
            else:
                self.status_line = f"{self.name_of(uid)} がカードを伏せました。"
            self._schedule_turn_or_ai_locked()
        await self._notify()
        return None

    async def _run_ai_turn(self) -> None:
        if self.ai_delay > 0:
            await asyncio.sleep(self.ai_delay)
        async with self._lock:
            if self.stage != STAGE_PLAYING or self.match is None or self.match.finished:
                return
            rnd = self.match.current
            if rnd.expected_uid != rules.TONEGAWA_UID:
                return
            ai_side = rnd.side_of(rules.TONEGAWA_UID) or rules.SIDE_EMPEROR
            ai_card = rules.tonegawa_pick(
                ai_side,
                rnd.citizens_left(rules.TONEGAWA_UID),
                rnd.has_trump(rules.TONEGAWA_UID),
                self._rng,
            )
            _ok, resolved = rnd.submit(rules.TONEGAWA_UID, ai_card)
            if resolved is not None:
                self._handle_resolved_turn_locked(resolved)
            else:
                self.quote = self._pick_quote("ai_first")
                self.status_line = f"{rules.TONEGAWA_NAME} がカードを伏せました。"
            self._schedule_turn_or_ai_locked()
        await self._notify()

    async def _on_turn_timeout(self, round_num: int, turn: int, loser_uid: int) -> None:
        async with self._lock:
            if self.stage != STAGE_PLAYING or self.match is None or self.match.finished:
                return
            if self.match.round_num != round_num or self.match.current.turn != turn:
                return
            if self.match.current.expected_uid != loser_uid:
                return
            winner_uid = self.guest_id if loser_uid == self.host_id else self.host_id
            assert winner_uid is not None
            winner_side = self.match.current.side_of(winner_uid) or rules.SIDE_EMPEROR
            self.match.current.winner_side = winner_side
            self.match.advance_after_round(f"第{round_num}戦: {self.name_of(loser_uid)} の時間切れにより決着")
            self.quote = self._pick_quote("timeout")
            self.status_line = f"⏱️ {self.name_of(loser_uid)} が時間切れとなりました。"
            if self.match.finished or self.match.vs_ai:
                self._settle_locked()
            else:
                self.watch_peeked_card = None
                self.watch_peeked_turn = None
                self._schedule_turn_or_ai_locked()
        await self._notify()

    def _handle_resolved_turn_locked(self, resolved: tuple[int, str, str, str]) -> None:
        assert self.match is not None
        turn, emp_c, slv_c, outcome = resolved
        self.watch_peeked_card = None
        self.watch_peeked_turn = None
        self.last_reveal = {"turn": turn, "emp_card": emp_c, "slv_card": slv_c, "outcome": outcome}
        if outcome == "draw":
            self.quote = self._pick_quote("draw")
            self.status_line = f"T{turn}: 市民 vs 市民 — 引き分け。"
            return
        rnd = self.match.current
        win_uid = rnd.winner_uid
        label = "👑 皇帝側 勝利" if outcome == rules.SIDE_EMPEROR else "⛓️ 奴隷側 下剋上！"
        summary = f"第{self.match.round_num}戦（T{turn}）: {label}（{self.name_of(win_uid or 0)}）"
        self.match.advance_after_round(summary)
        self.status_line = summary
        if self.match.finished:
            self._settle_locked()

    def _settle_locked(self) -> None:
        assert self.match is not None
        self.stage = STAGE_DONE
        self.turn_deadline = None
        self.close()
        if self.match.vs_ai:
            self._settle_ai_locked()
        else:
            self._settle_pvp_locked()

    def _settle_ai_locked(self) -> None:
        assert self.match is not None
        host_ctx = self.seats[self.host_id]
        won = self.match.winner_uid == self.host_id
        used_watch = self.match.current.watch_used
        payout = rules.ai_payout(host_ctx.bet, self.host_side, won, used_watch=used_watch)
        tags = {"ecard_slave"} if (won and self.host_side == rules.SIDE_SLAVE) else set()
        net = host_ctx.settle(payout, tags=tags)
        self.quote = self._pick_quote("ai_lose" if won else "ai_win")
        self.results = [
            ECardPlayerResult(
                user_id=self.host_id,
                name=self.name_of(self.host_id),
                payout=payout,
                net=net,
                won=won,
                notices=list(host_ctx.notices),
            )
        ]

    def _settle_pvp_locked(self) -> None:
        assert self.match is not None and self.guest_id is not None
        host_ctx = self.seats[self.host_id]
        guest_ctx = self.seats[self.guest_id]
        if self.match.winner_uid is None:
            host_ctx.abort()
            guest_ctx.abort()
            self.results = [
                ECardPlayerResult(uid, self.name_of(uid), self.bet, 0, False, [])
                for uid in (self.host_id, self.guest_id)
            ]
            return
        payout = rules.pvp_payout(self.bet)
        res: list[ECardPlayerResult] = []
        for uid, ctx in ((self.host_id, host_ctx), (self.guest_id, guest_ctx)):
            won = uid == self.match.winner_uid
            tags = {"ecard_slave"} if won else set()
            net = ctx.settle(payout if won else 0, tags=tags, pvp=True)
            res.append(
                ECardPlayerResult(
                    user_id=uid,
                    name=self.name_of(uid),
                    payout=payout if won else 0,
                    net=net,
                    won=won,
                    notices=list(ctx.notices),
                )
            )
        self.results = res
