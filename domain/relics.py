"""発掘品の効果（バフ）。持ち物に入っている間だけ効く。1個ごとの素の効果（★が1つ増えるごとに STAR_MULT 倍）を足し、
効果ごとの上限へ分数型（双曲線）でなだらかに頭打ちさせる（#358・#395）。

出品中（預かり中）の品は、持ち物から出ているので、効かない。Discord と DB に依存しない純粋なロジック。
"""

import random
from collections.abc import Iterable

from domain.ports import get_catalogs

_CFG = get_catalogs().relics()
BUFF_RATE = _CFG.buff_rate  # ★なしの発掘品1個ぶんの既定の効果の大きさ
MERGE_COUNT = _CFG.merge_count  # 同じ発掘品をこの個数集めると、★が1つ増えた1個に合体できる
STAR_MAX = _CFG.star_max  # ★の最大。★が1つ増えるごとに、目安の価値は MERGE_COUNT 倍（個数ぶんと同じ）
STAR_MULT = (
    _CFG.star_mult
)  # ★が1つ増えるごとに、素の効果が何倍になるか（MERGE_COUNT より大きいので、合体すると効果が増える）
BUFF_CAP = _CFG.buff_cap  # 効果ごとの既定の上限（なだらかに近づき、超えない）
# 品のID → (効果の名前, 効果の説明)。効果の名前は、処理側が見分ける
BUFFS = {k: (v.effect, v.description) for k, v in _CFG.buffs.items()}
BUFF_RATES = {k: (v.rate if v.rate is not None else BUFF_RATE) for k, v in _CFG.buffs.items()}
BUFF_CAPS = {v.effect: (v.cap if v.cap is not None else BUFF_CAP) for v in _CFG.buffs.values()}


def split_id(item_id: str) -> tuple[str, int]:
    """品のID → (★なしの品のID, ★の数)。ID は ★なしが `relic_fossil`、★n が `relic_fossil_sn`。"""
    head, sep, tail = item_id.rpartition("_s")
    if sep and tail.isdigit() and head in BUFFS:
        return head, int(tail)
    return item_id, 0


def star_id(base_id: str, star: int) -> str:
    """★なしの品のIDと★の数から、その品のID。"""
    return base_id if star <= 0 else f"{base_id}_s{star}"


def stars(star: int) -> str:
    return "★" * star


def buffs_of(held: dict[str, int] | Iterable[str]) -> dict[str, float]:
    """持っている発掘品から、効果ごとの上がり幅 {効果の名前: 実際の効果}。持っていない効果は入らない。

    素の効果（1個 rate × STAR_MULT^★ の合計）を分数型 capped で頭打ちさせる。
    held は {品のID: 個数}、または品のIDの並び（同じIDが複数あれば、その個数）。
    """
    counts = dict(held) if isinstance(held, dict) else {}
    if not isinstance(held, dict):
        for i in held:
            counts[i] = counts.get(i, 0) + 1
    raw: dict[str, float] = {}
    for item_id, qty in counts.items():
        base, star = split_id(item_id)
        if base in BUFFS and qty > 0:
            name = BUFFS[base][0]
            raw[name] = raw.get(name, 0.0) + raw_buff(star, BUFF_RATES[base]) * qty
    return {name: round(capped(v, BUFF_CAPS.get(name, BUFF_CAP)), 6) for name, v in raw.items()}


def raw_buff(star: int, rate: float = BUFF_RATE) -> float:
    """★の数の発掘品 1個ぶんの、素の効果。"""
    return rate * STAR_MULT**star


def capped(raw: float, cap: float = BUFF_CAP) -> float:
    """素の効果 → 実際の効果（分数型飽和 cap * raw / (raw + cap)。#395）。★2・★3 にも伸び代を残す。"""
    if raw <= 0.0 or cap <= 0.0:
        return 0.0
    return cap * raw / (raw + cap)


def buff_text(item_id: str) -> str:
    """その発掘品の効果の説明（品の説明に付ける）。"""
    base, star = split_id(item_id)
    name, what = BUFFS[base]
    val = capped(raw_buff(star, BUFF_RATES[base]), BUFF_CAPS.get(name, BUFF_CAP))
    return f"持っている間、{what}が上がる（1個で +{val:.1%}。同じ品を集めるほど、効果が重なります）"


def chance_round(x: float, rng=None) -> int:
    """小数を、確率で切り上げ・切り捨てして整数にする（1% のような小さな上がり幅も、平均では、そのとおり効く）。"""
    rng = rng or random
    base = int(x)
    return base + (1 if rng.random() < x - base else 0)
