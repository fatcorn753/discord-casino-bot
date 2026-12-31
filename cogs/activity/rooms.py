"""Activity マルチプレイヤー 5 卓のルーム台帳・WebSocket 配信ハブ。"""

import json
import logging
import secrets
from dataclasses import dataclass, field
from typing import Any

from aiohttp import web

from cogs.activity.ecard_engine import ECardRoomEngine
from cogs.activity.schemas import (
    serialize_chinchiro_table,
    serialize_ecard,
    serialize_kurofuda,
    serialize_manhunt,
    serialize_poker,
)
from cogs.casino import chinchiro_engine, kurofuda_engine, manhunt_engine, poker_engine
from cogs.casino.common import BeginFailure, CasinoDeps, begin_context
from domain import teiai
from domain.games import ecard as ecard_rules
from domain.games import kurofuda as kurofuda_rules
from domain.games import manhunt as manhunt_rules
from domain.games import poker as poker_rules

_log = logging.getLogger(__name__)
ROOM_GAMES = frozenset({"poker", "ecard", "kurofuda", "chinchiro_table", "manhunt"})
FINISHED_TTL_SECONDS = 180.0


@dataclass(eq=False)
class WsClient:
    """接続中の WebSocket クライアント。"""

    ws: web.WebSocketResponse
    user_id: int
    guild_id: int
    room_id: str | None = None


@dataclass
class RoomEntry:
    """稼働中の 1 ルーム。"""

    room_id: str
    guild_id: int
    game: str
    host_id: int
    bet: int
    engine: Any
    created_at: float
    finished_at: float | None = None
    settled_notified: bool = field(default=False)


def _room_finished(entry: RoomEntry) -> bool:
    eng = entry.engine
    if entry.game == "poker":
        return eng.phase in (poker_engine.FINISHED, poker_engine.FOLDED)
    if entry.game == "ecard":
        return eng.stage in ("done", "folded")
    if entry.game == "kurofuda":
        return eng.is_finished()
    if entry.game == "chinchiro_table":
        return eng.finished
    return eng.finished


def _room_stage(entry: RoomEntry) -> str:
    eng = entry.engine
    if entry.game == "poker":
        return str(eng.phase)
    if entry.game == "chinchiro_table":
        return str(eng.phase)
    return str(eng.stage)


def _room_max_players(entry: RoomEntry) -> int:
    if entry.game == "poker":
        return poker_rules.MAX_SEATS
    if entry.game == "ecard":
        return 2
    if entry.game == "kurofuda":
        return int(entry.engine.target_players)
    if entry.game == "chinchiro_table":
        return chinchiro_engine.MAX_SEATS
    return 2


def _room_summary(entry: RoomEntry) -> dict[str, Any]:
    eng = entry.engine
    host_name = eng.name_of(entry.host_id) if entry.host_id in eng.seats else ""
    return {
        "room_id": entry.room_id,
        "game": entry.game,
        "bet": entry.bet,
        "host_id": str(entry.host_id),
        "host_name": host_name,
        "players": len(eng.seats),
        "max_players": _room_max_players(entry),
        "stage": _room_stage(entry),
        "finished": _room_finished(entry),
        "member_ids": [str(uid) for uid in eng.seats],
    }


def _close_engine(entry: RoomEntry) -> None:
    eng = entry.engine
    if entry.game == "kurofuda":
        eng._cancel_timers()
        return
    closer = getattr(eng, "close", None)
    if callable(closer):
        closer()


def _serialize_room(entry: RoomEntry, viewer_id: int) -> dict[str, Any]:
    if entry.game == "poker":
        state = serialize_poker(entry.engine, viewer_id)
    elif entry.game == "ecard":
        state = serialize_ecard(entry.engine, viewer_id)
    elif entry.game == "kurofuda":
        state = serialize_kurofuda(entry.engine, viewer_id)
    elif entry.game == "chinchiro_table":
        state = serialize_chinchiro_table(entry.engine, viewer_id)
    else:
        state = serialize_manhunt(entry.engine, viewer_id)
    return {**_room_summary(entry), "state": state}


