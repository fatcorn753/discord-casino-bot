"""ブラックジャック。1デッキ、ディーラーは17でスタンド（ソフト17も）。スプリット・保険なし。"""

import random
from collections import defaultdict
from dataclasses import dataclass, field
from functools import cache

from domain.ports import get_catalogs

_CFG = get_catalogs().games().blackjack
SUITS = list(_CFG.suits)
RANKS = list(_CFG.ranks)


def new_deck(rng: random.Random) -> list[tuple[str, str]]:
    deck = [(r, s) for s in SUITS for r in RANKS]
    rng.shuffle(deck)
    return deck


def card_text(card) -> str:
    return f"{card[1]}{card[0]}"


def hand_text(cards) -> str:
    return " ".join(f"`{card_text(c)}`" for c in cards)


def value(cards) -> int:
    """手札の合計。Aは1か11のうち、バーストしない最大の方。"""
    total, aces = 0, 0
    for rank, _ in cards:
        match rank:
            case "A":
                aces += 1
                total += 11
            case "J" | "Q" | "K":
                total += 10
            case _:
                total += int(rank)
    while total > 21 and aces:
        total -= 10
        aces -= 1
    return total


def is_blackjack(cards) -> bool:
    return len(cards) == 2 and value(cards) == 21


@dataclass
class Game:
    rng: random.Random
    deck: list[tuple[str, str]] = field(default_factory=list)
    player: list[tuple[str, str]] = field(default_factory=list)
    dealer: list[tuple[str, str]] = field(default_factory=list)
    doubled: bool = False
    finished: bool = False

    def __post_init__(self):
        self.deck = new_deck(self.rng)
        self.player = [self.deck.pop(), self.deck.pop()]
        self.dealer = [self.deck.pop(), self.deck.pop()]
        # 最初の2枚で決着（ナチュラル）なら、すぐ終わる
        if is_blackjack(self.player) or is_blackjack(self.dealer):
            self.finished = True

    def hit(self) -> None:
        if self.finished:  # ナチュラル確定後やスタンド後には、もう引かせない
            return
        self.player.append(self.deck.pop())
        if value(self.player) >= 21:
            self.stand()

    def double(self) -> None:
        """賭け金を倍にして、1枚だけ引いて終わる。最初の2枚のときだけ有効。"""
        if self.finished or len(self.player) != 2:
            return
        self.doubled = True
        self.player.append(self.deck.pop())
        self.stand()

    def stand(self) -> None:
        if self.finished:
            return
        while value(self.dealer) < 17 and value(self.player) <= 21:
            self.dealer.append(self.deck.pop())
        self.finished = True

    def result(self) -> str:
        """ "blackjack" / "win" / "push" / "lose" / "bust"。"""
        p, d = value(self.player), value(self.dealer)
        if is_blackjack(self.player):
            return "push" if is_blackjack(self.dealer) else "blackjack"
        if is_blackjack(self.dealer):
            return "lose"
        if p > 21:
            return "bust"
        if d > 21 or p > d:
            return "win"
        return "push" if p == d else "lose"


