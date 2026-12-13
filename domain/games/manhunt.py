"""黒服狙撃（1on1 逆チューリングテスト心理戦）の純粋ルール・状態機械。Discord と DB に依存しない。

7 体の NPC に紛れた潜伏者（hider）1 体を、黒服（guard）が移動ログと定員バーストの読み合い、
定員操作（modify_capacity）、および 2 発の銃弾（shoot_unit）で撃ち抜く 6 ターンの 1on1 心理戦。
"""

import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from domain.ports import get_catalogs

_CFG = get_catalogs().games().manhunt

MAX_TURNS = _CFG.max_turns
ROOM_COUNT = _CFG.room_count
UNIT_COUNT = _CFG.unit_count
REWARD_MIN = _CFG.reward_min
REWARD_MAX = _CFG.reward_max
CAPACITY_MIN = _CFG.capacity_min
CAPACITY_MAX = _CFG.capacity_max
CAPACITY_MOD_MIN = _CFG.capacity_mod_min
CAPACITY_MOD_MAX = _CFG.capacity_mod_max
HIDER_BURST_QUOTA = _CFG.hider_burst_quota
BULLETS = _CFG.bullets
MAX_SHOTS_PER_TURN = _CFG.max_shots_per_turn
GUARD_CLOCK_SECONDS = _CFG.guard_clock_seconds
MOVE_SECONDS = _CFG.move_seconds
RAISE_RESPONSE_SECONDS = _CFG.raise_response_seconds
HIDER_READY_SECONDS = _CFG.hider_ready_seconds
JOIN_SECONDS = _CFG.join_seconds
JOIN_CHOICES = _CFG.join_choices
MAX_BET_RATE = _CFG.max_bet_rate
RAKE = _CFG.rake
LOOT_RATE_PER_POINT = _CFG.loot_rate_per_point
LOOT_MAX_RATE = _CFG.loot_max_rate
NPC_EQ_ITERS = _CFG.npc_eq_iters
NPC_TEMPERATURE = _CFG.npc_temperature
NPC_BURST_SHARPNESS = _CFG.npc_burst_sharpness
NPC_BURST_PENALTY = _CFG.npc_burst_penalty

ROOM_IDS: tuple[str, ...] = tuple(f"room_{i}" for i in range(1, ROOM_COUNT + 1))
_GREEK_UNIT_NAMES: tuple[str, ...] = ("α", "β", "γ", "δ", "ε", "ζ", "η", "θ", "ι", "κ", "λ", "μ")
UNIT_IDS: tuple[str, ...] = tuple(
    _GREEK_UNIT_NAMES[i] if i < len(_GREEK_UNIT_NAMES) else f"u{i + 1}" for i in range(UNIT_COUNT)
)


def short_room(room_id: str) -> str:
    """`room_1` のような部屋 ID を公開 UI 向けの短い表記 `R1` へ変換する。"""
    return "R" + room_id.removeprefix("room_")


ROLE_GUARD = "guard"
ROLE_HIDER = "hider"

MOVE_STAY = "stay"
MOVE_LEFT = "move_left"
MOVE_RIGHT = "move_right"
VALID_MOVES: tuple[str, ...] = (MOVE_STAY, MOVE_LEFT, MOVE_RIGHT)

PHASE_RAISE_RESPONSE = "raise_response"
PHASE_MOVE = "move"
PHASE_GUARD = "guard"
PHASE_DONE = "done"

END_SNIPED = "sniped"
END_OUT_OF_AMMO = "out_of_ammo"
END_QUOTA_FAILED = "quota_failed"
END_SURVIVED_QUOTA = "survived_quota"
END_CLOCK_EXPIRED = "clock_expired"
END_FOLDED = "folded"
LOOT_APPLIED_REASONS: frozenset[str] = frozenset({END_SNIPED, END_QUOTA_FAILED, END_SURVIVED_QUOTA})


@dataclass(frozen=True)
class RoomState:
    """部屋の現在パラメータ。"""

    room_id: str
    reward: int
    capacity: int
    capacity_mod: int = 0


