"""資産の回収（infra/db/schema/recall.py と manage.py recall）。"""

import os
import sqlite3

import pytest

import manage
from domain import market, recall, shop
from infra.db.repositories import open_repositories
from infra.db.schema.recall import RecallRunner
from tests.support import insert_test_loan, set_test_balance

pytestmark = pytest.mark.real_scope

G, G2 = 10, 20
RICH, MID, POOR, OTHER = 1, 2, 3, 4
CASH = {RICH: 1_000_000, MID: 50_000, POOR: 2_000}


def _setup(path: str) -> None:
    repos = open_repositories(path, strict=True)
    try:
        for uid, cash in CASH.items():
            repos.wallet.for_guild(G).balance(uid)
            set_test_balance(repos, uid, cash, guild_id=G)
        repos.wallet.for_guild(G2).balance(OTHER)
        set_test_balance(repos, OTHER, 300_000, guild_id=G2)
        repos.db.conn.execute(
            "INSERT INTO teiai_deposits (guild_id, user_id, amount) VALUES (?, ?, ?)", (G, MID, 20_000)
        )
        repos.db.conn.execute("INSERT INTO labor_pot (guild_id, user_id, pot) VALUES (?, ?, ?)", (G, POOR, 500))
        repos.db.conn.commit()
    finally:
        repos.close()


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "t.db")
    _setup(path)
    return path


def _runner(repos):
    return RecallRunner(repos)


def _balance(conn, gid, uid):
    return conn.execute("SELECT balance FROM accounts WHERE guild_id=? AND user_id=?", (gid, uid)).fetchone()[0]


def test_run_compresses_money_by_each_users_ratio(db):
    repos = open_repositories(db, strict=True)
    try:
        runner = _runner(repos)
        assert runner.unsupported() == [] and runner.blockers() == []
        with repos.db.tx():
            report = runner.run(repos.db.now_ts())
            runner.record(report, "t", repos.db.now_ts(), "")
        conn = repos.db.conn
        by_user = {(u.guild_id, u.user_id): u for u in report.users}
        rich = by_user[(G, RICH)]
        assert rich.ratio == pytest.approx(recall.ratio(CASH[RICH], CASH[RICH]))
        assert _balance(conn, G, RICH) == recall.scale(CASH[RICH], rich.ratio)
        assert _balance(conn, G, POOR) == recall.scale(CASH[POOR], by_user[(G, POOR)].ratio)
        mid = by_user[(G, MID)]
        assert mid.ratio == pytest.approx(recall.ratio(70_000, 70_000))  # 預金も純資産・総資産に入る
        assert conn.execute("SELECT amount FROM teiai_deposits WHERE user_id=?", (MID,)).fetchone()[0] == recall.scale(
            20_000, mid.ratio
        )
        assert conn.execute("SELECT pot FROM labor_pot WHERE user_id=?", (POOR,)).fetchone()[0] == recall.scale(
            500, by_user[(G, POOR)].ratio
        )
        # 全サーバーに同じ式をかける
        assert _balance(conn, G2, OTHER) == recall.scale(300_000, by_user[(G2, OTHER)].ratio)
        # 記念称号は配らない
        assert not repos.inventory.has(G, RICH, shop.NAMED_TITLE)
        # 実行履歴
        assert runner.already_applied()
        assert conn.execute("SELECT COUNT(*) FROM recall_users").fetchone()[0] == 4
        snap = report.guilds[G]
        assert snap["before"]["cash_total"] == sum(CASH.values())
        assert snap["after"]["cash_total"] < snap["before"]["cash_total"]
    finally:
        repos.close()


def test_unsupported_counts_contracts_debts_and_cdx_but_not_buffs(db):
    repos = open_repositories(db, strict=True)
    try:
        conn = repos.db.conn
        insert_test_loan(repos, RICH, POOR, 1_000, guild_id=G, accepted_at=0.0)
        conn.execute(
            "INSERT INTO user_buffs (guild_id, user_id, buff, charges) VALUES (?, ?, 'insurance', 2)", (G, MID)
        )
        conn.execute("INSERT INTO teiai_debts (guild_id, user_id, debt, principal) VALUES (?, ?, 100, 100)", (G, POOR))
        epoch = conn.execute(
            "INSERT INTO cdx_epochs (guild_id, started_at, ends_at, attach_point, detach_point) VALUES (?, 0, 1, 0, 10)",
            (G,),
        ).lastrowid
        conn.execute(
            "INSERT INTO cdx_positions (guild_id, epoch_id, buyer_id, cost, notional, ts) VALUES (?, ?, ?, 10, 100, 0)",
            (G, epoch, MID),
        )
        found = _runner(repos).unsupported()
        assert any("貸し借り: 1 件" in f for f in found)
        assert any("帝愛の借金: 1 件" in f for f in found)
        assert any("CDX トランチ（保有中）: 1 件" in f for f in found)
        assert not any("バフ" in f for f in found)  # バフは持ち物なので縮めず、止めもしない
    finally:
        repos.close()


