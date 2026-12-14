"""テキサスホールデム卓（`/カジノ ポーカー`）の非同期進行エンジン・タイマー・エスクロー精算。

ルールと役判定・AI は domain/games/poker.py、Discord の投稿とボタンは cogs/casino/poker_ui.py に分離する。
"""

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable

import discord

from cogs.casino.common import BeginFailure, CasinoDeps, GameContext, begin_context
from cogs.shared import ui
from domain.games import poker as rules

_log = logging.getLogger(__name__)

OPEN = "open"
PLAYING = "playing"
FINISHED = "finished"
FOLDED = "folded"

DEALER_THINK_SECONDS = 0.6
RNG = random.Random()


class PokerTable:
    """1ハンド完結のポーカー卓。2〜6人で対人戦、1人なら自動で帝愛ディーラーと1on1。"""

    def __init__(
        self,
        deps: CasinoDeps,
        host_id: int,
        buyin: int,
        join_seconds: int = rules.JOIN_SECONDS,
        *,
        rng: random.Random | None = None,
        turn_seconds: float = rules.TURN_SECONDS,
        dealer_delay: float = DEALER_THINK_SECONDS,
    ) -> None:
        self.deps = deps
        self.host_id = host_id
        self.buyin = buyin
        self.join_seconds = join_seconds
        self.closes_at = deps.casino.clock.now_ts() + join_seconds
        self._rng = rng or RNG
        self._turn_seconds = turn_seconds
        self._dealer_delay = dealer_delay

        self.seats: dict[int, GameContext] = {}
        self.names: dict[int, str] = {}
        self.phase: str = OPEN
        self.vs_dealer: bool = False
        self.fold_reason: str = ""
        self.hand: rules.PokerHand | None = None
        self.turn_deadline: float | None = None
        self.notices: dict[int, list[str]] = {}

        self._lock = asyncio.Lock()
        self._lobby_task: asyncio.Task[None] | None = None
        self._turn_task: asyncio.Task[None] | None = None
        self._listeners: list[Callable[[PokerTable], Awaitable[None]]] = []

    def add_listener(self, fn: Callable[["PokerTable"], Awaitable[None]]) -> None:
        self._listeners.append(fn)

    async def _notify(self) -> None:
        for fn in list(self._listeners):
            try:
                await fn(self)
            except Exception as exc:
                _log.warning("ポーカー卓の画面更新に失敗: %r", exc)

    def name_of(self, uid: int) -> str:
        if uid == rules.DEALER_UID:
            return rules.DEALER_NAME
        return self.names.get(uid, f"<@{uid}>")

    def add_host(self, ctx: GameContext, name: str) -> None:
        self.seats[ctx.user_id] = ctx
        self.names[ctx.user_id] = name

    async def join(self, interaction: discord.Interaction, user_id: int, name: str) -> str | None:
        """卓に座る（バイイン額をエスクロー預かり）。入れなければ理由を返す。"""
        async with self._lock:
            if self.phase != OPEN:
                return "もう募集を締め切りました。"
            if user_id in self.seats:
                return "すでにこの卓に座っています。"
            if len(self.seats) >= rules.MAX_SEATS:
                return "満席です。"
            got = begin_context(self.deps, ui.guild_id_of(interaction), user_id, name, self.buyin, "ポーカー")
            if isinstance(got, BeginFailure):
                return got.text or got.title
            self.seats[user_id] = got
            self.names[user_id] = name
            full = len(self.seats) >= rules.MAX_SEATS
        await self._notify()
        if full:
            await self.start()
        return None

    async def stand(self, uid: int) -> bool:
        """開始前に席を立つ（エスクロー全額返還）。"""
        async with self._lock:
            if self.phase != OPEN or uid not in self.seats:
                return False
            ctx = self.seats.pop(uid)
            self.names.pop(uid, None)
            ctx.abort()
            if not self.seats:
                self.phase = FOLDED
                self.fold_reason = "全員が席を立ったため、卓を閉じました。"
            elif uid == self.host_id:
                self.host_id = next(iter(self.seats))
        if self.phase == FOLDED:
            self._cancel_lobby()
        await self._notify()
        return True

    def schedule_start(self) -> None:
        async def _auto() -> None:
            await asyncio.sleep(self.join_seconds)
            await self.start()

        self._lobby_task = asyncio.get_running_loop().create_task(_auto())

    def _cancel_lobby(self) -> None:
        if self._lobby_task and self._lobby_task is not asyncio.current_task():
            self._lobby_task.cancel()

    def _cancel_turn(self) -> None:
        if self._turn_task and self._turn_task is not asyncio.current_task():
            self._turn_task.cancel()

    async def start(self) -> None:
        """募集を締め切ってハンドを開始する。1人なら自動で帝愛ディーラー戦へ移行する。"""
        async with self._lock:
            if self.phase != OPEN:
                return
            if not self.seats:
                self.phase = FOLDED
                self.fold_reason = "参加者がいなかったため、卓を閉じました。"
            elif len(self.seats) == 1 and self.buyin > rules.DEALER_MAX_BUYIN:
                self.phase = FOLDED
                self.fold_reason = (
                    f"参加者が1人のまま締切となりました（対 帝愛ディーラー戦の上限は "
                    f"{rules.DEALER_MAX_BUYIN:,} ペリカまでのため、参加費を返還しました）。"
                )
                for ctx in self.seats.values():
                    ctx.abort()
            else:
                seat_ids = list(self.seats)
                all_names = dict(self.names)
                if len(seat_ids) == 1:
                    self.vs_dealer = True
                    seat_ids.append(rules.DEALER_UID)
                    all_names[rules.DEALER_UID] = rules.DEALER_NAME
                self._rng.shuffle(seat_ids)
                self.hand = rules.start_hand(seat_ids, all_names, self.buyin, rng=self._rng)
                self.phase = PLAYING
                if self.hand.finished:
                    self._settle_locked()
        self._cancel_lobby()
        await self._notify()
        if self.phase == PLAYING:
            self._schedule_next_step()

    def _schedule_next_step(self) -> None:
        self._cancel_turn()
        if self.phase != PLAYING or self.hand is None or self.hand.finished:
            self.turn_deadline = None
            return
        uid = self.hand.current_uid
        if uid is None:
            return
        if uid == rules.DEALER_UID:
            self.turn_deadline = None
            self._turn_task = asyncio.get_running_loop().create_task(self._run_dealer_turn())
            return
        self.turn_deadline = self.deps.casino.clock.now_ts() + self._turn_seconds
        self._turn_task = asyncio.get_running_loop().create_task(self._turn_timeout(uid))

    async def _run_dealer_turn(self) -> None:
        if self._dealer_delay > 0:
            await asyncio.sleep(self._dealer_delay)
        async with self._lock:
            if self.phase != PLAYING or self.hand is None or self.hand.current_uid != rules.DEALER_UID:
                return
            action, raise_to = rules.dealer_action(self.hand, self._rng)
            self.hand.act(rules.DEALER_UID, action, raise_to=raise_to)
            if self.hand.finished:
                self._settle_locked()
        await self._notify()
        if self.phase == PLAYING:
            self._schedule_next_step()

    async def _turn_timeout(self, uid: int) -> None:
        await asyncio.sleep(self._turn_seconds)
        async with self._lock:
            if self.phase != PLAYING or self.hand is None or self.hand.current_uid != uid:
                return
            action = "check_call" if self.hand.to_call(uid) == 0 else "fold"
            self.hand.act(uid, action)
            if self.hand.finished:
                self._settle_locked()
        await self._notify()
        if self.phase == PLAYING:
            self._schedule_next_step()

    async def act(self, uid: int, action: str) -> str | None:
        """プレイヤーのアクションを処理する。失敗時は理由文字列、成功時は None。"""
        async with self._lock:
            if self.phase != PLAYING or self.hand is None:
                return "いまは操作できません。"
            if uid not in self.seats:
                return "この卓に座っていません。"
            err = self.hand.act(uid, action)
            if err is not None:
                return err
            if self.hand.finished:
                self._settle_locked()
        await self._notify()
        if self.phase == PLAYING:
            self._schedule_next_step()
        return None

    def _settle_locked(self) -> None:
        self._cancel_turn()
        self.turn_deadline = None
        self.phase = FINISHED
        assert self.hand is not None and self.hand.summary is not None
        summary = self.hand.summary
        for uid, ctx in self.seats.items():
            payout = summary.payouts[uid]
            ctx.settle(payout, rtp_done=True)
            self.notices[uid] = list(ctx.notices)
