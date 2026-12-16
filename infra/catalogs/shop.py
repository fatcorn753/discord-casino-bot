"""ショップ・スキン・発掘品カタログの Pydantic スキーマ。"""

import datetime
import re
from collections.abc import Mapping
from functools import lru_cache
from typing import Self

from pydantic import Field, model_validator
from pydantic.dataclasses import dataclass as pydantic_dataclass

from domain.ports.catalog_types.shop import (
    SKIN_ALT_SUFFIX,
    SKIN_EXTRA_HOOKS,
    SKIN_MOODS,
    NamedTitleContract,
    RelicBuffContract,
    RelicsCatalogContract,
    SeasonContract,
    ShopCatalogContract,
    ShopItemContract,
    SkinContract,
    SkinsCatalogContract,
    StockRuleContract,
)
from infra.catalogs.loader import STRICT_CONFIG, load_yaml_model


# ------------------------------------------------------------------ #
# shop.yaml
# ------------------------------------------------------------------ #
@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class ShopItemConfig(ShopItemContract):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    kind: str = Field(min_length=1)
    price: int = Field(ge=0)
    value: int | str | None = None
    desc: str = ""
    limited: bool = False
    mark: str = ""


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class StockRuleConfig(StockRuleContract):
    max: int = Field(gt=0)
    per_hour: float = Field(gt=0)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class NamedTitleConfig(NamedTitleContract):
    item: str = Field(min_length=1)
    must_contain: str = Field(min_length=1)
    max_len: int = Field(gt=0)
    rename_price: int = Field(gt=0)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class ShopCatalog(ShopCatalogContract):
    kind_labels: Mapping[str, str]
    role_prefix: str = Field(min_length=1)
    insurance_cap: int = Field(gt=0)
    auto_used: tuple[str, ...]
    items: tuple[ShopItemConfig, ...]
    stock_rules: Mapping[str, StockRuleConfig]
    confirm_from: int = Field(ge=0)
    status_nick_minutes: int = Field(gt=0)
    status_nick_per_guild: int = Field(gt=0)
    named_title: NamedTitleConfig

    @model_validator(mode="after")
    def _validate_items(self) -> Self:
        ids = [item.id for item in self.items]
        if len(ids) != len(set(ids)):
            raise ValueError("shop.yaml: duplicate item id")
        item_set = set(ids)
        for item in self.items:
            if item.kind not in self.kind_labels:
                raise ValueError(f"shop.yaml: unknown kind {item.kind!r} on {item.id!r}")
        for key in self.auto_used:
            if key not in item_set:
                raise ValueError(f"shop.yaml: auto_used references unknown item {key!r}")
        for key in self.stock_rules:
            if key not in item_set:
                raise ValueError(f"shop.yaml: stock_rules references unknown item {key!r}")
        named = next((item for item in self.items if item.id == self.named_title.item), None)
        # 名前を変えられる称号は、買えない・価値 0 の限定称号に限る（売り物にすると、名前を持つ品が売買されてしまう）
        if named is None or named.kind != "title" or not named.limited or named.price != 0:
            raise ValueError("shop.yaml: named_title.item must be a limited title with price 0")
        return self


