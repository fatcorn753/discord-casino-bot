"""サンタの箱 — `/サンタ` で 3 つの箱から 1 つ選ぶ。期間中、サーバーごとに 1 人 1 回。

中身は「受け取る」か 3 回目まで確定しない（確定するまで何も渡さないので、返却の処理がいらない）。
引き直しの途中はメモリに持つ。`/サンタ` を打ち直しても続きからになり、回数は戻らない。
"""

import asyncio
import logging
import random
from dataclasses import dataclass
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
MAX_DRAWS = 3
FRAME_SECONDS = 0.9
PRIZE_VIEW_SECONDS = 120
_FRAMES = ("🎁\n箱が ガタガタ…", "🎁💥\nリボンが ほどけて…", "✨🎊✨\nふたが ひらく！")
_REFUSALS = {
    "done": "この箱は 1 人 1 回だけです。また次の機会に！",
    "no_account": "今回は、イベントが始まる前から遊んでいる人が対象です。",
    "ended": "サンタはもう帰りました。また次の機会に！",
}


@dataclass
class _Session:
    """受け取りを確定する前の状態。"""

    wish: str
    prize: santa.Prize
    channel: Any
    draws: int = 1
    view: "PrizeView | None" = None


class _BoxButton(discord.ui.Button["BoxView"]):
    def __init__(self, number: int) -> None:
        super().__init__(label=f"{number} の箱", emoji="🎁", style=discord.ButtonStyle.primary)

    async def callback(self, interaction: discord.Interaction) -> None:
        assert self.view is not None
        await interaction.response.send_modal(_WishModal(self.view.cog))


class _WishModal(discord.ui.Modal, title="サンタへの願い事"):
    wish: discord.ui.TextInput["_WishModal"] = discord.ui.TextInput(
        label="願い事を書くと、箱が開きます", placeholder="例: 来年こそ当たりますように", max_length=WISH_MAX
    )

    def __init__(self, cog: "SantaCog") -> None:
        super().__init__()
        self.cog = cog

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.cog.open_box(interaction, self.wish.value)


class BoxView(discord.ui.View):
    def __init__(self, cog: "SantaCog") -> None:
        super().__init__(timeout=180)
        self.cog = cog
        for number in range(1, santa.BOXES + 1):
            self.add_item(_BoxButton(number))


