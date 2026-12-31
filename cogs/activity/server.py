"""Discord Activity 向け aiohttp HTTP/WebSocket サーバ（/.proxy 透過・厳格認証・静的アセット配信）。"""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from aiohttp import WSMsgType, web

from cogs.activity.auth import (
    ActivityConfig,
    DiscordOAuthClient,
    SessionClaims,
    TokenSigner,
    authorize_guild,
    dev_bypass_allowed,
)
from cogs.activity.dev_bots import DevBotCoordinator
from cogs.activity.rooms import RoomHub, WsClient
from cogs.activity.schemas import serialize_balance_card
from cogs.activity.solo_manager import SoloGameManager
from cogs.casino.common import CasinoDeps
from cogs.shared.bridges import IActivityBridge
from domain import features, teiai
from domain.games import rtplevel
from services.economy import EconomyService

_log = logging.getLogger(__name__)
ASSETS_DIR = Path(__file__).resolve().parents[2] / "assets"
ACTIVITY_DIR = ASSETS_DIR / "activity"
WS_AUTH_TIMEOUT_SECONDS = 10.0
WS_CLOSE_UNAUTHORIZED = 4401

# (guild_id, user_id) がそのサーバーのメンバーかを Discord に確かめる
MemberCheck = Callable[[int, int], Awaitable[bool]]

_CLAIM_KEY = web.AppKey("activity_claims", SessionClaims)
_PUBLIC_PATHS = frozenset(
    {
        "/",
        "/index.html",
        "/api/config",
        "/api/auth/token",
        "/api/auth/dev",
        "/api/health",
    }
)


def _json_ok(data: dict[str, Any], status: int = 200) -> web.Response:
    return web.json_response({"ok": True, **data}, status=status)


def _json_err(error: str, *, title: str = "エラー", status: int = 400) -> web.Response:
    return web.json_response({"ok": False, "title": title, "error": error}, status=status)


def _cache_control_middleware() -> Any:
    @web.middleware
    async def middleware(request: web.Request, handler: Any) -> web.StreamResponse:
        resp = await handler(request)
        if "/api/" in request.path:
            resp.headers.setdefault("Cache-Control", "no-store")
        elif "/static/" in request.path or request.path in ("/", "/index.html", "/.proxy/", "/.proxy/index.html"):
            resp.headers.setdefault("Cache-Control", "no-cache")
        return resp

    return middleware


