"""/会社 — 自分だけの会社（帝愛の子会社）を作り、事業所で製品を作って帝愛に売る。

数字と決まりは domain/company.py（catalogs/company.yaml）、処理は services/company.py（保存は infra/db/company.py）、画面の部品は cogs/company/*.py。
"""

import logging
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from cogs.company.broadcast import CompanyBroadcaster
from cogs.company.embeds import bond_list_embed, company_list_embed, kind_label
from cogs.company.pick import company_choices, parse_owner_id
from cogs.company.views import CompanyListView, CompanyPanel, lend_to
from cogs.market.fund_views import FundOwnerPanel
from cogs.shared import ui
from cogs.shared.announce import announce_channel
from cogs.shared.messages import format_failure
from cogs.shared.tasks import run_for_allowed_guilds
from domain import company as company_mod
from domain import fund as fund_mod
from domain.errors import Failure
from domain.ports.repos import IGuildRepo
from services.company import CompanyService
from services.fund import FundService

if TYPE_CHECKING:
    from cogs.shared.bot import CasinoBot

_log = logging.getLogger(__name__)
NONE = discord.AllowedMentions.none()


_KIND_CHOICES = [
    *[app_commands.Choice(name=kind.name, value=key) for key, kind in company_mod.KINDS.items()],
    app_commands.Choice(name=fund_mod.FUND_KIND_NAME, value=fund_mod.FUND_KIND),
]


