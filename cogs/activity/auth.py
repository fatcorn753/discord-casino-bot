"""Discord Activity 向け認証・設定・署名トークン検証モジュール。"""

import base64
import hashlib
import hmac
import json
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import aiohttp

from domain import approval
from domain.ports.clock import IClock
from domain.ports.repos import IGuildRepo

TOKEN_TTL_SECONDS = 12 * 3600
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
LOOPBACK_PEERS = frozenset({"127.0.0.1", "::1", "::ffff:127.0.0.1"})


@dataclass(frozen=True)
class ActivityConfig:
    """config.json の activity 設定セクション。"""

    enabled: bool = False
    replace_commands: bool = False
    client_id: str = ""
    client_secret: str = ""
    host: str = "127.0.0.1"
    port: int = 8765
    public_url: str = ""
    dev_bypass: bool = False
    session_secret: str = ""


def parse_activity_config(config: Mapping[str, Any]) -> ActivityConfig:
    """設定辞書から ActivityConfig を組み立てる。session_secret 未指定時はプロセスごとにランダム生成する。"""
    raw = config.get("activity") or {}
    if not isinstance(raw, Mapping):
        return ActivityConfig(session_secret=secrets.token_hex(32))
    port_raw = raw.get("port", 8765)
    port = int(port_raw) if isinstance(port_raw, (int, str)) and str(port_raw).isdigit() else 8765
    secret = str(raw.get("session_secret") or "").strip() or secrets.token_hex(32)
    return ActivityConfig(
        enabled=bool(raw.get("enabled", False)),
        replace_commands=bool(raw.get("replace_commands", False)),
        client_id=str(raw.get("client_id") or "").strip(),
        client_secret=str(raw.get("client_secret") or "").strip(),
        host=str(raw.get("host") or "127.0.0.1").strip(),
        port=port,
        public_url=str(raw.get("public_url") or "").strip(),
        dev_bypass=bool(raw.get("dev_bypass", False)),
        session_secret=secret,
    )


def dev_bypass_allowed(cfg: ActivityConfig, peer_ip: str | None) -> bool:
    """ローカル開発バイパスが許可されるのは、明示有効かつ loopback バインド・loopback 接続元のみ。"""
    if not cfg.dev_bypass or cfg.host not in LOOPBACK_HOSTS:
        return False
    return bool(peer_ip and peer_ip in LOOPBACK_PEERS)


@dataclass(frozen=True)
class SessionClaims:
    """検証済み Activity セッショントークンのクレーム。"""

    user_id: int
    guild_id: int
    channel_id: int
    display_name: str
    avatar_url: str
    exp: float


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode((text + padding).encode("ascii"))


class TokenSigner:
    """HMAC-SHA256 コンパクト署名トークン（IClock 基準で有効期限検証）。"""

    def __init__(self, secret: str, clock: IClock, ttl_seconds: float = TOKEN_TTL_SECONDS) -> None:
        self._key = secret.encode("utf-8")
        self._clock = clock
        self._ttl = ttl_seconds

    def issue(
        self,
        *,
        user_id: int,
        guild_id: int,
        channel_id: int,
        display_name: str,
        avatar_url: str = "",
    ) -> str:
        payload = {
            "uid": int(user_id),
            "gid": int(guild_id),
            "cid": int(channel_id),
            "name": str(display_name)[:64],
            "av": str(avatar_url)[:512],
            "exp": self._clock.now_ts() + self._ttl,
        }
        raw = _b64encode(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
        sig = _b64encode(hmac.new(self._key, raw.encode("ascii"), hashlib.sha256).digest())
        return f"{raw}.{sig}"

    def verify(self, token: str | None) -> SessionClaims | None:
        if not token or "." not in token:
            return None
        parts = token.split(".", 1)
        if len(parts) != 2:
            return None
        raw, sig = parts
        expected = _b64encode(hmac.new(self._key, raw.encode("ascii"), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expected):
            return None
        try:
            data = json.loads(_b64decode(raw).decode("utf-8"))
            exp = float(data["exp"])
            if exp <= self._clock.now_ts():
                return None
            return SessionClaims(
                user_id=int(data["uid"]),
                guild_id=int(data["gid"]),
                channel_id=int(data["cid"]),
                display_name=str(data.get("name") or ""),
                avatar_url=str(data.get("av") or ""),
                exp=exp,
            )
        except Exception:
            return None


@dataclass(frozen=True)
class DiscordAuthIdentity:
    """Discord OAuth2 交換で取得したユーザー情報とアクセストークン。"""

    access_token: str
    user_id: int
    display_name: str
    avatar_url: str


def _discord_avatar_url(user_json: Mapping[str, Any]) -> str:
    uid = str(user_json.get("id") or "")
    avatar_hash = str(user_json.get("avatar") or "")
    if not uid or not avatar_hash:
        return ""
    ext = "gif" if avatar_hash.startswith("a_") else "png"
    return f"https://cdn.discordapp.com/avatars/{uid}/{avatar_hash}.{ext}?size=128"


class DiscordOAuthClient:
    """Discord OAuth2 認可コードをアクセストークンと @me プロフィールへ交換する。"""

    TOKEN_URL = "https://discord.com/api/oauth2/token"
    ME_URL = "https://discord.com/api/users/@me"

    def __init__(self, client_id: str, client_secret: str) -> None:
        self._client_id = client_id
        self._client_secret = client_secret

    async def exchange_code(
        self,
        code: str,
        *,
        redirect_uri: str | None = None,
        session: aiohttp.ClientSession | None = None,
    ) -> DiscordAuthIdentity | None:
        if not self._client_id or not self._client_secret or not code:
            return None
        owns_session = session is None
        http = session or aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))
        try:
            form = {
                "client_id": self._client_id,
                "client_secret": self._client_secret,
                "grant_type": "authorization_code",
                "code": code,
            }
            if redirect_uri:
                form["redirect_uri"] = redirect_uri
            async with http.post(self.TOKEN_URL, data=form) as resp:
                if resp.status != 200:
                    return None
                token_data = await resp.json()
            access_token = str(token_data.get("access_token") or "")
            if not access_token:
                return None
            headers = {"Authorization": f"Bearer {access_token}"}
            async with http.get(self.ME_URL, headers=headers) as me_resp:
                if me_resp.status != 200:
                    return None
                me = await me_resp.json()
            uid = int(me["id"])
            name = str(me.get("global_name") or me.get("username") or f"User {uid}")
            return DiscordAuthIdentity(
                access_token=access_token,
                user_id=uid,
                display_name=name,
                avatar_url=_discord_avatar_url(me),
            )
        except Exception:
            return None
        finally:
            if owns_session:
                await http.close()


def authorize_guild(guild_repo: IGuildRepo, config: Mapping[str, Any], guild_id: int, user_id: int) -> bool:
    """guild_id が Bot 利用許可済み（または owner）か検証する。"""
    if guild_id <= 0:
        return False
    return approval.is_allowed(guild_repo, dict(config), guild_id, user_id)
