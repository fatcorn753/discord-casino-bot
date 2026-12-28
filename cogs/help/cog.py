"""/help — はじめての人向けの短い案内と、選択肢で開くカテゴリ別の説明。"""

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from cogs.help.texts import HOME_DESCRIPTION, HOME_TITLE, ODDS, PAGES, adjust_section, home_footer, odds_sections
from cogs.shared import ui
from domain.games.rtplevel import MIN_BET
from services.governor import GovernorView

if TYPE_CHECKING:
    from cogs.shared.bot import CasinoBot

HOME = "home"
HOME_LABEL = "🏠 はじめに"


def page_embed(
    key: str, version: str = "", levels: Mapping[str, int] | None = None, adjust: GovernorView | None = None
) -> discord.Embed:
    if key == HOME:
        e = ui.embed(HOME_TITLE, HOME_DESCRIPTION, ui.GOLD)
        e.set_footer(text=home_footer(MIN_BET, version))
        return e
    page = PAGES[key]
    e = ui.embed(page.title, page.intro, ui.GOLD)
    # 見出しごとの欄にして、行頭に「・」を付ける（詰まった一文の羅列にしない）
    sections = odds_sections(levels) if key == ODDS and levels else page.sections
    if key == ODDS and adjust is not None:
        sections = (*sections, adjust_section(adjust))
    for heading, lines in sections:
        e.add_field(name=heading, value="\n".join(f"・{line}" for line in lines), inline=False)
    e.set_footer(text="下の選択肢で、ほかの項目に切り替えられます")
    return e


def _split_label(label: str) -> tuple[str, str]:
    """「🎰 ゲーム」→（絵文字, 名前）。選択肢は絵文字を別に渡すと見やすい。"""
    emoji, _, name = label.partition(" ")
    return emoji, name


class HelpView(discord.ui.View):
    """項目を選ぶ選択肢（名前とひとことの説明つき）と、はじめに戻るボタン。"""

    def __init__(
        self,
        current: str = HOME,
        timeout: float = 180,
        version: str = "",
        levels_of: Callable[[int], Mapping[str, int]] | None = None,
        adjust_of: Callable[[int], GovernorView | None] | None = None,
    ):
        super().__init__(timeout=timeout)
        self.version = version
        self.levels_of = levels_of
        self.adjust_of = adjust_of
        options = []
        for key, page in PAGES.items():
            emoji, name = _split_label(page.label)
            options.append(
                discord.SelectOption(
                    label=name, value=key, description=page.summary, emoji=emoji, default=key == current
                )
            )
        self.pages: discord.ui.Select = discord.ui.Select(placeholder="📚 見たい項目を選ぶ", options=options, row=0)
        self.pages.callback = self._pick
        self.add_item(self.pages)
        home = discord.ui.Button(
            label=HOME_LABEL,
            style=discord.ButtonStyle.primary if current == HOME else discord.ButtonStyle.secondary,
            disabled=current == HOME,
            row=1,
        )
        home.callback = self._home
        self.add_item(home)

    async def _pick(self, interaction: discord.Interaction) -> None:
        key = self.pages.values[0]
        levels = None
        if key == ODDS and self.levels_of is not None and interaction.guild_id is not None:
            levels = self.levels_of(interaction.guild_id)
        adjust = None
        if key == ODDS and self.adjust_of is not None and interaction.guild_id is not None:
            adjust = self.adjust_of(interaction.guild_id)
        await interaction.response.edit_message(
            embed=page_embed(key, self.version, levels, adjust),
            view=HelpView(key, version=self.version, levels_of=self.levels_of, adjust_of=self.adjust_of),
        )

    async def _home(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(
            embed=page_embed(HOME, self.version),
            view=HelpView(HOME, version=self.version, levels_of=self.levels_of, adjust_of=self.adjust_of),
        )


class Help(commands.Cog):
    def __init__(
        self,
        version: str = "",
        levels_of: Callable[[int], Mapping[str, int]] | None = None,
        adjust_of: Callable[[int], GovernorView | None] | None = None,
    ) -> None:
        self.version = version
        self.levels_of = levels_of  # サーバーの、ゲームごとの還元率レベル
        self.adjust_of = adjust_of  # からくりの、いまの調整

    @app_commands.command(name="help", description="📖 はじめての人向けの案内（項目を選ぶと、くわしい説明）")
    async def help(self, interaction: discord.Interaction):
        await interaction.response.send_message(
            embed=page_embed(HOME, self.version),
            view=HelpView(version=self.version, levels_of=self.levels_of, adjust_of=self.adjust_of),
            ephemeral=True,
        )


async def setup(bot: "CasinoBot") -> None:
    await bot.add_cog(Help(bot.version, bot.services.casino.rtp_levels, bot.services.governor.view))
