"""ショップ・競売・持ち物画面のカタログ定数と埋め込み組み立て。"""

from collections.abc import Mapping, Sequence

import discord

from cogs.karakuri.promo_embeds import sale_line
from cogs.p2p.embeds import entry_text
from cogs.shared import ui
from cogs.shop.texts import (
    P2P_FILTERS as P2P_FILTERS,
)
from cogs.shop.texts import (
    P2P_ORDERS as P2P_ORDERS,
)
from cogs.shop.texts import (
    SECTION_NAME as SECTION_NAME,
)
from cogs.shop.texts import (
    TAB_NOTE as TAB_NOTE,
)
from cogs.shop.texts import (
    TABS as TABS,
)
from cogs.shop.texts import (
    TIERS as TIERS,
)
from cogs.shop.texts import (
    UNEQUIP_NAMES as UNEQUIP_NAMES,
)
from domain import p2p, promo, shop, teiai
from domain import types as eco_types
from domain.ports.contracts import (
    AuctionHorseRow,
    AuctionListing,
    ListingRow,
    ProfileView,
    ShopStockInfo,
    TeiaiMarketListing,
)

MAX_QTY = 10
SHOWN = 25  # 競売の画面で、選択肢に出すプレイヤーの出品の数（Discord の選択肢の上限）

SLOT_OF_KIND = {
    shop.TITLE: "title",
    shop.CARD_COLOR: "card_color",
    shop.CARD_ICON: "card_icon",
    shop.SKIN_DICE: "skin_dice",
    shop.SKIN_PACHINKO: "skin_pachinko",
    shop.SKIN_SLOT: "skin_slot",
}
EFFECT_OF_ITEM = dict(eco_types.CONSUMABLE_EFFECTS)


def shop_slots() -> tuple:
    """持ち物の画面で「装備中」を判定する、プロフィールの装備の列（色ロールは Discord 側のロールなので入らない）。"""
    return tuple(dict.fromkeys(SLOT_OF_KIND.values()))


def kind_name(kind: str) -> str:
    return shop.KIND_LABEL[kind].split(" ", 1)[1]


def stock_text(stock: ShopStockInfo) -> str:
    """在庫の表示（1人ずつ別々）。例: 在庫 3/10（次の補充 <t:…:R>）。"""
    text = f"在庫 {stock['stock']}/{stock['max']}"
    return text + (f"（次の補充 <t:{int(stock['next_at'])}:R>）" if stock["next_at"] else "")


def item_line(item, inv: dict[str, int], stock: ShopStockInfo | None = None, off: int = 0) -> str:
    """売り場の1行: 持っていれば ✅、値段をそろえて、名前。説明があれば、次の行に。在庫のある品は、このプレイヤーの在庫も。off は特価の値引き（%）。"""
    icon = item.value if item.kind in (shop.CARD_ICON, shop.COLLECTION) else item.mark
    mark = "✅" if item.unique and inv.get(item.id, 0) > 0 else "▫️"
    line = f"{mark} `{promo.sale_price(item.price, off):>10,}`　{icon}{item.name}"
    if off:
        line += f"　🏷️ **{off}%引き**（定価 {item.price:,}）"
    if item.kind in (shop.CONSUMABLE, shop.RACING) and inv.get(item.id, 0) > 0:
        line += f"　（持っている: {inv[item.id]}）"
    if item.kind == shop.MARKET:  # 値段は、そのときの売れ行きで動く
        line += "　（値段は目安。買う前の確認に、いまの値段が出ます）"
    line += f"\n　　📦 {stock_text(stock)}" if stock else ""
    return line + (f"\n　　└ {item.desc}" if item.desc else "")


def tab_items(tab: str) -> list:
    """売り場の商品を、値段の安い順に（限定品は出さない）。"""
    items = [i for k in TABS[tab][1] for i in shop.of_kind(k)]
    return sorted(items, key=lambda i: i.price)  # 同じ値段は、カタログの順のまま


