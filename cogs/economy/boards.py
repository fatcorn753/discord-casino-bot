"""ランキング表示ビュー（RankingView）と自動更新ランキング掲示板の管理。"""

import datetime
import logging

import discord

from cogs.economy.financials import FinancialStatementsView, bs_embed
from cogs.labor import embeds as labor_embeds
from cogs.shared import logthrottle, ranking, ui
from domain.ports.contracts import LeaderboardRow
from domain.ports.repos import IGuildRepo
from services.financials import FinancialsService
from services.labor import LaborService
from services.ranking import RankingService


class RankingView(ui.OwnerView):
    """ランキングの切り替え（純資産 / 総資産 / 流動資産 / 運転資本 / 採掘）と、自分の財務3表への導線。押せるのは開いた本人だけ。"""

    # measure -> (タイトル, フッター)。ボタンと同じ順に 1 行のタブとして並ぶ
    TABS: dict[str, tuple[str, str]] = {
        "net": (
            "🏆 このサーバーのランキング（純資産）",
            "純資産 = 総資産 − 負債（帝愛への借金・個人からの借入） ｜ ペリカはサーバーごとに別々です",
        ),
        "gross": (
            "🏆 このサーバーのランキング（総資産）",
            "総資産 = 流動資産 ＋ 固定資産（負債を引く前） ｜ ペリカはサーバーごとに別々です",
        ),
        "liquid": (
            "🏆 このサーバーのランキング（流動資産）",
            "流動資産 = 現金・預金・株式・債券など、すぐペリカにできる資産（固定資産・負債は含まない）",
        ),
        "liquid_net": (
            "🏆 このサーバーのランキング（運転資本）",
            "運転資本 = 流動資産 − 流動負債（固定資産・固定負債は含まない） ｜ 内訳は「自分の財務」で",
        ),
    }

    def __init__(
        self,
        ranking_repos: RankingService,
        user_id: int,
        guild_id: int,
        financials_svc: FinancialsService | None = None,
        labor_svc: LaborService | None = None,
    ):
        super().__init__(
            user_id,
            timeout=300,
            owner_message="これは他の人のランキングです。`/ペリカ ランキング` で自分を開けます。",
        )
        self._ranking_svc = ranking_repos
        self._financials_svc = financials_svc
        self._labor_svc = labor_svc
        self.guild_id = guild_id
        self.repos = ranking_repos.for_guild(guild_id)
        self.user_id = user_id
        if labor_svc is None:
            self.remove_item(self.labor_total)
            self.remove_item(self.labor_daily)

    def embed(self, mode: str) -> discord.Embed:
        if mode in ("labor_total", "labor_daily") and self._labor_svc is not None:
            daily = mode == "labor_daily"
            data = self._labor_svc.top(self.guild_id, daily, self.user_id)
            return labor_embeds.ranking_embed(data, daily)
        if mode not in self.TABS:
            mode = "net"
        title, footer = self.TABS[mode]
        return ranking.build_embed(self.repos, None, title, self.user_id, footer=footer, measure=mode)

    def _tab_buttons(self) -> dict[str, discord.ui.Button]:
        tabs: dict[str, discord.ui.Button] = {
            "net": self.net,
            "gross": self.gross,
            "liquid": self.liquid,
            "liquid_net": self.liquid_net,
        }
        if self._labor_svc is not None:
            tabs["labor_total"] = self.labor_total
            tabs["labor_daily"] = self.labor_daily
        return tabs

    async def _switch(self, interaction: discord.Interaction, mode: str) -> None:
        await interaction.response.defer()
        for key, button in self._tab_buttons().items():
            button.style = discord.ButtonStyle.primary if key == mode else discord.ButtonStyle.secondary
        embed = self.embed(mode)
        await interaction.edit_original_response(embed=embed, view=self)

    async def on_error(self, interaction: discord.Interaction, error: Exception, item) -> None:
        logging.getLogger(__name__).exception("ランキングの切り替えに失敗しました: %r", error)

    @discord.ui.button(label="純資産", emoji="🏆", style=discord.ButtonStyle.primary, row=0)
    async def net(self, interaction: discord.Interaction, _button: discord.ui.Button):
        await self._switch(interaction, "net")

    @discord.ui.button(label="総資産", emoji="📊", style=discord.ButtonStyle.secondary, row=0)
    async def gross(self, interaction: discord.Interaction, _button: discord.ui.Button):
        await self._switch(interaction, "gross")

    @discord.ui.button(label="流動資産", emoji="💧", style=discord.ButtonStyle.secondary, row=0)
    async def liquid(self, interaction: discord.Interaction, _button: discord.ui.Button):
        await self._switch(interaction, "liquid")

    @discord.ui.button(label="運転資本", emoji="⚖️", style=discord.ButtonStyle.secondary, row=0)
    async def liquid_net(self, interaction: discord.Interaction, _button: discord.ui.Button):
        await self._switch(interaction, "liquid_net")

    @discord.ui.button(label="採掘（通算）", emoji="⛏", style=discord.ButtonStyle.secondary, row=1)
    async def labor_total(self, interaction: discord.Interaction, _button: discord.ui.Button):
        await self._switch(interaction, "labor_total")

    @discord.ui.button(label="採掘（今日）", emoji="⛏", style=discord.ButtonStyle.secondary, row=1)
    async def labor_daily(self, interaction: discord.Interaction, _button: discord.ui.Button):
        await self._switch(interaction, "labor_daily")

    @discord.ui.button(label="自分の財務", emoji="📊", style=discord.ButtonStyle.secondary, row=1)
    async def mine(self, interaction: discord.Interaction, _button: discord.ui.Button):
        if self._financials_svc is not None:
            view = FinancialStatementsView(
                self._financials_svc, self._ranking_svc, self.user_id, self.guild_id, interaction.user.display_name
            )
            await ui.send_pre_edited(
                interaction,
                embed=view.embed(),
                view=view,
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return
        e = bs_embed(self.repos, self.user_id, interaction.user.display_name)
        await interaction.response.send_message(
            embed=e, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
        )


def board_embed(ranking_repos: RankingService, guild_id: int, interval_minutes: int) -> discord.Embed:
    ts = int(datetime.datetime.now().timestamp())
    return ranking.build_embed(
        ranking_repos.for_guild(guild_id),
        None,
        "🏆 ペリカランキング（純資産）",
        header=f"最終更新: <t:{ts}:R>\n\n",
        footer=f"{interval_minutes}分ごとに自動で更新されます",
    )


async def refresh_board(
    bot: discord.Client,
    ranking_repos: RankingService,
    guild_repo: IGuildRepo,
    board: LeaderboardRow,
    interval_minutes: int,
) -> None:
    """掲示板のメッセージを最新の順位に書き換える。消されていたら投稿し直す。"""
    guild = bot.get_guild(board["guild_id"])
    if guild is None:
        return
    channel = guild.get_channel(board["channel_id"])
    if channel is None:
        guild_repo.delete_leaderboard(guild.id)
        return
    embed = board_embed(ranking_repos, guild.id, interval_minutes)
    try:
        await ui.partial_message(channel, board["message_id"]).edit(embed=embed)
    except discord.NotFound:
        try:
            new = await ui.send_channel(channel, embed=embed, allowed_mentions=discord.AllowedMentions.none())
            if new is not None:
                guild_repo.set_leaderboard(guild.id, channel.id, new.id)
        except discord.HTTPException as exc:
            logthrottle.warn(
                ("board-repost", guild.id), f"ランキング掲示板を投稿し直せません: guild={guild.id}: {exc!r}"
            )
    except discord.HTTPException as exc:
        logthrottle.warn(("board", guild.id), f"ランキング掲示板を更新できません: guild={guild.id}: {exc!r}")


async def delete_board_message(guild: discord.Guild, board: LeaderboardRow | None) -> None:
    if not board:
        return
    channel = guild.get_channel(board["channel_id"])
    if channel is not None:
        try:
            await ui.partial_message(channel, board["message_id"]).delete()
        except discord.HTTPException:
            pass


async def board_set(
    ranking_repos: RankingService,
    guild_repo: IGuildRepo,
    interaction: discord.Interaction,
    channel: discord.TextChannel | None,
    stop: bool,
    interval_minutes: int,
) -> None:
    if stop:
        await board_unset(guild_repo, interaction)
        return
    if channel is None:
        await ui.reply_error(
            interaction,
            "掲示するチャンネルを指定します。止めるときは「止める」を True にしてください。",
            title="チャンネルを指定してください",
        )
        return
    guild = interaction.guild
    if guild is None:
        return
    perms = channel.permissions_for(guild.me)
    if not (perms.view_channel and perms.send_messages and perms.embed_links):
        await ui.reply_error(
            interaction,
            f"Bot が {channel.mention} に埋め込みを投稿できません。チャンネルの権限を確認してください。",
            title="掲示できません",
        )
        return
    await interaction.response.defer(ephemeral=True)
    old = guild_repo.get_leaderboard(guild.id)
    message = await channel.send(
        embed=board_embed(ranking_repos, guild.id, interval_minutes),
        allowed_mentions=discord.AllowedMentions.none(),
    )
    guild_repo.set_leaderboard(guild.id, channel.id, message.id)
    await delete_board_message(guild, old)
    await interaction.followup.send(
        embed=ui.ok_embed(
            "ランキングを掲示しました",
            f"{message.jump_url}\n{interval_minutes}分ごとに、この投稿を自動で書き換えます。止めるときは `/ペリカ ランキング掲示` の「止める」を True にしてください。",
        ),
        ephemeral=True,
    )


async def board_unset(guild_repo: IGuildRepo, interaction: discord.Interaction) -> None:
    guild = interaction.guild
    if guild is None:
        return
    board = guild_repo.get_leaderboard(guild.id)
    if board is None:
        await ui.reply_warn(interaction, "このサーバーには、ランキングの掲示がありません。", title="掲示していません")
        return
    await interaction.response.defer(ephemeral=True)
    await delete_board_message(guild, board)
    guild_repo.delete_leaderboard(guild.id)
    await interaction.followup.send(
        embed=ui.ok_embed("掲示を止めました", "自動の更新をやめて、ランキングの投稿を削除しました。"),
        ephemeral=True,
    )