@dataclass(frozen=True)
class MoveLog:
    """1 体の移動記録。"""

    unit_id: str
    src: str
    dst: str


@dataclass(frozen=True)
class RoomSummary:
    """移動集計後の部屋結果。"""

    room_id: str
    reward: int
    capacity: int
    capacity_mod: int
    units: tuple[str, ...]
    burst: bool
    reward_per_unit: float


@dataclass(frozen=True)
class TurnRecord:
    """1 ターン分の移動・バースト集計・黒服の射撃記録。"""

    turn: int
    rooms: tuple[RoomState, ...]
    moves: tuple[MoveLog, ...]
    summaries: tuple[RoomSummary, ...]
    hider_burst_this_turn: bool
    quota_announced: bool
    capacity_mod_applied: tuple[str, int] | None = None
    shots: tuple[tuple[str, bool], ...] = ()


@dataclass(frozen=True)
class ActionResult:
    """ゲーム操作の成否と理由。"""

    ok: bool
    reason: str = ""


@dataclass(frozen=True)
class ShotResult:
    """狙撃の結果。"""

    ok: bool
    reason: str = ""
    target: str = ""
    hit: bool = False
    remaining_bullets: int = 0


def adjacent_rooms(room_id: str) -> tuple[str, str, str]:
    """環状接続上の (現在地, 左の部屋, 右の部屋) を返す。"""
    idx = ROOM_IDS.index(room_id)
    left = ROOM_IDS[(idx - 1) % ROOM_COUNT]
    right = ROOM_IDS[(idx + 1) % ROOM_COUNT]
    return room_id, left, right


def destination_for(room_id: str, move: str) -> str:
    """現在地と移動コマンド（stay / move_left / move_right）から移動先の部屋 ID を返す。"""
    stay, left, right = adjacent_rooms(room_id)
    if move == MOVE_LEFT:
        return left
    if move == MOVE_RIGHT:
        return right
    return stay


def generate_rooms(
    rng: random.Random,
    pending_mod: tuple[str, int] | None = None,
) -> tuple[RoomState, ...]:
    """各部屋の報酬（1〜5）と定員（2〜4、操作があれば ±1 を反映）を生成する。"""
    rewards = [rng.randint(REWARD_MIN, REWARD_MAX) for _ in ROOM_IDS]
    if REWARD_MIN < REWARD_MAX and len(set(rewards)) == 1:
        idx = rng.randrange(ROOM_COUNT)
        rewards[idx] = rewards[idx] + 1 if rewards[idx] < REWARD_MAX else rewards[idx] - 1
    out: list[RoomState] = []
    for rid, reward in zip(ROOM_IDS, rewards, strict=True):
        base_cap = rng.randint(CAPACITY_MIN, CAPACITY_MAX)
        delta = pending_mod[1] if pending_mod is not None and pending_mod[0] == rid else 0
        cap = max(CAPACITY_MOD_MIN, min(CAPACITY_MOD_MAX, base_cap + delta))
        out.append(RoomState(rid, reward, cap, delta))
    return tuple(out)


def _unit_eq_probs(
    unit_id: str,
    positions: Mapping[str, str],
    rooms: Mapping[str, RoomState],
    total_pressure: Mapping[str, float],
    prev_probs: Mapping[str, float],
) -> dict[str, float]:
    """他者の移動分布から 1 ユニットの減衰均衡更新（0.5 × prev + 0.5 × best_response）を計算する。"""
    cands = adjacent_rooms(positions[unit_id])
    utilities: list[float] = []
    for rid in cands:
        expected_others = max(0.0, total_pressure[rid] - prev_probs.get(rid, 0.0))
        pred_n = 1.0 + expected_others
        room = rooms[rid]
        ev = room.reward / pred_n
        margin = room.capacity - pred_n
        p_burst = 1.0 / (1.0 + math.exp(NPC_BURST_SHARPNESS * (margin + 0.35)))
        utilities.append(ev * (1.0 - p_burst) - NPC_BURST_PENALTY * p_burst)
    max_u = max(utilities)
    weights = [math.exp((u - max_u) / NPC_TEMPERATURE) for u in utilities]
    norm = sum(weights) or 1.0
    return {rid: 0.5 * prev_probs.get(rid, 0.0) + 0.5 * (w / norm) for rid, w in zip(cands, weights, strict=True)}