# ------------------------------------------------------------------ #
# skins.yaml
# ------------------------------------------------------------------ #
@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class SkinConfig(SkinContract):
    item_id: str = Field(min_length=1)
    games: tuple[str, ...] = Field(min_length=1)
    title_prefix: str
    start_line: str
    win_line: str
    lose_line: str
    dice_mark: str = ""
    role_win: Mapping[str, str] | None = None
    role_lose: Mapping[str, str] | None = None
    roll_speaker: str = ""
    roll_mark: str = ""
    banner: str = ""
    banner_big: str = ""
    reel_symbols: Mapping[str, str] | None = None
    frame_deco: Mapping[str, str] | None = None
    stories: Mapping[str, tuple[tuple[str, str], ...]] | None = None
    omen_text: Mapping[str, str] | None = None
    step_text: tuple[str, ...] | None = None
    cutin: Mapping[str, tuple[str, ...]] | None = None
    whispers: tuple[str, ...] | None = None
    revive_text: tuple[tuple[str, str], ...] | None = None
    chain_wait: tuple[str, ...] | None = None
    reach_text: str = ""
    pseudo_text: str = ""
    pseudo_line: str = ""
    mood_colors: Mapping[str, tuple[str, ...]] | None = None
    extra_frames: Mapping[str, tuple[tuple[str, str], ...]] | None = None
    dice_mark_once: bool = False

    @model_validator(mode="after")
    def _check_staging(self) -> Self:
        for mood, colors in (self.mood_colors or {}).items():
            if mood not in SKIN_MOODS:
                raise ValueError(f"{self.item_id}: mood_colors の色合い {mood} は {SKIN_MOODS} のどれかにしてください")
            if not colors or not all(_HEX.fullmatch(c) for c in colors):
                raise ValueError(f"{self.item_id}: mood_colors.{mood} は #RRGGBB の色を1つ以上並べてください")
        for hook, frames in (self.extra_frames or {}).items():
            if SKIN_ALT_SUFFIX.sub("", hook) not in SKIN_EXTRA_HOOKS:
                raise ValueError(
                    f"{self.item_id}: extra_frames の場面 {hook} は {SKIN_EXTRA_HOOKS} のどれかにしてください"
                )
            for text, mood in frames:
                if not text or mood not in SKIN_MOODS:
                    raise ValueError(f"{self.item_id}: extra_frames.{hook} のコマは [文, 色合い] にしてください")
        return self


_HEX = re.compile(r"#[0-9a-fA-F]{6}")


def _aware(text: str) -> datetime.datetime:
    at = datetime.datetime.fromisoformat(text)
    if at.tzinfo is None:
        raise ValueError(f"タイムゾーンをつけてください（例: +09:00）: {text}")
    return at


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class SeasonConfig(SeasonContract):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    start: str
    end: str
    skins: tuple[SkinConfig, ...] = Field(min_length=1)
    daily_title: str = ""
    daily_line: str = ""
    house_horse_icon: str = ""

    @model_validator(mode="after")
    def _check(self) -> Self:
        if _aware(self.end) <= _aware(self.start):
            raise ValueError(f"季節演出 {self.id}: end は start より後にしてください")
        games = [g for s in self.skins for g in s.games]
        if len(games) != len(set(games)):
            raise ValueError(f"季節演出 {self.id}: 同じゲームに2つの見た目があります")
        return self


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class SkinsCatalog(SkinsCatalogContract):
    slot_of_game: Mapping[str, str]
    skins: tuple[SkinConfig, ...]
    seasons: tuple[SeasonConfig, ...] = ()


# ------------------------------------------------------------------ #
# relics.yaml
# ------------------------------------------------------------------ #
@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class RelicBuffConfig(RelicBuffContract):
    effect: str = Field(min_length=1)
    description: str = Field(min_length=1)
    rate: float | None = Field(default=None, gt=0)
    cap: float | None = Field(default=None, gt=0)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class RelicsCatalog(RelicsCatalogContract):
    buff_rate: float = Field(gt=0)
    merge_count: int = Field(ge=2)
    star_mult: float = Field(gt=1)
    buff_cap: float = Field(gt=0)
    star_max: int = Field(ge=1)
    buffs: Mapping[str, RelicBuffConfig]


@lru_cache(maxsize=1)
def shop() -> ShopCatalog:
    return load_yaml_model("shop.yaml", ShopCatalog)


@lru_cache(maxsize=1)
def skins() -> SkinsCatalog:
    return load_yaml_model("skins.yaml", SkinsCatalog)


@lru_cache(maxsize=1)
def relics() -> RelicsCatalog:
    return load_yaml_model("relics.yaml", RelicsCatalog)
