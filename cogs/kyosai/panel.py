"""`/共済 状況` の口座・ガバナンスのパネルと、動議の告知投稿の画面部品（cogs/kyosai/cog.py から使う。#253）。

- パネル（`KyosaiPanel`）: `/共済 状況` は口座とガバナンスに専念する。Embed に自分の口・配当の見込みと履歴・
  封鎖状況・最良気配の 1 行サマリを出し、売買・詳細な気配板・待機入札の取消は `/共済 板`（cogs/kyosai/board_panel.py）
  から開ける旨を案内する。パネルの下には、帝愛の競りへの入札（ボタン → 金額モーダル）と、投票中の動議への
  賛成/反対（動議を選ぶと、ボタンつきの画面が開く）だけを出す（`/ペリカ 帝愛` の TeiaiPanel と同じ使い勝手。#191・#193）
- 自動の描き直し（#241）: 入札・投票が終わると、パネルを最新の状況で描き直す（更新ボタンはない）
- 告知投稿（`motion_embed` / `motion_view` / `MotionButton`）: 動議を出したときの賛成・反対ボタンつき投稿。
  再起動しても動くよう、動議の番号を custom_id に入れている

P2P 市場（気配板・半板の売買・待機入札の取消）は `/共済 板` 側（cogs/kyosai/board_panel.py）に分離した（#253）。
数字とルールは domain/kyosai.py、処理は services/kyosai.py。ここは画面の部品だけ（読み込まれる Cog ではない）。
"""

import logging
import math
import re
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, cast

import discord

from cogs.kyosai.board_panel import best_price_summary
from cogs.shared import approval_guard, logthrottle, ui
from cogs.shared.amount import reject_bad_amount, typed_amount
from cogs.shared.announce import announce_channel
from cogs.shared.bridges import IKyosaiVoteBridge, NoOpKyosaiVoteBridge
from cogs.shared.messages import format_failure
from domain import kyosai, p2p
from domain.errors import Failure
from domain.ports.contracts import KyosaiAuctionRow, KyosaiOfferAuctionResult, KyosaiStandbyBidRow, KyosaiStatus
from domain.ports.repos import IGuildRepo
from services.kyosai import KyosaiService

if TYPE_CHECKING:
    from cogs.shared.bot import CasinoBot

_log = logging.getLogger(__name__)


def _need_yes(circulating: int) -> int:
    """可決に要る賛成の口数の下限（流通口数 × 最低賛成率。切り上げ）。"""
    return math.ceil(circulating * kyosai.MOTION_MIN_YES_SHARE)


def status_embed(
    s: KyosaiStatus,
    own_frame_count: int = 0,
    *,
    depth: kyosai.DepthBoard | None = None,
    standby: Sequence[KyosaiStandbyBidRow] = (),
) -> discord.Embed:
    """`/共済 状況` の Embed。口座・配当・帝愛の競り・封鎖状況・動議に加え、最良気配の 1 行サマリと `/共済 板` への案内を出す（#253）。

    standby があれば、待機中（返金済み）競り入札の件数だけを出し、確認・取消は `/共済 板` へ案内する（#255）。
    """
    share = s["units"] / s["total"] if s["total"] else 0.0
    lock_note = f"（🔒 売り入札でロック中 {s['locked_units']:,}口）" if s["locked_units"] > 0 else ""
    lines = [
        f"あなたの口: **{s['units']:,}口**（全 {s['total']:,}口 の {share:.2%}）　持っている人 {s['holders']}人"
        f"　譲渡可能 **{s['transferable']:,}口**{lock_note}",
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
        f"最良気配: {best_price_summary(depth or kyosai.DepthBoard())}"
        "（気配板・売買は `/共済 板` で見られます・操作できます）",
        f"帝愛信託の上乗せ金利: **1日 {s['premium']:.2%}**",
    ]
    for m in s["motions"]:
        lines.append(
            f"🗳️ 動議 #{m['id']}: 上乗せ金利を **1日 {m['premium']:.2%}** にする　賛成 {m['yes']:,}口 / 反対 {m['no']:,}口"
            f"（可決には賛成 {_need_yes(s['circulating']):,}口 以上も必要。締切 <t:{int(m['closes'])}:R>。下の選択肢から動議を選ぶと投票できます）"
        )
    if own_frame_count > 0:
        lines.append(f"📤 あなたのオファー枠: **{own_frame_count}件**（`/共済 オファー` で追加・編集・削除）")
    if standby:
        lines.append(f"⏳ 待機中の競り入札（返金済み）: **{len(standby)}件**（一覧と取消は `/共済 板` でできます）")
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


