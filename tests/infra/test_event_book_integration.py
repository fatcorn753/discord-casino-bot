"""イベント時の全参加者共通な連続二面擬似板（#441）の DB・取引統合テスト。"""

import sqlite3

import pytest

from domain import market
from domain import options as opt
from domain.errors import Failure
from infra.clock import ConfigClock
from infra.db.repositories import open_repositories
from infra.db.schema.runner import CURRENT_SCHEMA_VERSION, initialize_db

pytestmark = pytest.mark.real_scope


class _FixedClock(ConfigClock):
    def __init__(self, ts: float) -> None:
        super().__init__({})
        self._ts = ts

    def now_ts(self) -> float:
        return self._ts

    def advance(self, seconds: float) -> None:
        self._ts += seconds


def _setup_market(tmp_path, ts: float = 1_700_000_000.0):
    clock = _FixedClock(ts)
    repos = open_repositories(str(tmp_path / "eb.db"), strict=True, clock=clock)
    for sym in market.SYMBOLS:
        repos.market.market_set(ts, 1000.0, 0, sym.key)
    for gid in (1, 2):
        g = repos.for_guild(gid)
        for uid in (10, 20):
            g.wallet.credit(uid, 500_000, "テスト支給")
        g.bank.bank_deposit(10, 200_000, ts)
    return repos, clock


def test_normal_trading_unchanged_outside_events(tmp_path):
    """イベント時間外の通常売買は、連続擬似板の影響を一切受けず従来通りの価格で約定する。"""
    repos, clock = _setup_market(tmp_path)
    g1 = repos.for_guild(1)

    res = g1.crypto.crypto_buy(10, 100_000, 1000.0, "teio")
    assert res.ok
    # イベントなしなのでスポット 1000.0 ちょうどで 100,000 口（100 枚）買える
    expected_units, expected_total, _ = market.buy_quote(100_000, 1000.0, 0.0)
    assert res.units == expected_units
    assert res.money == expected_total
    # market_event_book に行は作られない
    row = repos.db.conn.execute("SELECT COUNT(*) FROM market_event_book").fetchone()
    assert row[0] == 0


def test_shared_book_across_guilds_and_users_no_subaccount_reset(tmp_path):
    """イベント中は全サーバー・全ユーザーで単一の板状態を共有し、別サーバー・別ユーザーでもリセットされない。"""
    repos, clock = _setup_market(tmp_path)
    now = clock.now_ts()
    with repos.db.tx():
        repos.db.conn.execute(
            "INSERT INTO earnings (symbol, announce_at, release_at, direction, size, announced, released, leak_hint) "
            "VALUES ('teio', ?, ?, 1, 0.15, 1, 0, 1)",
            (now - 60.0, now + 3600.0),
        )

    g1 = repos.for_guild(1)
    g2 = repos.for_guild(2)

    # ギルド 1 のユーザー 10 が大口現物買い
    r1 = g1.crypto.crypto_buy(10, 50_000, 1000.0, "teio")
    assert r1.ok
    # 同じ予算 50,000 でも、板がすでに上に押されているためギルド 2 のユーザー 20 が買える口数はさらに減る
    r2 = g2.crypto.crypto_buy(20, 50_000, 1000.0, "teio")
    assert r2.ok
    assert r2.units < r1.units

    # market_event_book には 1 行（全サーバー共通）しか存在しない
    rows = repos.db.conn.execute("SELECT event_key, log_odds, inventory FROM market_event_book").fetchall()
    assert len(rows) == 1
    assert rows[0]["log_odds"] > 0.0
    assert rows[0]["inventory"] < 0.0