def catalog_embed(
    inv: dict[str, int],
    balance: int,
    tab: str = "home",
    waiting: int = 0,
    stocks: Mapping[str, ShopStockInfo] | None = None,
    sales: Mapping[str, int] | None = None,
) -> discord.Embed:
    """売り場の画面。トップは、売り場の案内だけ。各売り場は、値段の安い順に、持っている品に ✅ を付けて並べる。"""
    stocks, sales = stocks or {}, sales or {}
    if tab == "home":
        e = ui.embed(
            "🛍️ ペリカショップ",
            "下のボタンで、売り場を選んでください。景品は、ゲーム内・サーバー内のものだけです（現実の価値はありません）。",
            ui.GOLD,
        )
        lines = []
        for key in ("title", "card", "item", "horse", "market", "style", "collection"):
            items = tab_items(key)
            lines.append(
                f"**{TABS[key][0]}**　{len(items)}種　{items[0].price:,}〜{items[-1].price:,}ペリカ\n　└ {TAB_NOTE[key]}"
            )
        e.add_field(name="売り場", value="\n".join(lines)[:1024], inline=False)
        if sales:
            rows = [sale_line(shop.BY_ID[i], off) for i, off in sales.items()]
            e.add_field(name="🏷️ 今週の特価（日曜の終わりまで）", value="\n".join(rows)[:1024], inline=False)
        e.add_field(
            name="🕴️ 帝愛の競売",
            value="破産で差し押さえた品が、定価の9割から安く出ます。"
            + (f"（いま **{waiting}種** 出品中）" if waiting else ""),
            inline=False,
        )
        e.add_field(name="🎒 持ち物", value="買った品を身につける・使うのは、こちらです。", inline=False)
        e.set_footer(text=f"あなたの残高: {ui.pelica(balance)}")
        return e
    e = ui.embed(f"{TABS[tab][0]}", TAB_NOTE[tab] + "\n価格はペリカ。✅ は持っている品です。", ui.GOLD)
    items = tab_items(tab)
    if tab in ("title", "collection"):  # 値段の段階（TIERS）ごとに、まとめる
        low = 0
        for limit, name in TIERS:
            group = [i for i in items if i.price >= low and (limit is None or i.price < limit)]
            if group:
                e.add_field(
                    name=name,
                    value="\n".join(item_line(i, inv, stocks.get(i.id), sales.get(i.id, 0)) for i in group)[:1024],
                    inline=False,
                )
            low = limit if limit is not None else low
    else:
        for kind in TABS[tab][1]:
            group = [i for i in items if i.kind == kind]
            if not group:
                continue
            if kind == shop.COLOR_ROLE:  # 色ロールだけ持っている品の注記つき
                owned = [i.name for i in group if inv.get(i.id, 0) > 0]
                value = f"{'・'.join(i.mark + i.name for i in group)}\n**各 {group[0].price:,}**" + (
                    f"\n✅ 持っている: {'・'.join(owned)}" if owned else ""
                )
                value += "".join(f"\n{item_line(i, inv, off=sales[i.id])}" for i in group if i.id in sales)
            else:
                value = "\n".join(item_line(i, inv, stocks.get(i.id), sales.get(i.id, 0)) for i in group)
            e.add_field(name=SECTION_NAME[kind], value=value[:1024], inline=False)
    e.set_footer(text=f"あなたの残高: {ui.pelica(balance)}")
    return e


