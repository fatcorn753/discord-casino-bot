"""からくり（自動運営）の定期処理。週を締めて日誌を出し、気になる動きを持ち主へ知らせる。

月曜に、呼び込み・お題・店番のその週の計画を決めて知らせる（イベントを開くのは cogs/event）。
週に 1 度、調速機が利息・生活費・還元率の案を出す。本番にしたサーバーでは、告知チャンネルで予告してから動かす。
`/運営 機能` で「からくり」を止めると、何もしなくなり、動かしていた分もふだんの設定に戻る。
"""

import logging
from typing import TYPE_CHECKING, Any

import discord
from discord.ext import commands, tasks

from cogs.karakuri.embeds import alerts_embed, owner_embed, public_embed
from cogs.karakuri.governor_embeds import decision_embed, notice_embed
from cogs.karakuri.promo_embeds import week_embed
from cogs.shared import logthrottle, ui
from cogs.shared.announce import announce_channel
from cogs.shared.tasks import run_for_allowed_guilds
from domain import approval, governor, karakuri, weekly
from domain.ports.repos import IGuildRepo
from services.governor import GovernorService
from services.karakuri import KarakuriService, WeekReport
from services.promo import PromoService

if TYPE_CHECKING:
    from cogs.shared.bot import CasinoBot

_log = logging.getLogger(__name__)
HISTORY_WEEKS = 6


class KarakuriCog(commands.Cog):
    def __init__(
        self,
        bot: commands.Bot,
        config: dict[str, Any],
        karakuri_svc: KarakuriService,
        governor_svc: GovernorService,
        promo_svc: PromoService,
        guild_repo: IGuildRepo,
    ) -> None:
        self.bot = bot
        self._config = config
        self._karakuri = karakuri_svc
        self._governor = governor_svc
        self._promo = promo_svc
        self._guild_repo = guild_repo

    async def cog_load(self) -> None:
        self.tick.start()

    async def cog_unload(self) -> None:
        self.tick.cancel()

    @tasks.loop(minutes=karakuri.CHECK_MINUTES)
    async def tick(self) -> None:
        await self.run_once()

    @tick.before_loop
    async def _before(self) -> None:
        await self.bot.wait_until_ready()

    async def run_once(self) -> None:
        await run_for_allowed_guilds(
            self.bot, self._guild_repo, self._config, self._handle, error_label="からくりの定期処理に失敗"
        )

    async def _handle(self, guild: discord.Guild) -> None:
        if karakuri.FEATURE in self._guild_repo.features_off(guild.id):
            return
        first, reports = self._karakuri.close_weeks(guild.id)
        for report in reports:
            if report.record.net == 0 and report.record.plays == 0:
                continue  # 誰も使っていない週は、記録だけ残す
            await self._diary(guild, report)
        # みんな向けは最新の週だけ。初めて動いたときは週の途中なので、次の月曜から出す
        if reports and not first and reports[-1].record.plays >= karakuri.PUBLIC_MIN_PLAYS:
            await self._publish(guild, public_embed(reports[-1]), silent=True)
        alerts = self._karakuri.new_alerts(guild.id)
        if alerts and await self._send_to_owners(alerts_embed(guild.name, alerts)):
            self._karakuri.mark_alerted(guild.id, alerts)
        await self._govern(guild)
        plan = self._promo.plan_week(guild.id)
        if plan is not None and not plan.empty:
            await self._publish(guild, week_embed(plan, self._promo.clock.offset_hours()), silent=True)

    async def _diary(self, guild: discord.Guild, report: WeekReport) -> None:
        history = self._karakuri.history(guild.id, HISTORY_WEEKS)
        title = f"からくりの日誌 {weekly.week_label(report.record.week)}"
        await self._send_to_owners(owner_embed(guild.name, report, title, history))

    async def _govern(self, guild: discord.Guild) -> None:
        """次の月曜からの調整を決める。みんなへ予告できたときだけ、本当に動かす。"""
        plan = self._governor.plan(guild.id)
        if plan is None:
            return
        announced = plan.live and plan.changed and await self._publish(guild, notice_embed(plan), silent=False)
        decision = self._governor.commit(guild.id, plan, announced)
        if decision.reason != governor.FEW_WEEKS:  # 使われていないサーバーのことは、毎週知らせない
            await self._send_to_owners(decision_embed(guild.name, plan, decision))

    async def _publish(self, guild: discord.Guild, embed: discord.Embed, *, silent: bool) -> bool:
        """告知チャンネルへ出す。出せたか。"""
        channel = announce_channel(guild, self._guild_repo)
        if channel is None:
            return False
        try:
            await ui.send_channel(channel, embed=embed, allowed_mentions=discord.AllowedMentions.none(), silent=silent)
        except discord.HTTPException as exc:
            logthrottle.warn(("karakuri", guild.id), f"からくりの投稿ができません: guild={guild.id}: {exc!r}")
            return False
        return True

    async def _send_to_owners(self, embed: discord.Embed) -> bool:
        """持ち主の誰か 1 人にでも届いたか。"""
        delivered = False
        for owner_id in approval.owner_ids(self._config):
            try:
                user = self.bot.get_user(owner_id) or await self.bot.fetch_user(owner_id)
                await user.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
                delivered = True
            except discord.HTTPException as exc:
                logthrottle.warn(("karakuri_dm", owner_id), f"からくりの知らせを持ち主へ送れません: {exc!r}")
        return delivered


async def setup(bot: "CasinoBot") -> None:
    svc = bot.services
    await bot.add_cog(KarakuriCog(bot, bot.config, svc.karakuri, svc.governor, svc.promo, bot.repos.guild))