def test_cross_instrument_no_bypass_spot_margin_option(tmp_path):
    """現物・信用・オプションが同一イベント板を共有し、現物買い後にオプションや信用で安価に迂回できない。"""
    repos, clock = _setup_market(tmp_path)
    now = clock.now_ts()
    with repos.db.tx():
        repos.db.conn.execute(
            "INSERT INTO earnings (symbol, announce_at, release_at, direction, size, announced, released, leak_hint) "
            "VALUES ('teio', ?, ?, 1, 0.15, 1, 0, 1)",
            (now - 60.0, now + 3600.0),
        )

    g1 = repos.for_guild(1)
    g2 = repos.for_guild(2)

    # 買いフローが入る前のコール見積もり口数
    err0, _k0, units_before, _c0 = g2.options.option_buy_quote(opt.CALL, "teio", 10_000, now)
    assert err0 is None

    # ギルド 1 で現物買い＋信用買い建て（決算告知中は維持率上 1 倍）を実行して板を押し上げる
    r_spot = g1.crypto.crypto_buy(10, 40_000, 1000.0, "teio")
    assert r_spot.ok
    r_margin = g1.margin.long_open(20, 20_000, 1000.0, 1, "teio")
    assert r_margin.ok

    # その後のコール見積もり・実購入では単価が上がり、同じ予算で買える口数が明確に減る
    err1, _k1, units_after, _c1 = g2.options.option_buy_quote(opt.CALL, "teio", 10_000, now)
    assert err1 is None
    assert units_after < units_before

    ok_opt, res_opt = g2.options.option_buy(20, opt.CALL, "teio", 10_000, now)
    assert ok_opt
    assert not isinstance(res_opt, Failure)
    assert res_opt["units"] == units_after

    # さらにコール購入自体も板の log_odds を押し上げている
    row_after_opt = repos.db.conn.execute("SELECT log_odds FROM market_event_book").fetchone()
    assert row_after_opt["log_odds"] > 0.0


def test_opposite_margin_close_and_time_resilience_in_db(tmp_path):
    """信用買い建て→決済の反対売買および無注文時間経過で、DB 上の板在庫が正しく回復する。"""
    repos, clock = _setup_market(tmp_path)
    now = clock.now_ts()
    with repos.db.tx():
        repos.db.conn.execute(
            "INSERT INTO market_rumors (symbol, leak_ts, jump_at, direction, size, real, hint, resolved) "
            "VALUES ('cs', ?, ?, 1, 0.08, 1, 1, 0)",
            (now - 60.0, now + 7200.0),
        )

    g1 = repos.for_guild(1)
    r_open = g1.margin.long_open(10, 20_000, 1000.0, 2, "cs")
    assert r_open.ok
    st_open = repos.db.conn.execute("SELECT log_odds, inventory FROM market_event_book").fetchone()
    assert st_open["log_odds"] > 0.0
    assert st_open["inventory"] < 0.0

    # 半減期（30分）経過後に見積もると、在庫のみ減衰し log_odds は保持されている
    clock.advance(1800.0)
    q_later = repos.event_book.quote("cs", 1000.0, 0.0, clock.now_ts())
    assert q_later is not None
    assert q_later[1].next_state.log_odds == pytest.approx(st_open["log_odds"], rel=1e-9)
    assert q_later[1].next_state.inventory == pytest.approx(st_open["inventory"] * 0.5, rel=1e-9)

    # 反対売買（信用買い決済）で在庫・log_odds がほぼ 0 に戻る（経過時間による E_global 減衰の微小差を許容）
    r_close = g1.margin.long_close(10, None, 1000.0, "cs")
    assert r_close.ok
    st_close = repos.db.conn.execute("SELECT log_odds, inventory FROM market_event_book").fetchone()
    assert abs(st_close["log_odds"]) < 1e-3
    assert st_close["inventory"] > st_open["inventory"]


def test_v36_to_v37_migration_creates_market_event_book(tmp_path):
    """v36 DB から v37 へ無損失移行し、market_event_book が作成される。"""
    path = str(tmp_path / "v36.db")
    conn = sqlite3.connect(path)
    try:
        initialize_db(conn, path)
        conn.executescript(
            """
            DROP TABLE market_event_book;
            PRAGMA user_version = 36;
            """
        )
        conn.commit()
        report = initialize_db(conn, path)
        assert report.start_version == 36
        assert report.end_version == CURRENT_SCHEMA_VERSION
        assert report.applied == ("v36_to_v37_market_event_book",)
        assert report.invariants_checked is True
        exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='market_event_book'").fetchone()
        assert exists is not None
    finally:
        conn.close()
