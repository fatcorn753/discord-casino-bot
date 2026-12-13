import datetime

import pytest

from domain import living_cost
from domain.types import INITIAL_BALANCE
from infra.db.repositories import open_repositories
from services.economy import EconomyService
from tests.support import set_test_balance, set_test_debt

K, R_MAX = 30_000, 0.005


@pytest.fixture
def eco(tmp_path):
    return open_repositories(str(tmp_path / "living-cost.db"))


def _service(eco) -> EconomyService:
    return EconomyService(
        wallet=eco.wallet,
        notices=eco.notices,
        earnings=eco.earnings,
        records=eco.records,
        clock=eco.db.clock,
        shop=eco.shop,
        crypto=eco.crypto,
        bonds=eco.bonds,
        assets=eco.assets,
        company=eco.company,
    )


def _mark_daily_activity(eco, user_id: int, day: datetime.date) -> None:
    eco.wallet.balance(user_id)
    eco.db.conn.execute(
        "INSERT INTO user_daily (guild_id, user_id, streak, last_daily) VALUES (0, ?, 1, ?)",
        (user_id, day.isoformat()),
    )


def test_living_cost_collects_once_and_funds_teiai_house(eco):
    today = eco.db.clock.today()
    eco.wallet.balance(1)
    set_test_balance(eco, 1, 200_000)
    _mark_daily_activity(eco, 1, today)
    service = _service(eco)

    want = living_cost.calculate(200_000, True, K, R_MAX)
    collected = service.collect_living_costs(0, today, K, R_MAX)

    assert collected == {1: want}
    assert eco.wallet.balance(1) == 200_000 - want
    assert eco.bank.house_account()["balance"] == want
    assert service.collect_living_costs(0, today, K, R_MAX) == {}
    assert eco.bank.house_account()["balance"] == want


def test_living_cost_skips_inactive_users(eco):
    today = eco.db.clock.today()
    eco.wallet.balance(1)
    set_test_balance(eco, 1, 500_000)
    _mark_daily_activity(eco, 1, today - datetime.timedelta(days=8))

    assert _service(eco).collect_living_costs(0, today, K, R_MAX) == {}
    assert eco.wallet.balance(1) == 500_000


def test_living_cost_closes_one_pelica_debt_dodge_loophole(eco):
    """#369: 種銭 1P 借入で生活費が 0 になる抜け道を塞ぎ、借金は純資産から差し引くだけにする。"""
    today = eco.db.clock.today()
    eco.wallet.balance(1)
    set_test_balance(eco, 1, 200_000)
    _mark_daily_activity(eco, 1, today)
    set_test_debt(eco, 1, 1)

    want = living_cost.calculate(199_999, True, K, R_MAX)
    assert want > 0
    assert _service(eco).collect_living_costs(0, today, K, R_MAX) == {1: want}
    assert eco.wallet.balance(1) == 200_000 - want


def test_living_cost_closes_zero_cash_dodge_by_deducting_from_deposit(eco):
    """#369: 現金 0 で全額を帝愛信託へ退避していても、信託から生活費を引き落とす。"""
    today = eco.db.clock.today()
    now_ts = eco.db.clock.now_ts()
    eco.wallet.credit(1, 200_000, "テスト")
    assert eco.bank.bank_deposit(1, 200_000, now_ts)[0]
    set_test_balance(eco, 1, 0)
    _mark_daily_activity(eco, 1, today)

    want = living_cost.calculate(200_000, True, K, R_MAX)
    collected = _service(eco).collect_living_costs(0, today, K, R_MAX)
    assert collected == {1: want}
    assert eco.wallet.balance(1) == 0
    assert eco.bank.deposit_of(1) == 200_000 - want
    assert eco.bank.house_account()["balance"] == want


def test_living_cost_respects_cash_floor_and_newcomer_protection(eco):
    today = eco.db.clock.today()
    eco.wallet.balance(1)  # INITIAL_BALANCE = 1,000 → c(1000) == 0
    _mark_daily_activity(eco, 1, today)
    service = _service(eco)

    assert service.collect_living_costs(0, today, K, R_MAX) == {}
    assert eco.wallet.balance(1) == INITIAL_BALANCE

    next_day = today + datetime.timedelta(days=1)
    eco.wallet.balance(2)
    set_test_balance(eco, 2, 400)  # cash_floor=500 以下は引き落とさない
    _mark_daily_activity(eco, 2, next_day)
    assert service.collect_living_costs(0, next_day, K, R_MAX, cash_floor=500) == {}
    assert eco.wallet.balance(2) == 400