def panel_embed(svc: KyosaiService, guild_id: int, uid: int) -> discord.Embed:
    """`/共済 状況` の画面（値は KyosaiService から集めて Embed にする）。P2P 市場は `/共済 板` 側。"""
    own_count = _count_frames(svc.offer_frames(guild_id, uid))
    s = svc.status(guild_id, uid)
    return status_embed(s, own_count, depth=svc.depth_board(guild_id, uid), standby=svc.standby_bids(guild_id, uid))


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
    if event.get("side") in (
        kyosai.SIDE_BAND,
        kyosai.SIDE_BAND_ABS,
    ):  # 両建て band / band_abs 競り盤（#239 Phase B・#302）
        if event["status"] == "settled":
            winners = "、".join(
                f"<@{w['buyer']}> {w['units']:,}口（単価 {ui.pelica(w['unit_price'])}）" for w in event["winners"][:5]
            )
            if len(event["winners"]) > 5:
                winners += f" ほか {len(event['winners']) - 5}名"
            return (
                "🔨 共済オファーバンド競りの結果",
                f"<@{event['seller']}> のバンド競り盤 **#{event['frame_id']}** で同時ネッティングにより合計 "
                f"**{event['sold_units']:,}口**（総額 {ui.pelica(event['total'])}・手数料 {ui.pelica(event['fee'])}）が約定しました。\n約定: {winners}",
            )
        if (
            event["status"] == "cancelled"
            and event["refunded_bids"] > 0
            and event["target_kind"] == kyosai.TARGET_PUBLIC
        ):
            return (
                "⚠️ 共済オファーバンド競りの中止",
                f"<@{event['seller']}> のバンド競り盤 **#{event['frame_id']}** は約定に至らなかったため自動取り消しとなりました"
                "（預かり金の返金・譲渡ロックの解除は済んでいます）。",
            )
        return None
    if event.get("side") == kyosai.SIDE_BUY:  # 逆競り（買い枠の競り。#239）
        if event["status"] == "settled":
            sellers = "、".join(
                f"<@{w['buyer']}> {w['units']:,}口（希望売却単価 {ui.pelica(w['unit_price'])}）"
                for w in event["winners"][:5]
            )
            if len(event["winners"]) > 5:
                sellers += f" ほか {len(event['winners']) - 5}名"
            return (
                "🔨 共済オファー逆競りの結果",
                f"<@{event['seller']}> の逆競りオファー **#{event['frame_id']}** で合計 **{event['sold_units']:,}口** "
                f"（支払い総額 {ui.pelica(event['total'])}・手数料 {ui.pelica(event['fee'])}）が買い約定しました。\n売り手: {sellers}",
            )
        if (
            event["status"] == "cancelled"
            and event["refunded_bids"] > 0
            and event["target_kind"] == kyosai.TARGET_PUBLIC
        ):
            return (
                "⚠️ 共済オファー逆競りの中止",
                f"<@{event['seller']}> の逆競りオファー **#{event['frame_id']}** は有効な売り入札が 0件 となったため"
                "自動取り消しとなりました（ロック中だった口数はすべて解除済みです）。",
            )
        return None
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
    """`/共済 状況` のパネルの下の部品（押せるのはコマンドを使った本人だけ。#253）。

    口座・ガバナンス専用。競りが出ていれば「入札する」（モーダルで金額）、投票中の動議があれば動議を選ぶと開く画面の
    「賛成・反対」で投票できる。P2P の売買・気配板・待機入札の取消は `/共済 板` のパネル（BoardPanel）で行う。ID を手で打つ必要はない。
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
        s = svc.status(guild_id, uid)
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

    def _rebuild(self) -> "KyosaiPanel":
        return KyosaiPanel(self.svc, self._guild_repo, self.uid, self.guild_id)

    async def _redraw(self, interaction: discord.Interaction, *, notice: discord.Embed | None = None) -> None:
        """パネルを最新の状況で描き直す（notice があれば本人だけに知らせる）。

        パネルのボタンや、パネルのボタンから開いたモーダルの送信から呼ぶ（どちらも edit_message でパネルを直せる）。
        """
        gid = ui.guild_id_of(interaction)
        rebuilt = self._rebuild()
        await interaction.response.edit_message(embed=panel_embed(self.svc, gid, self.uid), view=rebuilt)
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
        await origin.edit_original_response(embed=panel_embed(self.svc, gid, self.uid), view=rebuilt)
        await popup.response.edit_message(
            content=f"動議 #{result} に **{'賛成' if yes else '反対'}** を入れました（締切のときの口数で数えます）。",
            embed=None,
            view=None,
        )
