"""ショップの商品一覧（カタログ）。景品はすべてゲーム内・サーバー内で完結するもので、現実の価値はない。"""

import unicodedata
from dataclasses import dataclass

from domain import labor, relics
from domain.errors import Outcome, fail
from domain.ports import get_catalogs

TITLE, CARD_COLOR, CARD_ICON, CONSUMABLE, COLOR_ROLE = "title", "card_color", "card_icon", "consumable", "color_role"
RACING = "racing"  # 競馬の品（購入券・にんじん）。買うと持ち物に増え、`/競馬 厩舎` で使う（枚数が増える品なので、消耗品と同じ扱い）
SKIN_DICE, SKIN_PACHINKO, SKIN_BLACKJACK, SKIN_SLOT, SKIN_ROULETTE = (
    "skin_dice",
    "skin_pachinko",
    "skin_blackjack",
    "skin_slot",
    "skin_roulette",
)
COLLECTION = "collection"
SKIN_KINDS = (SKIN_DICE, SKIN_PACHINKO, SKIN_SLOT)  # ショップに商品がある演出の変更品の種類
# 装備の枠。演出はゲームごとに1枠（どのゲームがどの枠かは catalogs/skins.yaml の slot_of_game）。
EQUIP_SLOTS = (
    TITLE,
    CARD_COLOR,
    CARD_ICON,
    SKIN_DICE,
    SKIN_PACHINKO,
    SKIN_BLACKJACK,
    SKIN_SLOT,
    SKIN_ROULETTE,
)
RELIC = "relic"  # 発掘品（作業員が、鉱石を掘るときに、まれに見つける）。買えない。持っているだけで飾りになり、競売の画面で売り買いする
MARKET = "market"  # 帝愛市の品（裏情報メモなど）。持ち物には増えず、買うと、その場で効果が出る

_CFG = get_catalogs().shop()
KIND_LABEL = dict(_CFG.kind_labels)
# 名前の色ロールの名前の接頭辞。この接頭辞のロールだけを Bot が作って付け外しする
ROLE_PREFIX = _CFG.role_prefix

WEEKLY_KING = "title_weekly_king"
DAILY_DOUBLE = "daily_double"
INSURANCE = "insurance"
STREAK_GUARD = "streak_guard"
HORSE_VOUCHER = "horse_voucher"
CARROT = "carrot"
INSIDER_MEMO = "insider_memo"
RUMOR_MEMO = "rumor_memo"  # 平時の噂メモ（#155）。値段はサーバーの規模と残り在庫で動く
GOLD_CARROT = "gold_carrot"
LABOR_DRINK = "labor_drink"
AUTO_USED = _CFG.auto_used  # 「使う」を押さなくてよい（持っているだけ・別の画面で使う）消耗品
INSURANCE_CAP = _CFG.insurance_cap  # 保険券で戻る額の上限


@dataclass(frozen=True)
class Item:
    id: str
    name: str
    kind: str
    price: int
    value: object = None  # 色(16進)・絵文字など
    desc: str = ""
    limited: bool = False  # 買えない限定品（ランキングなどで贈られる）。販売の一覧・購入の候補には出ない
    mark: str = ""  # ショップの画面で、名前の前に付ける絵文字（名前そのものには入らない。ニックネームなどに出る名前は変わらない）

    @property
    def unique(self) -> bool:
        """一度買えば持ち続けるもの（消耗品以外）。"""
        return self.kind not in (CONSUMABLE, RACING, MARKET, RELIC)


CATALOG = [
    Item(
        i.id,
        i.name,
        i.kind,
        i.price,
        i.value,
        i.desc.format(insurance_cap=INSURANCE_CAP) if "{insurance_cap" in i.desc else i.desc,
        i.limited,
        i.mark,
    )
    for i in _CFG.items
]
# 発掘品（買えない限定品。ショップの値段は 0）。数字と出る確率は domain/labor.py の RELICS。取引の値段の幅の目安は RELIC_VALUE
CATALOG += [
    Item(
        labor.RELIC_ID[rid],
        name,
        RELIC,
        0,
        mark,
        desc="作業員が、まれに見つける、コレクション用の発掘品。競売の画面（「🕴️ 帝愛の競売」）で売り買いできる。"
        + relics.buff_text(labor.RELIC_ID[rid]),
        limited=True,
        mark=mark,
    )
    for rid, name, mark, _p, _value in labor.RELICS
]
# 発掘品を合体してできる★つき（★1〜）。★が1つ増えるごとに、目安の価値が10倍
CATALOG += [
    Item(
        relics.star_id(labor.RELIC_ID[rid], star),
        name + relics.stars(star),
        RELIC,
        0,
        mark,
        desc=f"{name}を{relics.MERGE_COUNT**star}個ぶん合体した、★{star}の発掘品。競売の画面で売り買いできる。"
        + relics.buff_text(relics.star_id(labor.RELIC_ID[rid], star)),
        limited=True,
        mark=mark,
    )
    for rid, name, mark, _p, _value in labor.RELICS
    for star in range(1, relics.STAR_MAX + 1)
]
RELIC_VALUE = {
    relics.star_id(labor.RELIC_ID[rid], star): value * relics.MERGE_COUNT**star
    for rid, _n, _m, _p, value in labor.RELICS
    for star in range(relics.STAR_MAX + 1)
}  # 目安の価値（取引の値段の幅の元）
BY_ID = {i.id: i for i in CATALOG}
BY_NAME = {}
for _i in CATALOG:
    # 同じ名前（例: 「赤」）は種類ごとに別物なので、「種類名」つきでも引けるようにする
    BY_NAME.setdefault(_i.name, _i)
    BY_NAME[f"{KIND_LABEL[_i.kind].split(' ', 1)[1]}:{_i.name}"] = _i


