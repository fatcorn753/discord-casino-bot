"""景気連動の入口: お金の総量に応じて、デイリー・地下作業・ミッション・会社の買取枠が絞られる。"""

import datetime

import pytest

from domain import company as co
from domain import missions
from domain.economy_throttle import throttled
from domain.types import DAILY_BASE, DAILY_STREAK_BONUS, INITIAL_BALANCE
from infra import catalogs
from infra.db.repositories import open_repositories
from tests.support import patch_throttle, set_test_balance

pytestmark = pytest.mark.real_scope

G, U, RICH = 10, 1, 2
TODAY = datetime.date(2026, 12, 1)
CFG = catalogs.economy().throttle


@pytest.fixture
def eco(tmp_path):
    return open_repositories(str(tmp_path / "throttle.db"), strict=True).for_guild(G)


def _make_rich(eco, cash: int = 1_000_000) -> None:
    """もう 1 人を作り、現金を持たせる（M を目標 T = 2 人 × 10,000 より大きくする）。"""
    eco.wallet.balance(RICH)
    set_test_balance(eco, RICH, cash)


def _g(eco) -> float:
    with eco.db.tx():
        return eco.wallet._account.throttle_multiplier(G)


# --------------------------------- 倍率 g の数え方 --------------------------------- #
def test_multiplier_is_one_while_money_is_below_target(eco):
    eco.wallet.balance(U)
    eco.wallet.balance(RICH)
    assert _g(eco) == 1.0  # 2 人 × 1,000 ≪ 目標 20,000


def test_multiplier_counts_cash_deposits_and_company_funds(eco):
    eco.wallet.balance(U)
    eco.wallet.balance(RICH)  # 目標 T = 2 人 × 10,000 = 20,000
    set_test_balance(eco, U, 15_000)
    set_test_balance(eco, RICH, 0)
    assert _g(eco) == 1.0  # M = 15,000
    eco.db.conn.execute("INSERT INTO teiai_deposits (guild_id, user_id, amount) VALUES (?, ?, 15_000)", (G, U))
    assert _g(eco) == pytest.approx(1.0 - 10_000 / 20_000)  # M = 30,000 = 1.5T
    eco.db.conn.execute(
        "INSERT INTO companies (guild_id, user_id, name, kind, funds, stock_ts, upkeep_day, created) "
        "VALUES (?, ?, 'x', 'mine', 30000, 0, '', 0)",
        (G, RICH),
    )
    assert _g(eco) == CFG.floor  # M = 60,000 = 3T


def test_multiplier_counts_only_users_with_recent_ledger(eco):
    eco.wallet.balance(U)
    set_test_balance(eco, U, 15_000)  # 1 人だけなら T = 10,000 で M = 15,000 = 1.5T
    assert _g(eco) == pytest.approx(0.5)
    week_ago = eco.db.now_ts() - (CFG.active_days + 1) * 86400
    eco.wallet.balance(RICH)
    set_test_balance(eco, RICH, 0)  # 現金は 0 にして、人数だけの違いを見る
    eco.db.conn.execute("UPDATE ledger SET ts=? WHERE guild_id=? AND user_id=?", (week_ago, G, RICH))
    assert _g(eco) == pytest.approx(0.5)  # 古い記録の人は数えない
    eco.db.conn.execute("UPDATE ledger SET ts=? WHERE guild_id=? AND user_id=?", (eco.db.now_ts(), G, RICH))
    assert _g(eco) == 1.0  # 2 人なら T = 20,000


def test_multiplier_is_per_guild(eco):
    _make_rich(eco)
    assert _g(eco) == CFG.floor
    assert eco.for_guild(20).wallet._account.throttle_multiplier(20) == 1.0


# --------------------------------- 各入口 --------------------------------- #
def test_daily_is_full_when_money_is_small_and_throttled_when_large(eco):
    full = eco.wallet.claim_daily(U, TODAY, 1)
    assert full.ok and full.amount == DAILY_BASE and full.throttle == 1.0
    _make_rich(eco)
    cut = eco.wallet.claim_daily(U, TODAY + datetime.timedelta(days=1), 2)
    assert cut.ok and cut.throttle == CFG.floor
    # 連続ボーナス込みの額にかかる
    assert cut.amount == throttled(DAILY_BASE + DAILY_STREAK_BONUS, CFG.floor) < DAILY_BASE


def test_initial_grant_is_never_throttled(eco):
    _make_rich(eco)
    assert _g(eco) == CFG.floor
    assert eco.wallet.balance(3) == INITIAL_BALANCE  # 新しい人は、お金が溢れていても満額


