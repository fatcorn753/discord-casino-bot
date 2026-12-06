"""資産の回収（infra/db/schema/recall.py と manage.py recall）。"""

import os
import sqlite3

import pytest

import manage
from domain import recall, shop
from infra.db.repositories import open_repositories
from infra.db.schema.recall import RecallRunner
from services.admin import AdminService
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
    admin = AdminService(repos.wallet, repos.rtp, repos.pachinko, repos.shop)
    return RecallRunner(repos, admin.grant_named_title)


def _balance(conn, gid, uid):
    return conn.execute("SELECT balance FROM accounts WHERE guild_id=? AND user_id=?", (gid, uid)).fetchone()[0]


def test_run_compresses_money_by_each_users_ratio_and_grants_titles(db):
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
        # 回収額 10 万以上の人だけに記念称号
        assert rich.titled and rich.recalled >= recall.TITLE_MIN_RECALLED
        assert repos.inventory.has(G, RICH, shop.NAMED_TITLE)
        assert not repos.inventory.has(G, POOR, shop.NAMED_TITLE)
        assert by_user[(G2, OTHER)].titled
        # 実行履歴
        assert runner.already_applied()
        assert conn.execute("SELECT COUNT(*) FROM recall_users").fetchone()[0] == 4
        snap = report.guilds[G]
        assert snap["before"]["cash_total"] == sum(CASH.values())
        assert snap["after"]["cash_total"] < snap["before"]["cash_total"]
        assert snap["after"]["titled"] == 1
    finally:
        repos.close()


def test_unsupported_counts_contracts_debts_bonds_companies_and_buffs(db):
    repos = open_repositories(db, strict=True)
    try:
        conn = repos.db.conn
        insert_test_loan(repos, RICH, POOR, 1_000, guild_id=G, accepted_at=0.0)
        conn.execute(
            "INSERT INTO user_buffs (guild_id, user_id, buff, charges) VALUES (?, ?, 'insurance', 2)", (G, MID)
        )
        conn.execute("INSERT INTO teiai_debts (guild_id, user_id, debt, principal) VALUES (?, ?, 100, 100)", (G, POOR))
        found = _runner(repos).unsupported()
        assert any("貸し借り: 1 件" in f for f in found)
        assert any("バフのストック: 1 件" in f for f in found)
        assert any("帝愛の借金: 1 件" in f for f in found)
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
    conn.execute("INSERT INTO user_buffs (guild_id, user_id, buff, charges) VALUES (?, ?, 'daily_boost', 1)", (G, MID))
    conn.commit()
    before = conn.execute("SELECT SUM(balance) FROM accounts").fetchone()[0]
    assert manage.main(["recall", "--db", db]) == 0
    assert "警告: 換算の規則をまだ入れていないもの" in capsys.readouterr().err
    assert manage.main(["recall", "--db", db, "--apply", "--tag", "x"]) == 1
    assert "中止" in capsys.readouterr().err
    assert sqlite3.connect(db).execute("SELECT SUM(balance) FROM accounts").fetchone()[0] == before
    assert sqlite3.connect(db).execute("SELECT COUNT(*) FROM recall_runs").fetchone()[0] == 0
