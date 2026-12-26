"""デイリー連続の停止期間（期間中の欠席では切れない・守り券も減らない）。"""

import datetime
import random

import pytest

from domain import streak
from domain.shop import STREAK_GUARD
from infra.db.repositories import open_repositories

G, U = 1, 10
pytestmark = pytest.mark.real_scope


def d(month, day, year=2026):
    return datetime.date(year, month, day)


def test_missed_days_skips_only_the_frozen_period():
    assert streak.missed_days(d(12, 22), d(12, 24)) == 1
    assert streak.missed_days(d(12, 24), d(1, 5, 2027)) == 0
    assert streak.missed_days(d(12, 23), d(12, 27)) == 1  # 12/24 だけ数える
    assert streak.missed_days(d(4, 9, 2027), d(4, 13, 2027)) == 2  # 4/11 と 4/12
    assert streak.missed_days(d(4, 20, 2027), d(4, 20, 2027)) == 0


def test_streak_continues_over_the_frozen_period_without_using_guards(tmp_path):
    eco = open_repositories(str(tmp_path / "t.db"), strict=True)
    a = eco.for_guild(G)
    a.wallet.claim_daily(U, d(12, 23), rng=random.Random(1))
    a.wallet.claim_daily(U, d(12, 24), rng=random.Random(1))
    a.inventory.add(G, U, STREAK_GUARD, 3)
    result = a.wallet.claim_daily(U, d(2, 1, 2027), rng=random.Random(1))
    assert (result.streak, result.guarded) == (3, 0)
    assert a.inventory.items(G, U) == {STREAK_GUARD: 3}
