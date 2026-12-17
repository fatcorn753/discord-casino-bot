"""ブラックジャックの return_distribution() が、Game の 17 スタンド戦略の実プレイと一致する（1 デッキ有限枚数）。"""

import random

from domain.games import blackjack


def _play_once(rng: random.Random) -> float:
    game = blackjack.Game(rng)
    while not game.finished and blackjack.value(game.player) < 17:
        game.hit()
    if not game.finished:
        game.stand()
    return {"blackjack": 1.5, "win": 1.0, "push": 0.0}.get(game.result(), -1.0)


def test_exact_finite_deck_distribution_matches_real_play():
    dist = blackjack.return_distribution()
    assert abs(sum(dist.values()) - 1.0) < 1e-12 and set(dist) == {-1.0, 0.0, 1.0, 1.5}
    rng = random.Random(20261217)
    n = 60_000
    seen: dict[float, int] = {}
    for _ in range(n):
        r = _play_once(rng)
        seen[r] = seen.get(r, 0) + 1
    for r, p in dist.items():
        assert abs(seen.get(r, 0) / n - p) < 0.01, (r, p, seen.get(r, 0) / n)  # 標準誤差 0.2% の 5 倍
    w = sum(p * r for r, p in dist.items() if r > 0)
    assert abs(w - 0.4357645) < 1e-6  # 無限デッキ近似の 0.4337 とは違う、有限枚数の値
