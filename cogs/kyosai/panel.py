"""`/共済 状況` のパネルと、動議の告知投稿の画面部品（cogs/kyosai/cog.py から使う）。

- パネル（`KyosaiPanel`）: 状況の Embed の下に、帝愛の競りへの入札（ボタン → 金額モーダル）・投票中の動議への
  賛成/反対（動議を選ぶと、ボタンつきの画面が開く）・買えるオファー枠からの分割購入（選択肢 + ボタン → 口数モーダル）を出し、
  ID の手打ちなしでその場から操作できる（`/ペリカ 帝愛` の TeiaiPanel と同じ使い勝手。#191・#193）
- 半板（#234）: 「📥 買う板」（売り枠の一覧）と「📤 売る板」（買い枠の一覧）のタブで切り替え、片側だけを出す。
  口を持っていない人には「売る」側がないので、「📤 売る板」のタブを出さない
- 気配板（#252）: 「📊 気配板」のタブで、全員公開・定価の枠を単価ごとに合算した上下 N 本の気配を等幅で出す（操作の選択肢は出さない）。
  サーバー共通の相場観なので、口を持っていない人にも出す
- 自動の描き直し（#241）: 入札・購入・売却・投票・タブ切替が終わると、パネルを最新の状況で描き直す（更新ボタンはない）。
  ほかの人の出品や入札を取り込みたいときは、選んでいるタブをもう一度押す
- 待機入札（#255）: 押し出されて返金済みの競り入札（standby）があるとき、Embed に一覧を出し、row 2 の
  「↩️ 待機入札を取消」Select（選ぶとその場でキャンセル）を出す
- 告知投稿（`motion_embed` / `motion_view` / `MotionButton`）: 動議を出したときの賛成・反対ボタンつき投稿。
  再起動しても動くよう、動議の番号を custom_id に入れている

数字とルールは domain/kyosai.py、処理は services/kyosai.py。ここは画面の部品だけ（読み込まれる Cog ではない）。
"""

import logging
import math
import re
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal, cast

import discord

from cogs.shared import approval_guard, logthrottle, ui
from cogs.shared.amount import optional_amount, reject_bad_amount, typed_amount
from cogs.shared.announce import announce_channel
from cogs.shared.bridges import IKyosaiVoteBridge, NoOpKyosaiVoteBridge
from cogs.shared.messages import format_failure
from domain import kyosai, p2p
from domain.errors import Failure
from domain.ports.contracts import (
    KyosaiAuctionRow,
    KyosaiBuyableOffer,
    KyosaiOfferAuctionResult,
    KyosaiOfferBidResult,
    KyosaiSellableOffer,
    KyosaiStandbyBidRow,
    KyosaiStatus,
)
from domain.ports.repos import IGuildRepo
from services.kyosai import KyosaiService

if TYPE_CHECKING:
    from cogs.shared.bot import CasinoBot

_log = logging.getLogger(__name__)

PanelTab = Literal["buy", "sell", "depth"]  # 📥 買う板（売り枠の一覧）/ 📤 売る板（買い枠の一覧）/ 📊 気配板（#252）
TAB_DEPTH: PanelTab = "depth"


def _need_yes(circulating: int) -> int:
    """可決に要る賛成の口数の下限（流通口数 × 最低賛成率。切り上げ）。"""
    return math.ceil(circulating * kyosai.MOTION_MIN_YES_SHARE)


def _format_offer_line(o: KyosaiBuyableOffer) -> str:
    badge = "🎯 あなた宛て" if o["target_kind"] == kyosai.TARGET_USER else "🌐 全員公開"
    if not o["auction"]:
        tag = "⚡即決バイアウト・" if o["buyout_of_id"] is not None else ""
        return (
            f"📥 オファー #{o['id']}（{tag}{badge}）: <@{o['seller']}> から 最大 **{o['effective_units']:,}口** ・"
            f"単価 {ui.pelica(o['unit_price'])}（期限 <t:{int(o['expiration'])}:R>・下の「購入する」から）"
        )
    board_note = f"・親競り盤 #{o['board_id']}" if o["board_id"] is not None and o["board_id"] != o["id"] else ""
    if o["top_bids"]:
        tops = " / ".join(f"{b['unit_price']:,}×{b['units']:,}口" for b in o["top_bids"][:3])
        bid_note = f"　入札 {o['bid_count']}件（上位: {tops}）"
    else:
        bid_note = "　まだ入札なし"
    req_note = f"・最低入札 {ui.pelica(o['min_bid_unit_price'])}" if o["min_bid_unit_price"] > o["unit_price"] else ""
    exp_note = f"締切 <t:{int(o['board_expiration'])}:R>" + (
        f"（枠受付 <t:{int(o['expiration'])}:R>）" if o["expiration"] < o["board_expiration"] else ""
    )
    return (
        f"🔨 競りオファー #{o['id']}（{badge}{board_note}）: <@{o['seller']}> から 最大 **{o['effective_units']:,}口** ・"
        f"最低単価 {ui.pelica(o['unit_price'])}{req_note}{bid_note}（{exp_note}・下の「競りに入札」から）"
    )