def test_run_compresses_records_tied_to_money(db):
    """会社の在庫・出資額・稼ぎの内訳・未精算の課税損益と繰越損失も縮める（#352）。出資額は社長の rᵤ（#360）。"""
    repos = open_repositories(db, strict=True)
    try:
        conn = repos.db.conn
        now = repos.db.now_ts()
        today = repos.db.clock.today().isoformat()
        conn.execute(
            "INSERT INTO companies (guild_id, user_id, name, kind, funds, stock, stock_ts, upkeep_day, created) "
            "VALUES (?, ?, 'c', 'fishery', 100000, 300.0, ?, ?, 0)",
            (G, RICH, now, today),
        )
        for investor, amount in ((MID, 40_000), (POOR, 40_000)):
            conn.execute(
                "INSERT INTO company_stakes (guild_id, owner_id, investor_id, amount) VALUES (?, ?, ?, ?)",
                (G, RICH, investor, amount),
            )
        conn.execute("UPDATE labor_pot SET pot_workers=400 WHERE guild_id=? AND user_id=?", (G, POOR))
        conn.execute("INSERT INTO tax_settlements (guild_id, week, settled_at) VALUES (?, '2026-11-30', 0)", (G,))
        for week, pnl in (("2026-11-30", 90_000), ("2026-12-07", 90_000)):
            conn.execute(
                "INSERT INTO realized_pnl_entries (guild_id, user_id, ts, week, kind, amount, taxable) "
                "VALUES (?, ?, 0.0, ?, 'crypto_sell_pnl', ?, 1)",
                (G, RICH, week, pnl),
            )
        conn.execute(
            "INSERT INTO realized_pnl_entries (guild_id, user_id, ts, week, kind, amount, taxable) "
            "VALUES (?, ?, 0.0, '2026-12-07', 'crypto_sell_pnl', -5000, 1)",
            (G, MID),
        )
        conn.execute(
            "INSERT INTO tax_loss_carry (guild_id, user_id, week, remaining) VALUES (?, ?, '2026-11-30', 8000)",
            (G, MID),
        )
        runner = _runner(repos)
        assert runner.unsupported() == []
        with repos.db.tx():
            report = runner.run(now)
        by_user = {u.user_id: u.ratio for u in report.users if u.guild_id == G}
        r_rich, r_mid, r_poor = by_user[RICH], by_user[MID], by_user[POOR]
        assert r_rich < 1 and r_mid < 1 and r_poor > r_rich
        assert conn.execute("SELECT stock FROM companies WHERE user_id=?", (RICH,)).fetchone()[0] == pytest.approx(
            300.0 * r_rich
        )
        # 出資額は社長（RICH）の rᵤ で揃えて縮め、出資者どうしの持ち分の比を保つ
        stakes = dict(conn.execute("SELECT investor_id, amount FROM company_stakes").fetchall())
        assert stakes == {MID: recall.scale(40_000, r_rich), POOR: recall.scale(40_000, r_rich)}
        pot, workers = conn.execute("SELECT pot, pot_workers FROM labor_pot WHERE user_id=?", (POOR,)).fetchone()
        assert workers == recall.scale(400, r_poor) and workers <= pot
        pnl = dict(
            conn.execute(
                "SELECT week, SUM(amount) FROM realized_pnl_entries WHERE user_id=? AND taxable=1 GROUP BY week",
                (RICH,),
            ).fetchall()
        )
        assert pnl == {"2026-11-30": 90_000, "2026-12-07": int(90_000 * r_rich)}  # 精算済みの週は据え置く
        assert conn.execute(
            "SELECT SUM(amount) FROM realized_pnl_entries WHERE user_id=? AND taxable=1", (MID,)
        ).fetchone()[0] == int(-5000 * r_mid)
        assert conn.execute("SELECT remaining FROM tax_loss_carry").fetchone()[0] == recall.scale(8000, r_mid)
    finally:
        repos.close()


