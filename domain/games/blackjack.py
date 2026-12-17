"""ブラックジャック。1デッキ、ディーラーは17でスタンド（ソフト17も）。スプリット・保険なし。"""

import itertools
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
        self.player.append(self.deck.pop())
        if value(self.player) >= 21:
            self.stand()

    def double(self) -> None:
        """賭け金を倍にして、1枚だけ引いて終わる。"""
        self.doubled = True
        self.player.append(self.deck.pop())
        self.stand()

    def stand(self) -> None:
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


def _add_card_value(total: int, soft_aces: int, val: int) -> tuple[int, int]:
    total += val
    if val == 11:
        soft_aces += 1
    while total > 21 and soft_aces > 0:
        total -= 10
        soft_aces -= 1
    return total, soft_aces


@cache
def _stand17_dist(total: int, soft_aces: int, rank_probs: tuple[tuple[int, float], ...]) -> dict[int, float]:
    if total > 21:
        return {0: 1.0}
    if total >= 17:
        return {total: 1.0}
    out: dict[int, float] = defaultdict(float)
    for val, prob in rank_probs:
        nt, ns = _add_card_value(total, soft_aces, val)
        for final_val, sub_prob in _stand17_dist(nt, ns, rank_probs).items():
            out[final_val] += prob * sub_prob
    return dict(out)


def _two_card_states(rank_probs: tuple[tuple[int, float], ...]) -> dict[tuple[int, int, bool], float]:
    states: dict[tuple[int, int, bool], float] = defaultdict(float)
    for (v1, p1), (v2, p2) in itertools.product(rank_probs, repeat=2):
        total, soft = _add_card_value(*_add_card_value(0, 0, v1), v2)
        states[(total, soft, total == 21)] += p1 * p2
    return dict(states)


def _accumulate_outcome(
    dist: dict[float, float],
    weight: float,
    p_dist: dict[int, float],
    d_dist: dict[int, float],
) -> None:
    for (pv, qp), (dv, qd) in itertools.product(p_dist.items(), d_dist.items()):
        if pv == 0:
            dist[-1.0] += weight * qp * qd
        elif dv == 0 or pv > dv:
            dist[1.0] += weight * qp * qd
        elif pv == dv:
            dist[0.0] += weight * qp * qd
        else:
            dist[-1.0] += weight * qp * qd


@cache
def return_distribution() -> dict[float, float]:
    """17 スタンド戦略での単位賭け金あたり純損益 R の厳密分布（無限デッキ近似・{R: 確率}）。"""
    counts: dict[int, int] = defaultdict(int)
    for rank in RANKS:
        counts[_rank_value(rank)] += 1
    total_ranks = len(RANKS)
    rank_probs = tuple((val, cnt / total_ranks) for val, cnt in sorted(counts.items()))
    two_cards = _two_card_states(rank_probs)

    dist: dict[float, float] = defaultdict(float)
    for (pt, ps, p_bj), wp in two_cards.items():
        p_dist = _stand17_dist(pt, ps, rank_probs)
        for (dt, ds, d_bj), wd in two_cards.items():
            w = wp * wd
            if p_bj or d_bj:
                r = 0.0 if (p_bj and d_bj) else (1.5 if p_bj else -1.0)
                dist[r] += w
                continue
            _accumulate_outcome(dist, w, p_dist, _stand17_dist(dt, ds, rank_probs))
    return dict(dist)