def find(key: str) -> Item | None:
    """ID または名前から商品を探す。"""
    key = (key or "").strip()
    return BY_ID.get(key) or BY_NAME.get(key)


def find_all(key: str) -> list[Item]:
    """ID・名前・「種類:名前」・表示名のどれかに合う商品をすべて返す（「赤」のように同名が複数ある場合のため）。"""
    key = (key or "").strip()
    return [i for i in CATALOG if key in (i.id, i.name, label(i), f"{KIND_LABEL[i.kind].split(' ', 1)[1]}:{i.name}")]


def label(item: Item) -> str:
    """一覧・候補に出す表示名（種類が分かる形）。"""
    icon = item.value if item.kind in (CARD_ICON, COLLECTION) else item.mark if item.kind == RELIC else ""
    return f"{KIND_LABEL[item.kind].split(' ', 1)[1]}：{icon}{item.name}"


def of_kind(kind: str, include_limited: bool = False) -> list[Item]:
    """その種類の商品。限定品は、販売の一覧には出さない（持ち物や称号の判定では include_limited=True）。"""
    return [i for i in CATALOG if i.kind == kind and (include_limited or not i.limited)]


# ---------------------------------------------------------------- #
# 名前を変えられる限定称号（回収の記念称号）。人ごとに名前を持ち、価値は 0
# ---------------------------------------------------------------- #
_NAMED = _CFG.named_title
NAMED_TITLE = _NAMED.item  # 名前を変えられる称号の ID
NAMED_TITLE_WORD = _NAMED.must_contain  # 名前に必ず含める言葉（NFKC で正規化して比べる）
NAMED_TITLE_MAX = _NAMED.max_len  # 名前の文字数の上限（UTF-16 の単位）
NAMED_TITLE_RENAME_PRICE = _NAMED.rename_price  # 2 回目からの名前の変更の料金
# メンション・装飾・ニックネームの【】を壊す文字。改行などの制御文字は別に弾く
NAMED_TITLE_BANNED = "@<>`*_~|#:/\\【】"


ANNIVERSARY_TITLE = "title_500"  # PR 500 件目の記念称号
CHRISTMAS_TITLES = ("title_santa", "title_reindeer")  # サンタの箱（2026-12-24〜25、終了）の当たり


def kept_on_seizure(item_id: str) -> bool:
    """破産でも没収しない品か（記念称号。価値 0 で、競売にも出さない）。"""
    return item_id in (NAMED_TITLE, ANNIVERSARY_TITLE, *CHRISTMAS_TITLES)


def title_text(item: Item, custom_name: str | None = None) -> str:
    """称号の表示名。名前を変えられる称号は、全員共通の印のあとに、その人の名前（なければ初期名）。"""
    if item.id == NAMED_TITLE:
        return f"{item.mark}{custom_name or item.name}"
    return item.name


def _ulen(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def check_title_name(raw: str) -> Outcome[str]:
    """称号の名前が使えるか。(使えるか, NFKC で正規化した名前か Failure)。

    NFKC で正規化するので、半角カナの「ｲﾝﾌﾚ」も「インフレ」として扱う（保存するのも正規化した名前）。
    """
    normalized = unicodedata.normalize("NFKC", raw or "")
    # 改行などの制御文字は、前後にあっても弾く（strip で消える前に見る）
    if any(unicodedata.category(c)[0] == "C" for c in normalized):
        return False, fail("title_name_invalid_chars")
    name = normalized.strip()
    if not name:
        return False, fail("title_name_empty")
    if any(c in NAMED_TITLE_BANNED for c in name) or "http" in name.lower():
        return False, fail("title_name_invalid_chars")
    if _ulen(name) > NAMED_TITLE_MAX:
        return False, fail("title_name_too_long", max=NAMED_TITLE_MAX)
    if NAMED_TITLE_WORD not in name:
        return False, fail("title_name_needs_word", word=NAMED_TITLE_WORD)
    return True, name


def collection_value(inventory: dict[str, int]) -> tuple[list[Item], int]:
    """持っているコレクションの (商品の並び, 資産価値)。資産価値は、定価の合計。"""
    owned = [i for i in of_kind(COLLECTION) if inventory.get(i.id, 0) > 0]
    return owned, sum(i.price for i in owned)


# ---------------------------------------------------------------- #
# 在庫（買える数）。1人ずつ別々に持ち、買うと減り、時間で補充される。買い占めを防ぐ
# ---------------------------------------------------------------- #
@dataclass(frozen=True)
class Stock:
    max: int  # 在庫の上限（最初は、満タン）
    per_hour: float  # 1時間に補充される数


STOCK_RULES = {
    k: Stock(max=v.max, per_hour=v.per_hour) for k, v in _CFG.stock_rules.items()
}  # 栄養ドリンコ: 10本まで、30分に1本ずつ補充


def stock_now(rule: Stock, stock: float, updated: float, now: float) -> float:
    """最後に記録してから時間がたった、いまの在庫（小数。上限まで）。"""
    return min(float(rule.max), stock + max(0.0, now - updated) / 3600.0 * rule.per_hour)


def next_refill_at(rule: Stock, stock: float, now: float) -> float | None:
    """次に1つ増える時刻（在庫が小数のとき、整数に届く時刻）。満タンなら None。"""
    if stock >= rule.max:
        return None
    return now + (1.0 - (stock - int(stock))) / rule.per_hour * 3600.0
