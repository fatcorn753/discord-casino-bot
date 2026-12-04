"""v19 から v20 への移行処理（#257: 会社の生産停止フラグ paused 追加と既存会社への資本金 8 万の一度きり付与）。"""

import sqlite3

from infra.db.schema.ddl.discord_ui import SCHEMA_FLAGS_DDL

_GRANT_FLAG = "v20_company_initial_capital_granted"
_INITIAL_CAPITAL = 80_000


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def migrate_v19_to_v20(conn: sqlite3.Connection) -> None:
    """companies に paused / capital_grant_notified 列を追加し、既存会社へ資本金 8 万を一度だけ付与する。"""
    conn.execute(SCHEMA_FLAGS_DDL)
    if not _table_exists(conn, "companies"):
        return
    cols = {r[1] for r in conn.execute("PRAGMA table_info(companies)").fetchall()}
    if "paused" not in cols:
        conn.execute("ALTER TABLE companies ADD COLUMN paused INTEGER NOT NULL DEFAULT 0 CHECK (paused IN (0, 1))")
    if "capital_grant_notified" not in cols:
        conn.execute(
            "ALTER TABLE companies ADD COLUMN capital_grant_notified INTEGER NOT NULL DEFAULT 1 "
            "CHECK (capital_grant_notified IN (0, 1))"
        )
    already = conn.execute("SELECT 1 FROM schema_flags WHERE key=?", (_GRANT_FLAG,)).fetchone()
    if already is not None:
        return
    rows = conn.execute("SELECT guild_id, user_id FROM companies").fetchall()
    has_house = _table_exists(conn, "teiai_house")
    for row in rows:
        gid, uid = int(row[0]), int(row[1])
        conn.execute(
            "UPDATE companies SET funds = funds + ?, capital_grant_notified = 0 WHERE guild_id=? AND user_id=?",
            (_INITIAL_CAPITAL, gid, uid),
        )
        if has_house:
            conn.execute(
                "UPDATE teiai_house SET balance = MAX(0, balance - ?) WHERE guild_id=?",
                (_INITIAL_CAPITAL, gid),
            )
    conn.execute("INSERT OR REPLACE INTO schema_flags (key, value) VALUES (?, '1')", (_GRANT_FLAG,))
