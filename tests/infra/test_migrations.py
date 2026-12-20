"""PRAGMA user_version ベースのマイグレーションランナー（v35 ベースライン）のテスト。"""

import os
import sqlite3

import pytest

from infra.db.schema import (
    CURRENT_SCHEMA_VERSION,
    MIGRATIONS,
    MIN_SUPPORTED_SCHEMA_VERSION,
    MigrationStep,
    backup_database,
    capture_invariants,
    diff_invariants,
    initialize_db,
    verify_invariants,
)


def _open(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _exec(sql: str):
    def _fn(c: sqlite3.Connection) -> None:
        c.execute(sql)

    return _fn


def test_fresh_db_initializes_at_current_baseline(tmp_path):
    path = str(tmp_path / "fresh.db")
    conn = _open(path)
    try:
        report = initialize_db(conn, path)
        assert report.fresh is True
        assert report.start_version == 0
        assert report.end_version == CURRENT_SCHEMA_VERSION
        assert report.applied == ()
        assert report.backup_paths == ()
        assert report.invariants_checked is False
        assert conn.execute("PRAGMA user_version").fetchone()[0] == CURRENT_SCHEMA_VERSION
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for expected in (
            "accounts",
            "ledger",
            "companies",
            "company_bonds",
            "funds",
            "fund_sip_plans",
            "scheduled_orders",
            "margin_positions",
            "teiai_debts",
            "labor_workers",
        ):
            assert expected in tables
    finally:
        conn.close()


def test_reopening_current_baseline_is_idempotent(tmp_path):
    path = str(tmp_path / "idempotent.db")
    conn = _open(path)
    try:
        first = initialize_db(conn, path)
        assert first.fresh is True
        second = initialize_db(conn, path)
        assert second.fresh is False
        assert second.start_version == CURRENT_SCHEMA_VERSION
        assert second.end_version == CURRENT_SCHEMA_VERSION
        assert second.applied == ()
        assert second.backup_paths == ()
        assert second.invariants_checked is False
    finally:
        conn.close()


def test_rejects_db_newer_than_supported_version(tmp_path):
    path = str(tmp_path / "newer.db")
    conn = _open(path)
    try:
        initialize_db(conn, path)
        conn.execute(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION + 1}")
        conn.commit()
        with pytest.raises(RuntimeError, match="より新しいです"):
            initialize_db(conn, path)
    finally:
        conn.close()


@pytest.mark.parametrize("old_ver", [0, 1, MIN_SUPPORTED_SCHEMA_VERSION - 1])
def test_rejects_db_older_than_minimum_supported_version(tmp_path, old_ver):
    path = str(tmp_path / f"old_v{old_ver}.db")
    conn = _open(path)
    try:
        conn.execute("CREATE TABLE legacy_dummy (id INTEGER PRIMARY KEY)")
        conn.execute(f"PRAGMA user_version = {old_ver}")
        conn.commit()
        with pytest.raises(RuntimeError, match="最小対応版"):
            initialize_db(conn, path)
    finally:
        conn.close()


def test_applies_incremental_step_with_backup_and_invariants(tmp_path):
    path = str(tmp_path / "upgrade.db")
    conn = _open(path)
    try:
        initialize_db(conn, path)
        conn.execute("INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (1, 10, 5000, 100.0)")
        conn.commit()

        next_ver = CURRENT_SCHEMA_VERSION + 1
        step = MigrationStep(
            version=next_ver,
            name=f"v{CURRENT_SCHEMA_VERSION}_to_v{next_ver}_add_note_table",
            fn=_exec("CREATE TABLE migration_test_notes (id INTEGER PRIMARY KEY, body TEXT NOT NULL)"),
        )
        report = initialize_db(conn, path, steps=(*MIGRATIONS, step), target_version=next_ver)
        assert report.fresh is False
        assert report.start_version == CURRENT_SCHEMA_VERSION
        assert report.end_version == next_ver
        assert report.applied == (step.name,)
        assert report.invariants_checked is True
        assert len(report.backup_paths) == 1
        assert os.path.exists(report.backup_paths[0])
        assert conn.execute("PRAGMA user_version").fetchone()[0] == next_ver
        assert conn.execute("SELECT balance FROM accounts WHERE guild_id=1 AND user_id=10").fetchone()[0] == 5000
    finally:
        conn.close()


def test_step_rolls_back_on_invariant_violation(tmp_path):
    path = str(tmp_path / "rollback.db")
    conn = _open(path)
    try:
        initialize_db(conn, path)
        conn.execute("INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (1, 10, 5000, 100.0)")
        conn.commit()

        next_ver = CURRENT_SCHEMA_VERSION + 1
        bad_step = MigrationStep(
            version=next_ver,
            name="bad_balance_mutation",
            fn=_exec("UPDATE accounts SET balance = balance - 100 WHERE guild_id=1 AND user_id=10"),
        )
        with pytest.raises(RuntimeError):
            initialize_db(conn, path, steps=(bad_step,), target_version=next_ver)

        assert conn.execute("PRAGMA user_version").fetchone()[0] == CURRENT_SCHEMA_VERSION
        assert conn.execute("SELECT balance FROM accounts WHERE guild_id=1 AND user_id=10").fetchone()[0] == 5000
    finally:
        conn.close()


def test_step_ignore_invariant_keys_and_fk_check(tmp_path):
    path = str(tmp_path / "ignore_and_fk.db")
    conn = _open(path)
    try:
        initialize_db(conn, path)
        conn.execute("INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (1, 10, 5000, 100.0)")
        conn.commit()

        next_ver = CURRENT_SCHEMA_VERSION + 1
        step = MigrationStep(
            version=next_ver,
            name="intentional_balance_adjustment",
            fn=_exec("UPDATE accounts SET balance = balance + 250 WHERE guild_id=1 AND user_id=10"),
            ignore_invariant_keys=("accounts_balance_sum",),
        )
        report = initialize_db(conn, path, steps=(step,), target_version=next_ver)
        assert report.end_version == next_ver
        assert conn.execute("SELECT balance FROM accounts WHERE guild_id=1 AND user_id=10").fetchone()[0] == 5250

        # 外部キー違反を起こすステップはロールバックされる
        fk_ver = next_ver + 1
        fk_step = MigrationStep(
            version=fk_ver,
            name="broken_fk",
            fn=_exec("INSERT INTO horse_bet_picks (bet_id, position, lane) VALUES (999999, 1, 1)"),
        )
        with pytest.raises(RuntimeError, match="外部キー整合性チェック"):
            initialize_db(conn, path, steps=(fk_step,), target_version=fk_ver)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == next_ver
    finally:
        conn.close()


def test_invariants_and_backup_helpers(tmp_path):
    mem = _open(":memory:")
    try:
        initialize_db(mem, ":memory:")
        assert backup_database(mem, ":memory:", "tag") is None
        before = capture_invariants(mem)
        after = capture_invariants(mem)
        assert diff_invariants(before, after) == []
        verify_invariants(before, after)
    finally:
        mem.close()

    path = str(tmp_path / "bak.db")
    conn = _open(path)
    try:
        initialize_db(conn, path)
        bak = backup_database(conn, path, "snap")
        assert bak is not None and os.path.exists(bak)
        assert backup_database(conn, path, "snap") == bak
    finally:
        conn.close()


def test_v35_to_v36_migrates_ledger_and_tax_realized_pnl(tmp_path):
    """#307: v35 DB から v36 へ無損失移行し、ledger の P/L 行と tax_realized_pnl が realized_pnl_entries へ統合される。"""
    path = str(tmp_path / "v35.db")
    conn = _open(path)
    try:
        # 現行テーブルを作成したあと v35 形状（realized_pnl_entries なし・tax_realized_pnl あり）へ戻す
        initialize_db(conn, path)
        conn.executescript(
            """
            DROP TABLE realized_pnl_entries;
            CREATE TABLE tax_realized_pnl (
                guild_id INTEGER NOT NULL,
                user_id  INTEGER NOT NULL,
                week     TEXT    NOT NULL,
                pnl      INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (guild_id, user_id, week)
            );
            INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (1, 10, 5000, 100.0);
            INSERT INTO ledger (guild_id, user_id, delta, balance_after, reason, ts, kind)
                VALUES (1, 10, 3000, 3000, '初期支給', 100.0, 'initial_grant'),
                       (1, 10, -500, 2500, '賭け:スロット', 110.0, 'game_bet'),
                       (1, 10, 2500, 5000, '払い戻し:スロット', 120.0, 'game_payout');
            INSERT INTO tax_realized_pnl (guild_id, user_id, week, pnl)
                VALUES (1, 10, '2026-12-14', 12000),
                       (1, 10, '2026-12-07', -3000);
            PRAGMA user_version = 35;
            """
        )
        conn.commit()

        report = initialize_db(conn, path)
        assert report.start_version == 35
        assert report.end_version == CURRENT_SCHEMA_VERSION
        assert "v35_to_v36_realized_pnl_entries" in report.applied
        assert "v36_to_v37_market_event_book" in report.applied
        assert report.invariants_checked is True
        assert conn.execute("PRAGMA user_version").fetchone()[0] == CURRENT_SCHEMA_VERSION
        assert (
            conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tax_realized_pnl'").fetchone()
            is None
        )

        # ledger の P/L 対象（game_bet / game_payout）は taxable=0、initial_grant は除外
        non_tax = conn.execute(
            "SELECT kind, amount FROM realized_pnl_entries WHERE guild_id=1 AND user_id=10 AND taxable=0 ORDER BY id"
        ).fetchall()
        assert [(r["kind"], r["amount"]) for r in non_tax] == [("game_bet", -500), ("game_payout", 2500)]

        # tax_realized_pnl は taxable=1 として無損失移行
        tax_rows = dict(
            conn.execute(
                "SELECT week, SUM(amount) FROM realized_pnl_entries WHERE guild_id=1 AND user_id=10 AND taxable=1 GROUP BY week"
            ).fetchall()
        )
        assert tax_rows == {"2026-12-14": 12000, "2026-12-07": -3000}
    finally:
        conn.close()
