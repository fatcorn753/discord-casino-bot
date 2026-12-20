"""Issue #348（#347 に向けた会社収益モデルの再設計）の単体・結合テスト。"""

import sqlite3

import pytest

from domain import company as co
from infra.db.repositories import open_repositories
from infra.db.schema.runner import CURRENT_SCHEMA_VERSION, initialize_db

pytestmark = pytest.mark.real_scope

G, U, V, W = 10, 1, 2, 3
DAY = 86400.0
NOON = 1_794_884_400.0
TZ = 9.0


@pytest.fixture
def eco(tmp_path):
    r = open_repositories(str(tmp_path / "co348.db"))
    yield r.for_guild(G)
    r.close()


def _found(eco, uid: int, kind: str = "mine", name: str = "テスト商事", now: float = NOON):
    eco.wallet.credit(uid, 500_000, "テスト支給")
    ok, res = eco.company.company_found(uid, name, kind, now)
    assert ok, res
    return res


def test_found_cost_and_diminishing_returns_curve():
    """#348: 設立費 20,000P（うち 50% が運転資金）、全業種で収穫逓減カーブを満たす。"""
    assert co.found_total_cost() == 20_000
    assert co.INITIAL_CAPITAL == 10_000
    assert co.INITIAL_CAPITAL / co.found_total_cost() == pytest.approx(0.5)
    assert co.bond_cap(1) == co.BUILD_COSTS[1]  # Lv1 社債上限 = Lv2 増築費

    for kind in co.KINDS:
        profits = [co.expected_daily_net_profit(kind, lv) for lv in range(1, co.MAX_LEVEL + 1)]
        rates = [co.expected_daily_net_rate(kind, lv) for lv in range(1, co.MAX_LEVEL + 1)]
        # レベルが上がると日次純利益は単調増加するが、投資額あたりの純益率は単調減少（収穫逓減）
        assert all(profits[i] < profits[i + 1] for i in range(len(profits) - 1))
        assert all(rates[i] > rates[i + 1] for i in range(len(rates) - 1))

    # 採掘場 Lv1 はデイリー(200P)を明確に上回り、Lv5 でも 3,000P 前後で頭打ち
    assert 500 <= co.expected_daily_net_profit("mine", 1) <= 750
    assert 2500 <= co.expected_daily_net_profit("mine", 5) <= 3100


def test_per_company_daily_guarantee_prevents_first_come_starvation(eco, monkeypatch):
    """#348: 大口会社が買取プールと全体枠を使い切っても、小口会社は自社基礎保証枠で確実に出荷できる。"""
    monkeypatch.setattr(co, "DAILY_GRANT", 500)
    _found(eco, U, "mine", "大口商事")
    _found(eco, V, "mine", "小口商事")
    # U を Lv3 まで増築し、3日分溜めてから先に出荷させる
    eco.company.company_invest(U, co.BUILD_COSTS[1] + co.BUILD_COSTS[2], NOON)
    assert eco.company.company_upgrade(U, NOON)[0]
    assert eco.company.company_upgrade(U, NOON)[0]

    t = NOON + 3 * DAY
    eco.company.company_get(U, t)
    eco.company.company_get(V, t)
    # 買取プールを空にして大口 U が先に出荷 → 全体枠 DAILY_GRANT も枯らす
    with eco.db.tx():
        eco.bank.house_pay_for(G, eco.bank.house_balance_for(G))
    ok_u, res_u = eco.company.company_ship(U, t)
    assert ok_u and res_u["paid"] > 0
    assert eco.bank.house_balance_for(G) == 0
    day = co.day_of(t, TZ)
    assert eco.bank.house_grant_left_for(G, day, co.DAILY_GRANT) == 0

    # この状態でも小口 V は自社基礎保証枠（company_daily_guarantee）で出荷できる
    v_view = eco.company.company_get(V, t)
    want_guarantee = co.company_daily_guarantee("mine", 1)
    assert v_view["own_grant_left"] == want_guarantee
    assert v_view["budget"] == want_guarantee
    ok_v, res_v = eco.company.company_ship(V, t)
    assert ok_v and res_v["paid"] == want_guarantee

    # 翌日には自社保証枠がリセットされる
    next_view = eco.company.company_get(V, t + DAY)
    assert next_view["own_grant_left"] == want_guarantee


