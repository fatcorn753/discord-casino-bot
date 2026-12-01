"""v7 から v8 への移行処理（#155: 平時の噂イベント・情報漏洩度 PIN・裏情報メモの共通シグナル）。"""

import sqlite3

from infra.db.schema.ddl.market import (
    MARKET_PIN_DDL,
    MARKET_RUMORS_DDL,
    RUMOR_MEMOS_DDL,
    RUMOR_SHOP_DDL,
)


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _has_col(conn: sqlite3.Connection, table: str, col: str) -> bool:
    return bool(conn.execute(f"PRAGMA table_info({table})").fetchall()) and any(
        r["name"] == col for r in conn.execute(f"PRAGMA table_info({table})")
    )


def migrate_v7_to_v8(conn: sqlite3.Connection) -> None:
    """噂（market_rumors）・基底漏洩強度（market_pin）・噂メモ（rumor_memos / rumor_shop）の表を作り、
    earnings に共通シグナル列 leak_hint を足す（既存行は NULL のまま。初回のメモ配信時に1回だけ抽選して保存する）。"""
    for ddl in (MARKET_RUMORS_DDL, MARKET_PIN_DDL, RUMOR_MEMOS_DDL, RUMOR_SHOP_DDL):
        conn.execute(ddl)
    if _table_exists(conn, "earnings") and not _has_col(conn, "earnings", "leak_hint"):
        conn.execute("ALTER TABLE earnings ADD COLUMN leak_hint INTEGER CHECK (leak_hint IN (-1, 1))")