def test_manage_preview_keeps_db_and_apply_backs_up_once(db, capsys):
    before = sqlite3.connect(db).execute("SELECT SUM(balance) FROM accounts").fetchone()[0]
    assert manage.main(["recall", "--db", db]) == 0
    assert "プレビュー" in capsys.readouterr().out
    assert sqlite3.connect(db).execute("SELECT SUM(balance) FROM accounts").fetchone()[0] == before

    assert manage.main(["recall", "--db", db, "--apply", "--tag", "t1"]) == 0
    assert os.path.exists(f"{db}.bak-pre-recall-t1")
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT SUM(balance) FROM accounts").fetchone()[0] < before
    assert conn.execute("SELECT tag FROM recall_runs").fetchall() == [("t1",)]
    bak = sqlite3.connect(f"{db}.bak-pre-recall-t1")
    assert bak.execute("SELECT SUM(balance) FROM accounts").fetchone()[0] == before

    assert manage.main(["recall", "--db", db, "--apply", "--tag", "t2"]) == 1  # 二度は流さない
    assert "もう流しています" in capsys.readouterr().err


def test_manage_apply_stops_when_unsupported_rows_exist(db, capsys):
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO teiai_debts (guild_id, user_id, debt, principal) VALUES (?, ?, 100, 100)", (G, POOR))
    conn.commit()
    before = conn.execute("SELECT SUM(balance) FROM accounts").fetchone()[0]
    assert manage.main(["recall", "--db", db]) == 0
    assert "警告: 換算の規則をまだ入れていないもの" in capsys.readouterr().err
    assert manage.main(["recall", "--db", db, "--apply", "--tag", "x"]) == 1
    assert "中止" in capsys.readouterr().err
    assert sqlite3.connect(db).execute("SELECT SUM(balance) FROM accounts").fetchone()[0] == before
    assert sqlite3.connect(db).execute("SELECT COUNT(*) FROM recall_runs").fetchone()[0] == 0


def _bank_cash(conn, gid):
    row = conn.execute("SELECT cash FROM teiai_bank WHERE guild_id=?", (gid,)).fetchone()
    return 0.0 if row is None else row[0]


def test_institution_balances_follow_player_money_and_bank_keeps_reserve_ratio(db):
    repos = open_repositories(db, strict=True)
    try:
        conn = repos.db.conn
        now = repos.db.now_ts()
        repos.bank.bank_sync_for(G, now)
        repos.bank.bank_set_for(G, 30_000.0, 0.0)  # 預金 20,000 に対して準備率 1.5
        conn.execute("INSERT INTO jackpot (guild_id, pool) VALUES (?, 10000)", (G,))
        conn.execute("INSERT INTO teiai_house (guild_id, balance, skimmed) VALUES (?, 5000, 7)", (G,))
        conn.execute("INSERT INTO kyosai_state (guild_id, paid, charged) VALUES (?, 900, 100)", (G,))
        conn.commit()
        ratio_before = repos.bank.for_guild(G).bank_status(now)["ratio"]
        runner = _runner(repos)
        with repos.db.tx():
            report = runner.run(now)
        factor = report.guilds[G]["after"]["money_factor"]
        assert 0 < factor < 1
        assert conn.execute("SELECT pool FROM jackpot WHERE guild_id=?", (G,)).fetchone()[0] == recall.scale(
            10_000, factor
        )
        assert tuple(conn.execute("SELECT balance, skimmed FROM teiai_house WHERE guild_id=?", (G,)).fetchone()) == (
            recall.scale(5_000, factor),
            7,  # 帳簿上の記録は据え置き
        )
        assert tuple(conn.execute("SELECT paid, charged FROM kyosai_state WHERE guild_id=?", (G,)).fetchone()) == (
            900,
            100,
        )
        assert repos.bank.for_guild(G).bank_status(now)["ratio"] == pytest.approx(ratio_before)
        assert _bank_cash(conn, G) < 30_000
    finally:
        repos.close()


