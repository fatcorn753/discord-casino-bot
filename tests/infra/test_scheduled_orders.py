"""証券の時間指定（予約）注文（#438）のパース・永続化・自動約定・取消のテスト。"""

import datetime

import pytest

from domain import schedule_order as sched
from domain.errors import Failure
from domain.ports.clock import IClock
from infra.db.repositories import open_repositories
from services.market import MarketService

pytestmark = pytest.mark.real_scope

G, U = 111, 1001
# 2026-12-15 18:00:00 +09:00
BASE_DT = datetime.datetime(2026, 12, 15, 18, 0, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=9)))
NOW = BASE_DT.timestamp()


class _Clock(IClock):
    def __init__(self, ts: float = NOW) -> None:
        self.ts = ts

    def now(self) -> datetime.datetime:
        return datetime.datetime.fromtimestamp(self.ts)

    def today(self) -> datetime.date:
        return self.now().date()

    def offset_hours(self) -> float:
        return 9.0


@pytest.fixture
def env():
    clock = _Clock()
    repos = open_repositories(":memory:", clock=clock, strict=True)
    svc = MarketService(
        market_data=repos.market,
        market_events_repo=repos.market_events,
        earnings_repo=repos.earnings,
        crypto=repos.crypto,
        margin=repos.margin,
        bonds_repo=repos.bonds,
        options_repo=repos.options,
        bank=repos.bank,
        clock=clock,
    )
    yield repos.for_guild(G), svc, clock
    repos.close()


def test_parse_schedule_offsets_and_datetimes():
    ok1, ts1 = sched.parse_schedule("+30m", NOW, 9.0)
    assert ok1 and ts1 == pytest.approx(NOW + 1800)

    ok2, ts2 = sched.parse_schedule("1時間30分", NOW, 9.0)
    assert ok2 and ts2 == pytest.approx(NOW + 5400)

    ok3, ts3 = sched.parse_schedule("21:30", NOW, 9.0)
    assert ok3 and ts3 == pytest.approx(NOW + 3.5 * 3600)

    # すでに過ぎた時刻は翌日扱い
    ok4, ts4 = sched.parse_schedule("09:00", NOW, 9.0)
    assert ok4 and ts4 == pytest.approx(NOW + 15 * 3600)

    ok5, ts5 = sched.parse_schedule("12/16 09:00", NOW, 9.0)
    assert ok5 and ts5 == pytest.approx(NOW + 15 * 3600)

    assert not sched.parse_schedule("invalid", NOW, 9.0)[0]
    assert not sched.parse_schedule("10d", NOW, 9.0)[0]


def test_schedule_order_execute_and_cancel(env):
    repos, svc, clock = env
    repos.wallet.credit(U, 50_000, "テスト")
    prices = svc.latest_prices()

    # 30分後に現物買い予約
    ok, row = svc.schedule_order(G, U, 999, "buy_spot", "cs", 10_000, 1, "+30m")
    assert ok and not isinstance(row, Failure)
    assert len(svc.list_scheduled_orders(G, U)) == 1

    # まだ時刻前なので実行されない
    assert svc.execute_due_scheduled_orders(clock.ts + 600, prices) == []

    # 時刻到達 → 自動約定
    clock.ts += 1805
    results = svc.execute_due_scheduled_orders(clock.ts, prices)
    assert len(results) == 1
    assert results[0][1] is True
    assert svc.crypto_holding(G, U, "cs")[0] > 0
    assert svc.list_scheduled_orders(G, U) == []

    # 予約して取消
    ok2, row2 = svc.schedule_order(G, U, 999, "sell_spot", "cs", 100, 1, "+1h")
    assert ok2 and not isinstance(row2, Failure)
    assert svc.cancel_scheduled_order(G, U, row2["id"]) is True
    assert svc.list_scheduled_orders(G, U) == []

    # 残高不足のまま約定時刻を迎えた場合は failed で終了
    ok3, row3 = svc.schedule_order(G, U, 999, "buy_spot", "cs", 9_999_999, 1, "+10m")
    assert ok3 and not isinstance(row3, Failure)
    clock.ts += 700
    res3 = svc.execute_due_scheduled_orders(clock.ts, prices)
    assert len(res3) == 1 and res3[0][1] is False