def _eq_step(
    positions: Mapping[str, str],
    alive: frozenset[str],
    rooms: Mapping[str, RoomState],
    probs: Mapping[str, Mapping[str, float]],
) -> dict[str, dict[str, float]]:
    total_pressure: dict[str, float] = dict.fromkeys(ROOM_IDS, 0.0)
    for uid in alive:
        for rid, share in probs[uid].items():
            total_pressure[rid] += share
    return {uid: _unit_eq_probs(uid, positions, rooms, total_pressure, probs[uid]) for uid in alive}


def npc_move_probs_all(
    positions: Mapping[str, str],
    alive: frozenset[str],
    rooms: Mapping[str, RoomState],
) -> dict[str, dict[str, float]]:
    """全生存ユニットの移動可能 3 部屋に対する減衰均衡確率分布 `{unit_id: {room_id: prob}}` を計算する。"""
    probs: dict[str, dict[str, float]] = {}
    for uid in alive:
        cands = adjacent_rooms(positions[uid])
        probs[uid] = dict.fromkeys(cands, 1.0 / len(cands))
    for _ in range(NPC_EQ_ITERS):
        probs = _eq_step(positions, alive, rooms, probs)
    return probs


def npc_move_probs(
    unit_id: str,
    positions: Mapping[str, str],
    alive: frozenset[str],
    rooms: Mapping[str, RoomState],
) -> dict[str, float]:
    """移動可能な 3 部屋に対する NPC の選択確率分布 `{room_id: prob}` を計算する。"""
    return npc_move_probs_all(positions, alive, rooms)[unit_id]


def choose_npc_move(
    rng: random.Random,
    unit_id: str,
    positions: Mapping[str, str],
    alive: frozenset[str],
    rooms: Mapping[str, RoomState],
    *,
    probs: Mapping[str, float] | None = None,
) -> str:
    """NPC の思考確率分布に従って移動先の部屋 ID を 1 つ選ぶ。"""
    dist = probs if probs is not None else npc_move_probs(unit_id, positions, alive, rooms)
    rids = tuple(dist.keys())
    weights = tuple(dist.values())
    return rng.choices(rids, weights=weights, k=1)[0]


def unit_burst_counts(history: Sequence[TurnRecord]) -> dict[str, int]:
    """公開履歴から各ユニットがバーストした部屋に居合わせた通算回数を返す。"""
    counts: dict[str, int] = dict.fromkeys(UNIT_IDS, 0)
    for rec in history:
        for summary in rec.summaries:
            if not summary.burst:
                continue
            for uid in summary.units:
                counts[uid] += 1
    return counts


def loot_ratio(
    reward_score: float,
    *,
    per_point: float = LOOT_RATE_PER_POINT,
    max_rate: float = LOOT_MAX_RATE,
) -> float:
    """潜伏者の累計部屋報酬スコアから戦利品スライド率（0.0〜max_rate）を返す。"""
    if reward_score <= 0.0 or per_point <= 0.0 or max_rate <= 0.0:
        return 0.0
    return min(max_rate, reward_score * per_point)


def pvp_payouts(
    stake: int,
    rake: float = RAKE,
    *,
    winner: str | None = None,
    end_reason: str = "",
    hider_reward_score: float = 0.0,
    loot_per_point: float = LOOT_RATE_PER_POINT,
    loot_max_rate: float = LOOT_MAX_RATE,
) -> tuple[int, int]:
    """1on1 総ポット内戦利品スライド方式の払い戻し `(勝者受取額, 敗者受取額)` を返す。"""
    if stake <= 0:
        return 0, 0
    net_pot = int(stake * (1 - rake))
    total_pool = stake + net_pot
    if end_reason not in LOOT_APPLIED_REASONS or winner not in (ROLE_GUARD, ROLE_HIDER):
        return total_pool, 0
    max_loot = min(net_pot, int(stake * loot_max_rate))
    loot = min(
        max_loot,
        int(stake * loot_ratio(hider_reward_score, per_point=loot_per_point, max_rate=loot_max_rate)),
    )
    if winner == ROLE_HIDER:
        defense_refund = max_loot - loot
        return total_pool - defense_refund, defense_refund
    return total_pool - loot, loot


