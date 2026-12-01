"""`/共済 状況` のパネルと、動議の告知投稿の画面部品（cogs/kyosai/cog.py から使う）。

- パネル（`KyosaiPanel`）: 状況の Embed の下に、帝愛の競りへの入札（ボタン → 金額モーダル）・投票中の動議への
  賛成/反対（選択肢 + ボタン）・自分に関わる申し出の受諾/取消（選択肢 + ボタン）を出し、ID の手打ちなしで
  その場から操作できる（`/ペリカ 帝愛` の TeiaiPanel と同じ使い勝手。#191）
- 告知投稿（`motion_embed` / `motion_view` / `MotionButton`）: 動議を出したときの賛成・反対ボタンつき投稿。
  再起動しても動くよう、動議の番号を custom_id に入れている

数字とルールは domain/kyosai.py、処理は services/kyosai.py。ここは画面の部品だけ（読み込まれる Cog ではない）。
"""

import logging
import math
import re
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, cast

import discord

from cogs.shared import approval_guard, logthrottle, ui
from cogs.shared.amount import reject_bad_amount, typed_amount
from cogs.shared.bridges import IKyosaiVoteBridge, NoOpKyosaiVoteBridge
from cogs.shared.messages import format_failure
from domain import kyosai, p2p
from domain.errors import Failure
from domain.ports.contracts import KyosaiOfferRow, KyosaiStatus
from domain.ports.repos import IGuildRepo
from services.kyosai import KyosaiService

if TYPE_CHECKING:
    from cogs.shared.bot import CasinoBot

_log = logging.getLogger(__name__)


def _need_yes(circulating: int) -> int:
    """可決に要る賛成の口数の下限（流通口数 × 最低賛成率。切り上げ）。"""
    return math.ceil(circulating * kyosai.MOTION_MIN_YES_SHARE)


def status_embed(s: KyosaiStatus, offers: Sequence[KyosaiOfferRow], user_id: int) -> discord.Embed:
    share = s["units"] / s["total"] if s["total"] else 0.0
    lines = [
        f"あなたの口: **{s['units']:,}口**（全 {s['total']:,}口 の {share:.2%}）　持っている人 {s['holders']}人",
        f"次の配当の見込み: 全体で {ui.pelica(s['pool'])}"
        + (f"（<t:{int(s['next_dividend'])}:R>）" if s["next_dividend"] else "")
        + f"　これまでの配当 {ui.pelica(int(s['paid']))}　これまでの負担 {ui.pelica(int(s['charged']))}",
    ]
    a = s["auction"]
    if a is not None:
        top = f"いまの最高値 {ui.pelica(a['top_bid'])}（<@{a['top_bidder']}>）" if a["top_bidder"] else "まだ入札なし"
        lines.append(
            f"🔨 帝愛の競り: **{a['units']:,}口**　{top}　締切 <t:{int(a['ends'])}:R>（下の「入札する」ボタンから）"
            f"　帝愛の持ち口 {s['house']:,}口"
        )
    lines += [
        "口の譲渡: " + ("🔒 **停止中**（準備率が低いか、破産猶予中の人がいます）" if s["locked"] else "🟢 できます"),
        f"帝愛信託の上乗せ金利: **1日 {s['premium']:.2%}**",
    ]
    for m in s["motions"]:
        lines.append(
            f"🗳️ 動議 #{m['id']}: 上乗せ金利を **1日 {m['premium']:.2%}** にする　賛成 {m['yes']:,}口 / 反対 {m['no']:,}口"
            f"（可決には賛成 {_need_yes(s['circulating']):,}口 以上も必要。締切 <t:{int(m['closes'])}:R>。下のボタンで投票できます）"
        )
    for o in offers:
        if o["seller"] == user_id:
            lines.append(
                f"📤 申し出 #{o['id']}: <@{o['buyer']}> へ {o['units']:,}口 を {ui.pelica(o['price'])} で"
                "（下の「取消する」ボタンから）"
            )
        else:
            lines.append(
                f"📥 申し出 #{o['id']}: <@{o['seller']}> から {o['units']:,}口 を {ui.pelica(o['price'])} で"
                "（下の「受諾する」ボタンから）"
            )
    embed = ui.embed("🏛️ 帝愛共済", "\n".join(lines))
    embed.set_footer(
        text="共済は帝愛銀行の最後の砦です。平時は余剰から配当を受け、信託でも払えない損失が出たときは口数に応じて負担します（足りなければ借金）。"
    )
    return embed


