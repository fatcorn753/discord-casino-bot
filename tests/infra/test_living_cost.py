import datetime

import pytest

from domain.types import INITIAL_BALANCE
from infra.db.repositories import open_repositories
from services.economy import EconomyService
from tests.support import set_test_balance, set_test_debt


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
    set_test_balance(eco, 1, 203_000)
    _mark_daily_activity(eco, 1, today)
    service = _service(eco)

    collected = service.collect_living_costs(0, today, 100_000, 0.002)

    assert collected == {1: 206}
    assert eco.wallet.balance(1) == 203_000 - 206
    assert eco.bank.house_account()["balance"] == 206
    assert service.collect_living_costs(0, today, 100_000, 0.002) == {}
    assert eco.bank.house_account()["balance"] == 206


def test_living_cost_skips_inactive_users(eco):
    today = eco.db.clock.today()
    eco.wallet.balance(1)
    set_test_balance(eco, 1, 500_000)
    _mark_daily_activity(eco, 1, today - datetime.timedelta(days=8))

    assert _service(eco).collect_living_costs(0, today, 100_000, 0.002) == {}
    assert eco.wallet.balance(1) == 500_000


def test_living_cost_skips_teiai_debt(eco):
    today = eco.db.clock.today()
    eco.wallet.balance(1)
    set_test_balance(eco, 1, 500_000)
    _mark_daily_activity(eco, 1, today)
    set_test_debt(eco, 1, 1)

    assert _service(eco).collect_living_costs(0, today, 100_000, 0.002) == {}
    assert eco.wallet.balance(1) == 500_000


def test_living_cost_does_not_charge_below_exemption_or_without_liquid_assets(eco):
    today = eco.db.clock.today()
    eco.wallet.balance(1)
    _mark_daily_activity(eco, 1, today)
    service = _service(eco)

    assert service.collect_living_costs(0, today, 100_000, 0.002) == {}
    assert eco.wallet.balance(1) == INITIAL_BALANCE

    next_day = today + datetime.timedelta(days=1)
    eco.wallet.balance(2)
    set_test_balance(eco, 2, 0)
    _mark_daily_activity(eco, 2, next_day)
    assert service.collect_living_costs(0, next_day, 100_000, 0.002) == {}
    assert eco.wallet.balance(2) == 0
