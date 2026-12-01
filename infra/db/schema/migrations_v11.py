"""v10 から v11 への移行処理（#194: kyosai_offer_frames.auction 列と kyosai_offer_bids テーブル導入）。"""

import sqlite3

from infra.db.schema.ddl import V11_KYOSAI_OFFER_AUCTION_STATEMENTS


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _has_col(conn: sqlite3.Connection, table: str, col: str) -> bool:
    return bool(conn.execute(f"PRAGMA table_info({table})").fetchall()) and any(
        r["name"] == col for r in conn.execute(f"PRAGMA table_info({table})")
    )


def migrate_v10_to_v11(conn: sqlite3.Connection) -> None:
    """kyosai_offer_frames に auction 列を追加し、kyosai_offer_bids テーブルを作成する。"""
    if _table_exists(conn, "kyosai_offer_frames") and not _has_col(conn, "kyosai_offer_frames", "auction"):
        conn.execute(
            "ALTER TABLE kyosai_offer_frames ADD COLUMN auction INTEGER NOT NULL DEFAULT 0 CHECK (auction IN (0, 1))"
        )
    for ddl in V11_KYOSAI_OFFER_AUCTION_STATEMENTS:
        conn.execute(ddl)