def payout(result: str, bet: int) -> int:
    """受け取る総額（bet は、ダブルダウンした場合は倍になった後の賭け金）。ブラックジャックは3:2。"""
    return {"blackjack": bet * 5 // 2, "win": bet * 2, "push": bet}.get(result, 0)


def _rank_value(rank: str) -> int:
    if rank == "A":
        return 11
    if rank in ("J", "Q", "K"):
        return 10
    return int(rank)


_VALUES = tuple(range(2, 12))  # 山札の数え方: 札の価値（2〜11。A は 11、10・J・Q・K は 10）ごとの残り枚数


def _add_card_value(total: int, soft_aces: int, val: int) -> tuple[int, int]:
    total += val
    if val == 11:
        soft_aces += 1
    while total > 21 and soft_aces > 0:
        total -= 10
        soft_aces -= 1
    return total, soft_aces


def _draw(deck: tuple[int, ...]):
    """山札（価値ごとの残り枚数）から 1 枚引く。(価値, 引く確率, 引いたあとの山札) を順に返す。"""
    n = sum(deck)
    for idx, cnt in enumerate(deck):
        if cnt:
            yield _VALUES[idx], cnt / n, deck[:idx] + (cnt - 1,) + deck[idx + 1 :]


def _draw_many(deck: tuple[int, ...], count: int, vals: tuple[int, ...] = (), prob: float = 1.0):
    """山札から count 枚を順に引く。(引いた価値の並び, 確率, 引いたあとの山札) を順に返す。"""
    if count == 0:
        yield vals, prob, deck
        return
    for val, p, rest in _draw(deck):
        yield from _draw_many(rest, count - 1, (*vals, val), prob * p)


@cache
def _dealer_final(deck: tuple[int, ...], total: int, soft_aces: int) -> dict[int, float]:
    """ディーラーが 17 以上になるまで引いたときの最終合計の分布（バーストは 0）。"""
    if total > 21:
        return {0: 1.0}
    if total >= 17:
        return {total: 1.0}
    out: dict[int, float] = defaultdict(float)
    for val, prob, rest in _draw(deck):
        nt, ns = _add_card_value(total, soft_aces, val)
        for final, sub in _dealer_final(rest, nt, ns).items():
            out[final] += prob * sub
    return dict(out)


@cache
def _player_stage(deck: tuple[int, ...], pt: int, ps: int, dt: int, ds: int) -> dict[float, float]:
    """プレイヤーが 17 以上になるまで引き、そのあとディーラーが引いたときの純損益 R の分布。"""
    if pt > 21:
        return {-1.0: 1.0}
    if pt < 17:
        out: dict[float, float] = defaultdict(float)
        for val, prob, rest in _draw(deck):
            nt, ns = _add_card_value(pt, ps, val)
            for r, sub in _player_stage(rest, nt, ns, dt, ds).items():
                out[r] += prob * sub
        return dict(out)
    out = defaultdict(float)
    for dealer, prob in _dealer_final(deck, dt, ds).items():
        r = 1.0 if (dealer == 0 or pt > dealer) else (0.0 if pt == dealer else -1.0)
        out[r] += prob
    return dict(out)


def _initial_deck() -> tuple[int, ...]:
    counts = dict.fromkeys(_VALUES, 0)
    for rank in RANKS:
        counts[_rank_value(rank)] += len(SUITS)
    return tuple(counts[v] for v in _VALUES)


@cache
def return_distribution() -> dict[float, float]:
    """17 スタンド戦略での単位賭け金あたり純損益 R の厳密分布（1 デッキ有限枚数・{R: 確率}）。

    配り順は プレイヤー2枚 → ディーラー2枚。どちらかがナチュラルなら、すぐ決着（Game と同じ）。
    プレイヤーは 17 以上になるまで引き、ディーラーも 17 以上になるまで引く（残りの山札から）。ダブルダウンは含めない。
    """
    dist: dict[float, float] = defaultdict(float)
    deals: dict[tuple[tuple[int, ...], int, int, int, int], float] = defaultdict(float)  # 配り終えた状態ごとの確率
    for vals, prob, deck in _draw_many(_initial_deck(), 4):
        pt, ps = _add_card_value(*_add_card_value(0, 0, vals[0]), vals[1])
        dt, ds = _add_card_value(*_add_card_value(0, 0, vals[2]), vals[3])
        deals[(deck, pt, ps, dt, ds)] += prob
    for (deck, pt, ps, dt, ds), w in deals.items():
        p_bj, d_bj = pt == 21, dt == 21
        if p_bj or d_bj:
            dist[0.0 if (p_bj and d_bj) else (1.5 if p_bj else -1.0)] += w
            continue
        for r, sub in _player_stage(deck, pt, ps, dt, ds).items():
            dist[r] += w * sub
    return dict(dist)
