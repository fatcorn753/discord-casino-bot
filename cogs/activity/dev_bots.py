"""ローカル開発プレビュー専用のマルチプレイ対戦 NPC 協調ドライバ。

`dev_bypass` が有効なローカル環境でのみ HTTP API から呼び出され、
本番環境（`dev_bypass: false`）では一切起動・操作できない。
"""

import asyncio
import contextlib
import logging
import random
from typing import Any

from cogs.activity.rooms import RoomEntry, RoomHub
from domain.games import ecard as ecard_rules
from domain.games import kurofuda as kurofuda_rules
from domain.games import manhunt as manhunt_rules

_log = logging.getLogger(__name__)

DEV_BOTS: tuple[tuple[int, str], ...] = (
    (2002, "利根川（テストNPC）"),
    (2003, "大槻（テストNPC）"),
    (2004, "遠藤（テストNPC）"),
    (2005, "黒服A（テストNPC）"),
)
DEV_BOT_IDS: frozenset[int] = frozenset(uid for uid, _ in DEV_BOTS)


def _is_entry_finished(entry: RoomEntry) -> bool:
    eng = entry.engine
    is_fin = getattr(eng, "is_finished", None)
    if callable(is_fin):
        return bool(is_fin())
    if getattr(eng, "finished", False):
        return True
    phase = getattr(eng, "phase", None) or getattr(eng, "stage", None)
    return phase in ("done", "finished", "folded", "failed")


def _pick_kurofuda_move(eng: Any, bot_uids: set[int], rng: random.Random) -> tuple[int, dict[str, Any]] | None:
    game = getattr(eng, "game", None)
    if game is None or game.is_finished():
        return None
    uid = game.active_uid
    if uid not in bot_uids:
        return None
    phase = game.phase
    if phase == kurofuda_rules.PHASE_TURN:
        hand = game.hands.get(uid, [])
        playable = [i for i, r in enumerate(hand) if r != kurofuda_rules.RANK_REBEL]
        if not playable:
            return None
        if game.total_debtor_discards() == 1:
            debtor_idx = next((i for i in playable if hand[i] == kurofuda_rules.RANK_DEBTOR), None)
            if debtor_idx is not None:
                return uid, {"action": "play_card", "hand_index": debtor_idx}
        return uid, {"action": "play_card", "hand_index": rng.choice(playable)}
    if phase == kurofuda_rules.PHASE_TARGET_PICK:
        targets = game.valid_targets_for(uid)
        return (uid, {"action": "pick_target", "target_uid": targets[0]}) if targets else None
    if phase == kurofuda_rules.PHASE_INTERROGATION:
        ranks = [r for r in kurofuda_rules.ALL_RANKS if r != kurofuda_rules.RANK_BLACKSUIT]
        return uid, {"action": "guess_blacksuit", "rank": rng.choice(ranks)}
    if phase == kurofuda_rules.PHASE_COLLECT_PICK:
        return uid, {"action": "pick_collector_target", "choice_index": 0}
    if phase == kurofuda_rules.PHASE_PURGE_PICK:
        cards = game.pending_target_cards
        best_idx = max(range(len(cards)), key=lambda i: cards[i]) if cards else 0
        return uid, {"action": "pick_purge_target", "choice_index": best_idx}
    if phase == kurofuda_rules.PHASE_STRATEGIST_PICK:
        choices = game.strategist_choices
        best_idx = max(range(len(choices)), key=lambda i: choices[i]) if choices else 0
        return uid, {"action": "pick_strategist_card", "choice_index": best_idx}
    return None


def _pick_chinchiro_table_move(eng: Any, bot_uids: set[int]) -> tuple[int, dict[str, Any]] | None:
    if getattr(eng, "phase", None) != "rolling":
        return None
    if getattr(eng, "rolling_uid", None) is not None:
        return None
    uid = getattr(eng, "current_uid", None)
    if uid in bot_uids:
        return uid, {"action": "roll"}
    return None


def _pick_manhunt_move(eng: Any, bot_uids: set[int], rng: random.Random) -> tuple[int, dict[str, Any]] | None:
    stage = getattr(eng, "stage", "")
    role_of = getattr(eng, "role_of", {})
    game = getattr(eng, "game", None)
    if stage == "awaiting_hider":
        hider = next((u for u, role in role_of.items() if role == manhunt_rules.ROLE_HIDER), None)
        return (hider, {"action": "hider_ready"}) if hider in bot_uids else None
    if stage != "playing" or game is None:
        return None
    phase = game.phase
    if phase == "raise_response" and game.raise_by:
        responder = next((u for u, role in role_of.items() if role != game.raise_by), None)
        return (responder, {"action": "respond_raise", "call": True}) if responder in bot_uids else None
    if phase == "move":
        hider = next((u for u, role in role_of.items() if role == manhunt_rules.ROLE_HIDER), None)
        if hider not in bot_uids:
            return None
        move = rng.choice((manhunt_rules.MOVE_LEFT, manhunt_rules.MOVE_STAY, manhunt_rules.MOVE_RIGHT))
        return hider, {"action": "move", "move": move}
    if phase == "guard":
        guard = next((u for u, role in role_of.items() if role == manhunt_rules.ROLE_GUARD), None)
        if guard not in bot_uids:
            return None
        alive = game.alive_units()
        if game.bullets > 0 and alive and rng.random() < 0.35:
            return guard, {"action": "shoot", "unit_id": rng.choice(alive)}
        return guard, {"action": "end_turn"}
    return None


