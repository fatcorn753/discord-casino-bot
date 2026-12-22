"""スロット（3×3 の盤面・#180）。出目の重み、8 ラインの判定と払い戻しの倍率、還元率（RTP）の計算。

9 マスを重みで独立に抽選する。横 3・縦 3・斜め 2 の 8 ラインのうち、同じ絵柄が 3 つ並んだラインごとに
その絵柄の配当（賭け金に対する倍率）を払い、複数ラインは合算する。賭け金は 1 回分で、8 ライン全部に乗る。
"""

import itertools
import random
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache

from domain.ports import get_catalogs

_CFG = get_catalogs().games().slot

# 出目と重み（重いほど出やすい）
WEIGHTS = {s.symbol: s.weight for s in _CFG.symbols}
# 1 ラインで 3 つ揃ったときの払い戻し倍率（賭け金に対する総額）
LINE = {s.symbol: float(s.line_mult) for s in _CFG.symbols}

SYMBOLS = list(WEIGHTS)
JACKPOT = "7️⃣"  # 大当たりの絵柄

SIZE = 3
CELLS = SIZE * SIZE

# 盤面は左上から右へ、行ごとに並べた 9 マス（0 1 2 / 3 4 5 / 6 7 8）
LINES: tuple[tuple[str, tuple[int, int, int]], ...] = (
    ("横・上段", (0, 1, 2)),
    ("横・中段", (3, 4, 5)),
    ("横・下段", (6, 7, 8)),
    ("縦・左列", (0, 3, 6)),
    ("縦・中列", (1, 4, 7)),
    ("縦・右列", (2, 5, 8)),
    ("斜め ↘", (0, 4, 8)),
    ("斜め ↗", (6, 4, 2)),
)

Grid = tuple[str, ...]


@dataclass(frozen=True)
class LineHit:
    """揃ったライン 1 本。"""

    name: str
    symbol: str
    mult: float


def spin(rng: random.Random) -> Grid:
    """9 マスを抽選する（左上から行ごと）。"""
    return tuple(rng.choices(SYMBOLS, weights=[WEIGHTS[s] for s in SYMBOLS], k=CELLS))


def rows(grid: Sequence[str]) -> list[tuple[str, str, str]]:
    return [(grid[r * SIZE], grid[r * SIZE + 1], grid[r * SIZE + 2]) for r in range(SIZE)]


def hits(grid: Sequence[str]) -> list[LineHit]:
    """揃ったライン（LINES の順）。"""
    out = []
    for name, (a, b, c) in LINES:
        if grid[a] == grid[b] == grid[c]:
            out.append(LineHit(name, grid[a], LINE[grid[a]]))
    return out


def multiplier(grid: Sequence[str]) -> float:
    """払い戻しの倍率（賭け金に対する受け取り総額。0 ならハズレ）。揃ったラインの配当の合計。"""
    return round(sum(h.mult for h in hits(grid)), 6)


def has_high_line(grid: Sequence[str]) -> bool:
    """🔔 以上の配当の絵柄がそろったか。"""
    return any(LINE[h.symbol] >= LINE["🔔"] for h in hits(grid))


def is_jackpot(grid: Sequence[str]) -> bool:
    """7️⃣ のラインが揃った（大当たり）か。"""
    return any(h.symbol == JACKPOT for h in hits(grid))


def label(grid: Sequence[str]) -> str:
    """結果の見出し。"""
    hs = hits(grid)
    if not hs:
        return "ハズレ"
    if any(h.symbol == JACKPOT for h in hs):
        head = "7️⃣ 大当たり！！"
    elif len(hs) >= 2:
        head = f"{len(hs)}ライン同時！"
    else:
        head = f"{hs[0].symbol} そろった！"
    return f"{head}（合計 {fmt_mult(multiplier(grid))}倍）"


def hit_lines(grid: Sequence[str]) -> list[str]:
    """揃ったラインを 1 行ずつ（例: 「横・中段 🔔🔔🔔 6倍」）。"""
    return [f"{h.name} {h.symbol * 3} {fmt_mult(h.mult)}倍" for h in hits(grid)]


def fmt_mult(m: float) -> str:
    return f"{m:g}"


def line_probability(symbol: str) -> float:
    """1 本のラインに symbol が 3 つ並ぶ確率。"""
    return (WEIGHTS[symbol] / sum(WEIGHTS.values())) ** SIZE


def rtp() -> float:
    """還元率（賭けた額に対して平均でいくら戻るか）。

    配当はラインごとの合計なので、期待値の線形性から「ライン本数 × 1 ラインの期待配当」で正確に出る
    （ライン同士が同じマスを共有していても、期待値の和は変わらない）。
    """
    return len(LINES) * sum(line_probability(s) * LINE[s] for s in SYMBOLS)


def _bottom_dist(
    base: float,
    cols: tuple[str | None, ...],
    down: str | None,
    up: str | None,
    rows: list[tuple[str, ...]],
    row_p: dict[tuple[str, ...], float],
) -> dict[float, float]:
    sub: dict[float, float] = defaultdict(float)
    for b in rows:
        m = base + (LINE[b[0]] if b[0] == b[1] == b[2] else 0.0)
        m += sum(LINE[b[c]] for c in range(SIZE) if cols[c] == b[c])
        m += LINE[b[2]] if down == b[2] else 0.0
        m += LINE[b[0]] if up == b[0] else 0.0
        sub[round(m, 6)] += row_p[b]
    return dict(sub)


@cache
def distribution() -> dict[float, float]:
    """3×3 スロットの払い戻し倍率の厳密な分布 {倍率: 確率}（全 6⁹ 通り）。

    上段 × 中段 の組ごとに下段で揃いうるライン（縦 3・斜め 2）の条件が決まるため、同条件を下段集計で再利用する。
    """
    total = sum(WEIGHTS.values())
    prob = {s: WEIGHTS[s] / total for s in SYMBOLS}
    rows = list(itertools.product(SYMBOLS, repeat=SIZE))
    row_p = {r: prob[r[0]] * prob[r[1]] * prob[r[2]] for r in rows}

    def row_line(r: tuple[str, ...]) -> float:
        return LINE[r[0]] if r[0] == r[1] == r[2] else 0.0

    dist: dict[float, float] = defaultdict(float)
    sub_cache: dict[tuple[float, tuple[str | None, ...], str | None, str | None], dict[float, float]] = {}
    for top, mid in itertools.product(rows, repeat=2):
        cols = tuple(top[c] if top[c] == mid[c] else None for c in range(SIZE))
        down = top[0] if top[0] == mid[1] else None
        up = top[2] if top[2] == mid[1] else None
        base = row_line(top) + row_line(mid)
        key = (base, cols, down, up)
        sub = sub_cache.get(key)
        if sub is None:
            sub = _bottom_dist(base, cols, down, up, rows, row_p)
            sub_cache[key] = sub
        w = row_p[top] * row_p[mid]
        for m, p in sub.items():
            dist[m] += w * p
    return dict(dist)
