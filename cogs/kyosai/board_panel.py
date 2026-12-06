"""`/共済 板` の P2P 市場パネル（cogs/kyosai/cog.py から使う。#253）。

- パネル（`BoardPanel`）: 気配板（全員公開・定価の枠を単価ごとに合算した上下 N 本。#252）と、選択中の半板
  （「📥 買う板」=売り枠の一覧 / 「📤 売る板」=買い枠の一覧。#234）を 1 画面に併置して出す。
  タブで半板を切り替え、選んでいるタブをもう一度押すと最新の状況で描き直す（更新ボタンはない。#241）
- 半板の選択肢を選んだ瞬間に、枠の種別ごとのモーダルが開く 1 ステップ方式（定価→分割購入 `BuyOfferModal`、
  競り→単価×希望口数の入札 `BidOfferModal`、買い枠→分割売却 `SellOfferModal`。全 SelectOption の default=False。#237）
- 保有 0 口でも「📥 買う板」と気配板は見られる（「📤 売る板」のタブは出さない）
- 待機中（返金済み standby）の競り入札があるときは Embed に一覧を出し、row 2 の「↩️ 待機入札を取消」Select で
  その場で取消できる（#255）。P2P 売買・気配板・待機入札取消はこの `/共済 板` 1 画面で完結する
- 帝愛の競りが出ているときは、Embed に「🔨 帝愛の競り」のセクションを出し、row 1 の「🔨 帝愛の競りに入札」ボタンから
  その場で入札できる（入札の処理は `/共済 状況` と共通の cogs/kyosai/house_auction.py。P2P のオファー・気配板には混ぜない）

数字とルールは domain/kyosai.py、処理は services/kyosai.py。ここは画面の部品だけ（読み込まれる Cog ではない）。
"""

import logging
from typing import Literal

import discord

from cogs.kyosai import house_auction
from cogs.shared import approval_guard, logthrottle, ui
from cogs.shared.amount import optional_amount, reject_bad_amount, typed_amount
from cogs.shared.announce import announce_channel
from cogs.shared.messages import format_failure
from domain import kyosai, p2p
from domain.errors import Failure
from domain.ports.contracts import (
    KyosaiBuyableOffer,
    KyosaiOfferBidResult,
    KyosaiSellableOffer,
    KyosaiStandbyBidRow,
    KyosaiStatus,
)
from domain.ports.repos import IGuildRepo
from services.kyosai import KyosaiService

_log = logging.getLogger(__name__)

BoardTab = Literal["buy", "sell"]  # 📥 買う板（売り枠の一覧）/ 📤 売る板（買い枠の一覧）


def _target_badge(target_kind: str) -> str:
    """宛先バッジ。全員公開は冗長なので省略し、自分宛ての枠にだけ 🎯 を付ける（#237）。"""
    return "🎯 あなた宛て" if target_kind == kyosai.TARGET_USER else ""


def _format_offer_line(o: KyosaiBuyableOffer) -> str:
    badge = _target_badge(o["target_kind"])
    if not o["auction"]:
        tag = "⚡即決バイアウト" if o["buyout_of_id"] is not None else ""
        labels = "・".join(x for x in (tag, badge) if x)
        head = f"（{labels}）" if labels else ""
        return (
            f"📥 オファー #{o['id']}{head}: <@{o['seller']}> から 最大 **{o['effective_units']:,}口** ・"
            f"単価 {ui.pelica(o['unit_price'])}（期限 <t:{int(o['expiration'])}:R>）"
        )
    board = f"親競り盤 #{o['board_id']}" if o["board_id"] is not None and o["board_id"] != o["id"] else ""
    labels = "・".join(x for x in (badge, board) if x)
    head = f"（{labels}）" if labels else ""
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
        f"🔨 競りオファー #{o['id']}{head}: <@{o['seller']}> から 最大 **{o['effective_units']:,}口** ・"
        f"最低単価 {ui.pelica(o['unit_price'])}{req_note}{bid_note}（{exp_note}）"
    )