def panel_embed(svc: KyosaiService, guild_id: int, uid: int) -> discord.Embed:
    """`/共済 状況` の画面（値は KyosaiService から集めて Embed にする）。"""
    return status_embed(svc.status(guild_id, uid), svc.offers(guild_id, uid), uid)


def motion_embed(m: Mapping[str, Any]) -> discord.Embed:
    """動議の投稿（動議を出したときに告知チャンネルへ出す。ボタンで投票すると書き換わり、締めると結果になる）。"""
    closed = m.get("status", "open") != "open"
    lines = [
        f"<@{m['proposer']}> が、帝愛信託の上乗せ金利を **1日 {m['premium']:.2%}** にする動議を出しました。",
        f"賛成 **{m.get('yes', 0):,}口** / 反対 **{m.get('no', 0):,}口**"
        + ("（締切のときの口数）" if closed else "（締切のときの口数で数え直します）"),
        f"可決の条件: 賛成が反対より多く、かつ賛成が **{_need_yes(m.get('circulating', 0)):,}口** 以上"
        f"（流通口数の {kyosai.MOTION_MIN_YES_SHARE:.0%}）",
    ]
    if closed:
        lines.append(f"締め切りました: **{'✅ 可決' if m['status'] == 'passed' else '❌ 否決'}**")
    else:
        lines.append(
            f"締切 <t:{int(m['closes'])}:R>。口を持つ人は、下のボタンか `/共済 状況` のパネルで投票できます（あとから変えられます）。"
        )
    return ui.embed(f"🗳️ 帝愛共済の動議 #{m['id']}", "\n".join(lines))


class MotionButton(discord.ui.DynamicItem[discord.ui.Button], template=r"kyosai:(?P<act>yes|no):(?P<id>\d+)"):
    """動議の投稿の賛成・反対ボタン。再起動しても動くよう、動議の番号を custom_id に入れている。"""

    def __init__(self, yes: bool, motion_id: int):
        act = "yes" if yes else "no"
        super().__init__(
            discord.ui.Button(
                label="賛成" if yes else "反対",
                emoji="👍" if yes else "👎",
                style=discord.ButtonStyle.success if yes else discord.ButtonStyle.danger,
                custom_id=f"kyosai:{act}:{motion_id}",
            )
        )
        self.yes, self.motion_id = yes, motion_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Item[Any], match: re.Match):
        return cls(match["act"] == "yes", int(match["id"]))

    async def callback(self, interaction: discord.Interaction):
        bot = cast("CasinoBot", interaction.client)
        bridge = bot.bridges.resolve_or(IKyosaiVoteBridge, NoOpKyosaiVoteBridge())
        await bridge.handle_vote(interaction, self.yes, self.motion_id)