def test_full_storage_stops_variable_cost_automatically(eco):
    """#348: 倉庫満杯時は生産と変動費を自動停止し、維持費のみ課すことで理不尽な放置倒産を防ぐ。"""
    _found(eco, U, "mine", "マイペース商事")
    # 倉庫を満杯（3日分）まで溜めた直後の資金を記録
    t_full = NOON + 4 * DAY
    c_full = eco.company.company_get(U, t_full)
    assert c_full is not None
    assert c_full["storage_full"] is True
    assert c_full["variable_cost"] == 0
    funds_at_full = c_full["funds"]

    # さらに 10 日間（> BANKRUPT_DAYS）出荷せずに放置しても、維持費のみ（24P × 10 = 240P）で倒産しない
    t_later = t_full + 10 * DAY
    c_later = eco.company.company_get(U, t_later)
    assert c_later is not None
    assert c_later["unpaid_days"] == 0
    assert c_later["funds"] == funds_at_full - 10 * co.daily_upkeep(1)


def test_teiai_daily_order_applies_bonus_up_to_target(eco):
    """#347/#348: 帝愛の注文の対象業種は目標残量まで高値ボーナスで買い取られ、超過分は通常価格に戻る。"""
    day = co.day_of(NOON + 2 * DAY, TZ)
    order = co.daily_order(G, day)
    # 対象業種と対象外業種を 1 社ずつ設立
    other_kind = next(k for k in co.KINDS if k != order.kind)
    _found(eco, U, order.kind, "特需商事")
    _found(eco, V, other_kind, "通常商事")

    t = NOON + 2 * DAY
    view_u = eco.company.company_get(U, t)
    assert view_u["order_kind"] == order.kind
    assert view_u["order_bonus_mult"] == pytest.approx(order.bonus_mult)
    assert view_u["order_remaining"] > 0

    # 対象業種の出荷額が、通常価格出荷（sale）より高くなる
    price_u = view_u["price"]
    normal_paid, _, _ = co.sale(view_u["stock"], price_u, view_u["budget"])
    ok_u, res_u = eco.company.company_ship(U, t)
    assert ok_u and res_u["paid"] > normal_paid

    # 注文残量が減っていること
    view_after = eco.company.company_get(U, t)
    assert view_after["order_remaining"] < view_u["order_remaining"]

    # 対象外業種の出荷は通常価格のまま
    view_v = eco.company.company_get(V, t)
    expected_v, _, _ = co.sale(view_v["stock"], view_v["price"], view_v["budget"])
    ok_v, res_v = eco.company.company_ship(V, t)
    assert ok_v and res_v["paid"] == expected_v


def test_v37_to_v38_migration_adds_company_guarantee_and_orders(tmp_path):
    """v37 DB から v38 へ無損失移行し、companies の保証枠列と teiai_orders が作成される。"""
    path = str(tmp_path / "v37.db")
    conn = sqlite3.connect(path)
    try:
        initialize_db(conn, path)
        conn.executescript(
            """
            DROP TABLE teiai_orders;
            PRAGMA user_version = 37;
            """
        )
        conn.commit()
        report = initialize_db(conn, path)
        assert report.start_version == 37
        assert report.end_version == CURRENT_SCHEMA_VERSION
        assert report.applied == ("v37_to_v38_company_guarantee_and_orders",)
        assert report.invariants_checked is True
        exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='teiai_orders'").fetchone()
        assert exists is not None
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(companies)").fetchall()}
        assert {"grant_day", "grant_used"} <= cols
    finally:
        conn.close()