def _format_sellable_line(o: KyosaiSellableOffer) -> str:
    badge = _target_badge(o["target_kind"])
    head = f"（{badge}）" if badge else ""
    if o["auction"]:  # 逆競り枠（#239）: 売り手が希望売却単価を付けて競う
        if o["max_ask_unit_price"] is None:
            ask_note = "いまはこれ以上の売り入札が入れません（枠が満杯）"
        else:
            ask_note = f"希望売却単価は {ui.pelica(o['max_ask_unit_price'])} 以下"
        if o["top_bids"]:
            tops = " / ".join(f"{b['unit_price']:,}×{b['units']:,}口" for b in o["top_bids"][:3])
            bid_note = f"　売り入札 {o['bid_count']}件（最安: {tops}）"
        else:
            bid_note = "　まだ売り入札なし"
        return (
            f"🔨 逆競りオファー #{o['id']}{head}: <@{o['buyer']}> が 最大 **{o['effective_units']:,}口** を"
            f"買い上限単価 {ui.pelica(o['unit_price'])} で買い上げます{bid_note}・{ask_note}"
            f"（締切 <t:{int(o['expiration'])}:R>）"
        )
    return (
        f"📤 買いオファー #{o['id']}{head}: <@{o['buyer']}> が 最大 **{o['effective_units']:,}口** を"
        f"単価 {ui.pelica(o['unit_price'])} で買います（期限 <t:{int(o['expiration'])}:R>）"
    )


def _format_standby_line(b: KyosaiStandbyBidRow) -> str:
    """待機中（standby）の競り入札の1行（#255。#239: side='sell' はロック解除済みの売り入札）。"""
    badge = "🎯 あなた宛て" if b["board_target_kind"] == kyosai.TARGET_USER else "🌐 全員公開"
    if b["side"] == "sell":
        return (
            f"⏳ 逆競り盤 #{b['board_frame_id']}（{badge}）: <@{b['seller']}> の盤へ 希望売却単価 {ui.pelica(b['unit_price'])} × "
            f"**{b['units']:,}口**（締切 <t:{int(b['board_expiration'])}:R>・ロック解除済みで待機中）"
        )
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


def best_price_summary(board: kyosai.DepthBoard) -> str:
    """最良気配の 1 行サマリ（`/共済 状況` に載せる用。#253）。"""
    if not board.asks and not board.bids:
        return "いま全員公開・定価のオファーがありません"
    parts = []
    if board.asks:
        parts.append(f"最良売り @{board.asks[0].unit_price:,}")
    if board.bids:
        parts.append(f"最良買い @{board.bids[0].unit_price:,}")
    spread = board.spread()
    if spread is not None:
        parts.append(f"差 {spread:,}" if spread > 0 else "交差しています")
    return " ／ ".join(parts)


def auction_lines(s: KyosaiStatus) -> list[str]:
    """帝愛の競り（`s["auction"]`）のセクション。競りがなければ空。P2P のオファーとはルールが違うので、別の枠で出す。"""
    a = s["auction"]
    if a is None:
        return []
    top = f"いまの最高値 {ui.pelica(a['top_bid'])}（<@{a['top_bidder']}>）" if a["top_bidder"] else "まだ入札なし"
    need = p2p.min_next_bid(kyosai.AUCTION_MIN_BID, a["top_bid"])
    return [
        "**🔨 帝愛の競り**（P2P のオファーとは別ルール。気配板・半板には混ざりません）",
        f"出品 **{a['units']:,}口**　{top}　次の入札は {ui.pelica(need)} 以上"
        f"　締切 <t:{int(a['ends'])}:R>　帝愛の残り持ち口 {s['house']:,}口",
        "出品の口まるごとへの**総額入札**です（単価指定・分割購入・手数料 5% はありません）。"
        "借金があると入札できません。準備率が低い間や破産猶予中でも競りは止まりません。",
    ]