def _pick_poker_move(eng: Any, bot_uids: set[int]) -> tuple[int, dict[str, Any]] | None:
    phase = getattr(eng, "phase", "")
    if phase == "between_hands":
        bot_uid = next((u for u in eng.seats if u in bot_uids), None)
        return (bot_uid, {"action": "next_hand"}) if bot_uid is not None else None
    hand = getattr(eng, "hand", None)
    if phase != "playing" or hand is None or hand.finished:
        return None
    uid = hand.current_uid
    if uid in bot_uids:
        return uid, {"action": "check_call"}
    return None


def _pick_ecard_move(eng: Any, bot_uids: set[int]) -> tuple[int, dict[str, Any]] | None:
    if getattr(eng, "stage", "") != "playing":
        return None
    match = getattr(eng, "match", None)
    rnd = getattr(match, "current", None) if match is not None else None
    if rnd is None or rnd.expected_uid not in bot_uids:
        return None
    uid = rnd.expected_uid
    side = rnd.side_of(uid)
    if side is None:
        return None
    if rnd.citizens_left(uid) > 0:
        return uid, {"action": "pick", "card": ecard_rules.CITIZEN}
    trump = ecard_rules.EMPEROR if side == ecard_rules.SIDE_EMPEROR else ecard_rules.SLAVE
    return uid, {"action": "pick", "card": trump}


def _pick_move(entry: RoomEntry, bot_uids: set[int], rng: random.Random) -> tuple[int, dict[str, Any]] | None:
    game = entry.game
    if game == "kurofuda":
        return _pick_kurofuda_move(entry.engine, bot_uids, rng)
    if game == "chinchiro_table":
        return _pick_chinchiro_table_move(entry.engine, bot_uids)
    if game == "manhunt":
        return _pick_manhunt_move(entry.engine, bot_uids, rng)
    if game == "poker":
        return _pick_poker_move(entry.engine, bot_uids)
    if game == "ecard":
        return _pick_ecard_move(entry.engine, bot_uids)
    return None


class DevBotCoordinator:
    """開発プレビュー用のテスト NPC 着席・自動手番ドライバ。"""

    def __init__(self, rooms: RoomHub) -> None:
        self._rooms = rooms
        self._room_bots: dict[str, set[int]] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._rng = random.Random()

    def _entry(self, guild_id: int, room_id: str) -> RoomEntry | None:
        return self._rooms._entry_for(guild_id, room_id)

    def _ensure_driver(self, guild_id: int, room_id: str) -> None:
        existing = self._tasks.get(room_id)
        if existing is not None and not existing.done():
            return
        self._tasks[room_id] = asyncio.get_running_loop().create_task(self._drive_room(guild_id, room_id))

    async def _drive_room(self, guild_id: int, room_id: str) -> None:
        try:
            while True:
                entry = self._entry(guild_id, room_id)
                if entry is None or _is_entry_finished(entry):
                    return
                bots = self._room_bots.get(room_id, set()) | (DEV_BOT_IDS & set(entry.engine.seats.keys()))
                move = _pick_move(entry, bots, self._rng)
                if move is None:
                    await asyncio.sleep(0.45)
                    continue
                await asyncio.sleep(0.85)
                entry = self._entry(guild_id, room_id)
                if entry is None or _is_entry_finished(entry):
                    return
                move = _pick_move(entry, bots, self._rng)
                if move is not None:
                    bot_uid, payload = move
                    await self._rooms.room_action(guild_id, room_id, bot_uid, payload)
        except asyncio.CancelledError:
            raise
        except Exception:
            _log.exception("テスト NPC 自動進行で例外が発生: room=%s", room_id)
        finally:
            self._tasks.pop(room_id, None)

    async def join_next_bot(self, guild_id: int, room_id: str, viewer_id: int) -> tuple[bool, dict[str, Any]]:
        entry = self._entry(guild_id, room_id)
        if entry is None:
            return False, {"title": "卓が見つかりません", "error": "この卓は閉じられました。"}
        seated = set(entry.engine.seats.keys())
        candidates = [(uid, name) for uid, name in DEV_BOTS if uid not in seated and uid != viewer_id]
        if not candidates:
            return False, {"title": "満員", "error": "呼び出せるテスト相手がありません。"}
        last_res: dict[str, Any] = {"title": "満員", "error": "呼び出せるテスト相手がありません。"}
        for bot_uid, bot_name in candidates:
            ok, res = await self._rooms.join_room(guild_id, room_id, bot_uid, bot_name)
            if ok:
                self._room_bots.setdefault(room_id, set()).add(bot_uid)
                self._ensure_driver(guild_id, room_id)
                room = self._rooms.get_room_state(guild_id, room_id, viewer_id)
                return True, room if room is not None else res
            last_res = res
            if "いま遊んでいるゲーム" not in str(res.get("error", "")):
                return False, res
        return False, last_res

    async def step_once(self, guild_id: int, room_id: str, viewer_id: int) -> tuple[bool, dict[str, Any]]:
        entry = self._entry(guild_id, room_id)
        if entry is None:
            return False, {"title": "卓が見つかりません", "error": "この卓は閉じられました。"}
        bots = self._room_bots.get(room_id, set()) | (DEV_BOT_IDS & set(entry.engine.seats.keys()))
        move = _pick_move(entry, bots, self._rng)
        if move is None:
            room = self._rooms.get_room_state(guild_id, room_id, viewer_id)
            return False, {"title": "待機中", "error": "今はテスト相手の手番ではありません。", "room": room}
        bot_uid, payload = move
        ok, res = await self._rooms.room_action(guild_id, room_id, bot_uid, payload)
        if not ok:
            return False, res
        room = self._rooms.get_room_state(guild_id, room_id, viewer_id)
        return True, room if room is not None else res

    async def close(self) -> None:
        tasks = list(self._tasks.values())
        self._tasks.clear()
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._room_bots.clear()
