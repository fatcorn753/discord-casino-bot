"""サンタの箱 — `/サンタ` で 3 つの箱から 1 つ選ぶ。期間中、サーバーごとに無料の 1 回と、追加で買う 2 回。

中身は「受け取る」か 3 回目まで確定しない（確定するまで何も渡さないので、返却の処理がいらない）。
画面はチャンネルの全員に見える（ボタンを押せるのは本人だけ）。
引き直しの途中はメモリに持つ。`/サンタ` を打ち直しても続きからになり、回数は戻らない。
"""

import asyncio
import logging
import random
from dataclasses import dataclass, field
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
_PUBLIC = "願い事: 公開する"
_PRIVATE = "願い事: 公開しない"
FRAME_SECONDS = 0.9
PRIZE_VIEW_SECONDS = 120
_FRAMES = ("🎁\n箱が ガタガタ…", "🎁💥\nリボンが ほどけて…", "✨🎊✨\nふたが ひらく！")
_REFUSALS = {
    "done": "開けられる箱はもうありません。また次の機会に！",
    "limit": f"追加の箱は {santa.MAX_PAID} 回までです。",
    "debt": "借金があるあいだは、追加の箱は買えません。",
    "balance": f"ペリカが足りません（{santa.BOX_PRICE:,} ペリカ必要です）。",
    "unopened": "まだ開けていない箱があります。`/サンタ` で開けてください。",
    "no_account": "今回は、イベントが始まる前から遊んでいる人が対象です。",
    "ended": "サンタはもう帰りました。また次の機会に！",
}


@dataclass
class _Session:
    """受け取りを確定する前の状態。"""

    wish: str
    prize: santa.Prize
    interaction: discord.Interaction  # 放置で確定したときに、画面を書き換える
    draws: int = 1
    public: bool = True  # 願い事を、みんなに見せるか
    view: "PrizeView | None" = None
    history: list[str] = field(default_factory=list)  # 引き直して消えた中身


class _BoxButton(discord.ui.Button["BoxView"]):
    def __init__(self, number: int) -> None:
        super().__init__(label=f"{number} の箱", emoji="🎁", style=discord.ButtonStyle.primary)

    async def callback(self, interaction: discord.Interaction) -> None:
        assert self.view is not None
        await interaction.response.send_modal(_WishModal(self.view.cog, self.view.public))


class _PublicToggle(discord.ui.Button["BoxView"]):
    def __init__(self) -> None:
        super().__init__(label=_PUBLIC, emoji="📢", style=discord.ButtonStyle.secondary, row=1)

    async def callback(self, interaction: discord.Interaction) -> None:
        assert self.view is not None
        self.view.public = not self.view.public
        self.label, self.emoji = (_PUBLIC, "📢") if self.view.public else (_PRIVATE, "🔒")
        await ui.safe_edit_message(interaction, view=self.view)


class _WishModal(discord.ui.Modal, title="サンタへの願い事"):
    wish: discord.ui.TextInput["_WishModal"] = discord.ui.TextInput(
        label="願い事（公開しません）", placeholder="例: 来年こそ当たりますように", max_length=WISH_MAX
    )

    def __init__(self, cog: "SantaCog", public: bool) -> None:
        super().__init__()
        self.cog = cog
        self.public = public
        self.wish.label = "願い事（みんなに見えます）" if public else "願い事（公開しません）"

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.cog.open_box(interaction, self.wish.value, self.public)


class _OwnerView(discord.ui.View):
    """画面は全員に見えるので、押せる人を本人に限る。"""

    def __init__(self, owner_id: int, timeout: float) -> None:
        super().__init__(timeout=timeout)
        self.owner_id = owner_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.owner_id:
            return True
        await ui.reply_error(interaction, "これは他の人の箱です。`/サンタ` で自分の箱を開けてください。")
        return False


class BoxView(_OwnerView):
    def __init__(self, cog: "SantaCog", owner_id: int) -> None:
        super().__init__(owner_id, 180)
        self.cog = cog
        for number in range(1, santa.BOXES + 1):
            self.add_item(_BoxButton(number))
        self.public = True
        self.add_item(_PublicToggle())