def _parse_int(value: Any, *, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


async def _read_json(request: web.Request) -> dict[str, Any]:
    try:
        data = await request.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


class ActivityServer:
    """単一プロセス内で動作する Discord Activity HTTP + WebSocket サーバ。"""

    def __init__(
        self,
        *,
        cfg: ActivityConfig,
        bot_config: dict[str, Any],
        deps: CasinoDeps,
        economy_svc: EconomyService,
        solo: SoloGameManager,
        rooms: RoomHub,
        bridge: IActivityBridge,
        is_member: MemberCheck,
        version: str = "dev",
        oauth_client: DiscordOAuthClient | None = None,
    ) -> None:
        self.cfg = cfg
        self._bot_config = bot_config
        self._deps = deps
        self._economy = economy_svc
        self._solo = solo
        self._rooms = rooms
        self._dev_bots = DevBotCoordinator(rooms)
        self._bridge = bridge
        self._is_member = is_member
        self._version = version
        self._signer = TokenSigner(cfg.session_secret, deps.casino.clock)
        self._oauth = oauth_client or DiscordOAuthClient(cfg.client_id, cfg.client_secret)
        self.app = self._build_app()
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None

    def _extract_token(self, request: web.Request) -> str | None:
        auth = request.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        return None

    def _authenticate(self, token: str | None) -> SessionClaims | None:
        claims = self._signer.verify(token)
        if claims is None:
            return None
        if not authorize_guild(self._deps.guild_repo, self._bot_config, claims.guild_id, claims.user_id):
            return None
        return claims

    def _require_claims(self, request: web.Request) -> SessionClaims | web.Response:
        token = self._extract_token(request)
        claims = self._signer.verify(token)
        if claims is None:
            return _json_err("認証トークンが無効または期限切れです。", title="認証エラー", status=401)
        if not authorize_guild(self._deps.guild_repo, self._bot_config, claims.guild_id, claims.user_id):
            return _json_err("このサーバーでは利用できません。", title="利用不可", status=403)
        return claims

    def _build_app(self) -> web.Application:
        app = web.Application(middlewares=[_cache_control_middleware()])
        for prefix in ("", "/.proxy"):
            app.router.add_get(f"{prefix}/", self._handle_index)
            app.router.add_get(f"{prefix}/index.html", self._handle_index)
            app.router.add_get(f"{prefix}/api/health", self._handle_health)
            app.router.add_get(f"{prefix}/api/config", self._handle_config)
            app.router.add_post(f"{prefix}/api/auth/token", self._handle_auth_token)
            app.router.add_post(f"{prefix}/api/auth/dev", self._handle_auth_dev)
            app.router.add_get(f"{prefix}/api/me", self._handle_me)
            app.router.add_get(f"{prefix}/api/balance", self._handle_balance)
            app.router.add_post(f"{prefix}/api/solo/blackjack/start", self._handle_bj_start)
            app.router.add_post(f"{prefix}/api/solo/blackjack/hit", self._handle_bj_hit)
            app.router.add_post(f"{prefix}/api/solo/blackjack/stand", self._handle_bj_stand)
            app.router.add_post(f"{prefix}/api/solo/blackjack/double", self._handle_bj_double)
            app.router.add_post(f"{prefix}/api/solo/roulette/spin", self._handle_roulette_spin)
            app.router.add_post(f"{prefix}/api/solo/slot/spin", self._handle_slot_spin)
            app.router.add_post(f"{prefix}/api/solo/chinchiro/start", self._handle_ch_start)
            app.router.add_post(f"{prefix}/api/solo/chinchiro/roll", self._handle_ch_roll)
            app.router.add_post(f"{prefix}/api/solo/pachinko/play", self._handle_pachinko_play)
            app.router.add_get(f"{prefix}/api/rooms", self._handle_rooms_list)
            app.router.add_post(f"{prefix}/api/rooms", self._handle_rooms_create)
            app.router.add_get(f"{prefix}/api/rooms/{{room_id}}", self._handle_room_get)
            app.router.add_post(f"{prefix}/api/rooms/{{room_id}}/join", self._handle_room_join)
            app.router.add_post(f"{prefix}/api/rooms/{{room_id}}/leave", self._handle_room_leave)
            app.router.add_post(f"{prefix}/api/rooms/{{room_id}}/start", self._handle_room_start)
            app.router.add_post(f"{prefix}/api/rooms/{{room_id}}/action", self._handle_room_action)
            app.router.add_post(f"{prefix}/api/dev/rooms/{{room_id}}/bot-join", self._handle_dev_bot_join)
            app.router.add_post(f"{prefix}/api/dev/rooms/{{room_id}}/bot-step", self._handle_dev_bot_step)
            app.router.add_get(f"{prefix}/ws", self._handle_ws)
            if ACTIVITY_DIR.exists():
                app.router.add_static(f"{prefix}/static/", ACTIVITY_DIR)
            if (ASSETS_DIR / "visual").exists():
                app.router.add_static(f"{prefix}/assets/visual/", ASSETS_DIR / "visual")
            if (ASSETS_DIR / "fonts").exists():
                app.router.add_static(f"{prefix}/assets/fonts/", ASSETS_DIR / "fonts")
        return app

    async def start(self) -> None:
        if self._runner is not None:
            return
        self._runner = web.AppRunner(self.app)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, self.cfg.host, self.cfg.port)
        await self._site.start()
        _log.info("✓ Activity サーバ起動: http://%s:%s", self.cfg.host, self.cfg.port)

    async def stop(self) -> None:
        await self._dev_bots.close()
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
            self._site = None

    # ------------------------------ 公開ルート ------------------------------ #
    async def _handle_index(self, _request: web.Request) -> web.StreamResponse:
        index_path = ACTIVITY_DIR / "index.html"
        if not index_path.exists():
            return _json_err("Activity UI が配置されていません。", status=404)
        return web.FileResponse(index_path)

    async def _handle_health(self, _request: web.Request) -> web.Response:
        return _json_ok({"status": "up", "version": self._version})

    async def _handle_config(self, request: web.Request) -> web.Response:
        return _json_ok(
            {
                "client_id": self.cfg.client_id,
                "dev_bypass": dev_bypass_allowed(self.cfg, request.remote),
                "version": self._version,
                "min_bet": rtplevel.MIN_BET,
            }
        )

    async def _handle_auth_token(self, request: web.Request) -> web.Response:
        body = await _read_json(request)
        code = str(body.get("code") or "")
        guild_id = _parse_int(body.get("guild_id"))
        channel_id = _parse_int(body.get("channel_id"))
        if guild_id <= 0:
            return _json_err("サーバー内のチャンネルから起動してください。", title="利用不可", status=403)
        identity = await self._oauth.exchange_code(code, redirect_uri=body.get("redirect_uri") or None)
        if identity is None:
            return _json_err("Discord OAuth2 認証に失敗しました。", title="認証エラー", status=401)
        if not authorize_guild(self._deps.guild_repo, self._bot_config, guild_id, identity.user_id):
            return _json_err("このサーバーでは利用できません。", title="利用不可", status=403)
        # guild_id は画面側の自己申告なので、本当にそのサーバーのメンバーかを Discord に確かめる
        if not await self._is_member(guild_id, identity.user_id):
            return _json_err("このサーバーのメンバーだけが利用できます。", title="利用不可", status=403)
        session_token = self._signer.issue(
            user_id=identity.user_id,
            guild_id=guild_id,
            channel_id=channel_id,
            display_name=identity.display_name,
            avatar_url=identity.avatar_url,
        )
        return _json_ok(
            {
                "access_token": identity.access_token,
                "session_token": session_token,
                "user": {
                    "id": str(identity.user_id),
                    "name": identity.display_name,
                    "avatar_url": identity.avatar_url,
                    "guild_id": str(guild_id),
                },
            }
        )

    async def _handle_auth_dev(self, request: web.Request) -> web.Response:
        if not dev_bypass_allowed(self.cfg, request.remote):
            return _json_err("ローカル開発認証は無効です。", title="禁止", status=403)
        body = await _read_json(request)
        user_id = _parse_int(body.get("user_id"), default=1001)
        guild_id = _parse_int(body.get("guild_id"), default=1)
        display_name = str(body.get("display_name") or "地下労働者テスト")[:32]
        if not authorize_guild(self._deps.guild_repo, self._bot_config, guild_id, user_id):
            return _json_err("このサーバーでは利用できません。", title="利用不可", status=403)
        session_token = self._signer.issue(
            user_id=user_id,
            guild_id=guild_id,
            channel_id=_parse_int(body.get("channel_id"), default=1),
            display_name=display_name,
            avatar_url="",
        )
        return _json_ok(
            {
                "session_token": session_token,
                "user": {"id": str(user_id), "name": display_name, "avatar_url": "", "guild_id": str(guild_id)},
            }
        )

    # ------------------------------ 認証済みルート ------------------------------ #
    async def _handle_me(self, request: web.Request) -> web.Response:
        claims = self._require_claims(request)
        if isinstance(claims, web.Response):
            return claims
        gid, uid = claims.guild_id, claims.user_id
        balance = self._deps.casino.balance_of(gid, uid)
        debt = self._deps.teiai.debt_of(gid, uid)
        status = self._deps.teiai.status_of(gid, uid)
        disabled = sorted(self._deps.guild_repo.features_off(gid))
        jackpot_pool = self._deps.casino.jackpot_pool(gid)
        try:
            card = self._economy.balance_card(gid, uid, uid)
            tier = card.display_status if card else status
        except Exception:
            tier = status
        intent = self._bridge.consume_launch_intent(gid, uid)
        return _json_ok(
            {
                "user": {
                    "id": str(uid),
                    "name": claims.display_name,
                    "avatar_url": claims.avatar_url,
                    "guild_id": str(gid),
                    "channel_id": str(claims.channel_id),
                },
                "balance": balance,
                "debt": debt,
                "status": tier,
                "withheld": status != teiai.KATAGI,
                "jackpot_pool": jackpot_pool,
                "disabled_features": disabled,
                "feature_labels": {k: features.label(k) for k in disabled},
                "active_solo": self._solo.active_state(uid),
                "active_rooms": self._rooms.active_rooms_for_user(gid, uid),
                "rooms": self._rooms.list_rooms(gid),
                "launch_intent": intent,
            }
        )

    async def _handle_balance(self, request: web.Request) -> web.Response:
        claims = self._require_claims(request)
        if isinstance(claims, web.Response):
            return claims
        gid, uid = claims.guild_id, claims.user_id
        card = self._economy.balance_card(gid, uid, uid)
        if card is None:
            return _json_err("口座が見つかりません。", status=404)
        quote = self._deps.teiai.trust_withdraw_quote(gid, uid, None)
        debt = self._deps.teiai.debt_of(gid, uid)
        payload = serialize_balance_card(
            card,
            claims.display_name,
            claims.avatar_url,
            trust_exit_fee=int(quote["exit_fee"]),
            debt=debt,
        )
        return _json_ok({"card": payload})

    def _result_response(self, ok: bool, data: dict[str, Any]) -> web.Response:
        if ok:
            return _json_ok(data)
        return _json_err(str(data.get("error") or "失敗しました"), title=str(data.get("title") or "エラー"), status=400)

    # ------------------------------ ソロ 5 ゲーム ------------------------------ #
    async def _handle_bj_start(self, request: web.Request) -> web.Response:
        claims = self._require_claims(request)
        if isinstance(claims, web.Response):
            return claims
        body = await _read_json(request)
        ok, data = await self._solo.bj_start(
            claims.guild_id, claims.user_id, claims.display_name, _parse_int(body.get("bet"))
        )
        return self._result_response(ok, data)

    async def _handle_bj_hit(self, request: web.Request) -> web.Response:
        claims = self._require_claims(request)
        if isinstance(claims, web.Response):
            return claims
        ok, data = await self._solo.bj_hit(claims.guild_id, claims.user_id)
        return self._result_response(ok, data)

    async def _handle_bj_stand(self, request: web.Request) -> web.Response:
        claims = self._require_claims(request)
        if isinstance(claims, web.Response):
            return claims
        ok, data = await self._solo.bj_stand(claims.guild_id, claims.user_id)
        return self._result_response(ok, data)

    async def _handle_bj_double(self, request: web.Request) -> web.Response:
        claims = self._require_claims(request)
        if isinstance(claims, web.Response):
            return claims
        body = await _read_json(request)
        ok, data = await self._solo.bj_double(
            claims.guild_id, claims.user_id, credit_confirmed=bool(body.get("credit_confirmed"))
        )
        return self._result_response(ok, data)

    async def _handle_roulette_spin(self, request: web.Request) -> web.Response:
        claims = self._require_claims(request)
        if isinstance(claims, web.Response):
            return claims
        body = await _read_json(request)
        raw_num = body.get("number")
        num = None if raw_num is None or raw_num == "" else _parse_int(raw_num, default=-1)
        ok, data = await self._solo.roulette_spin(
            claims.guild_id,
            claims.user_id,
            claims.display_name,
            _parse_int(body.get("bet")),
            str(body.get("kind") or ""),
            num,
        )
        return self._result_response(ok, data)

    async def _handle_slot_spin(self, request: web.Request) -> web.Response:
        claims = self._require_claims(request)
        if isinstance(claims, web.Response):
            return claims
        body = await _read_json(request)
        ok, data = await self._solo.slot_spin(
            claims.guild_id, claims.user_id, claims.display_name, _parse_int(body.get("bet"))
        )
        return self._result_response(ok, data)

    async def _handle_ch_start(self, request: web.Request) -> web.Response:
        claims = self._require_claims(request)
        if isinstance(claims, web.Response):
            return claims
        body = await _read_json(request)
        ok, data = await self._solo.ch_start(
            claims.guild_id, claims.user_id, claims.display_name, _parse_int(body.get("bet"))
        )
        return self._result_response(ok, data)

    async def _handle_ch_roll(self, request: web.Request) -> web.Response:
        claims = self._require_claims(request)
        if isinstance(claims, web.Response):
            return claims
        ok, data = await self._solo.ch_roll(claims.guild_id, claims.user_id)
        return self._result_response(ok, data)

    async def _handle_pachinko_play(self, request: web.Request) -> web.Response:
        claims = self._require_claims(request)
        if isinstance(claims, web.Response):
            return claims
        body = await _read_json(request)
        ok, data = await self._solo.pachinko_play(
            claims.guild_id,
            claims.user_id,
            claims.display_name,
            _parse_int(body.get("bet")),
            _parse_int(body.get("sets"), default=1),
        )
        return self._result_response(ok, data)

    # ------------------------------ マルチ卓 5 種 ------------------------------ #
    async def _handle_rooms_list(self, request: web.Request) -> web.Response:
        claims = self._require_claims(request)
        if isinstance(claims, web.Response):
            return claims
        game = request.query.get("game") or None
        return _json_ok({"rooms": self._rooms.list_rooms(claims.guild_id, game=game)})

    async def _handle_rooms_create(self, request: web.Request) -> web.Response:
        claims = self._require_claims(request)
        if isinstance(claims, web.Response):
            return claims
        body = await _read_json(request)
        ok, data = await self._rooms.create_room(
            claims.guild_id,
            claims.user_id,
            claims.display_name,
            str(body.get("game") or ""),
            body,
        )
        if not ok:
            return self._result_response(False, data)
        return _json_ok({"room": data}, status=201)

    async def _handle_room_get(self, request: web.Request) -> web.Response:
        claims = self._require_claims(request)
        if isinstance(claims, web.Response):
            return claims
        room = self._rooms.get_room_state(claims.guild_id, request.match_info["room_id"], claims.user_id)
        if room is None:
            return _json_err("卓が見つかりません。", status=404)
        return _json_ok({"room": room})

    async def _handle_room_join(self, request: web.Request) -> web.Response:
        claims = self._require_claims(request)
        if isinstance(claims, web.Response):
            return claims
        ok, data = await self._rooms.join_room(
            claims.guild_id, request.match_info["room_id"], claims.user_id, claims.display_name
        )
        return _json_ok({"room": data}) if ok else self._result_response(False, data)

    async def _handle_room_leave(self, request: web.Request) -> web.Response:
        claims = self._require_claims(request)
        if isinstance(claims, web.Response):
            return claims
        ok, data = await self._rooms.leave_room(claims.guild_id, request.match_info["room_id"], claims.user_id)
        return _json_ok({"room": data}) if ok else self._result_response(False, data)

    async def _handle_room_start(self, request: web.Request) -> web.Response:
        claims = self._require_claims(request)
        if isinstance(claims, web.Response):
            return claims
        ok, data = await self._rooms.start_room(claims.guild_id, request.match_info["room_id"], claims.user_id)
        return _json_ok({"room": data}) if ok else self._result_response(False, data)

    async def _handle_room_action(self, request: web.Request) -> web.Response:
        claims = self._require_claims(request)
        if isinstance(claims, web.Response):
            return claims
        body = await _read_json(request)
        ok, data = await self._rooms.room_action(claims.guild_id, request.match_info["room_id"], claims.user_id, body)
        return _json_ok({"room": data}) if ok else self._result_response(False, data)

    async def _handle_dev_bot_join(self, request: web.Request) -> web.Response:
        if not dev_bypass_allowed(self.cfg, request.remote):
            return _json_err("ローカル開発機能は無効です。", title="禁止", status=403)
        claims = self._require_claims(request)
        if isinstance(claims, web.Response):
            return claims
        ok, data = await self._dev_bots.join_next_bot(claims.guild_id, request.match_info["room_id"], claims.user_id)
        return _json_ok({"room": data}) if ok else self._result_response(False, data)

    async def _handle_dev_bot_step(self, request: web.Request) -> web.Response:
        if not dev_bypass_allowed(self.cfg, request.remote):
            return _json_err("ローカル開発機能は無効です。", title="禁止", status=403)
        claims = self._require_claims(request)
        if isinstance(claims, web.Response):
            return claims
        ok, data = await self._dev_bots.step_once(claims.guild_id, request.match_info["room_id"], claims.user_id)
        return _json_ok({"room": data}) if ok else self._result_response(False, data)

    # ------------------------------ WebSocket ------------------------------ #
    async def _handle_ws(self, request: web.Request) -> web.StreamResponse:
        ws = web.WebSocketResponse(heartbeat=25.0)
        await ws.prepare(request)
        claims = await self._ws_authenticate(ws)
        if claims is None:
            await ws.close(code=WS_CLOSE_UNAUTHORIZED, message=b"unauthorized")
            return ws
        client = WsClient(ws=ws, user_id=claims.user_id, guild_id=claims.guild_id)
        self._rooms.register_client(client)
        try:
            await ws.send_str(
                json.dumps({"type": "rooms_list", "rooms": self._rooms.list_rooms(claims.guild_id)}, ensure_ascii=False)
            )
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                await self._handle_ws_message(client, msg.data)
        finally:
            self._rooms.unregister_client(client)
        return ws

    async def _ws_authenticate(self, ws: web.WebSocketResponse) -> SessionClaims | None:
        """最初のメッセージ {"type": "auth", "token": ...} で認証する。

        URL に付けると、アクセスログやリバースプロキシのログにトークンが残るため、本文で受け取る。
        """
        try:
            msg = await asyncio.wait_for(ws.receive(), timeout=WS_AUTH_TIMEOUT_SECONDS)
            data = json.loads(msg.data) if msg.type == WSMsgType.TEXT else None
        except (TimeoutError, ValueError):
            return None
        if not isinstance(data, dict) or data.get("type") != "auth":
            return None
        return self._authenticate(str(data.get("token") or ""))

    async def _handle_ws_message(self, client: WsClient, raw: str) -> None:
        try:
            data = json.loads(raw)
        except Exception:
            return
        if not isinstance(data, dict):
            return
        kind = data.get("type")
        if kind == "ping":
            await client.ws.send_str('{"type":"pong"}')
            return
        if kind == "subscribe_room":
            room_id = str(data.get("room_id") or "")
            client.room_id = room_id or None
            if room_id:
                room = self._rooms.get_room_state(client.guild_id, room_id, client.user_id)
                if room is not None:
                    await client.ws.send_str(json.dumps({"type": "room_state", "room": room}, ensure_ascii=False))
            return
        if kind == "unsubscribe_room":
            client.room_id = None
