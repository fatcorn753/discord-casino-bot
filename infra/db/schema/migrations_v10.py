"""v9 から v10 への移行処理（#193: 共済オファー枠 kyosai_offer_frames / kyosai_offer_trades 導入と旧 kyosai_offers 廃止）。"""

import sqlite3

from infra.db.schema.ddl import V10_KYOSAI_OFFER_FRAME_STATEMENTS


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def migrate_v9_to_v10(conn: sqlite3.Connection) -> None:
    """kyosai_offer_frames / kyosai_offer_trades を作成し、旧 kyosai_offers を移行して削除する。"""
    for ddl in V10_KYOSAI_OFFER_FRAME_STATEMENTS:
        conn.execute(ddl)
    if not _table_exists(conn, "kyosai_offers"):
        return
    conn.execute(
        "INSERT INTO kyosai_offer_trades (guild_id, frame_id, seller, buyer, units, unit_price, total, fee, traded_at) "
        "SELECT guild_id, NULL, seller, buyer, units, MAX(0, price) / units, MAX(0, price), "
        "(MAX(0, price) * 5) / 100, done_at "
        "FROM kyosai_offers "
        "WHERE status = 'done' AND seller > 0 AND buyer > 0 AND units > 0"
    )
    conn.execute(
        "INSERT INTO kyosai_offer_frames "
        "(guild_id, seller, parent_id, units, unit_price, target_kind, target_user_id, expiration, status, created_at) "
        "SELECT guild_id, seller, NULL, units, "
        "CASE WHEN price > 0 THEN (price + units - 1) / units ELSE 0 END, "
        "'user', buyer, expires, 'active', 0 "
        "FROM kyosai_offers "
        "WHERE status = 'open' AND seller > 0 AND buyer > 0 AND units > 0"
    )
    conn.execute("DROP TABLE kyosai_offers")