class PrizeView(discord.ui.View):
    """中身を見て「受け取る」か「引き直す」を選ぶ。放置したら、今の中身を受け取る。"""

    def __init__(self, cog: "SantaCog", key: tuple[int, int], draws: int) -> None:
        super().__init__(timeout=PRIZE_VIEW_SECONDS)
        self.cog = cog
        self.key = key
        self.redraw.label = f"引き直す（あと {MAX_DRAWS - draws} 回）"

    @discord.ui.button(label="受け取る", emoji="✅", style=discord.ButtonStyle.success)
    async def accept(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        await self.cog.accept(interaction, self.key)

    @discord.ui.button(label="引き直す", emoji="🔁", style=discord.ButtonStyle.secondary)
    async def redraw(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        await self.cog.redraw(interaction, self.key)

    async def on_timeout(self) -> None:
        await self.cog.expire(self.key, self)


class SantaCog(commands.Cog):
    def __init__(self, shop_svc: ShopService, rng: random.Random = RNG, frame_seconds: float = FRAME_SECONDS) -> None:
        self._shop_svc = shop_svc
        self._rng = rng
        self._frame_seconds = frame_seconds
        self.sessions: dict[tuple[int, int], _Session] = {}

    @app_commands.command(name="サンタ", description="🎅 クリスマス限定。3 つの箱から 1 つ選んでプレゼントを受け取る")
    @app_commands.guild_only()
    async def santa_box(self, interaction: discord.Interaction) -> None:
        assert interaction.guild_id is not None
        key = (interaction.guild_id, interaction.user.id)
        session = self.sessions.get(key)
        if session is not None:  # 途中の人は続きから（終了時刻を過ぎていても受け取れる）
            await interaction.response.send_message(
                embed=self._prize_embed(session), view=self._new_view(key, session), ephemeral=True
            )
            return
        status = self._shop_svc.santa_status(*key)
        if status != "ok":
            await ui.reply_error(interaction, _REFUSALS[status])
            return
        embed = discord.Embed(
            title="🎅 サンタの箱",
            description=f"箱を 1 つ選んで、願い事を書いてください。\n中身は **{MAX_DRAWS} 回** まで引けます。",
            colour=discord.Colour.red(),
        )
        await interaction.response.send_message(embed=embed, view=BoxView(self), ephemeral=True)

    async def open_box(self, interaction: discord.Interaction, wish: str) -> None:
        assert interaction.guild_id is not None
        key = (interaction.guild_id, interaction.user.id)
        wish = " ".join(wish.split())
        if not wish:
            await ui.reply_error(interaction, "願い事を書いてください。")
            return
        session = self.sessions.get(key)
        if session is None:
            status = self._shop_svc.santa_status(*key)
            if status != "ok":
                await ui.reply_error(interaction, _REFUSALS[status])
                return
            session = self.sessions[key] = _Session(wish, santa.draw(self._rng), interaction.channel)
        await self._reveal(interaction, key, session)

    async def redraw(self, interaction: discord.Interaction, key: tuple[int, int]) -> None:
        session = self.sessions.get(key)
        if session is None or session.draws >= MAX_DRAWS:
            await ui.reply_error(interaction, _REFUSALS["done"])
            return
        if session.view is not None:
            session.view.stop()
            session.view = None
        session.draws += 1
        session.prize = santa.draw(self._rng)
        await self._reveal(interaction, key, session)

    async def accept(self, interaction: discord.Interaction, key: tuple[int, int]) -> None:
        session = self.sessions.get(key)
        if session is None:
            await ui.reply_error(interaction, _REFUSALS["done"])
            return
        status = self._finalize(key)
        if status != "ok":
            await ui.reply_error(interaction, _REFUSALS[status])
            return
        await ui.safe_edit_message(interaction, embed=self._received_embed(session.prize), view=None)
        await self._publish(key, session)

    async def expire(self, key: tuple[int, int], view: PrizeView) -> None:
        session = self.sessions.get(key)
        if session is None or session.view is not view:
            return
        if self._finalize(key) == "ok":
            await self._publish(key, session)

    async def _reveal(self, interaction: discord.Interaction, key: tuple[int, int], session: _Session) -> None:
        draws = session.draws
        await self._animate(interaction)
        if self.sessions.get(key) is not session or session.draws != draws:
            return  # 演出の間に、別の画面で受け取った・引き直した
        if draws >= MAX_DRAWS:
            if self._finalize(key) == "ok":
                await self._show(interaction, self._received_embed(session.prize), None)
                await self._publish(key, session)
            return
        await self._show(interaction, self._prize_embed(session), self._new_view(key, session))

    async def _animate(self, interaction: discord.Interaction) -> None:
        for index, frame in enumerate(_FRAMES):
            embed = discord.Embed(description=f"# {frame}", colour=discord.Colour.red())
            if index == 0:
                await ui.safe_edit_message(interaction, embed=embed, view=None)
            else:
                await self._show(interaction, embed, None)
            await asyncio.sleep(self._frame_seconds)

    async def _show(self, interaction: discord.Interaction, embed: discord.Embed, view: PrizeView | None) -> None:
        try:
            if view is None:
                await interaction.edit_original_response(embed=embed, view=None)
            else:
                await interaction.edit_original_response(embed=embed, view=view)
        except discord.HTTPException as exc:
            _log.warning("サンタの箱: 画面の更新に失敗: %r", exc)

    def _new_view(self, key: tuple[int, int], session: _Session) -> PrizeView:
        if session.view is not None:
            session.view.stop()  # 古い画面の時間切れで、勝手に確定しないように
        session.view = PrizeView(self, key, session.draws)
        return session.view

    def _finalize(self, key: tuple[int, int]) -> str:
        """中身を渡して、途中の状態を消す（await を挟まないので二重には渡らない）。"""
        session = self.sessions.pop(key)
        if session.view is not None:
            session.view.stop()
        return self._shop_svc.santa_claim(*key, session.prize, session.wish)

    def _prize_embed(self, session: _Session) -> discord.Embed:
        return discord.Embed(
            title=f"🎁 {session.draws} 回目の中身",
            description=(
                f"# {session.prize.label}\n受け取りますか？ 引き直すと、この中身は消えます。\n"
                "そのままにすると、この中身を受け取ります。"
            ),
            colour=discord.Colour.gold(),
        )

    def _received_embed(self, prize: santa.Prize) -> discord.Embed:
        hint = "\n`/ショップ` の「🎒 持ち物」で確認できます。" if prize.item_id else ""
        return discord.Embed(
            title="🎉 受け取りました！", description=f"# {prize.label}{hint}", colour=discord.Colour.gold()
        )

    async def _publish(self, key: tuple[int, int], session: _Session) -> None:
        try:
            await session.channel.send(
                f"🎅 <@{key[1]}> がサンタの箱で **{session.prize.label}** を受け取りました！",
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except (discord.HTTPException, AttributeError) as exc:
            _log.warning("サンタの箱: 結果の投稿に失敗: %r", exc)


async def setup(bot: "CasinoBot") -> None:
    await bot.add_cog(SantaCog(bot.services.shop))
