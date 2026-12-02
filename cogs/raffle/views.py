"""抽選の参加ボタンと、ビンゴの「自分のカード」ボタン。"""

from typing import TYPE_CHECKING

import discord

if TYPE_CHECKING:
    from cogs.raffle.cog import RaffleCog

JOIN_ID = "raffle:join"
CARD_ID = "raffle:card"


class _JoinButton(discord.ui.Button["JoinView"]):
    def __init__(self, cog: "RaffleCog", bingo: bool):
        super().__init__(
            label="カードを買う" if bingo else "参加する",
            emoji="🎫" if bingo else "🎟️",
            style=discord.ButtonStyle.success,
            custom_id=JOIN_ID,
        )
        self.cog = cog

    async def callback(self, interaction: discord.Interaction):
        await self.cog.on_join(interaction)


class _CardButton(discord.ui.Button["JoinView"]):
    def __init__(self, cog: "RaffleCog"):
        super().__init__(label="自分のカード", emoji="🔍", style=discord.ButtonStyle.secondary, custom_id=CARD_ID)
        self.cog = cog

    async def callback(self, interaction: discord.Interaction):
        await self.cog.on_card(interaction)


class JoinView(discord.ui.View):
    """参加ボタン（ビンゴなら「自分のカード」も）。再起動しても動くように、タイムアウトなし・固定の custom_id にしている。"""

    def __init__(self, cog: "RaffleCog", bingo: bool = False):
        super().__init__(timeout=None)
        self.cog = cog
        self.add_item(_JoinButton(cog, bingo))
        if bingo:
            self.add_item(_CardButton(cog))
