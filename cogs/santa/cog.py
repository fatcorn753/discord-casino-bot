"""サンタの箱 — `/サンタ` で 3 つの箱から 1 つ選ぶ。期間中、サーバーごとに 1 人 1 回。"""

import logging
import random
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands

from cogs.shared import ui
from domain import santa
from services.shop import ShopService

_log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from cogs.shared.bot import CasinoBot

RNG = random.SystemRandom()
WISH_MAX = 100
_REFUSALS = {
    "done": "この箱は 1 人 1 回だけです。また次の機会に！",
    "no_account": "今回は、イベントが始まる前から遊んでいる人が対象です。",
    "ended": "サンタはもう帰りました。また次の機会に！",
}


class _BoxButton(discord.ui.Button["BoxView"]):
    def __init__(self, number: int) -> None:
        super().__init__(label=f"{number} の箱", emoji="🎁", style=discord.ButtonStyle.primary)

    async def callback(self, interaction: discord.Interaction) -> None:
        assert self.view is not None
        await interaction.response.send_modal(_WishModal(self.view.cog, self.label or "箱"))


class _WishModal(discord.ui.Modal, title="サンタへの願い事"):
    wish: discord.ui.TextInput["_WishModal"] = discord.ui.TextInput(
        label="願い事を書くと、箱が開きます", placeholder="例: 来年こそ当たりますように", max_length=WISH_MAX
    )

    def __init__(self, cog: "SantaCog", box: str) -> None:
        super().__init__()
        self.cog = cog
        self.box = box

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.cog.open_box(interaction, self.box, self.wish.value)


class BoxView(discord.ui.View):
    def __init__(self, cog: "SantaCog") -> None:
        super().__init__(timeout=180)
        self.cog = cog
        for number in range(1, santa.BOXES + 1):
            self.add_item(_BoxButton(number))


class SantaCog(commands.Cog):
    def __init__(self, shop_svc: ShopService, rng: random.Random = RNG) -> None:
        self._shop_svc = shop_svc
        self._rng = rng

    @app_commands.command(name="サンタ", description="🎅 今夜だけ。3 つの箱から 1 つ選んでプレゼントを受け取る")
    @app_commands.guild_only()
    async def santa_box(self, interaction: discord.Interaction) -> None:
        if not self._shop_svc.santa_open():
            await ui.reply_error(interaction, _REFUSALS["ended"])
            return
        embed = discord.Embed(
            title="🎅 サンタの箱",
            description="箱を 1 つ選んで、願い事を書いてください。\n2,000〜5,000 ペリカか、お得な品、限定称号が入っています。",
            colour=discord.Colour.red(),
        )
        await interaction.response.send_message(embed=embed, view=BoxView(self), ephemeral=True)

    async def open_box(self, interaction: discord.Interaction, box: str, wish: str) -> None:
        assert interaction.guild_id is not None
        wish = " ".join(wish.split())
        if not wish:
            await ui.reply_error(interaction, "願い事を書いてください。")
            return
        status, prize = self._shop_svc.santa_claim(interaction.guild_id, interaction.user.id, self._rng, wish)
        if status != "ok":
            await ui.reply_error(interaction, _REFUSALS[status])
            return
        hint = "\n`/ショップ` の「🎒 持ち物」で確認できます。" if prize.item_id else ""
        embed = discord.Embed(
            title=f"🎁 {box}を開けた！",
            description=f"中身は **{prize.label}** でした！{hint}",
            colour=discord.Colour.gold(),
        )
        await ui.safe_edit_message(interaction, embed=embed, view=None)
        if prize.item_id:
            await self._cheer(interaction, prize)

    async def _cheer(self, interaction: discord.Interaction, prize: santa.Prize) -> None:
        channel: Any = interaction.channel
        try:
            await channel.send(
                f"🎅 <@{interaction.user.id}> がサンタの箱で **{prize.label}** を引き当てました！",
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except (discord.HTTPException, AttributeError) as exc:
            _log.warning("サンタの箱: 当たりの投稿に失敗: %r", exc)


async def setup(bot: "CasinoBot") -> None:
    await bot.add_cog(SantaCog(bot.services.shop))