def auction_embed(
    balance: int,
    tab: str = "teiai",
    p2p_filter: str = "all",
    p2p_order: str = "end",
    p2p_rows: Sequence[tuple[ListingRow, str]] = (),
    listed: Sequence[AuctionListing] = (),
    horses: Sequence[AuctionHorseRow] = (),
    market: Sequence[TeiaiMarketListing] = (),
) -> discord.Embed:
    """帝愛の競売の画面。tab は、プレイヤーの出品（players）か、帝愛の棚（teiai。破産で差し押さえた品。値段は日ごとに下がる）。"""
    footer = f"あなたの残高: {ui.pelica(balance)}"
    if tab == "players":
        label, _kind, _mode = P2P_FILTERS[p2p_filter]
        e = ui.embed(
            "🤝 帝愛の競売 — プレイヤーの出品",
            "プレイヤーが出した品・馬です。下の選択肢で出品を選ぶと、**買う**（定価）・**入札する**（競り）ができます。"
            f"自分の品・馬は「📤 出品する」で出せます（売れると{p2p.FEE_RATE:.0%}の手数料）。\n"
            f"絞り込み: **{label}**　並び順: **{P2P_ORDERS[p2p_order]}**　（{len(p2p_rows)}件）",
            ui.GOLD,
        )
        if p2p_rows:
            shown = p2p_rows[:8]
            e.add_field(
                name="出品（上から8件。残りは、下の選択肢に出ます）" if len(p2p_rows) > 8 else "出品",
                value="\n".join(entry_text(r, item_label) for r, item_label in shown)[:1024],
                inline=False,
            )
        else:
            e.add_field(
                name="出品",
                value="いまは、出ている品・馬はありません。「📤 出品する」で、最初の出品者になれます。",
                inline=False,
            )
        e.set_footer(text=footer)
        return e
    e = ui.embed(
        "🕴️ 帝愛の競売 — 帝愛の棚",
        "破産で差し押さえた品を、帝愛が売りに出します。**買えるのはカタギだけ**。"
        f"値段は定価の{teiai.AUCTION_START:.0%}から、1日ごとに{teiai.AUCTION_STEP:.0%}ずつ下がり、{teiai.AUCTION_FLOOR:.0%}で止まります。\n"
        "売上は、帝愛銀行の収入になります。",
        ui.GOLD,
    )
    if market:
        e.add_field(
            name="🕴️ 帝愛の出品（期間限定。1日に何回か、帝愛が出します）",
            value="\n".join(market_line(x) for x in market)[:1024],
            inline=False,
        )
    if not listed and not horses:
        if not market:
            e.add_field(name="棚", value="いまは、売りに出ている品はありません。", inline=False)
    else:
        if listed:
            e.add_field(
                name="棚",
                value="\n".join(
                    f"{shop.label(shop.BY_ID[x['item_id']])} — **{ui.pelica(x['price'])}**（定価の{x['rate']:.0%}）"
                    + (f" ×{x['qty']}" if not shop.BY_ID[x["item_id"]].unique else "")
                    for x in listed
                )[:1024],
                inline=False,
            )
        if horses:
            e.add_field(
                name="🐴 競走馬（名前とステータスは、そのまま引き継ぎます）",
                value="\n".join(
                    f"{h['silks']} **{h['name']}**（{h['coat']}）— **{ui.pelica(h['price'])}**（定価の{h['rate']:.0%}）"
                    f"　速{h['speed']} ス{h['stamina']} パ{h['power']} 根{h['guts']}　{h['races']}戦{h['wins']}勝"
                    for h in horses
                )[:1024],
                inline=False,
            )
    e.set_footer(text=footer)
    return e


def market_label(x: TeiaiMarketListing) -> str:
    """帝愛の出品の名前。闇市品は、中身が未鑑定であることを示す。"""
    name = shop.label(shop.BY_ID[x["item_id"]])
    return f"❓闇市品「{name}」（未鑑定）" if x["black"] else name


def market_line(x: TeiaiMarketListing) -> str:
    mode = "競売・値下がり中" if x["mode"] == "auction" else "定価販売"
    qty = f" 残り{x['qty']}" if not shop.BY_ID[x["item_id"]].unique else ""
    return (
        f"{market_label(x)} — **{ui.pelica(x['price'])}**（定価の{x['rate']:.0%}・{mode}）{qty}"
        f"　<t:{int(x['expires_at'])}:R>まで"
    )


def inventory_embed(inv: dict[str, int], prof: ProfileView) -> discord.Embed:
    """持ち物と、装備中のもの、使用中の効果。何も持っていなければ、その案内。"""
    if not inv and not prof["daily_boost"] and not prof["insurance"]:
        return ui.embed("🎒 持ち物", "まだ何も持っていません。「🛍️ ショップ」の画面で、景品を買えます。", ui.INFO)
    equipped = {prof[slot] for slot in shop_slots()}
    e = ui.embed(
        "🎒 持ち物",
        "下の選択肢から、身につける・使う品を選びます。【装備中】は、いま身につけている品です。",
        ui.INFO,
    )
    for k in shop.KIND_LABEL:
        lines = []
        for it in shop.of_kind(k, include_limited=True):
            if it.id in inv:
                mark = " 【装備中】" if it.id in equipped else ""
                lines.append(
                    "・"
                    + f"{it.value if k in (shop.CARD_ICON, shop.COLLECTION, shop.RELIC) else ''}{it.name}"
                    + (f" ×{inv[it.id]}" if not it.unique else "")
                    + mark
                )
        if lines:
            e.add_field(name=shop.KIND_LABEL[k], value="\n".join(lines)[:1024], inline=False)
    active = []
    if prof["daily_boost"]:
        active.append(f"デイリー2倍券（次のデイリーが2倍）×{prof['daily_boost']}")
    if prof["insurance"]:
        active.append(f"保険券（次に負けたとき半額返金）×{prof['insurance']}")
    if active:
        e.add_field(name="⏳ 使用中の効果", value="\n".join(active), inline=False)
    return e
