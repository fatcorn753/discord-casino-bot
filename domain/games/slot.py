"""スロット（3×3 の盤面・#180）。出目の重み、8 ラインの判定と払い戻しの倍率、還元率（RTP）の計算。

9 マスを重みで独立に抽選する。横 3・縦 3・斜め 2 の 8 ラインのうち、同じ絵柄が 3 つ並んだラインごとに
その絵柄の配当（賭け金に対する倍率）を払い、複数ラインは合算する。賭け金は 1 回分で、8 ライン全部に乗る。
"""

import random
from collections.abc import Sequence
from dataclasses import dataclass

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
