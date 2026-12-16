"""ショップ・スキン・発掘品カタログの公称データ契約。"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class ShopItemContract:
    id: str
    name: str
    kind: str
    price: int
    value: int | str | None
    desc: str
    limited: bool
    mark: str


@dataclass(frozen=True)
class StockRuleContract:
    max: int
    per_hour: float


@dataclass(frozen=True)
class NamedTitleContract:
    item: str
    must_contain: str
    max_len: int
    rename_price: int


@dataclass(frozen=True)
class ShopCatalogContract:
    kind_labels: Mapping[str, str]
    role_prefix: str
    insurance_cap: int
    auto_used: tuple[str, ...]
    items: tuple[ShopItemContract, ...]
    stock_rules: Mapping[str, StockRuleContract]
    confirm_from: int
    status_nick_minutes: int
    status_nick_per_guild: int
    named_title: NamedTitleContract


# パチンコの演出のコマの色合い（black はブラックアウト用）
SKIN_MOODS = ("normal", "blue", "red", "gold", "black")
# スキンが演出のコマを足せる場面
# omen_upgrade: 金の予告で当たる回転の、予告のあと（昇格演出）／premium_rush: プレミアムのリーチ発展のあと（群予告）
# pre_reveal: 当たりの見出しの前（カウントダウン）／pre_reveal_big: 激アツ確変（30倍〜）の見出しの前（ブラックアウト）
# push: リーチの出目が決まる直前（最後のコマで PUSH ボタンを出して待つ）／pushed: PUSH を押したときに出すコマ（先頭の1つ）
# どの場面も、末尾に _alt1, _alt2 … を付けた別案を持てる（例: pre_reveal_alt1）。本体と別案から、遊ぶたびに1つを選んで出す
# pre_reveal_small: 小当たり（10倍未満）の見出しの前。あれば pre_reveal の代わりに出す
SKIN_EXTRA_HOOKS = (
    "omen_upgrade",
    "premium_rush",
    "pre_reveal",
    "pre_reveal_small",
    "pre_reveal_big",
    "push",
    "pushed",
)
SKIN_ALT_SUFFIX = re.compile(r"_alt[1-9]$")


@dataclass(frozen=True)
class SkinContract:
    item_id: str
    games: tuple[str, ...]
    title_prefix: str
    start_line: str
    win_line: str
    lose_line: str
    dice_mark: str
    role_win: Mapping[str, str] | None
    role_lose: Mapping[str, str] | None
    roll_speaker: str
    roll_mark: str
    banner: str
    banner_big: str
    reel_symbols: Mapping[str, str] | None = None
    frame_deco: Mapping[str, str] | None = None
    stories: Mapping[str, Sequence[Sequence[str]]] | None = None
    omen_text: Mapping[str, str] | None = None
    step_text: Sequence[str] | None = None
    cutin: Mapping[str, Sequence[str]] | None = None
    whispers: Sequence[str] | None = None
    revive_text: Sequence[Sequence[str]] | None = None
    chain_wait: Sequence[str] | None = None
    reach_text: str = ""
    pseudo_text: str = ""
    pseudo_line: str = ""
    mood_colors: Mapping[str, Sequence[str]] | None = None
    extra_frames: Mapping[str, Sequence[Sequence[str]]] | None = None
    dice_mark_once: bool = False


@dataclass(frozen=True)
class SeasonContract:
    id: str
    name: str
    start: str  # 始まり（ISO 8601、タイムゾーンつき。この時刻を含む）
    end: str  # 終わり（ISO 8601、タイムゾーンつき。この時刻を含まない）
    skins: tuple[SkinContract, ...]
    daily_title: str  # デイリーボーナスの見出し（空なら、いつもの見出し）
    daily_line: str  # デイリーボーナスの先頭に添える一言（空なら、なし）
    house_horse_icon: str  # 競馬: 帝愛の馬（NPC）の絵（空なら、いつもの 🐎）


@dataclass(frozen=True)
class SkinsCatalogContract:
    slot_of_game: Mapping[str, str]
    skins: tuple[SkinContract, ...]
    seasons: tuple[SeasonContract, ...]


@dataclass(frozen=True)
class RelicBuffContract:
    effect: str
    description: str
    rate: float | None = None
    cap: float | None = None


@dataclass(frozen=True)
class RelicsCatalogContract:
    buff_rate: float
    merge_count: int
    star_mult: float
    buff_cap: float
    star_max: int
    buffs: Mapping[str, RelicBuffContract]