def test_forced_sale_takes_no_fee_spread_or_interest(db, monkeypatch):
    repos = open_repositories(db, strict=True)
    try:
        conn = repos.db.conn
        unit = market.UNIT
        repos.market.market_set(repos.db.now_ts(), 1_000, symbol="cs")
        conn.execute(
            "INSERT INTO crypto (guild_id, user_id, symbol, units, cost) VALUES (?, ?, 'cs', ?, 8000)",
            (G, MID, 10 * unit),
        )
        conn.execute(
            "INSERT INTO margin_positions (guild_id, user_id, symbol, side, units, entry_value, margin, unpaid_fee) "
            "VALUES (?, ?, 'cs', 'long', ?, 4000, 2000, 300)",
            (G, POOR, 5 * unit),
        )
        monkeypatch.setattr(type(repos.crypto), "_spread_for", lambda self, symbol: 0.05)
        monkeypatch.setattr(type(repos.margin), "_spread_for", lambda self, symbol: 0.05)
        cash_before = _bank_cash(conn, G)
        mid_before = _balance(conn, G, MID)
        poor_before = _balance(conn, G, POOR)
        repos.crypto.crypto_sell_locked_for(G, MID, None, 1_000, "cs", fee_free=True)
        repos.margin.margin_close_locked_for(G, POOR, "long", None, 1_000, "回収", "cs", fee_free=True)
        assert _balance(conn, G, MID) == mid_before + 10_000  # 売値の総額そのまま
        assert _balance(conn, G, POOR) == poor_before + 2_000 + 1_000  # 担保 + 損益（金利・スプレッドなし）
        assert _bank_cash(conn, G) == cash_before  # 帝愛の手元は増えない
    finally:
        repos.close()


def test_run_scales_securities_by_units_and_settles_only_tiny_lots(db):
    """証券は口数割り（#351）。単価・建値・損益率は変わらず、口数が 0 になる小口だけ決済する。"""
    repos = open_repositories(db, strict=True)
    try:
        conn = repos.db.conn
        now = repos.db.now_ts()
        unit = market.UNIT
        repos.market.market_set(now, 1_000, symbol="cs")
        conn.execute(
            "INSERT INTO crypto (guild_id, user_id, symbol, units, cost) VALUES (?, ?, 'cs', ?, 90000)",
            (G, RICH, 100 * unit),
        )
        conn.execute("INSERT INTO crypto (guild_id, user_id, symbol, units, cost) VALUES (?, ?, 'cs', 1, 1)", (G, MID))
        conn.execute(
            "INSERT INTO margin_positions (guild_id, user_id, symbol, side, units, entry_value, margin, accrued, "
            "unpaid_fee) VALUES (?, ?, 'cs', 'long', ?, 40000, 20000, 50, 300)",
            (G, RICH, 50 * unit),
        )
        opt = conn.execute(
            "INSERT INTO options (guild_id, user_id, kind, symbol, strike, units, premium, expiry, spot, ts, side) "
            "VALUES (?, ?, 'call', 'cs', 1050, ?, 6000, ?, 1000, ?, 'short')",
            (G, RICH, 20 * unit, now + 86400, now),
        ).lastrowid
        conn.execute("INSERT INTO option_short_margins (option_id, margin) VALUES (?, 30000)", (opt,))
        runner = _runner(repos)
        assert runner.unsupported() == []
        with repos.db.tx():
            report = runner.run(now)
        r = next(u.ratio for u in report.users if (u.guild_id, u.user_id) == (G, RICH))
        units, cost = conn.execute("SELECT units, cost FROM crypto WHERE user_id=?", (RICH,)).fetchone()
        assert units == int(100 * unit * r) and cost == int(90000 * units / (100 * unit))
        m = conn.execute(
            "SELECT units, entry_value, margin, accrued, unpaid_fee FROM margin_positions WHERE user_id=?", (RICH,)
        ).fetchone()
        eff = m[0] / (50 * unit)
        assert m[0] == int(50 * unit * r)
        assert m[1] == pytest.approx(40000 * eff) and m[2] == int(20000 * eff)
        assert m[3] == pytest.approx(50 * eff) and m[4] == pytest.approx(300 * eff)
        o_units, premium = conn.execute("SELECT units, premium FROM options WHERE id=?", (opt,)).fetchone()
        o_eff = o_units / (20 * unit)
        assert o_units == int(20 * unit * r) and premium == int(6000 * o_eff)
        assert conn.execute("SELECT margin FROM option_short_margins WHERE option_id=?", (opt,)).fetchone()[0] == int(
            30000 * o_eff
        )
        # 口数が 0 になる小口だけ決済して、行がなくなる
        assert conn.execute("SELECT units FROM crypto WHERE user_id=?", (MID,)).fetchone() in (None, (0,))
        assert report.unsold == 0
    finally:
        repos.close()