def board_embed(svc: KyosaiService, guild_id: int, uid: int, side: BoardTab = "buy") -> discord.Embed:
    """`/共済 板` の画面。気配板と選択中の半板（buy なら売り枠、sell なら買い枠）を併置する。口がなければ売る板は買う板に落とす。"""
    s = svc.status(guild_id, uid)
    if side == "sell" and s["units"] <= 0:
        side = "buy"
    depth = svc.depth_board(guild_id, uid)
    standby = svc.standby_bids(guild_id, uid)
    lines = [
        f"**📊 気配板**（全員公開・定価の枠を単価ごとに合算。売り・買い 各{kyosai.DEPTH_LEVELS}本まで。"
        "`*` はあなたの枠を含む単価）"
    ]
    lines += depth_lines(depth)
    lines += auction_lines(s)
    if side == "sell":
        lines.append("**📤 売る板**（あなたに見える買いオファーを単価の高い順に並べます。選ぶと売却画面が開きます）")
        lines += [_format_sellable_line(o) for o in svc.sellable_offers(guild_id, uid)[:25]] or ["（いまはありません）"]
    else:
        lines.append(
            "**📥 買う板**（あなたに見える売りオファーを単価の安い順に並べます。選ぶと購入/入札画面が開きます）"
        )
        lines += [_format_offer_line(o) for o in svc.buyable_offers(guild_id, uid)]
    if standby:
        lines.append(
            f"**⏳ 待機中の入札: {len(standby)}件**（買い入札は返金済み・売り入札はロック解除済み。"
            "増枠・上位取消時は締切で繰り上がることがあります。下の「↩️ 待機入札を取消」からいつでも取消できます）"
        )
        lines += [_format_standby_line(b) for b in standby[:5]]
        if len(standby) > 5:
            lines.append(f"（ほか {len(standby) - 5}件あります）")
    embed = ui.embed("📊 帝愛共済の板（P2P 市場）", "\n".join(lines))
    embed.set_footer(
        text="口の売買（オファー）はここで行います。手数料は売り手の受け取りから 5%（帝愛の競りは手数料なし）。帝愛の競りへの入札もここからできます。「/共済 状況」で口・配当・動議を見られます。"
    )
    return embed


class BuyOfferModal(discord.ui.Modal):
    """オファー枠からの分割購入口数の入力。"""

    def __init__(self, panel: "BoardPanel", offer: KyosaiBuyableOffer):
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

    def __init__(self, panel: "BoardPanel", offer: KyosaiSellableOffer, max_units: int):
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

    def __init__(self, panel: "BoardPanel", offer: KyosaiBuyableOffer):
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


