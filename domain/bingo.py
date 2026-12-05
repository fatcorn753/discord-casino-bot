"""ビンゴ（75 球・5×5・中央 FREE）の規則。カードの作成と、球を引いて最初のビンゴまで進める計算。

抽選のビンゴ形式で使う。当たりは締切の時点で決め（先に精算）、画面はその結果をなぞって実況する。
"""

import random
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

SIZE = 5
FREE = 0  # 中央のマス。最初から開いている
BALLS = 75
LETTERS = "BINGO"
PER_COLUMN = BALLS // SIZE  # 1列 15 個（B=1〜15、I=16〜30 …）

# 横 5・縦 5・斜め 2 の 12 本。マスは行優先の 0〜24
LINES: tuple[tuple[int, ...], ...] = (
    *(tuple(r * SIZE + c for c in range(SIZE)) for r in range(SIZE)),
    *(tuple(r * SIZE + c for r in range(SIZE)) for c in range(SIZE)),
    tuple(i * SIZE + i for i in range(SIZE)),
    tuple(i * SIZE + (SIZE - 1 - i) for i in range(SIZE)),
)


def new_card(rng: random.Random) -> list[int]:
    """カードを1枚作る。列ごとに決まった範囲から5つ選び、中央は FREE（0）。"""
    columns = [rng.sample(range(c * PER_COLUMN + 1, (c + 1) * PER_COLUMN + 1), SIZE) for c in range(SIZE)]
    card = [columns[c][r] for r in range(SIZE) for c in range(SIZE)]
    card[(SIZE * SIZE) // 2] = FREE
    return card


def is_valid_card(card: Iterable[int]) -> bool:
    cells = list(card)
    if len(cells) != SIZE * SIZE or cells[(SIZE * SIZE) // 2] != FREE:
        return False
    for i, n in enumerate(cells):
        if i == (SIZE * SIZE) // 2:
            continue
        c = i % SIZE
        if not c * PER_COLUMN < n <= (c + 1) * PER_COLUMN:
            return False
    return len({n for n in cells if n != FREE}) == SIZE * SIZE - 1


def ball_label(n: int) -> str:
    """球の表示（例: 12 → B-12）。"""
    return f"{LETTERS[(n - 1) // PER_COLUMN]}-{n}"


def _open_counts(card: list[int], drawn: set[int]) -> list[int]:
    """線ごとの、まだ開いていないマスの数。"""
    return [sum(1 for i in line if card[i] != FREE and card[i] not in drawn) for line in LINES]


def remaining(card: list[int], drawn: set[int]) -> int:
    """いちばん揃いそうな線の、残りのマスの数（0 ならビンゴ、1 ならリーチ）。"""
    return min(_open_counts(card, drawn))


def is_bingo(card: list[int], drawn: set[int]) -> bool:
    return 0 in _open_counts(card, drawn)


def is_reach(card: list[int], drawn: set[int]) -> bool:
    """あと1つでビンゴ（まだビンゴではない）。"""
    counts = _open_counts(card, drawn)
    return 0 not in counts and 1 in counts


@dataclass(frozen=True)
class BingoStep:
    """1球引いたあとの様子。reach はリーチ中の人（ビンゴの人は含めない）、bingo はこの球でビンゴした人。"""

    ball: int
    reach: tuple[int, ...]
    bingo: tuple[int, ...]


def play(cards: Mapping[int, list[int]], order: Iterable[int]) -> list[BingoStep]:
    """球を順に引き、誰かがビンゴした球で止める。cards は {user_id: カード}。

    75 球をすべて引けば全員ビンゴになるので、カードが1枚でもあれば必ず止まる。同じ球で揃った人は全員が当選。
    """
    drawn: set[int] = set()
    steps: list[BingoStep] = []
    for ball in order:
        drawn.add(ball)
        bingo = tuple(u for u, card in cards.items() if is_bingo(card, drawn))
        reach = tuple(u for u, card in cards.items() if u not in bingo and is_reach(card, drawn))
        steps.append(BingoStep(ball, reach, bingo))
        if bingo:
            break
    return steps


def split_prize(prize: int, winners: list[int]) -> dict[int, int]:
    """賞金を当選者で山分けする。割り切れない端数は、先に参加した人から1ずつ足す（winners は参加順）。"""
    if not winners:
        return {}
    base, rest = divmod(prize, len(winners))
    return {u: base + (1 if i < rest else 0) for i, u in enumerate(winners)}
