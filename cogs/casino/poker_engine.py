"""テキサスホールデム卓（`/カジノ ポーカー`）の非同期進行エンジン・タイマー・エスクロー精算。

複数局（1/3/5/10局）のスタック持ち越しに対応。2〜6人の対人戦と、1人時の帝愛ディーラー戦を扱う。
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable

import discord

from cogs.casino.common import BeginFailure, CasinoDeps, GameContext, begin_context
from cogs.shared import ui
from domain.games import poker as rules

_log = logging.getLogger(__name__)
FLUSH_CATEGORY = 5  # evaluate_5 の役の番号（5=フラッシュ）

OPEN = "open"
PLAYING = "playing"
BETWEEN_HANDS = "between_hands"
FINISHED = "finished"
FOLDED = "folded"

DEALER_THINK_SECONDS = 0.6
HAND_GAP_SECONDS = 5.0
RNG = random.Random()


class PokerTable:
    """マルチハンド対応ポーカー卓。持ちペリカ（スタック）を次局へ持ち越し、終了時に一括精算する。"""

    def __init__(
        self,
        deps: CasinoDeps,
        host_id: int,
        buyin: int,
        join_seconds: int = rules.JOIN_SECONDS,
        *,
        total_hands: int = rules.DEFAULT_HANDS,
        rng: random.Random | None = None,
        turn_seconds: float = rules.TURN_SECONDS,
        dealer_delay: float = DEALER_THINK_SECONDS,
        hand_gap_seconds: float = HAND_GAP_SECONDS,
    ) -> None:
        self.deps = deps
        self.host_id = host_id
        self.buyin = buyin
        self.join_seconds = join_seconds
        self.total_hands = max(1, total_hands)
        self.closes_at = deps.casino.clock.now_ts() + join_seconds
        self._rng = rng or RNG
        self._turn_seconds = turn_seconds
        self._dealer_delay = dealer_delay
        self._hand_gap_seconds = hand_gap_seconds

        self.seats: dict[int, GameContext] = {}
        self.names: dict[int, str] = {}
        self.seat_order: list[int] = []
        self.stacks: dict[int, int] = {}
        self.hand_num: int = 0
        self.total_rake: int = 0
        self.tags: dict[int, set[str]] = {}  # 局ごとの達成の印（精算はマッチの最後にまとめて渡す）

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

    def add_listener(self, fn: Callable[[PokerTable], Awaitable[None]]) -> None:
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
        return await self.join_guild(ui.guild_id_of(interaction), user_id, name)

    async def join_guild(self, guild_id: int, user_id: int, name: str) -> str | None:
        """ギルドID指定で卓に座る（Activity WS / Discord 共通入口）。"""
        async with self._lock:
            if self.phase != OPEN:
                return "もう募集を締め切りました。"
            if user_id in self.seats:
                return "すでにこの卓に座っています。"
            if len(self.seats) >= rules.MAX_SEATS:
                return "満席です。"
            got = begin_context(self.deps, guild_id, user_id, name, self.buyin, "ポーカー")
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

    def _start_hand_locked(self) -> None:
        """次の1局を配り始める（self._lock 内で呼ぶ）。"""
        alive = [u for u in self.seat_order if self.stacks.get(u, 0) > 0]
        if len(alive) <= 1:
            self._settle_match_locked()
            return
        self.hand_num += 1
        shift = (self.hand_num - 1) % len(alive)
        rotated = alive[shift:] + alive[:shift]
        all_names = {u: self.name_of(u) for u in rotated}
        self.hand = rules.start_hand(rotated, all_names, self.buyin, rng=self._rng, stacks=self.stacks)
        self.phase = PLAYING
        if self.hand.finished:
            self._on_hand_finished_locked()

    async def start(self) -> None:
        """募集を締め切って第1局を開始する。1人なら自動で帝愛ディーラー戦へ移行する。"""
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
                if len(seat_ids) == 1:
                    self.vs_dealer = True
                    seat_ids.append(rules.DEALER_UID)
                self._rng.shuffle(seat_ids)
                self.seat_order = seat_ids
                self.stacks = dict.fromkeys(seat_ids, self.buyin)
                self._start_hand_locked()
        self._cancel_lobby()
        await self._show_and_continue()

    async def next_hand(self) -> bool:
        """局間インターバル（BETWEEN_HANDS）から次の局へ進む。"""
        async with self._lock:
            if self.phase != BETWEEN_HANDS:
                return False
            self._cancel_turn()
            self._start_hand_locked()
        await self._show_and_continue()
        return True

    async def _show_and_continue(self) -> None:
        """画面を更新して、次の手番（または次の局）の時計を動かす。"""
        hand = self.hand
        human = self.phase == PLAYING and hand is not None and hand.current_uid not in (None, rules.DEALER_UID)
        # 画面に出す締切は、描く前に決める（描いたあとに決めると、1つ前の手番の締切が出る）
        self.turn_deadline = self.deps.casino.clock.now_ts() + self._turn_seconds if human else None
        await self._notify()
        self._schedule_after_notify()

    def _schedule_after_notify(self) -> None:
        if self.phase == PLAYING:
            self._schedule_next_step()
        elif self.phase == BETWEEN_HANDS:
            self._schedule_next_hand()

    def _schedule_next_hand(self) -> None:
        self._cancel_turn()
        self.turn_deadline = None

        async def _auto_next() -> None:
            if self._hand_gap_seconds > 0:
                await asyncio.sleep(self._hand_gap_seconds)
            await self.next_hand()

        self._turn_task = asyncio.get_running_loop().create_task(_auto_next())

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
                self._on_hand_finished_locked()
        await self._show_and_continue()

    async def _turn_timeout(self, uid: int) -> None:
        await asyncio.sleep(self._turn_seconds)
        async with self._lock:
            if self.phase != PLAYING or self.hand is None or self.hand.current_uid != uid:
                return
            action = "check_call" if self.hand.to_call(uid) == 0 else "fold"
            self.hand.act(uid, action)
            if self.hand.finished:
                self._on_hand_finished_locked()
        await self._show_and_continue()

    def close(self) -> None:
        """進行中タイマーを停止する（預かり金は動かさない）。"""
        self._cancel_lobby()
        self._cancel_turn()

    async def act(self, uid: int, action: str, *, raise_to: int | None = None) -> str | None:
        """プレイヤーのアクションを処理する。失敗時は理由文字列、成功時は None。"""
        async with self._lock:
            if self.phase != PLAYING or self.hand is None:
                return "いまは操作できません。"
            if uid not in self.seats:
                return "この卓に座っていません。"
            err = self.hand.act(uid, action, raise_to=raise_to)
            if err is not None:
                return err
            if self.hand.finished:
                self._on_hand_finished_locked()
        await self._show_and_continue()
        return None

    def _on_hand_finished_locked(self) -> None:
        assert self.hand is not None and self.hand.summary is not None
        summary = self.hand.summary
        for uid, stack_after in summary.payouts.items():
            self.stacks[uid] = stack_after
        self.total_rake += summary.rake
        if summary.showdown:
            for uid in summary.winners:
                cards = [*self.hand.players[uid].hole, *self.hand.board]
                if summary.net[uid] > 0 and rules.best_hand(cards)[0] >= FLUSH_CATEGORY:
                    self.tags.setdefault(uid, set()).add("poker_flush")
        alive = [u for u in self.seat_order if self.stacks.get(u, 0) > 0]
        if self.hand_num >= self.total_hands or len(alive) <= 1:
            self._settle_match_locked()
            return
        self.turn_deadline = None
        self.phase = BETWEEN_HANDS

    def _settle_match_locked(self) -> None:
        self._cancel_turn()
        self.turn_deadline = None
        self.phase = FINISHED
        for uid, ctx in self.seats.items():
            payout = self.stacks.get(uid, 0)
            try:
                # 持ち込み額で抽選すると、大金を持ち込んですぐ降りるだけで、ジャックポットを安く引けてしまう
                lost = max(0, ctx.bet - payout)
                ctx.settle(payout, rtp_done=True, tags=self.tags.get(uid, set()), jackpot_bet=lost, pvp=True)
            except Exception:
                # 1席の精算失敗で、残りの参加者のエスクロー・セッションが解放されないままにしない
                _log.exception("ポーカーの精算に失敗しました: user_id=%s", uid)
                continue
            self.notices[uid] = list(ctx.notices)