class AskOfferModal(discord.ui.Modal):
    """逆競り枠（買いオファーの競り）への売り入札（希望売却単価 × 希望口数）の入力（#239）。

    希望売却単価は 0 〜 min(買い上限単価, いま入札できる上限) ペリカ/口。安い単価ほど締切時に優先して約定される。
    """

    def __init__(self, panel: "BoardPanel", offer: KyosaiSellableOffer, max_units: int):
        ceiling = offer["unit_price"]
        max_ask = offer["max_ask_unit_price"]
        top = min(ceiling, max_ask) if max_ask is not None else ceiling
        super().__init__(title=f"🔨 逆競りオファー #{offer['id']} に売り入札")
        self.panel = panel
        self.offer = offer
        self.max_units = max_units
        self.unit_price: discord.ui.TextInput[AskOfferModal] = discord.ui.TextInput(
            label=f"希望売却単価（0〜{top:,}ペリカ/口）",
            default=str(top),
            required=True,
            max_length=12,
        )
        self.units: discord.ui.TextInput[AskOfferModal] = discord.ui.TextInput(
            label=f"希望口数（1〜{max_units:,}口）",
            default=str(max_units),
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
        qty = self.max_units if units is None else units
        await self.panel.do_ask(interaction, self.offer["id"], unit_price, qty)


class BoardPanel(ui.OwnerView):
    """`/共済 板` のパネルの下の部品（押せるのはコマンドを使った本人だけ）。

    気配板と選択中の半板を併置して出し、半板の選択肢を選ぶと枠の種別に応じたモーダルがその場で開く
    （定価→分割購入・競り→単価×希望口数の入札・買い枠→分割売却。1 ステップ。#237）。
    自分の待機中（返金済み standby）の競り入札があれば row 2 の Select からその場で取消できる（#255）。ID を手で打つ必要はない。
    """

    def __init__(self, svc: KyosaiService, guild_repo: IGuildRepo, uid: int, guild_id: int, side: BoardTab = "buy"):
        super().__init__(
            uid,
            timeout=300,
            owner_message="この画面を使えるのは、コマンドを使った本人だけです。",
        )
        self.svc = svc
        self._guild_repo = guild_repo
        self.uid = uid
        self.guild_id = guild_id
        self._standby_by_id: dict[int, KyosaiStandbyBidRow] = {}
        s = svc.status(guild_id, uid)
        # 選んでいる半板（口がなければ売る板は選べない。買う板と気配板は口がなくても見られる）
        self.side: BoardTab = "buy" if side == "sell" and s["units"] <= 0 else side
        standby = svc.standby_bids(guild_id, uid)
        if standby:
            # row 2 は空き行: 待機中（返金済み）入札の取消 Select（選ぶとその場でキャンセル。#255）
            self._standby_by_id = {b["id"]: b for b in standby}
            standby_select = discord.ui.Select(
                placeholder="↩️ 待機入札を取消（選ぶと取り消します）",
                options=[
                    discord.SelectOption(
                        label=(
                            f"⏳ {'売り入札' if b['side'] == 'sell' else '入札'} 盤 #{b['board_frame_id']} "
                            f"単価 {ui.pelica(b['unit_price'])}×{b['units']:,}口"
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
        if s["auction"] is not None:
            # row 1 は空き行: 帝愛の競りへの入札ボタン（P2P の半板とは独立した導線）
            bid = discord.ui.Button(label="🔨 帝愛の競りに入札", style=discord.ButtonStyle.success, row=1)
            bid.callback = self._on_bid_house_auction
            self.add_item(bid)
        tabs: tuple[tuple[BoardTab, str], ...] = (
            ("buy", "📥 買う板"),
            ("sell", "📤 売る板"),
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
        if self.side == "sell":
            self._add_sell_side(svc.sellable_offers(guild_id, uid))
        else:
            self._add_buy_side(svc.buyable_offers(guild_id, uid))

    def _add_sell_side(self, sellable: list[KyosaiSellableOffer]) -> None:
        """売り手向けの半板（row 3）: 買いオファーの選択肢。選んだ瞬間に売却モーダルが開く（#237）。"""
        if not sellable:
            return
        offer_select = discord.ui.Select(
            placeholder="売る相手の買いオファーを選ぶ（選ぶと売却画面が開きます）",
            options=[
                discord.SelectOption(label=self._sellable_label(o)[:100], value=str(o["id"]), default=False)
                for o in sellable[:25]
            ],
            row=3,
        )
        offer_select.callback = self._on_pick_sell_offer
        self.add_item(offer_select)

    def _add_buy_side(self, buyable: list[KyosaiBuyableOffer]) -> None:
        """買い手向けの半板（row 3）: 売りオファーの選択肢。選んだ瞬間に種別ごとのモーダルが開く（#237）。"""
        if not buyable:
            return
        offer_select = discord.ui.Select(
            placeholder="購入・入札するオファーを選ぶ（選ぶと入力画面が開きます）",
            options=[
                discord.SelectOption(label=self._offer_label(o)[:100], value=str(o["id"]), default=False)
                for o in buyable[:25]
            ],
            row=3,
        )
        offer_select.callback = self._on_pick_buy_offer
        self.add_item(offer_select)

    def _sellable_label(self, o: KyosaiSellableOffer) -> str:
        mark = "🎯 " if o["target_kind"] == kyosai.TARGET_USER else ""  # 全員公開の 🌐 表記は省略（#237）
        if o["auction"]:  # 逆競り枠（#239）
            ask = "上限で満杯" if o["max_ask_unit_price"] is None else f"〜{o['max_ask_unit_price']:,}"
            return (
                f"{mark}🔨 #{o['id']} 最大 {o['effective_units']:,}口 買い上限 {ui.pelica(o['unit_price'])}"
                f" 希望売却単価 {ask}・入札 {o['bid_count']}件"
            )
        return f"{mark}#{o['id']} 最大 {o['effective_units']:,}口 単価 {ui.pelica(o['unit_price'])}"

    def _offer_label(self, o: KyosaiBuyableOffer) -> str:
        marks = ("🔨" if o["auction"] else "⚡" if o["buyout_of_id"] is not None else "") + (
            "🎯" if o["target_kind"] == kyosai.TARGET_USER else ""  # 全員公開の 🌐 表記は省略（#237）
        )
        head = f"{marks} " if marks else ""
        if o["auction"]:
            top = o["top_bids"][0]["unit_price"] if o["top_bids"] else o["unit_price"]
            return f"{head}#{o['id']} 最大{o['effective_units']:,}口 最低@{o['min_bid_unit_price']:,} (最高@{top:,})"
        return f"{head}#{o['id']} 最大 {o['effective_units']:,}口 単価 {ui.pelica(o['unit_price'])}"

    def _rebuild(self) -> "BoardPanel":
        return BoardPanel(self.svc, self._guild_repo, self.uid, self.guild_id, self.side)

    async def _redraw(self, interaction: discord.Interaction, *, notice: discord.Embed | None = None) -> None:
        """パネルを最新の状況で描き直す（notice があれば本人だけに知らせる）。

        パネルのボタンや、パネルのボタンから開いたモーダルの送信から呼ぶ（どちらも edit_message でパネルを直せる）。
        """
        gid = ui.guild_id_of(interaction)
        rebuilt = self._rebuild()
        await interaction.response.edit_message(embed=board_embed(self.svc, gid, self.uid, rebuilt.side), view=rebuilt)
        if notice is not None:
            await interaction.followup.send(embed=notice, ephemeral=True)

    async def _on_bid_house_auction(self, interaction: discord.Interaction) -> None:
        """「🔨 帝愛の競りに入札」ボタン。金額モーダルを開く（処理は `/共済 状況` と共通。cogs/kyosai/house_auction.py）。"""
        await house_auction.open_bid_modal(interaction, self.svc, self._guild_repo, self.uid, self.do_bid_house_auction)

    async def do_bid_house_auction(self, interaction: discord.Interaction, amount: int) -> None:
        """モーダルから渡された金額で、帝愛の競りに入札する。入札後は板を描き直す。"""
        await house_auction.place_bid(interaction, self.svc, self._guild_repo, amount, self._redraw)

    async def _on_pick_standby_cancel(self, interaction: discord.Interaction) -> None:
        """row 2 の「↩️ 待機入札を取消」Select。選んだ自分の standby 入札をその場でキャンセルして描き直す（#255・#239）。"""
        if not await approval_guard.feature_guard(interaction, self._guild_repo, "kyosai"):
            return
        bid_id = int(ui.selected_values(interaction)[0])
        gid = ui.guild_id_of(interaction)
        row = self._standby_by_id.get(bid_id)
        ok, result = self.svc.cancel_standby_bid(gid, self.uid, bid_id)
        if not ok:
            return await ui.reply_error(interaction, format_failure(result), title="取消できません")
        assert not isinstance(result, Failure)
        if row is not None and row["side"] == "sell":
            detail = (
                f"逆競り盤 **#{result}** の待機中の売り入札（入札 #{bid_id}）を取り消しました。"
                "ロックはすでに解除済みのため、譲渡可能口数は変わりません。"
            )
        else:
            detail = (
                f"競り盤 **#{result}** の待機入札（入札 #{bid_id}）を取り消しました。"
                "預かり金はすでに全額返金済みのため、残高は変わりません。"
            )
        await self._redraw(
            interaction,
            notice=ui.ok_embed("↩️ 待機入札を取り消しました", detail),
        )

    async def _on_pick_buy_offer(self, interaction: discord.Interaction) -> None:
        """「📥 買う板」の選択肢を選んだ瞬間に、枠の種別に応じたモーダルを開く 1 ステップ方式（#237）。

        定価枠なら分割購入の `BuyOfferModal`、競り枠なら単価 × 希望口数入札の `BidOfferModal`。
        選択状態は持たず（options はすべて default=False）、モーダルをキャンセルしたあとに同じ枠を選び直すときは
        選択中タブの再押しでパネルを描き直してから選び直す。
        """
        if not await approval_guard.feature_guard(interaction, self._guild_repo, "kyosai"):
            return
        gid = ui.guild_id_of(interaction)
        offer_id = int(ui.selected_values(interaction)[0])
        offer = next((o for o in self.svc.buyable_offers(gid, self.uid) if o["id"] == offer_id), None)
        if offer is None:
            return await ui.reply_error(
                interaction,
                "そのオファー枠はもう見つかりません（期限切れか、売り切れか、取り消されました）。",
                title="選べません",
            )
        if offer["auction"]:
            await interaction.response.send_modal(BidOfferModal(self, offer))
            return
        await interaction.response.send_modal(BuyOfferModal(self, offer))

    async def _on_pick_sell_offer(self, interaction: discord.Interaction) -> None:
        """「📤 売る板」の選択肢を選んだ瞬間にモーダルを開く 1 ステップ方式（#237・#239）。

        定価の買い枠なら売却モーダル、逆競り枠（🔨）なら売り入札モーダル（希望売却単価 × 希望口数）。
        売れる/入札できるのは 1 〜 min(買い枠の実効口数, 自分の譲渡可能口数) 口。
        """
        if not await approval_guard.feature_guard(interaction, self._guild_repo, "kyosai"):
            return
        gid = ui.guild_id_of(interaction)
        offer_id = int(ui.selected_values(interaction)[0])
        offer = next((o for o in self.svc.sellable_offers(gid, self.uid) if o["id"] == offer_id), None)
        transferable = self.svc.status(gid, self.uid)["transferable"]
        if offer is None:
            return await ui.reply_error(
                interaction,
                "その買いオファーはもう見つかりません（期限切れか、買い手の残高が足りないか、取り消されました）。",
                title="売却できません",
            )
        if transferable <= 0:
            return await ui.reply_error(
                interaction,
                "いまは譲渡可能な口がありません（売り入札の譲渡ロック中の口ばかりです）。",
                title="売却できません",
            )
        max_units = min(offer["effective_units"], transferable)
        if offer["auction"]:
            if offer["max_ask_unit_price"] is None:
                return await ui.reply_error(
                    interaction,
                    "この逆競り枠はいま満杯のため、これ以上の売り入札はできません。",
                    title="入札できません",
                )
            await interaction.response.send_modal(AskOfferModal(self, offer, max_units))
            return
        await interaction.response.send_modal(SellOfferModal(self, offer, max_units))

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
                    "`/共済 板` の「📥 買う板」で競り枠を選ぶと、もっと高い単価で入札できます。",
                ),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException as exc:
            logthrottle.warn(("kyosai-offer-bid", gid), f"共済オファー競りの入札を告知できません: guild={gid}: {exc!r}")

    def _make_tab(self, side: BoardTab):
        async def callback(interaction: discord.Interaction) -> None:
            """半板のタブ。選んでいるタブをもう一度押したときも、最新の状況で描き直す（更新ボタンの代わり）。"""
            self.side = side
            await self._redraw(interaction)

        return callback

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

    async def do_ask(self, interaction: discord.Interaction, frame_id: int, ask_price: int, units: int) -> None:
        """モーダルから渡された（希望売却単価 × 希望口数）で逆競り枠へ売り入札する（譲渡ロック。#239）。"""
        ok, result = self.svc.ask_offer(ui.guild_id_of(interaction), interaction.user.id, frame_id, ask_price, units)
        if not ok:
            return await ui.reply_error(interaction, format_failure(result), title="売り入札できません")
        assert not isinstance(result, Failure)
        pruned_note = (
            f"\n押し出された {result['pruned_count']}件 の高い希望売却単価の入札は待機中（standby）に移りました。"
            if result["pruned_count"]
            else ""
        )
        await self._redraw(
            interaction,
            notice=ui.ok_embed(
                "🔨 逆競りに売り入札しました",
                f"<@{result['seller']}> の逆競りオファー **#{result['frame_id']}**（盤 #{result['board_id']}）へ "
                f"希望売却単価 **{ui.pelica(result['unit_price'])} × {result['units']:,}口** で売り入札しました。\n"
                f"譲渡ロック: **{result['locked_units']:,}口**（締切 <t:{int(result['board_expiration'])}:R> まで"
                f"その口は売却・譲渡できません。預かり金はありません）。{pruned_note}",
            ),
        )
        await self._announce_offer_ask(interaction, result)

    async def _announce_offer_ask(self, interaction: discord.Interaction, bid: KyosaiOfferBidResult) -> None:
        """全員公開の逆競り枠への売り入札を、告知チャンネルに知らせる（#239）。"""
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
                    "🔨 共済オファー逆競りに売り入札がありました",
                    f"<@{bid['seller']}> の逆競りオファー **#{bid['board_id']}**"
                    f"（買い上限単価 {ui.pelica(board.unit_price or 0)}）に、<@{bid['bidder']}> が "
                    f"希望売却単価 **{ui.pelica(bid['unit_price'])} × {bid['units']:,}口** で売り入札しました"
                    f"（締切 <t:{int(bid['board_expiration'])}:R>）。\n"
                    "`/共済 板` の「📤 売る板」でこの逆競り枠を選ぶと、もっと安い希望売却単価で入札できます。",
                ),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException as exc:
            logthrottle.warn(
                ("kyosai-offer-ask", gid), f"共済オファー逆競りの売り入札を告知できません: guild={gid}: {exc!r}"
            )
