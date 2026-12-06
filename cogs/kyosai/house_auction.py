"""帝愛の競りへの入札の共通処理（`/共済 状況` の KyosaiPanel と `/共済 板` の BoardPanel の両方から使う）。

入札のボタン → 金額モーダル → 入札 → 画面の描き直し → 告知チャンネルへの告知、の流れをここに 1 つだけ持つ。
パネルごとに違うのは「描き直し」だけなので、呼び出し側が `redraw` を渡す。
数字とルールは domain/kyosai.py、処理は services/kyosai.py。ここは画面の部品だけ（読み込まれる Cog ではない）。
"""

from collections.abc import Awaitable, Callable

import discord

from cogs.shared import approval_guard, logthrottle, ui
from cogs.shared.amount import reject_bad_amount, typed_amount
from cogs.shared.announce import announce_channel
from cogs.shared.messages import format_failure
from domain import kyosai, p2p
from domain.errors import Failure
from domain.ports.contracts import KyosaiAuctionRow
from domain.ports.repos import IGuildRepo
from services.kyosai import KyosaiService

# 画面の描き直し（notice があれば本人だけに知らせる）。パネルの `_redraw` を渡す
Redraw = Callable[..., Awaitable[None]]
# モーダルから渡された金額で入札する処理。パネルの `do_bid` を渡す
SubmitBid = Callable[[discord.Interaction, int], Awaitable[None]]


class BidModal(discord.ui.Modal):
    """帝愛の競りへの入札額の入力。"""

    def __init__(self, submit: SubmitBid, need: int):
        super().__init__(title="🔨 帝愛の競りに入札")
        self._submit = submit
        self.amount = discord.ui.TextInput(label=f"入札額（{ui.pelica(need)} 以上）", default=str(need), max_length=12)
        self.add_item(self.amount)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        amount = typed_amount(self.amount.value)
        if amount is None:
            await reject_bad_amount(interaction)
            return
        await self._submit(interaction, amount)


async def open_bid_modal(
    interaction: discord.Interaction, svc: KyosaiService, guild_repo: IGuildRepo, uid: int, submit: SubmitBid
) -> None:
    """入札ボタンの処理。競りが出ていれば、最低入札額を初期値にした金額モーダルを開く。"""
    if not await approval_guard.feature_guard(interaction, guild_repo, "kyosai"):
        return
    a = svc.status(ui.guild_id_of(interaction), uid)["auction"]
    if a is None:
        return await ui.reply_error(interaction, "いまは競りに出ている口がありません。", title="入札できません")
    await interaction.response.send_modal(BidModal(submit, p2p.min_next_bid(kyosai.AUCTION_MIN_BID, a["top_bid"])))


async def place_bid(
    interaction: discord.Interaction,
    svc: KyosaiService,
    guild_repo: IGuildRepo,
    amount: int,
    redraw: Redraw,
) -> None:
    """モーダルから渡された金額で入札する。成功したら画面を描き直し、告知チャンネルへ知らせる。"""
    ok, result = svc.bid(ui.guild_id_of(interaction), interaction.user.id, amount)
    if not ok:
        return await ui.reply_error(interaction, format_failure(result), title="入札できません")
    assert not isinstance(result, Failure)
    await redraw(
        interaction,
        notice=ui.ok_embed(
            "🔨 入札しました",
            f"共済の口 **{result['units']:,}口** に {ui.pelica(amount)} で入札しました（締切 <t:{int(result['ends'])}:R>）。\n"
            "入札額は預かります。ほかの人に上回られたら、手元に戻ります。",
        ),
    )
    await announce_bid(interaction, guild_repo, result, amount)


async def announce_bid(
    interaction: discord.Interaction, guild_repo: IGuildRepo, auction: KyosaiAuctionRow, amount: int
) -> None:
    """入札を、告知チャンネルに知らせる（パネルは本人にしか見えないので、ほかの人が競りに気づけるように）。"""
    guild = interaction.guild
    channel = announce_channel(guild, guild_repo) if guild is not None else None
    if guild is None or channel is None:
        return
    try:
        await ui.send_channel(
            channel,
            embed=ui.embed(
                "🔨 帝愛共済の競りに入札がありました",
                f"共済の口 **{auction['units']:,}口** に、<@{interaction.user.id}> が **{ui.pelica(amount)}** で入札しました"
                f"（締切 <t:{int(auction['ends'])}:R>）。\n"
                "`/共済 状況` のパネルの「入札する」ボタンか、`/共済 板` の「🔨 帝愛の競りに入札」で、もっと高く入札できます。",
            ),
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except discord.HTTPException as exc:
        logthrottle.warn(("kyosai-bid", guild.id), f"共済の入札を告知できません: guild={guild.id}: {exc!r}")