def motion_view(motion_id: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(MotionButton(True, motion_id))
    view.add_item(MotionButton(False, motion_id))
    return view


def _motion_post(guild: discord.Guild, m: Mapping[str, Any]) -> Any | None:
    """動議の告知の投稿（覚えているときだけ）。"""
    channel = guild.get_channel(m.get("channel_id") or 0)
    return ui.partial_message(channel, m["message_id"]) if channel is not None and m.get("message_id") else None


async def _edit_open_post(guild: discord.Guild, m: Mapping[str, Any]) -> None:
    """投票中の動議の告知の投稿を、最新の票数の Embed だけで書き換える（ボタンは残す。投稿を覚えていないときは何もしない）。"""
    msg = _motion_post(guild, m)
    if msg is None:
        return
    try:
        await msg.edit(embed=motion_embed(m))
    except discord.HTTPException as exc:
        logthrottle.warn(("kyosai", m["id"]), f"共済の動議の投稿を直せません: motion={m['id']}: {exc!r}")


async def edit_closed_post(guild: discord.Guild, m: Mapping[str, Any]) -> None:
    """締めた動議の告知の投稿を、結果に書き換えてボタンとピン留めを外す（投稿を覚えていないときは何もしない）。"""
    msg = _motion_post(guild, m)
    if msg is None:
        return
    try:
        await msg.edit(embed=motion_embed(m), view=None)
    except discord.HTTPException as exc:
        logthrottle.warn(("kyosai", m["id"]), f"共済の動議の投稿を直せません: motion={m['id']}: {exc!r}")
    await ui.unpin_message(msg, log_key=("kyosai-unpin", guild.id), label=f"共済の動議 #{m['id']}")


def motion_result(motion: Mapping[str, Any]) -> tuple[str, str]:
    verdict = "✅ 可決" if motion["status"] == "passed" else "❌ 否決"
    text = (
        f"動議 #{motion['id']}（帝愛信託の上乗せ金利を 1日 {motion['premium']:.2%} にする）は **{verdict}** されました。"
        f"\n賛成 {motion['yes']:,}口 / 反対 {motion['no']:,}口（可決には賛成 {_need_yes(motion['circulating']):,}口 以上も必要）"
    )
    return "🗳️ 帝愛共済の動議の結果", text


def auction_post(event: Mapping[str, Any]) -> tuple[str, str] | None:
    if event["event"] == "sold":
        return (
            "🔨 帝愛共済の競りの結果",
            f"共済の口 **{event['units']:,}口** を <@{event['top_bidder']}> が {ui.pelica(event['top_bid'])} で落札しました。",
        )
    if event["event"] == "listed":
        return (
            "🔨 帝愛共済の口の競り",
            f"帝愛が回収した共済の口 **{event['units']:,}口** を競りに出しました（締切 <t:{int(event['ends'])}:R>）。\n"
            f"`/共済 状況` のパネルの「入札する」ボタンで入札できます（借金がある人は入札できません）。",
        )
    return None


class BidModal(discord.ui.Modal):
    """帝愛の競りへの入札額の入力。"""

    def __init__(self, panel: "KyosaiPanel", need: int):
        super().__init__(title="🔨 帝愛の競りに入札")
        self.panel = panel
        self.amount = discord.ui.TextInput(label=f"入札額（{ui.pelica(need)} 以上）", default=str(need), max_length=12)
        self.add_item(self.amount)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        amount = typed_amount(self.amount.value)
        if amount is None:
            await reject_bad_amount(interaction)
            return
        await self.panel.do_bid(interaction, amount)


class KyosaiPanel(ui.OwnerView):
    """`/共済 状況` のパネルの下の部品（押せるのはコマンドを使った本人だけ）。

    競りが出ていれば「入札する」（モーダルで金額）、投票中の動議があれば動議を選んで「賛成・反対」で即投票、
    自分が出した/自分あての申し出があれば選んで「受諾する・取消する」。申し出や動議の ID を手で打つ必要はない。
    """

    def __init__(self, svc: KyosaiService, guild_repo: IGuildRepo, uid: int, guild_id: int):
        super().__init__(
            uid,
            timeout=300,
            owner_message="この画面を使えるのは、コマンドを使った本人だけです。",
        )
        self.svc = svc
        self._guild_repo = guild_repo
        self.uid = uid
        self.guild_id = guild_id
        self.motion_id: int | None = None
        self.offer_id: int | None = None
        self._motion_select: discord.ui.Select[Any] | None = None
        self._offer_select: discord.ui.Select[Any] | None = None
        s = svc.status(guild_id, uid)
        if s["auction"] is not None:
            bid = discord.ui.Button(label="🔨 入札する", style=discord.ButtonStyle.success, row=0)
            bid.callback = self._on_bid
            self.add_item(bid)
        motions = s["motions"]
        if motions:
            self.motion_id = motions[0]["id"]
            motion_select = discord.ui.Select(
                placeholder="投票する動議を選ぶ",
                options=[
                    discord.SelectOption(
                        label=f"🗳️ 動議 #{m['id']}: 上乗せ金利 1日 {m['premium']:.2%}（賛成 {m['yes']:,} / 反対 {m['no']:,}口）"[
                            :100
                        ],
                        value=str(m["id"]),
                        default=m["id"] == self.motion_id,
                    )
                    for m in motions[:25]
                ],
                row=1,
            )
            motion_select.callback = self._on_pick_motion
            self.add_item(motion_select)
            self._motion_select = motion_select
            for yes in (True, False):
                button = discord.ui.Button(
                    label="賛成" if yes else "反対",
                    emoji="👍" if yes else "👎",
                    style=discord.ButtonStyle.success if yes else discord.ButtonStyle.danger,
                    row=2,
                )
                button.callback = self._make_vote(yes)
                self.add_item(button)
        offers = svc.offers(guild_id, uid)
        if offers:
            self.offer_id = offers[0]["id"]
            offer_select = discord.ui.Select(
                placeholder="受諾・取消する申し出を選ぶ",
                options=[
                    discord.SelectOption(
                        label=self._offer_label(o)[:100], value=str(o["id"]), default=o["id"] == self.offer_id
                    )
                    for o in offers[:25]
                ],
                row=3,
            )
            offer_select.callback = self._on_pick_offer
            self.add_item(offer_select)
            self._offer_select = offer_select
            accept = discord.ui.Button(label="✅ 受諾する", style=discord.ButtonStyle.success, row=4)
            accept.callback = self._on_accept
            self.add_item(accept)
            cancel = discord.ui.Button(label="❌ 取消する", style=discord.ButtonStyle.secondary, row=4)
            cancel.callback = self._on_cancel
            self.add_item(cancel)
        refresh = discord.ui.Button(label="🔄 更新", style=discord.ButtonStyle.secondary, row=0)
        refresh.callback = self._on_refresh
        self.add_item(refresh)

    def _offer_label(self, o: KyosaiOfferRow) -> str:
        if o["seller"] == self.uid:
            return (
                f"📤 申し出 #{o['id']}: <@{o['buyer']}> へ {o['units']:,}口 を {ui.pelica(o['price'])} で（取消する）"
            )
        return f"📥 申し出 #{o['id']}: <@{o['seller']}> から {o['units']:,}口 を {ui.pelica(o['price'])} で（受諾する）"

    def _rebuild(self) -> "KyosaiPanel":
        return KyosaiPanel(self.svc, self._guild_repo, self.uid, self.guild_id)

    async def _redraw(self, interaction: discord.Interaction, *, note: str | None = None) -> None:
        """パネルを最新の状況で描き直す（note があれば本人だけに知らせる）。"""
        gid = ui.guild_id_of(interaction)
        await interaction.response.edit_message(embed=panel_embed(self.svc, gid, self.uid), view=self._rebuild())
        if note is not None:
            await interaction.followup.send(note, ephemeral=True)

    async def _on_bid(self, interaction: discord.Interaction) -> None:
        if not await approval_guard.feature_guard(interaction, self._guild_repo, "kyosai"):
            return
        gid = ui.guild_id_of(interaction)
        a = self.svc.status(gid, self.uid)["auction"]
        if a is None:
            return await ui.reply_error(interaction, "いまは競りに出ている口がありません。", title="入札できません")
        await interaction.response.send_modal(BidModal(self, p2p.min_next_bid(kyosai.AUCTION_MIN_BID, a["top_bid"])))

    async def do_bid(self, interaction: discord.Interaction, amount: int) -> None:
        """モーダルから渡された金額で入札する。"""
        ok, result = self.svc.bid(ui.guild_id_of(interaction), interaction.user.id, amount)
        if not ok:
            return await ui.reply_error(interaction, format_failure(result), title="入札できません")
        assert not isinstance(result, Failure)
        await ui.reply_ok(
            interaction,
            f"共済の口 **{result['units']:,}口** に {ui.pelica(amount)} で入札しました（締切 <t:{int(result['ends'])}:R>）。\n"
            "入札額は預かります。ほかの人に上回られたら、手元に戻ります。",
            title="🔨 入札しました",
        )

    async def _on_pick_motion(self, interaction: discord.Interaction) -> None:
        self.motion_id = int(ui.selected_values(interaction)[0])
        if self._motion_select is not None:
            for opt in self._motion_select.options:
                opt.default = opt.value == str(self.motion_id)
        await interaction.response.edit_message(view=self)

    async def _on_pick_offer(self, interaction: discord.Interaction) -> None:
        self.offer_id = int(ui.selected_values(interaction)[0])
        if self._offer_select is not None:
            for opt in self._offer_select.options:
                opt.default = opt.value == str(self.offer_id)
        await interaction.response.edit_message(view=self)

    def _make_vote(self, yes: bool):
        async def callback(interaction: discord.Interaction) -> None:
            if not await approval_guard.feature_guard(interaction, self._guild_repo, "kyosai"):
                return
            if self.motion_id is None:
                return await ui.reply_error(interaction, "先に動議を選択肢から選んでください。", title="選んでください")
            gid = ui.guild_id_of(interaction)
            ok, result = self.svc.vote(gid, interaction.user.id, yes, self.motion_id)
            if not ok:
                return await ui.reply_error(interaction, format_failure(result), title="投票できません")
            assert not isinstance(result, Failure)
            m = self.svc.motion(gid, result)
            if m is not None and interaction.guild is not None:
                await _edit_open_post(interaction.guild, m)  # 告知の投稿も最新の票数に書き換える（ボタンは残す）
            await self._redraw(
                interaction,
                note=f"動議 #{result} に **{'賛成' if yes else '反対'}** を入れました（締切のときの口数で数えます）。",
            )

        return callback

    async def _on_accept(self, interaction: discord.Interaction) -> None:
        if not await approval_guard.feature_guard(interaction, self._guild_repo, "kyosai"):
            return
        if self.offer_id is None:
            return await ui.reply_error(interaction, "先に申し出を選択肢から選んでください。", title="選んでください")
        ok, result = self.svc.accept(ui.guild_id_of(interaction), interaction.user.id, self.offer_id)
        if not ok:
            return await ui.reply_error(interaction, format_failure(result), title="受諾できません")
        assert not isinstance(result, Failure)
        await self._redraw(
            interaction,
            note=f"<@{result['seller']}> から {result['units']:,}口 を {ui.pelica(result['price'])} で受け取りました"
            f"（売り手の手数料 {ui.pelica(result['fee'])}）。",
        )

    async def _on_cancel(self, interaction: discord.Interaction) -> None:
        # 取消は「手じまい」なので、機能が止まっていても使える（従来の /共済 取消 と同じ）
        if self.offer_id is None:
            return await ui.reply_error(interaction, "先に申し出を選択肢から選んでください。", title="選んでください")
        offer_id = self.offer_id
        if not self.svc.cancel(ui.guild_id_of(interaction), interaction.user.id, offer_id):
            return await ui.reply_error(interaction, "その申し出は見つかりません。", title="できません")
        await self._redraw(interaction, note=f"申し出 #{offer_id} を取り消しました。")

    async def _on_refresh(self, interaction: discord.Interaction) -> None:
        await self._redraw(interaction)
