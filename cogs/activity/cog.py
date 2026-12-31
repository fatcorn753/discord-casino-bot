"""Discord Activity Cog（IActivityBridge 登録・LAUNCH_ACTIVITY 応答・HTTP/WS サーバのライフサイクル管理）。"""

import logging
from typing import TYPE_CHECKING, Any

import discord
from discord.ext import commands

from cogs.activity.auth import parse_activity_config
from cogs.activity.rooms import RoomHub
from cogs.activity.server import ActivityServer
from cogs.activity.solo_manager import SoloGameManager
from cogs.casino.common import CasinoDeps
from cogs.shared import ui
from cogs.shared.bridges import IActivityBridge
from domain.ports.repos import IGuildRepo
from services.casino import CasinoService
from services.economy import EconomyService
from services.teiai import TeiaiService

if TYPE_CHECKING:
    from cogs.shared.bot import CasinoBot

_log = logging.getLogger(__name__)
INTENT_TTL_SECONDS = 30.0


class ActivityCog(commands.Cog, IActivityBridge):
    """帝愛・地下カジノ Discord Activity を統合管理する Cog。"""

    def __init__(
        self,
        bot: "CasinoBot",
        config: dict[str, Any],
        casino_svc: CasinoService,
        economy_svc: EconomyService,
        teiai_svc: TeiaiService,
        guild_repo: IGuildRepo,
    ) -> None:
        self.bot = bot
        self._config = config
        self._cfg = parse_activity_config(config)
        self._deps = CasinoDeps(
            casino=casino_svc,
            teiai=teiai_svc,
            guild_repo=guild_repo,
            config=config,
        )
        self._clock = casino_svc.clock
        self._intents: dict[tuple[int, int], tuple[float, dict[str, Any]]] = {}
        self.solo = SoloGameManager(self._deps)
        self.rooms = RoomHub(self._deps)
        self.server = ActivityServer(
            cfg=self._cfg,
            bot_config=config,
            deps=self._deps,
            economy_svc=economy_svc,
            solo=self.solo,
            rooms=self.rooms,
            bridge=self,
            is_member=self._is_member,
            version=str(getattr(bot, "version", "dev")),
        )

    async def cog_load(self) -> None:
        self.bot.bridges.register(IActivityBridge, self)
        if self._cfg.enabled:
            await self.server.start()

    async def cog_unload(self) -> None:
        self.bot.bridges.unregister(IActivityBridge, self)
        await self.server.stop()
        self.solo.close()
        await self.rooms.close()

    def is_enabled(self) -> bool:
        return self._cfg.enabled

    def takes_over_commands(self) -> bool:
        return self._cfg.enabled and self._cfg.replace_commands

    async def _is_member(self, guild_id: int, user_id: int) -> bool:
        """そのサーバーのメンバーか。Discord に確かめられないときは、通さない。"""
        guild = self.bot.get_guild(guild_id)
        if guild is None:
            return False
        try:
            await guild.fetch_member(user_id)
        except discord.NotFound:
            return False
        except discord.HTTPException as e:
            _log.warning("Activity: メンバーの確認に失敗しました（guild=%s）: %r", guild_id, e)
            return False
        return True

    def register_launch_intent(
        self,
        guild_id: int,
        user_id: int,
        *,
        game: str | None = None,
        bet: int | None = None,
        room_id: str | None = None,
    ) -> None:
        now = self._clock.now_ts()
        self._prune_intents(now)
        payload: dict[str, Any] = {"game": game or "lobby"}
        if bet is not None:
            payload["bet"] = int(bet)
        if room_id is not None:
            payload["room_id"] = room_id
        self._intents[(guild_id, user_id)] = (now + INTENT_TTL_SECONDS, payload)

    def consume_launch_intent(self, guild_id: int, user_id: int) -> dict[str, Any] | None:
        now = self._clock.now_ts()
        self._prune_intents(now)
        entry = self._intents.pop((guild_id, user_id), None)
        if entry is None or entry[0] < now:
            return None
        return entry[1]

    def _prune_intents(self, now: float) -> None:
        expired = [key for key, (exp, _val) in self._intents.items() if exp < now]
        for key in expired:
            self._intents.pop(key, None)

    async def launch(
        self,
        interaction: discord.Interaction,
        *,
        game: str | None = None,
        bet: int | None = None,
        room_id: str | None = None,
    ) -> None:
        if not self._cfg.enabled:
            await ui.reply_error(
                interaction,
                "この環境では Activity が有効化されていません（`config.json` の `activity.enabled` を確認してください）。",
                title="Activity は無効です",
            )
            return
        self.register_launch_intent(
            ui.guild_id_of(interaction),
            interaction.user.id,
            game=game,
            bet=bet,
            room_id=room_id,
        )
        try:
            await interaction.response.launch_activity()
        except discord.HTTPException:
            await ui.reply_error(
                interaction,
                "Activity を起動できませんでした。Developer Portal の Activities 設定とチャンネル種別を確認してください。",
                title="起動できませんでした",
            )


async def sync_global_preserving_entry_points(bot_obj: Any) -> None:
    """PRIMARY_ENTRY_POINT (type=4) コマンドを消さずにグローバルコマンドを同期する。"""
    app_id = bot_obj.application_id
    if app_id is None:
        await bot_obj.tree.sync()
        return
    existing = await bot_obj.http.get_global_commands(app_id)
    entry_points = [dict(cmd) for cmd in existing if cmd.get("type") == 4]
    if not entry_points:
        await bot_obj.tree.sync()
        return
    payload = [cmd.to_dict(bot_obj.tree) for cmd in bot_obj.tree._get_all_commands(guild=None)]
    payload.extend(entry_points)
    await bot_obj.http.bulk_upsert_global_commands(app_id, payload=payload)


async def setup(bot: "CasinoBot") -> None:
    await bot.add_cog(
        ActivityCog(
            bot,
            bot.config,
            bot.services.casino,
            bot.services.economy,
            bot.services.teiai,
            bot.repos.guild,
        )
    )