class BuyView(_OwnerView):
    """追加の箱を買うボタン。"""

    def __init__(self, cog: "SantaCog", key: tuple[int, int], left: int) -> None:
        super().__init__(key[1], 600)
        self.cog = cog
        self.key = key
        self.buy.label = f"{santa.BOX_PRICE:,} ペリカでもう 1 箱（あと {left} 回）"

    @discord.ui.button(label="もう 1 箱", emoji="💰", style=discord.ButtonStyle.primary)
    async def buy(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        await self.cog.buy(interaction, self.key)


class PrizeView(_OwnerView):
    """中身を見て「受け取る」か「引き直す」を選ぶ。放置したら、今の中身を受け取る。"""

    def __init__(self, cog: "SantaCog", key: tuple[int, int], draws: int) -> None:
        super().__init__(key[1], PRIZE_VIEW_SECONDS)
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
            session.interaction = interaction
            await interaction.response.send_message(
                embed=self._prize_embed(key, session), view=self._new_view(key, session)
            )
            return
        status = self._shop_svc.santa_status(*key)
        buy_view = self._buy_view(key) if status == "done" else None
        if buy_view is not None:
            embed = discord.Embed(
                title="🎅 サンタの箱",
                description=f"<@{key[1]}> さん、追加の箱を買えます。",
                colour=discord.Colour.red(),
            )
            await interaction.response.send_message(embed=embed, view=buy_view)
            return
        if status != "ok":
            await ui.reply_error(interaction, _REFUSALS[status])
            return
        await interaction.response.send_message(embed=self._box_embed(key), view=BoxView(self, key[1]))

    async def buy(self, interaction: discord.Interaction, key: tuple[int, int]) -> None:
        status = self._shop_svc.santa_buy(*key)
        if status != "ok":
            await ui.reply_error(interaction, _REFUSALS[status])
            return
        # 前の箱の結果が残るように、新しい箱は別のメッセージで出す
        await ui.safe_edit_message(interaction, view=None)
        await interaction.followup.send(embed=self._box_embed(key), view=BoxView(self, key[1]))

    def _box_embed(self, key: tuple[int, int]) -> discord.Embed:
        return discord.Embed(
            title="🎅 サンタの箱",
            description=(
                f"<@{key[1]}> さんの箱です。1 つ選んで、願い事を書いてください。\n"
                f"中身は **{MAX_DRAWS} 回** まで引けます。\n願い事を公開するかは、下のボタンで切り替えられます。"
            ),
            colour=discord.Colour.red(),
        )

    def _buy_view(self, key: tuple[int, int]) -> BuyView | None:
        left = self._shop_svc.santa_extra_left(*key)
        return BuyView(self, key, left) if left > 0 else None

    async def open_box(self, interaction: discord.Interaction, wish: str, public: bool = True) -> None:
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
            session = self.sessions[key] = _Session(wish, santa.draw(self._rng), interaction, public=public)
        await self._reveal(interaction, key, session)

    async def redraw(self, interaction: discord.Interaction, key: tuple[int, int]) -> None:
        session = self.sessions.get(key)
        if session is None or session.draws >= MAX_DRAWS:
            await ui.reply_error(interaction, _REFUSALS["done"])
            return
        if session.view is not None:
            session.view.stop()
            session.view = None
        session.history.append(session.prize.label)
        session.draws += 1
        session.interaction = interaction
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
        await ui.safe_edit_message(interaction, embed=self._received_embed(key, session), view=self._buy_view(key))

    async def expire(self, key: tuple[int, int], view: PrizeView) -> None:
        session = self.sessions.get(key)
        if session is None or session.view is not view:
            return
        if self._finalize(key) == "ok":
            await self._show(session.interaction, self._received_embed(key, session), self._buy_view(key))

    async def _reveal(self, interaction: discord.Interaction, key: tuple[int, int], session: _Session) -> None:
        draws = session.draws
        await self._animate(interaction, key, session)
        if self.sessions.get(key) is not session or session.draws != draws:
            return  # 演出の間に、別の画面で受け取った・引き直した
        if draws >= MAX_DRAWS:
            if self._finalize(key) == "ok":
                await self._show(interaction, self._received_embed(key, session), self._buy_view(key))
            return
        await self._show(interaction, self._prize_embed(key, session), self._new_view(key, session))

    async def _animate(self, interaction: discord.Interaction, key: tuple[int, int], session: _Session) -> None:
        for index, frame in enumerate(_FRAMES):
            embed = discord.Embed(
                description=f"<@{key[1]}> さんの箱\n# {frame}{self._history_line(session)}", colour=discord.Colour.red()
            )
            if index == 0:
                await ui.safe_edit_message(interaction, embed=embed, view=None)
            else:
                await self._show(interaction, embed, None)
            await asyncio.sleep(self._frame_seconds)

    async def _show(self, interaction: discord.Interaction, embed: discord.Embed, view: discord.ui.View | None) -> None:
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

    def _prize_embed(self, key: tuple[int, int], session: _Session) -> discord.Embed:
        return discord.Embed(
            title=f"🎁 {session.draws} 回目の中身",
            description=(
                f"<@{key[1]}> さんの箱\n# {session.prize.label}{self._wish_line(session)}{self._history_line(session)}\n"
                "受け取りますか？ 引き直すと、この中身は消えます。そのままにすると、この中身を受け取ります。"
            ),
            colour=discord.Colour.gold(),
        )

    def _received_embed(self, key: tuple[int, int], session: _Session) -> discord.Embed:
        hint = "\n`/ショップ` の「🎒 持ち物」で確認できます。" if session.prize.item_id else ""
        return discord.Embed(
            title="🎉 受け取りました！",
            description=f"<@{key[1]}> さんの箱\n# {session.prize.label}{self._wish_line(session)}{self._history_line(session)}{hint}",
            colour=discord.Colour.gold(),
        )

    def _history_line(self, session: _Session) -> str:
        """引き直す前の中身。画面を上書きするので、ここに残す。"""
        return "".join(f"\n{n} 回目: ~~{label}~~" for n, label in enumerate(session.history, 1))

    def _wish_line(self, session: _Session) -> str:
        if not session.public:
            return ""
        # 埋め込みはメンションの通知が飛ばない。飾りやリンクは効かないようにする
        return f"\n🌟 願い事: {discord.utils.escape_markdown(session.wish)}"


async def setup(bot: "CasinoBot") -> None:
    await bot.add_cog(SantaCog(bot.services.shop))