class CompanyCog(commands.Cog):
    def __init__(
        self,
        bot: commands.Bot,
        config: dict[str, Any],
        company: CompanyService,
        guild_repo: IGuildRepo,
        fund_svc: FundService | None = None,
    ) -> None:
        self.bot = bot
        self._config = config
        self._company = company
        self._fund = fund_svc
        self._guild_repo = guild_repo
        self._busy: set[int] = set()
        self._broadcaster = CompanyBroadcaster(company, guild_repo)

    async def cog_load(self) -> None:
        self.tick.start()

    async def cog_unload(self) -> None:
        self.tick.cancel()

    group = app_commands.Group(name="会社", description="🏢 会社（帝愛の子会社を作って、製品を売る）", guild_only=True)

    @group.command(name="設立", description="会社を設立する（設立費＋建設費、ファンドは登記費＋初期自己出資）")
    @app_commands.rename(name="社名", kind="事業")
    @app_commands.describe(name=f"社名（{company_mod.NAME_MAX}文字まで）", kind="事業の種類")
    @app_commands.choices(kind=_KIND_CHOICES)
    async def found(self, interaction: discord.Interaction, name: str, kind: app_commands.Choice[str]) -> None:
        gid = ui.guild_id_of(interaction)
        ok, result = self._company.found(gid, interaction.user.id, name, kind.value)
        if not ok:
            await ui.reply_error(interaction, format_failure(result), title="設立できません")
            return
        assert not isinstance(result, Failure)
        extra = (
            "\n`/会社 状況` で配分リバランスや報酬設定、`/証券 ファンド` で専用チャートを確認できます。"
            if result["kind"] == fund_mod.FUND_KIND
            else ""
        )
        await interaction.response.send_message(
            embed=ui.ok_embed(
                "🏢 会社を設立しました",
                f"{interaction.user.mention} が、帝愛の子会社 **{result['name']}**（{kind_label(result['kind'])}）を設立しました。{extra}",
            ),
            allowed_mentions=NONE,
        )

    @group.command(name="事業変更", description="既存事業所を解体清算（建設費50%返金）して別事業・ファンドへ転換する")
    @app_commands.rename(kind="新しい事業")
    @app_commands.describe(kind="変更後の事業の種類")
    @app_commands.choices(kind=_KIND_CHOICES)
    async def change_kind(self, interaction: discord.Interaction, kind: app_commands.Choice[str]) -> None:
        gid = ui.guild_id_of(interaction)
        ok, result = self._company.change_kind(gid, interaction.user.id, kind.value)
        if not ok:
            await ui.reply_error(interaction, format_failure(result), title="事業変更できません")
            return
        extra = (
            "\n`/会社 状況` でファンドのリバランス・報酬設定ができます。"
            if kind.value == fund_mod.FUND_KIND
            else "\n既存事業所の建設費50%が会社資金へ清算されました。"
        )
        await interaction.response.send_message(
            embed=ui.ok_embed("🔄 事業を変更しました", f"事業を **{kind_label(kind.value)}** へ変更しました。{extra}"),
            ephemeral=True,
        )

    @group.command(name="状況", description="自分の会社を見る・出荷・増築・ファンド運用をする")
    async def status(self, interaction: discord.Interaction) -> None:
        gid = ui.guild_id_of(interaction)
        c = self._company.get(gid, interaction.user.id)
        if c is not None and c["kind"] == fund_mod.FUND_KIND and self._fund is not None:
            tz = float(self._config.get("utc_offset_hours", 9.0))
            panel = FundOwnerPanel(self._fund, interaction.user.id, interaction.guild, tz_hours=tz)
            rendered = panel.render()
            if rendered is not None:
                embed, chart = rendered
                await interaction.response.send_message(embed=embed, file=chart, view=panel, ephemeral=True)
                return
        panel = CompanyPanel(self._company, interaction.user.id, gid, self._broadcaster)
        await interaction.response.send_message(embed=panel.embed(), view=panel, ephemeral=True)

    @group.command(name="一覧", description="このサーバーの会社を見て、募集中の会社債に融資する")
    async def company_list(self, interaction: discord.Interaction) -> None:
        rows = self._company.company_list(ui.guild_id_of(interaction))
        if not rows:
            await interaction.response.send_message(embed=company_list_embed([], 0, 1), ephemeral=True)
            return
        view = CompanyListView(self._company, interaction.user.id, interaction.guild, rows)
        await interaction.response.send_message(embed=view.embed(), view=view, ephemeral=True, allowed_mentions=NONE)

    async def _company_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        if interaction.guild_id is None:
            return []
        rows = self._company.company_list(interaction.guild_id)
        return company_choices(rows, interaction.guild, current)

    async def _resolve_owner(self, interaction: discord.Interaction, raw: str) -> int | None:
        """autocomplete の値を社長の ID にする。数字でない・会社が無いときは、エラーを返して None。"""
        owner_id = parse_owner_id(raw)
        if owner_id is None or self._company.get(ui.guild_id_of(interaction), owner_id) is None:
            await ui.reply_error(
                interaction,
                "会社を、候補から選んでください（`/会社 一覧` でも探せます）。",
                title="会社が見つかりません",
            )
            return None
        return owner_id

    # ------------------------------ 業績連動型の会社債（#273） ------------------------------ #
    @group.command(name="募集", description="自分の会社で業績連動型の会社債を募集する（帝愛銀行から完全隔離）")
    @app_commands.rename(
        target="目標額", term_days="期間_日", base_pct="基礎利率_パーセント", bonus_pct="業績ボーナス率_パーセント"
    )
    @app_commands.describe(
        target=f"募集する総額（{company_mod.BOND_MIN_AMOUNT:,}ペリカ以上、借入上限＝建設費累計の{company_mod.BOND_CAP_RATIO:g}倍）",
        term_days=f"満期までの日数（{company_mod.BOND_MIN_TERM_DAYS}〜{company_mod.BOND_MAX_TERM_DAYS}日）",
        base_pct=f"満期合計の基礎利率（0〜{company_mod.BOND_BASE_RATE_MAX * 100:g}%）",
        bonus_pct=f"期間中の出荷売上に対する業績ボーナス率（0〜{company_mod.BOND_BONUS_RATE_MAX * 100:g}%、上限元本+{company_mod.BOND_BONUS_CAP_RATIO:.0%}）",
    )
    async def bond_offer(
        self,
        interaction: discord.Interaction,
        target: int,
        term_days: app_commands.Range[int, 1, 30],
        base_pct: app_commands.Range[float, 0.0, 100.0] = 1.5,
        bonus_pct: app_commands.Range[float, 0.0, 100.0] = 10.0,
    ) -> None:
        gid = ui.guild_id_of(interaction)
        ok, result = self._company.bond_offer(
            gid, interaction.user.id, target, term_days, base_pct / 100, bonus_pct / 100
        )
        if not ok:
            await ui.reply_error(interaction, format_failure(result), title="募集できません")
            return
        assert not isinstance(result, Failure)
        await interaction.response.send_message(
            embed=ui.ok_embed(
                "📜 会社債の募集を開始しました",
                f"{interaction.user.mention} の **{result['company_name']}** が会社債を募集しています。\n"
                f"目標額: **{ui.pelica(result['target'])}**　期間: **{result['term_days']}日**\n"
                f"基礎利率: **{result['base_rate']:.1%}**　業績ボーナス率: **{result['bonus_rate']:.0%}**（上限元本+{company_mod.BOND_BONUS_CAP_RATIO:.0%}）\n"
                f"募集締切: <t:{int(result['expires_at'])}:R>　`/会社 融資` で引き受けられます。",
            ),
            allowed_mentions=NONE,
        )

    @group.command(name="募集停止", description="募集中の会社債枠を締め切る")
    async def bond_close(self, interaction: discord.Interaction) -> None:
        gid = ui.guild_id_of(interaction)
        ok, result = self._company.bond_close_offer(gid, interaction.user.id)
        if not ok:
            await ui.reply_error(interaction, format_failure(result), title="締め切れません")
            return
        await ui.reply_ok(interaction, "募集中の会社債枠を締め切りました。", title="募集を締め切りました")

    @group.command(name="融資", description="募集中の会社債を引き受ける（個人残高から会社資金へ融資）")
    @app_commands.rename(company="会社", amount="金額")
    @app_commands.describe(
        company="融資する会社（募集中の会社が先に出ます）",
        amount=f"引き受ける額（{company_mod.BOND_MIN_AMOUNT:,}ペリカから）",
    )
    @app_commands.autocomplete(company=_company_autocomplete)
    async def bond_buy(self, interaction: discord.Interaction, company: str, amount: int) -> None:
        owner_id = await self._resolve_owner(interaction, company)
        if owner_id is not None:
            await lend_to(self._company, interaction, owner_id, amount)

    @group.command(name="社債一覧", description="募集中の会社債と、自分が保有している会社債を見る")
    async def bond_list(self, interaction: discord.Interaction) -> None:
        gid = ui.guild_id_of(interaction)
        offers = self._company.bond_offers_open(gid)
        holdings = self._company.bond_holdings(gid, interaction.user.id)
        await interaction.response.send_message(
            embed=bond_list_embed(offers, holdings), ephemeral=True, allowed_mentions=NONE
        )

    # ------------------------------ 定時の精算（維持費・倒産・決算速報） ------------------------------ #
    @tasks.loop(minutes=10)
    async def tick(self) -> None:
        try:
            await self.run_once()
        except Exception as exc:
            _log.exception("会社の精算に失敗: %r", exc)

    @tick.before_loop
    async def _before(self) -> None:
        await self.bot.wait_until_ready()

    async def run_once(self) -> None:
        async def _handle(guild: discord.Guild) -> None:
            for gone in self._company.settle_all(guild.id):
                channel = announce_channel(guild, self._guild_repo)
                if channel is None:
                    continue
                try:
                    await ui.send_channel(
                        channel,
                        embed=ui.embed(
                            "🏚️ 倒産",
                            f"<@{gone['user_id']}> の **{gone['name']}** は、維持費を払えない日が続いたため倒産しました。",
                            ui.ERROR,
                        ),
                        allowed_mentions=NONE,
                    )
                except discord.HTTPException as exc:
                    _log.warning("倒産の告知に失敗: guild=%s: %r", guild.id, exc)
            await self._broadcaster.post_closings(guild)
            if self._fund is not None:
                self._fund.tick_guild(guild.id)

        await run_for_allowed_guilds(
            self.bot,
            self._guild_repo,
            self._config,
            _handle,
            error_label="会社を精算できません",
            busy=self._busy,
            logger=_log,
        )


async def setup(bot: "CasinoBot") -> None:
    await bot.add_cog(CompanyCog(bot, bot.config, bot.services.company, bot.repos.guild, bot.services.fund))