class RoomHub:
    """ギルド単位のマルチルーム管理・秘匿情報対応 WebSocket ブロードキャスト。"""

    def __init__(self, deps: CasinoDeps) -> None:
        self._deps = deps
        self._rooms: dict[str, RoomEntry] = {}
        self._clients: dict[int, set[WsClient]] = {}

    def _now(self) -> float:
        return self._deps.casino.clock.now_ts()

    def register_client(self, client: WsClient) -> None:
        self._clients.setdefault(client.guild_id, set()).add(client)

    def unregister_client(self, client: WsClient) -> None:
        bucket = self._clients.get(client.guild_id)
        if bucket is not None:
            bucket.discard(client)
            if not bucket:
                self._clients.pop(client.guild_id, None)

    async def _send_json(self, client: WsClient, payload: dict[str, Any]) -> None:
        if client.ws.closed:
            self.unregister_client(client)
            return
        try:
            await client.ws.send_str(json.dumps(payload, ensure_ascii=False))
        except Exception:
            self.unregister_client(client)

    async def _broadcast_room_update(self, entry: RoomEntry) -> None:
        finished = _room_finished(entry)
        if finished and entry.finished_at is None:
            entry.finished_at = self._now()
        clients = list(self._clients.get(entry.guild_id, ()))
        summary_msg = {"type": "rooms_list", "rooms": self.list_rooms(entry.guild_id)}
        for client in clients:
            if client.room_id == entry.room_id:
                await self._send_json(
                    client,
                    {"type": "room_state", "room": _serialize_room(entry, client.user_id)},
                )
            await self._send_json(client, summary_msg)
        if finished and not entry.settled_notified:
            entry.settled_notified = True
            await self._notify_balances(entry.guild_id, list(entry.engine.seats.keys()))

    async def _notify_balances(self, guild_id: int, user_ids: list[int]) -> None:
        clients = [c for c in list(self._clients.get(guild_id, ())) if c.user_id in user_ids]
        for client in clients:
            bal = self._deps.casino.balance_of(guild_id, client.user_id)
            debt = self._deps.teiai.debt_of(guild_id, client.user_id)
            status = self._deps.teiai.status_of(guild_id, client.user_id)
            await self._send_json(
                client,
                {
                    "type": "balance_update",
                    "balance": bal,
                    "debt": debt,
                    "status": status,
                    "withheld": status != teiai.KATAGI,
                },
            )

    def prune_old_rooms(self) -> None:
        now = self._now()
        stale = [
            rid
            for rid, entry in self._rooms.items()
            if entry.finished_at is not None and now - entry.finished_at > FINISHED_TTL_SECONDS
        ]
        for rid in stale:
            entry = self._rooms.pop(rid)
            _close_engine(entry)

    async def close(self) -> None:
        for entry in list(self._rooms.values()):
            _close_engine(entry)
        self._rooms.clear()
        for bucket in list(self._clients.values()):
            for client in list(bucket):
                if not client.ws.closed:
                    await client.ws.close()
        self._clients.clear()

    def list_rooms(self, guild_id: int, game: str | None = None) -> list[dict[str, Any]]:
        self.prune_old_rooms()
        return [
            _room_summary(entry)
            for entry in self._rooms.values()
            if entry.guild_id == guild_id and (game is None or entry.game == game)
        ]

    def active_rooms_for_user(self, guild_id: int, user_id: int) -> list[dict[str, Any]]:
        self.prune_old_rooms()
        return [
            _room_summary(entry)
            for entry in self._rooms.values()
            if entry.guild_id == guild_id and not _room_finished(entry) and user_id in entry.engine.seats
        ]

    def get_room_state(self, guild_id: int, room_id: str, viewer_id: int) -> dict[str, Any] | None:
        entry = self._rooms.get(room_id)
        if entry is None or entry.guild_id != guild_id:
            return None
        return _serialize_room(entry, viewer_id)

    def _entry_for(self, guild_id: int, room_id: str) -> RoomEntry | None:
        entry = self._rooms.get(room_id)
        if entry is None or entry.guild_id != guild_id:
            return None
        return entry

    async def _attach_and_store(self, guild_id: int, game: str, host_id: int, bet: int, engine: Any) -> RoomEntry:
        room_id = secrets.token_hex(6)
        entry = RoomEntry(
            room_id=room_id,
            guild_id=guild_id,
            game=game,
            host_id=host_id,
            bet=bet,
            engine=engine,
            created_at=self._now(),
        )

        async def _listener(_eng: Any) -> None:
            await self._broadcast_room_update(entry)

        add_fn = getattr(engine, "add_listener", None)
        if callable(add_fn):
            add_fn(_listener)
        else:
            engine.listeners.append(_listener)
        self._rooms[room_id] = entry
        await self._broadcast_room_update(entry)
        return entry

    async def create_room(
        self, guild_id: int, user_id: int, name: str, game: str, payload: dict[str, Any]
    ) -> tuple[bool, dict[str, Any]]:
        if game not in ROOM_GAMES:
            return False, {"title": "不明なゲーム", "error": "対応していない卓タイプです。"}
        bet = int(payload.get("bet") or 0)
        game_label = {
            "poker": "ポーカー",
            "ecard": "Eカード",
            "kurofuda": "黒札",
            "chinchiro_table": "チンチロ",
            "manhunt": "黒服狙撃",
        }[game]
        got = begin_context(self._deps, guild_id, user_id, name, bet, game_label)
        if isinstance(got, BeginFailure):
            return False, {"title": got.title, "error": got.text}
        try:
            entry = await self._build_room_entry(guild_id, user_id, name, game, bet, got, payload)
            return True, _serialize_room(entry, user_id)
        except Exception:
            got.abort()
            raise

    async def _build_room_entry(
        self,
        guild_id: int,
        user_id: int,
        name: str,
        game: str,
        bet: int,
        ctx: Any,
        payload: dict[str, Any],
    ) -> RoomEntry:
        join_sec = int(payload.get("join_seconds") or 60)
        if game == "poker":
            hands = int(payload.get("hands") or poker_rules.DEFAULT_HANDS)
            if hands not in poker_rules.HAND_CHOICES:
                hands = poker_rules.DEFAULT_HANDS
            tbl = poker_engine.PokerTable(self._deps, user_id, bet, join_seconds=join_sec, total_hands=hands)
            tbl.add_host(ctx, name)
            entry = await self._attach_and_store(guild_id, game, user_id, bet, tbl)
            if bool(payload.get("vs_dealer")):
                await tbl.start()
            else:
                tbl.schedule_start()
            return entry
        if game == "ecard":
            side = str(payload.get("side") or ecard_rules.SIDE_SLAVE)
            vs_ai = bool(payload.get("vs_ai"))
            eng = ECardRoomEngine(self._deps, guild_id, ctx, host_side=side, vs_ai=vs_ai, join_seconds=float(join_sec))
            entry = await self._attach_and_store(guild_id, game, user_id, bet, eng)
            await eng.boot()
            return entry
        if game == "kurofuda":
            target = int(payload.get("target_players") or kurofuda_rules.DEFAULT_PLAYERS)
            match = kurofuda_engine.KurofudaMatch(
                self._deps, guild_id, bet, user_id, join_seconds=join_sec, target_players=target
            )
            match.seat_host(ctx)
            entry = await self._attach_and_store(guild_id, game, user_id, bet, match)
            match.schedule_lobby_timeout()
            return entry
        if game == "chinchiro_table":
            closes_at = self._now() + join_sec
            ctbl = chinchiro_engine.ChinchiroTable(self._deps, guild_id, bet, user_id, closes_at, join_seconds=join_sec)
            ctbl.seat_host(ctx)
            entry = await self._attach_and_store(guild_id, game, user_id, bet, ctbl)
            ctbl.schedule_start()
            return entry
        preferred = str(payload.get("role") or "random")
        closes_at = self._now() + join_sec
        mh = manhunt_engine.ManhuntMatch(
            self._deps, guild_id, bet, user_id, closes_at, preferred_role=preferred, join_seconds=join_sec
        )
        mh.seat_host(ctx)
        entry = await self._attach_and_store(guild_id, game, user_id, bet, mh)
        mh.schedule_lobby_timeout()
        return entry

    async def join_room(self, guild_id: int, room_id: str, user_id: int, name: str) -> tuple[bool, dict[str, Any]]:
        entry = self._entry_for(guild_id, room_id)
        if entry is None:
            return False, {"title": "卓が見つかりません", "error": "この卓は閉じられました。"}
        err = await self._join_dispatch(entry, guild_id, user_id, name)
        if err is not None:
            return False, {"title": "参加できません", "error": err}
        return True, _serialize_room(entry, user_id)

    async def _join_dispatch(self, entry: RoomEntry, guild_id: int, user_id: int, name: str) -> str | None:
        eng = entry.engine
        if entry.game == "poker":
            return await eng.join_guild(guild_id, user_id, name)
        if entry.game == "ecard":
            return await eng.join(user_id, name)
        if entry.game == "kurofuda":
            msg, _started = await eng.join(user_id, name)
            return msg
        if entry.game == "chinchiro_table":
            res = await eng.sit(user_id, name)
            return res.text if isinstance(res, BeginFailure) else res
        res, _role = await eng.join(user_id, name)
        return res.text if isinstance(res, BeginFailure) else res

    async def leave_room(self, guild_id: int, room_id: str, user_id: int) -> tuple[bool, dict[str, Any]]:
        entry = self._entry_for(guild_id, room_id)
        if entry is None:
            return False, {"title": "卓が見つかりません", "error": "この卓は閉じられました。"}
        err = await self._leave_dispatch(entry, user_id)
        if err is not None:
            return False, {"title": "退出できません", "error": err}
        return True, _serialize_room(entry, user_id)

    async def _leave_dispatch(self, entry: RoomEntry, user_id: int) -> str | None:
        eng = entry.engine
        if entry.game == "poker":
            return None if await eng.stand(user_id) else "現在は退出できません。"
        if entry.game == "ecard":
            return await eng.cancel(user_id)
        if entry.game == "kurofuda":
            ok, msg = await (eng.cancel(user_id) if user_id == eng.host_id else eng.leave(user_id))
            return None if ok else msg
        if entry.game == "chinchiro_table":
            return None if await eng.stand(user_id) else "現在は退出できません。"
        return await eng.cancel_lobby(user_id)

    async def start_room(self, guild_id: int, room_id: str, user_id: int) -> tuple[bool, dict[str, Any]]:
        entry = self._entry_for(guild_id, room_id)
        if entry is None:
            return False, {"title": "卓が見つかりません", "error": "この卓は閉じられました。"}
        err = await self._start_dispatch(entry, user_id)
        if err is not None:
            return False, {"title": "開始できません", "error": err}
        return True, _serialize_room(entry, user_id)

    async def _start_dispatch(self, entry: RoomEntry, user_id: int) -> str | None:
        eng = entry.engine
        if entry.game == "poker":
            if user_id != eng.host_id:
                return "開始できるのは主催者だけです。"
            await eng.start()
            return None
        if entry.game == "ecard":
            return await eng.start_ai(user_id)
        if entry.game == "kurofuda":
            ok, msg = await eng.start_early(user_id)
            return None if ok else msg
        if entry.game == "chinchiro_table":
            if user_id != eng.host_id:
                return "開始できるのは主催者だけです。"
            await eng.play()
            return None
        return "この卓は相手が揃うと自動で開始します。"

    async def room_action(
        self, guild_id: int, room_id: str, user_id: int, payload: dict[str, Any]
    ) -> tuple[bool, dict[str, Any]]:
        entry = self._entry_for(guild_id, room_id)
        if entry is None:
            return False, {"title": "卓が見つかりません", "error": "この卓は閉じられました。"}
        err = await self._action_dispatch(entry, user_id, payload)
        if err is not None:
            return False, {"title": "操作できません", "error": err}
        return True, _serialize_room(entry, user_id)

    async def _action_dispatch(self, entry: RoomEntry, user_id: int, payload: dict[str, Any]) -> str | None:
        action = str(payload.get("action") or "")
        if entry.game == "poker":
            return await self._poker_action(entry.engine, user_id, action, payload)
        if entry.game == "ecard":
            return await self._ecard_action(entry.engine, user_id, action, payload)
        if entry.game == "kurofuda":
            return await self._kurofuda_action(entry.engine, user_id, action, payload)
        if entry.game == "chinchiro_table":
            return await entry.engine.roll(user_id) if action == "roll" else "不明な操作です。"
        return await self._manhunt_action(entry.engine, user_id, action, payload)

    async def _poker_action(
        self, eng: poker_engine.PokerTable, uid: int, action: str, payload: dict[str, Any]
    ) -> str | None:
        if action == "next_hand":
            if uid not in eng.seats:
                return "参加者だけが進められます。"
            return None if await eng.next_hand() else "今は次の局へ進めません。"
        raise_raw = payload.get("raise_to")
        raise_to = int(raise_raw) if isinstance(raise_raw, (int, float)) else None
        return await eng.act(uid, action, raise_to=raise_to)

    async def _ecard_action(self, eng: ECardRoomEngine, uid: int, action: str, payload: dict[str, Any]) -> str | None:
        if action == "watch":
            return await eng.use_watch(uid)
        if action == "pick":
            return await eng.pick(uid, str(payload.get("card") or ""))
        return "不明な操作です。"

    async def _kurofuda_action(
        self, eng: kurofuda_engine.KurofudaMatch, uid: int, action: str, payload: dict[str, Any]
    ) -> str | None:
        if action == "play_card":
            res = await eng.play_card(uid, int(payload.get("hand_index", -1)))
        elif action == "pick_target":
            res = await eng.pick_target(uid, int(payload.get("target_uid", 0)))
        elif action == "guess_blacksuit":
            res = await eng.guess_blacksuit(uid, int(payload.get("rank", 0)))
        elif action == "pick_collector_target":
            res = await eng.pick_collector_target(uid, int(payload.get("choice_index", -1)))
        elif action == "pick_purge_target":
            res = await eng.pick_purge_target(uid, int(payload.get("choice_index", -1)))
        elif action == "pick_strategist_card":
            res = await eng.pick_strategist_card(uid, int(payload.get("choice_index", -1)))
        elif action == "forfeit":
            res = await eng.forfeit(uid)
        else:
            return "不明な操作です。"
        return None if res.ok else res.error

    async def _manhunt_action(
        self, eng: manhunt_engine.ManhuntMatch, uid: int, action: str, payload: dict[str, Any]
    ) -> str | None:
        if action == "hider_ready":
            return await eng.mark_hider_ready(uid)
        if action == "move":
            return await eng.submit_hider_move(uid, str(payload.get("move") or manhunt_rules.MOVE_STAY))
        if action == "modify_capacity":
            return await eng.modify_capacity(uid, str(payload.get("room_id") or ""), int(payload.get("delta", 0)))
        if action == "shoot":
            return await eng.shoot_unit(uid, str(payload.get("unit_id") or ""))
        if action == "end_turn":
            return await eng.end_turn(uid)
        if action == "reserve_double":
            return await eng.reserve_double_bet(uid)
        if action == "respond_raise":
            return await eng.respond_raise(uid, bool(payload.get("call", False)))
        return "不明な操作です。"