def _seed_pot(eco, pot: int) -> None:
    eco.wallet.balance(U)
    eco.db.conn.execute(
        "INSERT INTO labor_pot (guild_id, user_id, pot) VALUES (?, ?, ?) ON CONFLICT(guild_id, user_id) DO UPDATE SET pot=?",
        (G, U, pot, pot),
    )
    eco.db.conn.commit()


def test_labor_collect_pays_full_when_small_and_throttled_once_when_large(eco):
    now = eco.db.clock.now_ts()
    _seed_pot(eco, 1000)
    before = eco.wallet.balance(U)
    assert eco.labor.labor_collect(U, now, str(TODAY)) == 1000 - _skim(1000)  # 満額（ピンハネだけ引かれる）

    _make_rich(eco)
    _seed_pot(eco, 1000)
    before = eco.wallet.balance(U)
    got = eco.labor.labor_collect(U, now + 1, str(TODAY))
    assert throttled(1000, CFG.floor) == 100
    assert got == 100 - _skim(100)  # 1 回だけかかる（1000 × 0.1 = 100。10 にはならない）
    assert eco.wallet.balance(U) - before == got


def _skim(amount: int) -> int:
    from domain import teiai

    return teiai.labor_skim(amount)


def test_labor_click_itself_is_not_throttled(eco):
    """クリックは pot に足すだけ（お金は生まれない）。景気連動は受け取るときの 1 回だけ。"""
    _make_rich(eco)
    now = eco.db.clock.now_ts()
    ok = eco.labor.labor_click(U, now, str(TODAY))
    assert ok["ok"]
    pot = eco.db.conn.execute("SELECT pot FROM labor_pot WHERE guild_id=? AND user_id=?", (G, U)).fetchone()[0]
    assert pot == ok["pay"]


def _fixed_missions(monkeypatch):
    fixed = [missions.BY_ID["play5"], missions.BY_ID["win3"], missions.BY_ID["wager5k"]]
    monkeypatch.setattr(missions, "today_missions", lambda day: fixed)
    return fixed


def test_mission_rewards_are_full_when_small(eco, monkeypatch):
    _fixed_missions(monkeypatch)
    eco.wallet.balance(U)
    paid = bonus = 0
    for _ in range(8):
        ev = eco.records.record_play(U, "スロット", 1_000, 500, TODAY)
        paid += sum(r for _, r in ev["completed"])
        bonus += ev["bonus"]
    assert paid == 300 + 400 + 400 and bonus == missions.COMPLETE_BONUS


def test_mission_rewards_and_bonus_are_throttled_when_large(eco, monkeypatch):
    _fixed_missions(monkeypatch)
    _make_rich(eco)
    eco.wallet.balance(U)
    paid = bonus = 0
    for _ in range(8):
        ev = eco.records.record_play(U, "スロット", 1_000, 500, TODAY)
        paid += sum(r for _, r in ev["completed"])
        bonus += ev["bonus"]
    assert paid == sum(throttled(r, CFG.floor) for r in (300, 400, 400))
    assert bonus == throttled(missions.COMPLETE_BONUS, CFG.floor)
    ledger = eco.db.conn.execute(
        "SELECT COALESCE(SUM(delta), 0) FROM ledger WHERE guild_id=? AND user_id=? AND kind IN ('mission_reward', 'mission_bonus')",
        (G, U),
    ).fetchone()[0]
    assert ledger == paid + bonus  # 台帳にも減った額が入る


def test_company_daily_grant_is_throttled(eco, monkeypatch):
    now = co.day_start("2026-11-17", 9.0) + 86400 / 2
    patch_throttle(monkeypatch, per_capita_target=10**9)  # 設立のあいだは平常にしておく
    eco.wallet.credit(U, 5_000_000, "テスト")
    ok, _ = eco.company.company_found(U, "テスト商事", "mine", now)
    assert ok
    later = now + 86400 / 2
    eco.company.company_get(U, later)
    with eco.db.tx():
        eco.bank.house_pay_for(G, eco.bank.house_account()["balance"])  # 買取プールを空にする
    assert eco.company.company_get(U, later)["budget"] == co.DAILY_GRANT  # 平常: 満額

    monkeypatch.undo()
    assert eco.company.company_get(U, later)["budget"] == throttled(co.DAILY_GRANT, CFG.floor)  # 過熱: 絞られる


def test_daily_embed_shows_economy_state():
    from cogs.economy import embeds
    from domain.types import DailyResult

    normal = embeds.daily_embed(DailyResult(ok=True, amount=100, streak=1, balance=1000), "18時", 0)
    assert "景気: 平常" in (normal.description or "")
    hot = embeds.daily_embed(DailyResult(ok=True, amount=60, streak=1, balance=1000, throttle=0.6), "18時", 0)
    assert "景気: 過熱（入口 ×0.60）" in (hot.description or "")