def test_margin_shortfall_and_live_auction_bids_stop_apply(db):
    repos = open_repositories(db, strict=True)
    try:
        conn = repos.db.conn
        now = repos.db.now_ts()
        repos.market.market_set(now, 100, symbol="cs")
        # 口数が 0 になる小口（決済する）で、担保が足りないもの
        conn.execute(
            "INSERT INTO margin_positions (guild_id, user_id, symbol, side, units, entry_value, margin) "
            "VALUES (?, ?, 'cs', 'long', 1, 10000, 1000)",
            (G, RICH),
        )
        # 口数割りで残る建玉は、担保も同じ比率で縮むので止めない
        conn.execute(
            "INSERT INTO margin_positions (guild_id, user_id, symbol, side, units, entry_value, margin) "
            "VALUES (?, ?, 'cs', 'short', ?, 100, 1000)",
            (G, RICH, 10 * market.UNIT),
        )
        cur = conn.execute(
            "INSERT INTO market_listings (guild_id, seller_id, kind, ref, mode, price, created, end_at) "
            "VALUES (?, ?, 'item', 'x', 'auction', 1500, ?, ?)",
            (G, MID, now, now + 3600),
        )
        conn.execute(
            "INSERT INTO market_auction_bids (listing_id, bidder_id, amount) VALUES (?, ?, 1600)", (cur.lastrowid, POOR)
        )
        runner = _runner(repos)
        assert any("不足分が出る信用取引: 1 件" in f for f in runner.unsupported())
        assert any("進行中の P2P の競りの入札: 1 件" in f for f in runner.blockers())
    finally:
        repos.close()


def test_run_settles_pending_worker_wages_and_production_before_compressing(db):
    """回収の前に生まれた作業員の稼ぎ・会社の生産は、締めてから縮める（#360）。回収後に縮まずに入らない。"""
    repos = open_repositories(db, strict=True)
    try:
        conn = repos.db.conn
        now = repos.db.now_ts()
        today = repos.db.clock.today().isoformat()
        conn.execute(
            "INSERT INTO companies (guild_id, user_id, name, kind, funds, stock, stock_ts, upkeep_day, created) "
            "VALUES (?, ?, 'c', 'fishery', 100000, 0.0, ?, ?, 0)",
            (G, RICH, now - 6 * 3600, today),
        )
        conn.execute(
            "INSERT INTO labor_workers (guild_id, user_id, kind, expires_at) VALUES (?, ?, 'prospector', ?)",
            (G, RICH, now + 86400),
        )
        conn.execute(
            "INSERT INTO labor_pot (guild_id, user_id, pot, idle_at) VALUES (?, ?, 0, ?)", (G, RICH, now - 6 * 3600)
        )
        runner = _runner(repos)
        with repos.db.tx():
            runner.run(now)
        stock, stock_ts = conn.execute("SELECT stock, stock_ts FROM companies WHERE user_id=?", (RICH,)).fetchone()
        assert stock > 0 and stock_ts == now
        pot, idle_at = conn.execute("SELECT pot, idle_at FROM labor_pot WHERE user_id=?", (RICH,)).fetchone()
        assert pot > 0 and idle_at == now
        # 回収のあとに開いても、回収前の分は増えない
        assert repos.labor.for_guild(G).labor_state(RICH, now, today)["idle_pending"] == 0
    finally:
        repos.close()