def _format_sellable_line(o: KyosaiSellableOffer) -> str:
    badge = "🎯 あなた宛て" if o["target_kind"] == kyosai.TARGET_USER else "🌐 全員公開"
    return (
        f"📤 買いオファー #{o['id']}（{badge}）: <@{o['buyer']}> が 最大 **{o['effective_units']:,}口** を"
        f"単価 {ui.pelica(o['unit_price'])} で買います（期限 <t:{int(o['expiration'])}:R>・下の「売却する」から）"
    )


def _format_standby_line(b: KyosaiStandbyBidRow) -> str:
    """待機中（返金済み standby）の競り入札の1行（#255）。"""
    badge = "🎯 あなた宛て" if b["board_target_kind"] == kyosai.TARGET_USER else "🌐 全員公開"
    return (
        f"⏳ 競り盤 #{b['board_frame_id']}（{badge}）: <@{b['seller']}> の盤へ 単価 {ui.pelica(b['unit_price'])} × "
        f"**{b['units']:,}口**（締切 <t:{int(b['board_expiration'])}:R>・預かり金なしで待機中）"
    )


_DEPTH_RULE = "─" * 30


def _depth_row(ask: str, price: str, bid: str) -> str:
    return f"{ask:>7} | {price:>10} | {bid:>7}".rstrip()


def _depth_price(level: kyosai.DepthLevel) -> str:
    return f"@{level.unit_price:,}" + ("*" if level.mine else " ")


def depth_lines(board: kyosai.DepthBoard) -> list[str]:
    """気配板（#252）の行。売りは高い順に上から並べて最良売りを区切り線の直上に、買いは最良買いを直下に置く。"""
    if not board.asks and not board.bids:
        return ["（いまは全員公開・定価のオファーがありません）"]
    rows = ["```text", " 売口数 |    価格    |  買口数"]
    rows += [_depth_row(f"{lv.units:,}", _depth_price(lv), "") for lv in reversed(board.asks)] or ["（売り気配なし）"]
    rows.append(_DEPTH_RULE)
    rows += [_depth_row("", _depth_price(lv), f"{lv.units:,}") for lv in board.bids] or ["（買い気配なし）"]
    rows.append("```")
    spread = board.spread()
    if spread is not None:
        best = f"最良売り @{board.asks[0].unit_price:,} ／ 最良買い @{board.bids[0].unit_price:,}"
        rows.append(best + (f" ／ 差 {spread:,}" if spread > 0 else " ／ 交差しています"))
    return rows


def status_embed(
    s: KyosaiStatus,
    buyable: Sequence[KyosaiBuyableOffer],
    own_frame_count: int = 0,
    *,
    side: PanelTab = "buy",
    sellable: Sequence[KyosaiSellableOffer] = (),
    depth: kyosai.DepthBoard | None = None,
    standby: Sequence[KyosaiStandbyBidRow] = (),
) -> discord.Embed:
    """`/共済 状況` の Embed。side が buy なら売り枠（買える枠）を、sell なら買い枠（売れる枠）を、depth なら気配板を出す。

    standby があれば、自分の待機中（返金済み）競り入札の一覧も末尾に出す（#255）。
    """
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
        "口の売買（オファー）: "
        + ("🔒 **停止中**（準備率が低いか、破産猶予中の人がいます）" if s["locked"] else "🟢 できます"),
        f"帝愛信託の上乗せ金利: **1日 {s['premium']:.2%}**",
    ]
    for m in s["motions"]:
        lines.append(
            f"🗳️ 動議 #{m['id']}: 上乗せ金利を **1日 {m['premium']:.2%}** にする　賛成 {m['yes']:,}口 / 反対 {m['no']:,}口"
            f"（可決には賛成 {_need_yes(s['circulating']):,}口 以上も必要。締切 <t:{int(m['closes'])}:R>。下の選択肢から動議を選ぶと投票できます）"
        )
    if own_frame_count > 0:
        lines.append(f"📤 あなたのオファー枠: **{own_frame_count}件**（`/共済 オファー` で追加・編集・削除）")
    if side == TAB_DEPTH:
        lines.append(
            f"**📊 気配板**（全員公開・定価の枠を単価ごとに合算。売り・買い 各{kyosai.DEPTH_LEVELS}本まで。"
            "`*` はあなたの枠を含む単価）"
        )
        lines += depth_lines(depth or kyosai.DepthBoard())
    elif side == "sell":
        lines.append("**📤 売る**（あなたに見える買いオファー。あなた宛てが先、その下は高い順）")
        lines += [_format_sellable_line(o) for o in sellable[:25]] or ["（いまはありません）"]
    else:
        if s["units"] > 0:
            lines.append("**📥 買う**（あなたに見える売りオファー。あなた宛てが先、その下は安い順）")
        lines += [_format_offer_line(o) for o in buyable]
    if standby:
        lines.append(
            f"**⏳ 待機中の競り入札（返金済み）: {len(standby)}件**（増枠・上位取消時は締切で繰り上がることがあります。"
            "下の「↩️ 待機入札を取消」からいつでも取消できます）"
        )
        lines += [_format_standby_line(b) for b in standby[:5]]
        if len(standby) > 5:
            lines.append(f"（ほか {len(standby) - 5}件あります）")
    embed = ui.embed("🏛️ 帝愛共済", "\n".join(lines))
    embed.set_footer(
        text="共済は帝愛銀行の最後の砦です。平時は余剰から配当を受け、信託でも払えない損失が出たときは口数に応じて負担します（足りなければ借金）。"
    )
    return embed