class ManhuntGame:
    """黒服狙撃 1 試合の状態とルール遷移を管理する純粋ドメイン状態機械。"""

    def __init__(self, rng: random.Random) -> None:
        units = list(UNIT_IDS)
        rng.shuffle(units)
        self.positions: dict[str, str] = {uid: ROOM_IDS[i % ROOM_COUNT] for i, uid in enumerate(units)}
        self.alive: set[str] = set(UNIT_IDS)
        self.hider_unit: str = rng.choice(UNIT_IDS)
        self.turn: int = 1
        self.phase: str = PHASE_MOVE
        self.bet_rate: int = 1
        self.bullets: int = BULLETS
        self.shots_this_turn: int = 0
        self.guard_clock: float = float(GUARD_CLOCK_SECONDS)
        self.hider_bursts: int = 0
        self.hider_reward_score: float = 0.0
        self.quota_achieved: bool = False
        self.winner: str | None = None
        self.end_reason: str = ""
        self.raise_by: str | None = None
        self.raise_reservations: set[str] = set()
        self.mutual_raise_this_turn: bool = False
        self.capacity_mod_used_this_turn: bool = False
        self.pending_capacity_mod: tuple[str, int] | None = None
        self._applied_mod_this_turn: tuple[str, int] | None = None
        self.rooms: dict[str, RoomState] = {r.room_id: r for r in generate_rooms(rng)}
        self.next_rooms: dict[str, RoomState] = {r.room_id: r for r in generate_rooms(rng)} if MAX_TURNS > 1 else {}
        self.history: list[TurnRecord] = []

    @property
    def finished(self) -> bool:
        return self.phase == PHASE_DONE

    def other_role(self, role: str) -> str:
        return ROLE_HIDER if role == ROLE_GUARD else ROLE_GUARD

    def alive_units(self) -> tuple[str, ...]:
        return tuple(uid for uid in UNIT_IDS if uid in self.alive)

    def unit_room(self, unit_id: str) -> str:
        return self.positions[unit_id]

    def hider_room(self) -> str:
        return self.positions[self.hider_unit]

    def hider_reachable(self) -> tuple[str, str, str]:
        return adjacent_rooms(self.hider_room())

    def latest_turn(self) -> TurnRecord | None:
        return self.history[-1] if self.history else None

    def reserve_double_bet(self, role: str) -> ActionResult:
        """次ターンの倍プッシュ（double_bet）を事前予約する。"""
        if self.finished:
            return ActionResult(False, "すでに決着しています。")
        if role not in (ROLE_GUARD, ROLE_HIDER):
            return ActionResult(False, "役職が不正です。")
        if self.turn >= MAX_TURNS:
            return ActionResult(False, "最終ターンのため、次ターンの倍プッシュは予約できません。")
        if self.phase not in (PHASE_MOVE, PHASE_GUARD):
            return ActionResult(False, "現在は倍プッシュ予約の受付中ではありません。")
        if role in self.raise_reservations:
            return ActionResult(False, "このターンはすでに倍プッシュ予約済みです。")
        if self.bet_rate * 2 > MAX_BET_RATE:
            return ActionResult(False, f"賭け金レートは最大 {MAX_BET_RATE} 倍までです。")
        self.raise_reservations.add(role)
        return ActionResult(True)

    def respond_raise(self, role: str, call: bool) -> ActionResult:
        """相手からの double_bet に対して call（続行）か fold（現在レートで即敗北）を返す。"""
        if self.finished:
            return ActionResult(False, "すでに決着しています。")
        if self.phase != PHASE_RAISE_RESPONSE or self.raise_by is None:
            return ActionResult(False, "レイズ返答待ちではありません。")
        if role != self.other_role(self.raise_by):
            return ActionResult(False, "レイズに返答できるのは相手プレイヤーのみです。")
        if call:
            self.bet_rate *= 2
            self.raise_by = None
            self.phase = PHASE_MOVE
            return ActionResult(True)
        self.winner = self.raise_by
        self.end_reason = END_FOLDED
        self.phase = PHASE_DONE
        return ActionResult(True)

    def resolve_moves(self, hider_move: str, rng: random.Random) -> TurnRecord:
        """潜伏者と生存 NPC 全員の移動を同時確定し、集計・バースト処理を行う。"""
        if self.phase != PHASE_MOVE:
            raise RuntimeError(f"resolve_moves called in invalid phase: {self.phase}")
        move = hider_move if hider_move in VALID_MOVES else MOVE_STAY
        alive_frozen = frozenset(self.alive)
        probs_all = npc_move_probs_all(self.positions, alive_frozen, self.rooms)
        moves: list[MoveLog] = []
        next_pos: dict[str, str] = {}
        for uid in self.alive_units():
            src = self.positions[uid]
            if uid == self.hider_unit:
                dst = destination_for(src, move)
            else:
                dst = choose_npc_move(rng, uid, self.positions, alive_frozen, self.rooms, probs=probs_all[uid])
            moves.append(MoveLog(uid, src, dst))
            next_pos[uid] = dst
        self.positions.update(next_pos)
        summaries = self._summarize_rooms()
        hider_room_id = self.positions[self.hider_unit]
        hider_summary = next(s for s in summaries if s.room_id == hider_room_id)
        hider_burst = hider_summary.burst
        quota_announced = False
        if hider_burst:
            self.hider_bursts += 1
            if not self.quota_achieved and self.hider_bursts >= HIDER_BURST_QUOTA:
                self.quota_achieved = True
                quota_announced = True
        else:
            self.hider_reward_score += hider_summary.reward_per_unit
        record = TurnRecord(
            turn=self.turn,
            rooms=tuple(self.rooms[rid] for rid in ROOM_IDS),
            moves=tuple(moves),
            summaries=summaries,
            hider_burst_this_turn=hider_burst,
            quota_announced=quota_announced,
            capacity_mod_applied=self._applied_mod_this_turn,
        )
        self.history.append(record)
        self.phase = PHASE_GUARD
        return record

    def _summarize_rooms(self) -> tuple[RoomSummary, ...]:
        alive_ordered = self.alive_units()
        summaries: list[RoomSummary] = []
        for rid in ROOM_IDS:
            room = self.rooms[rid]
            occupants = tuple(uid for uid in alive_ordered if self.positions[uid] == rid)
            burst = len(occupants) > room.capacity
            rpu = 0.0 if (burst or not occupants) else room.reward / len(occupants)
            summaries.append(RoomSummary(rid, room.reward, room.capacity, room.capacity_mod, occupants, burst, rpu))
        return tuple(summaries)

    def consume_guard_clock(self, elapsed: float) -> bool:
        """黒服の持ち時間を消費する。0 秒以下になって決着したとき True を返す。"""
        if self.finished:
            return False
        self.guard_clock = max(0.0, self.guard_clock - max(0.0, elapsed))
        if self.guard_clock <= 0.0:
            self.guard_clock = 0.0
            self.phase = PHASE_DONE
            self.winner = ROLE_HIDER
            self.end_reason = END_CLOCK_EXPIRED
            return True
        return False

    def modify_capacity(self, room_id: str, delta: int) -> ActionResult:
        """黒服が次ターンの 1 部屋の定員を ±1 操作する（毎ターン 1 回まで）。"""
        if self.finished:
            return ActionResult(False, "すでに決着しています。")
        if self.phase != PHASE_GUARD:
            return ActionResult(False, "定員操作は黒服フェーズ中のみ行えます。")
        if self.turn >= MAX_TURNS:
            return ActionResult(False, "最終ターンのため、次ターンの定員操作はできません。")
        if self.capacity_mod_used_this_turn:
            return ActionResult(False, "このターンはすでに定員操作を実行済みです。")
        if room_id not in ROOM_IDS:
            return ActionResult(False, "対象の部屋が不正です。")
        if delta not in (-1, 1):
            return ActionResult(False, "定員の変更幅は +1 または -1 のみです。")
        self.capacity_mod_used_this_turn = True
        self.pending_capacity_mod = (room_id, delta)
        if room_id in self.next_rooms:
            base = self.next_rooms[room_id]
            new_cap = max(CAPACITY_MOD_MIN, min(CAPACITY_MOD_MAX, base.capacity + delta))
            self.next_rooms[room_id] = RoomState(room_id, base.reward, new_cap, delta)
        return ActionResult(True)

    def shoot_unit(self, unit_id: str) -> ShotResult:
        """黒服がエージェント 1 体を狙撃する（弾薬を 1 消費・1 ターン最大 MAX_SHOTS_PER_TURN 発）。"""
        if self.finished:
            return ShotResult(False, "すでに決着しています。")
        if self.phase != PHASE_GUARD:
            return ShotResult(False, "狙撃は黒服フェーズ中のみ実行できます。")
        if self.shots_this_turn >= MAX_SHOTS_PER_TURN:
            return ShotResult(False, f"1ターンに狙撃できるのは {MAX_SHOTS_PER_TURN} 発までです。")
        if self.bullets <= 0:
            return ShotResult(False, "残弾がありません。")
        if unit_id not in UNIT_IDS:
            return ShotResult(False, "対象エージェントが不正です。")
        if unit_id not in self.alive:
            return ShotResult(False, "そのエージェントはすでに排除済みです。")
        self.bullets -= 1
        self.shots_this_turn += 1
        self.alive.remove(unit_id)
        hit = unit_id == self.hider_unit
        if self.history:
            last = self.history[-1]
            self.history[-1] = replace(last, shots=(*last.shots, (unit_id, hit)))
        if hit:
            self.winner = ROLE_GUARD
            self.end_reason = END_SNIPED
            self.phase = PHASE_DONE
        elif self.bullets <= 0:
            self.winner = ROLE_HIDER
            self.end_reason = END_OUT_OF_AMMO
            self.phase = PHASE_DONE
        return ShotResult(True, target=unit_id, hit=hit, remaining_bullets=self.bullets)

    def end_guard_turn(self, rng: random.Random, *, allow_raise: bool = True) -> ActionResult:
        """黒服フェーズを終了し、最終ターンなら決着、それ以外は予約レイズを解決して次ターンへ進む。"""
        if self.finished:
            return ActionResult(False, "すでに決着しています。")
        if self.phase != PHASE_GUARD:
            return ActionResult(False, "いまは黒服フェーズではありません。")
        if self.turn >= MAX_TURNS:
            self.phase = PHASE_DONE
            if self.quota_achieved:
                self.winner = ROLE_HIDER
                self.end_reason = END_SURVIVED_QUOTA
            else:
                self.winner = ROLE_GUARD
                self.end_reason = END_QUOTA_FAILED
            return ActionResult(True)
        self.turn += 1
        self._applied_mod_this_turn = self.pending_capacity_mod
        self.rooms = self.next_rooms or {r.room_id: r for r in generate_rooms(rng, self.pending_capacity_mod)}
        self.next_rooms = {r.room_id: r for r in generate_rooms(rng)} if self.turn < MAX_TURNS else {}
        self.pending_capacity_mod = None
        self.capacity_mod_used_this_turn = False
        self.shots_this_turn = 0
        self.mutual_raise_this_turn = False
        self.raise_by = None
        reservations = set(self.raise_reservations)
        self.raise_reservations.clear()
        if not allow_raise or not reservations or self.bet_rate * 2 > MAX_BET_RATE:
            self.phase = PHASE_MOVE
        elif len(reservations) == 1:
            self.raise_by = next(iter(reservations))
            self.phase = PHASE_RAISE_RESPONSE
        else:
            self.bet_rate *= 2
            self.mutual_raise_this_turn = True
            self.phase = PHASE_MOVE
        return ActionResult(True)