def test_run_compresses_thermostat_and_keeps_tiny_premium_and_margin(db):
    """サーモスタットは factor 倍（#360）。口数割りで掛け金・担保が 0 に落ちず、元が正なら 1 以上残る。"""
    repos = open_repositories(db, strict=True)
    try:
        conn = repos.db.conn
        now = repos.db.now_ts()
        repos.market.market_set(now, 1_000, symbol="cs")
        repos.bank.for_guild(G).bank_sync_for(G, now)
        conn.execute(
            "INSERT INTO teiai_thermostat (guild_id, load, capacity, ts) VALUES (?, 50000, 400000, ?) "
            "ON CONFLICT(guild_id) DO UPDATE SET load=excluded.load, capacity=excluded.capacity, ts=excluded.ts",
            (G, now),
        )
        conn.execute(
            "INSERT INTO margin_positions (guild_id, user_id, symbol, side, units, entry_value, margin) "
            "VALUES (?, ?, 'cs', 'long', ?, 1000, 1)",
            (G, RICH, 10 * market.UNIT),
        )
        conn.execute(
            "INSERT INTO options (guild_id, user_id, kind, symbol, strike, units, premium, expiry, spot, ts, side) "
            "VALUES (?, ?, 'call', 'cs', 1050, ?, 1, ?, 1000, ?, 'long')",
            (G, RICH, 10 * market.UNIT, now + 86400, now),
        )
        runner = _runner(repos)
        with repos.db.tx():
            report = runner.run(now)
        factor = report.guilds[G]["after"]["money_factor"]
        assert factor < 1
        load, capacity = conn.execute("SELECT load, capacity FROM teiai_thermostat WHERE guild_id=?", (G,)).fetchone()
        assert load == pytest.approx(50_000 * factor) and capacity < 400_000
        assert conn.execute("SELECT margin FROM margin_positions WHERE user_id=?", (RICH,)).fetchone()[0] == 1
        assert conn.execute("SELECT premium FROM options WHERE user_id=?", (RICH,)).fetchone()[0] == 1
    finally:
        repos.close()


def test_tiny_short_option_shortfall_reads_margin_from_child_table(db):
    """口数が 0 になる売りオプションの不足判定は、証拠金を子表から読む（#360。以前は存在しない列で落ちた）。"""
    repos = open_repositories(db, strict=True)
    try:
        conn = repos.db.conn
        now = repos.db.now_ts()
        repos.market.market_set(now, 1_000, symbol="cs")
        opt = conn.execute(
            "INSERT INTO options (guild_id, user_id, kind, symbol, strike, units, premium, expiry, spot, ts, side) "
            "VALUES (?, ?, 'call', 'cs', 500, 20, 10, ?, 1000, ?, 'short')",
            (G, RICH, now + 86400, now),
        ).lastrowid
        conn.execute("INSERT INTO option_short_margins (option_id, margin) VALUES (?, 1)", (opt,))
        assert any("買い戻しで不足分が出るオプションの売り: 1 件" in f for f in _runner(repos).unsupported())
    finally:
        repos.close()


def test_active_cds_and_kyosai_auction_bids_stop_apply(db):
    repos = open_repositories(db, strict=True)
    try:
        conn = repos.db.conn
        now = repos.db.now_ts()
        conn.execute(
            "INSERT INTO cds (guild_id, buyer_id, target_id, stake, odds, ts, expires) VALUES (?, ?, ?, 100, 2.0, ?, ?)",
            (G, MID, POOR, now, now + 86400),
        )
        conn.execute(
            "INSERT INTO kyosai_auctions (guild_id, units, top_bid, top_bidder, ends) VALUES (?, 1, 500, ?, ?)",
            (G, MID, now + 3600),
        )
        runner = _runner(repos)
        assert any("CDS（保有中）: 1 件" in f for f in runner.unsupported())
        assert any("帝愛の持ち口の競りの入札（預かり金つき）: 1 件" in f for f in runner.blockers())
    finally:
        repos.close()