def _count_frames(frames: Sequence[kyosai.OfferFrame]) -> int:
    total = 0
    for f in frames:
        total += 1 + _count_frames(f.children)
    return total


def panel_embed(svc: KyosaiService, guild_id: int, uid: int, side: PanelTab = "buy") -> discord.Embed:
    """`/共済 状況` の画面（値は KyosaiService から集めて Embed にする）。口がなければ「売る」側は出さない。"""
    own_count = _count_frames(svc.offer_frames(guild_id, uid))
    s = svc.status(guild_id, uid)
    standby = svc.standby_bids(guild_id, uid)
    if side == TAB_DEPTH:
        return status_embed(s, (), own_count, side=side, depth=svc.depth_board(guild_id, uid), standby=standby)
    if side == "sell" and s["units"] > 0:
        return status_embed(s, (), own_count, side=side, sellable=svc.sellable_offers(guild_id, uid), standby=standby)
    return status_embed(s, svc.buyable_offers(guild_id, uid), own_count, standby=standby)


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


def offer_auction_post(event: KyosaiOfferAuctionResult) -> tuple[str, str] | None:
    """オファー枠競りの締切精算・自動取消の告知メッセージを組み立てる。"""
    if event["status"] == "settled":
        winners = "、".join(
            f"<@{w['buyer']}> {w['units']:,}口（単価 {ui.pelica(w['unit_price'])}）" for w in event["winners"][:5]
        )
        if len(event["winners"]) > 5:
            winners += f" ほか {len(event['winners']) - 5}名"
        return (
            "🔨 共済オファー競りの結果",
            f"<@{event['seller']}> のオファー競り **#{event['frame_id']}** で合計 **{event['sold_units']:,}口** "
            f"（総額 {ui.pelica(event['total'])}）が約定しました。\n落札者: {winners}",
        )
    if event["status"] == "cancelled" and event["refunded_bids"] > 0 and event["target_kind"] == kyosai.TARGET_PUBLIC:
        return (
            "⚠️ 共済オファー競りの中止",
            f"<@{event['seller']}> のオファー競り **#{event['frame_id']}** は有効残口数が 0口 となったため自動取り消しとなりました"
            "（全入札者の預かり金を全額返金済み）。",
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


class BuyOfferModal(discord.ui.Modal):
    """オファー枠からの分割購入口数の入力。"""

    def __init__(self, panel: "KyosaiPanel", offer: KyosaiBuyableOffer):
        super().__init__(title=f"🛒 オファー #{offer['id']} を購入")
        self.panel = panel
        self.offer = offer
        self.units: discord.ui.TextInput[BuyOfferModal] = discord.ui.TextInput(
            label=f"購入口数（1〜{offer['effective_units']:,}口）",
            default=str(offer["effective_units"]),
            required=False,
            max_length=10,
        )
        self.add_item(self.units)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        ok, units = optional_amount(self.units.value or "")
        if not ok:
            await reject_bad_amount(interaction)
            return
        qty = self.offer["effective_units"] if units is None else units
        await self.panel.do_buy(interaction, self.offer["id"], qty)


class SellOfferModal(discord.ui.Modal):
    """買いオファーへ売る口数の入力。"""

    def __init__(self, panel: "KyosaiPanel", offer: KyosaiSellableOffer, max_units: int):
        super().__init__(title=f"🏷️ 買いオファー #{offer['id']} に売る")
        self.panel = panel
        self.offer = offer
        self.max_units = max_units
        self.units: discord.ui.TextInput[SellOfferModal] = discord.ui.TextInput(
            label=f"売る口数（1〜{max_units:,}口）",
            default=str(max_units),
            required=False,
            max_length=10,
        )
        self.add_item(self.units)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        ok, units = optional_amount(self.units.value or "")
        if not ok:
            await reject_bad_amount(interaction)
            return
        qty = self.max_units if units is None else units
        await self.panel.do_sell(interaction, self.offer["id"], qty)


class BidOfferModal(discord.ui.Modal):
    """競りオファー枠への（単価 × 希望口数）入札入力。"""

    def __init__(self, panel: "KyosaiPanel", offer: KyosaiBuyableOffer):
        super().__init__(title=f"🔨 競りオファー #{offer['id']} に入札")
        self.panel = panel
        self.offer = offer
        self.unit_price: discord.ui.TextInput[BidOfferModal] = discord.ui.TextInput(
            label=f"入札単価（{offer['min_bid_unit_price']:,}ペリカ/口 以上）",
            default=str(offer["min_bid_unit_price"]),
            required=True,
            max_length=12,
        )
        self.units: discord.ui.TextInput[BidOfferModal] = discord.ui.TextInput(
            label=f"希望口数（1〜{offer['effective_units']:,}口）",
            default=str(offer["effective_units"]),
            required=False,
            max_length=10,
        )
        self.add_item(self.unit_price)
        self.add_item(self.units)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        unit_price = typed_amount(self.unit_price.value)
        ok_u, units = optional_amount(self.units.value or "")
        if unit_price is None or not ok_u:
            await reject_bad_amount(interaction)
            return
        qty = self.offer["effective_units"] if units is None else units
        await self.panel.do_bid_offer(interaction, self.offer["id"], unit_price, qty)


class MotionVoteView(ui.OwnerView):
    """動議を選んだあとに開く、本人だけの賛成・反対の画面（Modal はボタンを持てないので ephemeral の View にする）。"""

    def __init__(self, panel: "KyosaiPanel", origin: discord.Interaction, motion_id: int):
        super().__init__(
            panel.uid,
            timeout=120,
            owner_message="この画面を使えるのは、コマンドを使った本人だけです。",
        )
        self.panel, self.origin, self.motion_id = panel, origin, motion_id
        for yes in (True, False):
            button: discord.ui.Button[MotionVoteView] = discord.ui.Button(
                label="賛成" if yes else "反対",
                emoji="👍" if yes else "👎",
                style=discord.ButtonStyle.success if yes else discord.ButtonStyle.danger,
            )
            button.callback = self._make_vote(yes)
            self.add_item(button)

    def _make_vote(self, yes: bool):
        async def callback(interaction: discord.Interaction) -> None:
            if not await approval_guard.feature_guard(interaction, self.panel._guild_repo, "kyosai"):
                return
            await self.panel.do_vote(interaction, self.origin, self.motion_id, yes)

        return callback


class KyosaiPanel(ui.OwnerView):
    """`/共済 状況` のパネルの下の部品（押せるのはコマンドを使った本人だけ）。

    競りが出ていれば「入札する」（モーダルで金額）、投票中の動議があれば動議を選ぶと開く画面の「賛成・反対」で投票、
    自分が買える/入札できるオファー枠があれば選んで「購入する」または「競りに入札」。ID を手で打つ必要はない。
    自分の待機中（返金済み standby）の競り入札があれば row 2 の Select からその場で取消できる（#255）。
    """

    def __init__(self, svc: KyosaiService, guild_repo: IGuildRepo, uid: int, guild_id: int, side: PanelTab = "buy"):
        super().__init__(
            uid,
            timeout=300,
            owner_message="この画面を使えるのは、コマンドを使った本人だけです。",
        )
        self.svc = svc
        self._guild_repo = guild_repo
        self.uid = uid
        self.guild_id = guild_id
        self.offer_id: int | None = None
        self._offer_select: discord.ui.Select[Any] | None = None
        self._offers_by_id: dict[int, KyosaiBuyableOffer] = {}
        self._buy_btn: discord.ui.Button[Any] | None = None
        self._offer_bid_btn: discord.ui.Button[Any] | None = None
        self._sellable_by_id: dict[int, KyosaiSellableOffer] = {}
        self._standby_by_id: dict[int, KyosaiStandbyBidRow] = {}
        s = svc.status(guild_id, uid)
        self.my_units = s["units"]
        # 選んでいるタブ（口がなければ売る板は選べない。気配板は口がなくても見られる）
        self.side: PanelTab = "buy" if side == "sell" and s["units"] <= 0 else side
        if s["auction"] is not None:
            bid = discord.ui.Button(label="🔨 入札する", style=discord.ButtonStyle.success, row=0)
            bid.callback = self._on_bid
            self.add_item(bid)
        motions = s["motions"]
        if motions:
            motion_select = discord.ui.Select(
                placeholder="動議を選ぶと、投票の画面が開きます",
                options=[
                    discord.SelectOption(
                        label=f"🗳️ 動議 #{m['id']}: 上乗せ金利 1日 {m['premium']:.2%}（賛成 {m['yes']:,} / 反対 {m['no']:,}口）"[
                            :100
                        ],
                        value=str(m["id"]),
                    )
                    for m in motions[:25]
                ],
                row=1,
            )
            motion_select.callback = self._on_pick_motion
            self.add_item(motion_select)
        if self.side == "sell":
            self._add_sell_side(svc.sellable_offers(guild_id, uid))
        elif self.side == "buy":
            self._add_buy_side(svc.buyable_offers(guild_id, uid))
        standby = svc.standby_bids(guild_id, uid)
        if standby:
            # row 2 は空き行: 待機中（返金済み）入札の取消 Select（選ぶとその場でキャンセル。#255）
            self._standby_by_id = {b["id"]: b for b in standby}
            standby_select = discord.ui.Select(
                placeholder="↩️ 待機入札を取消（選ぶと取り消します）",
                options=[
                    discord.SelectOption(
                        label=(
                            f"⏳ 盤 #{b['board_frame_id']} 単価 {ui.pelica(b['unit_price'])}×{b['units']:,}口"
                            f"（締切 <t:{int(b['board_expiration'])}:R>）"
                        )[:100],
                        value=str(b["id"]),
                    )
                    for b in standby[:25]
                ],
                row=2,
            )
            standby_select.callback = self._on_pick_standby_cancel
            self.add_item(standby_select)
        tabs: tuple[tuple[PanelTab, str], ...] = (
            ("buy", "📥 買う板"),
            ("sell", "📤 売る板"),
            (TAB_DEPTH, "📊 気配板"),
        )
        for tab_side, label in tabs:
            if tab_side == "sell" and s["units"] <= 0:
                continue  # 口がなければ売れないので、売る板のタブは出さない
            selected = tab_side == self.side
            tab = discord.ui.Button(
                label=label,
                style=discord.ButtonStyle.primary if selected else discord.ButtonStyle.secondary,
                row=0,
            )
            tab.callback = self._make_tab(tab_side)
            self.add_item(tab)

    def _add_sell_side(self, sellable: list[KyosaiSellableOffer]) -> None:
        """売り手向けの半板: 買いオファーの選択肢と「売却する」ボタン。"""
        if not sellable:
            return
        self._sellable_by_id = {o["id"]: o for o in sellable}
        self.offer_id = sellable[0]["id"]
        offer_select = discord.ui.Select(
            placeholder="売る相手の買いオファーを選ぶ",
            options=[
                discord.SelectOption(
                    label=(
                        f"{'🎯' if o['target_kind'] == kyosai.TARGET_USER else '🌐'} #{o['id']} "
                        f"最大 {o['effective_units']:,}口 単価 {ui.pelica(o['unit_price'])}"
                    )[:100],
                    value=str(o["id"]),
                    default=o["id"] == self.offer_id,
                )
                for o in sellable[:25]
            ],
            row=3,
        )
        offer_select.callback = self._on_pick_offer
        self.add_item(offer_select)
        self._offer_select = offer_select
        sell = discord.ui.Button(label="🏷️ 売却する", style=discord.ButtonStyle.success, row=4)
        sell.callback = self._on_sell
        self.add_item(sell)

    def _add_buy_side(self, buyable: list[KyosaiBuyableOffer]) -> None:
        """買い手向けの半板: 売りオファーの選択肢と「購入する」「競りに入札」ボタン。"""
        if buyable:
            self._offers_by_id = {o["id"]: o for o in buyable}
            first = buyable[0]
            self.offer_id = first["id"]
            offer_select = discord.ui.Select(
                placeholder="購入・入札するオファーを選ぶ",
                options=[
                    discord.SelectOption(
                        label=self._offer_label(o)[:100], value=str(o["id"]), default=o["id"] == self.offer_id
                    )
                    for o in buyable[:25]
                ],
                row=3,
            )
            offer_select.callback = self._on_pick_offer
            self.add_item(offer_select)
            self._offer_select = offer_select
            if any(not o["auction"] for o in buyable):
                buy = discord.ui.Button(
                    label="🛒 購入する", style=discord.ButtonStyle.success, disabled=first["auction"], row=4
                )
                buy.callback = self._on_buy
                self.add_item(buy)
                self._buy_btn = buy
            if any(o["auction"] for o in buyable):
                offer_bid = discord.ui.Button(
                    label="🔨 競りに入札", style=discord.ButtonStyle.primary, disabled=not first["auction"], row=4
                )
                offer_bid.callback = self._on_bid_offer
                self.add_item(offer_bid)
                self._offer_bid_btn = offer_bid

    def _offer_label(self, o: KyosaiBuyableOffer) -> str:
        if o["auction"]:
            mark = "🎯" if o["target_kind"] == kyosai.TARGET_USER else "🌐"
            top = o["top_bids"][0]["unit_price"] if o["top_bids"] else o["unit_price"]
            return f"🔨{mark} #{o['id']} 最大{o['effective_units']:,}口 最低@{o['min_bid_unit_price']:,} (最高@{top:,})"
        mark = "⚡" if o["buyout_of_id"] is not None else ("🎯" if o["target_kind"] == kyosai.TARGET_USER else "🌐")
        return f"{mark} #{o['id']} 最大 {o['effective_units']:,}口 単価 {ui.pelica(o['unit_price'])}"

    def _rebuild(self) -> "KyosaiPanel":
        return KyosaiPanel(self.svc, self._guild_repo, self.uid, self.guild_id, self.side)

    async def _redraw(self, interaction: discord.Interaction, *, notice: discord.Embed | None = None) -> None:
        """パネルを最新の状況で描き直す（notice があれば本人だけに知らせる）。

        パネルのボタンや、パネルのボタンから開いたモーダルの送信から呼ぶ（どちらも edit_message でパネルを直せる）。
        """
        gid = ui.guild_id_of(interaction)
        rebuilt = self._rebuild()
        await interaction.response.edit_message(embed=panel_embed(self.svc, gid, self.uid, rebuilt.side), view=rebuilt)
        if notice is not None:
            await interaction.followup.send(embed=notice, ephemeral=True)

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
        await self._redraw(
            interaction,
            notice=ui.ok_embed(
                "🔨 入札しました",
                f"共済の口 **{result['units']:,}口** に {ui.pelica(amount)} で入札しました（締切 <t:{int(result['ends'])}:R>）。\n"
                "入札額は預かります。ほかの人に上回られたら、手元に戻ります。",
            ),
        )
        await self._announce_bid(interaction, result, amount)

    async def _announce_bid(self, interaction: discord.Interaction, auction: KyosaiAuctionRow, amount: int) -> None:
        """入札を、告知チャンネルに知らせる（パネルは本人にしか見えないので、ほかの人が競りに気づけるように）。"""
        guild = interaction.guild
        channel = announce_channel(guild, self._guild_repo) if guild is not None else None
        if guild is None or channel is None:
            return
        try:
            await ui.send_channel(
                channel,
                embed=ui.embed(
                    "🔨 帝愛共済の競りに入札がありました",
                    f"共済の口 **{auction['units']:,}口** に、<@{interaction.user.id}> が **{ui.pelica(amount)}** で入札しました"
                    f"（締切 <t:{int(auction['ends'])}:R>）。\n"
                    "`/共済 状況` のパネルの「入札する」ボタンで、もっと高く入札できます。",
                ),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException as exc:
            logthrottle.warn(("kyosai-bid", guild.id), f"共済の入札を告知できません: guild={guild.id}: {exc!r}")

    async def _on_pick_motion(self, interaction: discord.Interaction) -> None:
        """動議を選んだ瞬間に、その動議の賛成・反対ボタンつきの画面を本人だけに開く（パネルは動かさない）。"""
        if not await approval_guard.feature_guard(interaction, self._guild_repo, "kyosai"):
            return
        motion_id = int(ui.selected_values(interaction)[0])
        m = self.svc.motion(ui.guild_id_of(interaction), motion_id)
        if m is None or m["status"] != "open":
            return await ui.reply_error(interaction, "その動議はもう締め切られています。", title="投票できません")
        await interaction.response.defer()  # パネルの選択状態は変えず、あとで元のパネルを描き直せるようにする
        await interaction.followup.send(
            embed=motion_embed(m), view=MotionVoteView(self, interaction, motion_id), ephemeral=True
        )

    async def do_vote(self, popup: discord.Interaction, origin: discord.Interaction, motion_id: int, yes: bool) -> None:
        """投票画面のボタンから呼ばれる。告知の投稿と元のパネルを最新の票数に直し、投票画面は閉じる。"""
        gid = ui.guild_id_of(popup)
        ok, result = self.svc.vote(gid, popup.user.id, yes, motion_id)
        if not ok:
            return await ui.reply_error(popup, format_failure(result), title="投票できません")
        assert not isinstance(result, Failure)
        m = self.svc.motion(gid, result)
        if m is not None and popup.guild is not None:
            await _edit_open_post(popup.guild, m)  # 告知の投稿も最新の票数に書き換える（ボタンは残す）
        rebuilt = self._rebuild()
        await origin.edit_original_response(embed=panel_embed(self.svc, gid, self.uid, rebuilt.side), view=rebuilt)
        await popup.response.edit_message(
            content=f"動議 #{result} に **{'賛成' if yes else '反対'}** を入れました（締切のときの口数で数えます）。",
            embed=None,
            view=None,
        )

    async def _on_pick_offer(self, interaction: discord.Interaction) -> None:
        self.offer_id = int(ui.selected_values(interaction)[0])
        if self._offer_select is not None:
            for opt in self._offer_select.options:
                opt.default = opt.value == str(self.offer_id)
        picked = self._offers_by_id.get(self.offer_id)
        if picked is not None:
            if self._buy_btn is not None:
                self._buy_btn.disabled = picked["auction"]
            if self._offer_bid_btn is not None:
                self._offer_bid_btn.disabled = not picked["auction"]
        await interaction.response.edit_message(view=self)

    async def _on_pick_standby_cancel(self, interaction: discord.Interaction) -> None:
        """row 2 の「↩️ 待機入札を取消」Select。選んだ自分の standby 入札をその場でキャンセルして描き直す（#255）。"""
        if not await approval_guard.feature_guard(interaction, self._guild_repo, "kyosai"):
            return
        bid_id = int(ui.selected_values(interaction)[0])
        gid = ui.guild_id_of(interaction)
        ok, result = self.svc.cancel_standby_bid(gid, self.uid, bid_id)
        if not ok:
            return await ui.reply_error(interaction, format_failure(result), title="取消できません")
        assert not isinstance(result, Failure)
        await self._redraw(
            interaction,
            notice=ui.ok_embed(
                "↩️ 待機入札を取り消しました",
                f"競り盤 **#{result}** の待機入札（入札 #{bid_id}）を取り消しました。"
                "預かり金はすでに全額返金済みのため、残高は変わりません。",
            ),
        )

    async def _on_buy(self, interaction: discord.Interaction) -> None:
        if not await approval_guard.feature_guard(interaction, self._guild_repo, "kyosai"):
            return
        if self.offer_id is None:
            return await ui.reply_error(interaction, "先にオファーを選択肢から選んでください。", title="選んでください")
        gid = ui.guild_id_of(interaction)
        target_id = self.offer_id
        offer = next((o for o in self.svc.buyable_offers(gid, self.uid) if o["id"] == target_id), None)
        if offer is None:
            return await ui.reply_error(
                interaction,
                "そのオファー枠はもう見つかりません（期限切れか、売り切れか、取り消されました）。",
                title="購入できません",
            )
        if offer["auction"]:
            return await ui.reply_error(
                interaction,
                "この枠は競り形式です。「🔨 競りに入札」ボタンから入札してください。",
                title="購入できません",
            )
        await interaction.response.send_modal(BuyOfferModal(self, offer))

    async def _on_bid_offer(self, interaction: discord.Interaction) -> None:
        if not await approval_guard.feature_guard(interaction, self._guild_repo, "kyosai"):
            return
        if self.offer_id is None:
            return await ui.reply_error(
                interaction, "先に競りオファーを選択肢から選んでください。", title="選んでください"
            )
        gid = ui.guild_id_of(interaction)
        target_id = self.offer_id
        offer = next((o for o in self.svc.buyable_offers(gid, self.uid) if o["id"] == target_id), None)
        if offer is None:
            return await ui.reply_error(
                interaction,
                "そのオファー枠はもう見つかりません（期限切れか、残口0か、取り消されました）。",
                title="入札できません",
            )
        if not offer["auction"]:
            return await ui.reply_error(
                interaction,
                "この枠は定価オファーです。「🛒 購入する」ボタンから購入してください。",
                title="入札できません",
            )
        await interaction.response.send_modal(BidOfferModal(self, offer))

    async def do_buy(self, interaction: discord.Interaction, frame_id: int, units: int) -> None:
        """モーダルから渡された口数でオファー枠から分割購入する。"""
        ok, result = self.svc.buy_offer(ui.guild_id_of(interaction), interaction.user.id, frame_id, units)
        if not ok:
            return await ui.reply_error(interaction, format_failure(result), title="購入できません")
        assert not isinstance(result, Failure)
        await self._redraw(
            interaction,
            notice=ui.ok_embed(
                "🛒 購入完了",
                f"<@{result['seller']}> から **{result['units']:,}口** を {ui.pelica(result['total'])} で購入しました"
                f"（単価 {ui.pelica(result['unit_price'])}・売り手の手数料 {ui.pelica(result['fee'])}）。",
            ),
        )

    async def do_bid_offer(self, interaction: discord.Interaction, frame_id: int, unit_price: int, units: int) -> None:
        """モーダルから渡された（単価 × 希望口数）で競りオファー枠へ入札する。"""
        ok, result = self.svc.bid_offer(ui.guild_id_of(interaction), interaction.user.id, frame_id, unit_price, units)
        if not ok:
            return await ui.reply_error(interaction, format_failure(result), title="入札できません")
        assert not isinstance(result, Failure)
        pruned_note = (
            f"\n下回られた {result['pruned_count']}件 の下位入札は自動返金されました。"
            if result["pruned_count"]
            else ""
        )
        await self._redraw(
            interaction,
            notice=ui.ok_embed(
                "🔨 オファー競りに入札しました",
                f"<@{result['seller']}> のオファー競り盤 **#{result['board_id']}**（枠 #{result['frame_id']}）へ "
                f"単価 **{ui.pelica(result['unit_price'])} × {result['units']:,}口** で入札しました。\n"
                f"仮預かり金: **{ui.pelica(result['escrow'])}**（締切 <t:{int(result['board_expiration'])}:R>）。"
                f"{pruned_note}",
            ),
        )
        await self._announce_offer_bid(interaction, result)

    async def _announce_offer_bid(self, interaction: discord.Interaction, bid: KyosaiOfferBidResult) -> None:
        """全員公開の競り枠への入札を、告知チャンネルに知らせる（相手を限った競りは、関係のない人に見せない）。"""
        guild = interaction.guild
        if guild is None:
            return
        gid = ui.guild_id_of(interaction)
        stack, board = list(self.svc.offer_frames(gid, bid["seller"])), None
        while stack and board is None:  # 競り盤は子枠のこともあるので、木をたどって探す
            f = stack.pop()
            board = f if f.id == bid["board_id"] else None
            stack.extend(f.children)
        if board is None or board.target.kind != kyosai.TARGET_PUBLIC:
            return
        channel = announce_channel(guild, self._guild_repo)
        if channel is None:
            return
        try:
            await ui.send_channel(
                channel,
                embed=ui.embed(
                    "🔨 共済オファー競りに入札がありました",
                    f"<@{bid['seller']}> のオファー競り **#{bid['board_id']}** に、<@{bid['bidder']}> が "
                    f"単価 **{ui.pelica(bid['unit_price'])} × {bid['units']:,}口** で入札しました"
                    f"（締切 <t:{int(bid['board_expiration'])}:R>）。\n"
                    "`/共済 状況` のパネルの「🔨 競りに入札」から、もっと高い単価で入札できます。",
                ),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException as exc:
            logthrottle.warn(("kyosai-offer-bid", gid), f"共済オファー競りの入札を告知できません: guild={gid}: {exc!r}")

    def _make_tab(self, side: PanelTab):
        async def callback(interaction: discord.Interaction) -> None:
            """半板・気配板のタブ。選んでいるタブをもう一度押したときも、最新の状況で描き直す（更新ボタンの代わり）。"""
            self.side = side
            await self._redraw(interaction)

        return callback

    async def _on_sell(self, interaction: discord.Interaction) -> None:
        if not await approval_guard.feature_guard(interaction, self._guild_repo, "kyosai"):
            return
        if self.offer_id is None:
            return await ui.reply_error(
                interaction, "先に買いオファーを選択肢から選んでください。", title="選んでください"
            )
        gid = ui.guild_id_of(interaction)
        target_id = self.offer_id
        offer = next((o for o in self.svc.sellable_offers(gid, self.uid) if o["id"] == target_id), None)
        units = self.svc.status(gid, self.uid)["units"]
        if offer is None or units <= 0:
            return await ui.reply_error(
                interaction,
                "その買いオファーはもう見つかりません（期限切れか、買い手の残高が足りないか、取り消されました）。",
                title="売却できません",
            )
        await interaction.response.send_modal(SellOfferModal(self, offer, min(offer["effective_units"], units)))

    async def do_sell(self, interaction: discord.Interaction, frame_id: int, units: int) -> None:
        """モーダルから渡された口数で、買いオファーへ売る。"""
        ok, result = self.svc.sell_offer(ui.guild_id_of(interaction), interaction.user.id, frame_id, units)
        if not ok:
            return await ui.reply_error(interaction, format_failure(result), title="売却できません")
        assert not isinstance(result, Failure)
        await self._redraw(
            interaction,
            notice=ui.ok_embed(
                "🏷️ 売却完了",
                f"<@{result['buyer']}> へ **{result['units']:,}口** を {ui.pelica(result['total'])} で売りました"
                f"（単価 {ui.pelica(result['unit_price'])}・手数料 {ui.pelica(result['fee'])}・"
                f"受け取り {ui.pelica(result['total'] - result['fee'])}）。",
            ),
        )