def test_open_user_quiz_race_entry_and_loan_offer_stop_apply(db):
    """旧い桁のまま回収後に動くお金（#373）: 出題者の後払い報酬・出走料・承諾待ちの貸し借り。"""
    repos = open_repositories(db, strict=True)
    try:
        conn = repos.db.conn
        now = repos.db.now_ts()
        q = conn.execute(
            "INSERT INTO quiz_questions (question, reward, expires, created) VALUES ('q', 5000, ?, ?)",
            (now + 86400 * 365, now),
        ).lastrowid
        conn.execute(
            "INSERT INTO quiz_user_submissions (question_id, guild_id, author_id) VALUES (?, ?, ?)", (q, G, MID)
        )
        old = conn.execute(
            "INSERT INTO quiz_questions (question, reward, expires, created) VALUES ('old', 5000, 1, 0)"
        ).lastrowid
        conn.execute(
            "INSERT INTO quiz_user_submissions (question_id, guild_id, author_id) VALUES (?, ?, ?)", (old, G, MID)
        )
        race = conn.execute(
            "INSERT INTO horse_races (guild_id, kind, start_at, entry_close, bet_close, status, created) "
            "VALUES (?, 'regular', ?, ?, ?, 'entry', ?)",
            (G, now + 7200, now + 3600, now + 7000, now),
        ).lastrowid
        horse = conn.execute(
            "INSERT INTO horses (guild_id, name, coat, silks, speed, stamina, power, guts, created) "
            "VALUES (?, 'h', 'c', 's', 50, 50, 50, 50, ?)",
            (G, now),
        ).lastrowid
        conn.execute(
            "INSERT INTO horse_race_registrations (race_id, horse_id, owner_id, name, coat, silks) "
            "VALUES (?, ?, ?, 'h', 'c', 's')",
            (race, horse, MID),
        )
        loan = insert_test_loan(repos, RICH, POOR, 1_000, guild_id=G, accepted_at=0.0)
        conn.execute("UPDATE loans SET status='offer' WHERE id=?", (loan,))
        found = _runner(repos).blockers()
        assert any("締め切り前のユーザー出題クイズ: 1 件" in f for f in found)  # 期限切れの問題は数えない
        assert any("締め切り前の競馬の出走申し込み: 1 件" in f for f in found)
        assert any("承諾待ちの貸し借りの申し出: 1 件" in f for f in found)
    finally:
        repos.close()


def test_run_scales_consumable_charges_by_owners_ratio(db):
    """旧い値段で買い込んだ消耗品を、回収後に現金へ戻せないよう、残り回数も rᵤ 倍にする（#373）。最低 1 回は残る。"""
    repos = open_repositories(db, strict=True)
    try:
        conn = repos.db.conn
        conn.execute(
            "INSERT INTO user_buffs (guild_id, user_id, buff, charges) VALUES (?, ?, 'insurance', 500)", (G, RICH)
        )
        conn.execute(
            "INSERT INTO user_buffs (guild_id, user_id, buff, charges) VALUES (?, ?, 'insurance', 1)", (G, POOR)
        )
        with repos.db.tx():
            report = _runner(repos).run(repos.db.now_ts())
        r = next(u.ratio for u in report.users if (u.guild_id, u.user_id) == (G, RICH))
        rich = conn.execute("SELECT charges FROM user_buffs WHERE user_id=?", (RICH,)).fetchone()[0]
        assert rich == recall.scale(500, r) < 500
        assert conn.execute("SELECT charges FROM user_buffs WHERE user_id=?", (POOR,)).fetchone()[0] == 1
    finally:
        repos.close()


def test_forced_option_close_skips_the_bank(db):
    """回収で決済する小口オプションは、現物・信用と同じく銀行とサーモスタットを動かさない（#373）。"""
    repos = open_repositories(db, strict=True)
    try:
        conn = repos.db.conn
        now = repos.db.now_ts()
        repos.market.market_set(now, 1_000, symbol="cs")
        long_opt = conn.execute(
            "INSERT INTO options (guild_id, user_id, kind, symbol, strike, units, premium, expiry, spot, ts, side) "
            "VALUES (?, ?, 'call', 'cs', 900, ?, 100, ?, 1000, ?, 'long')",
            (G, MID, market.UNIT, now + 86400, now),
        ).lastrowid
        short_opt = conn.execute(
            "INSERT INTO options (guild_id, user_id, kind, symbol, strike, units, premium, expiry, spot, ts, side) "
            "VALUES (?, ?, 'call', 'cs', 900, ?, 100, ?, 1000, ?, 'short')",
            (G, POOR, market.UNIT, now + 86400, now),
        ).lastrowid
        assert long_opt is not None and short_opt is not None
        conn.execute("INSERT INTO option_short_margins (option_id, margin) VALUES (?, 5000)", (short_opt,))
        row = conn.execute("SELECT * FROM options WHERE id=?", (long_opt,)).fetchone()
        value = repos.options.option_value(row, now, repos.market.latest_prices())
        cash_before = _bank_cash(conn, G)
        mid_before = _balance(conn, G, MID)
        with repos.db.tx():
            assert repos.options.option_close_locked_for(G, MID, long_opt, now, fee_free=True) == (True, value)
            assert repos.options.option_close_locked_for(G, POOR, short_opt, now, fee_free=True)[0]
        assert value > 0 and _balance(conn, G, MID) == mid_before + value
        assert _bank_cash(conn, G) == cash_before  # 帝愛の手元は動かない
    finally:
        repos.close()
