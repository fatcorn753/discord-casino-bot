"""v15 から v16 への移行処理（#255: kyosai_offer_bids.status に 'standby' を追加し、standby は escrow=0 のテーブルへ再構築）。

テーブルを作り直して v15 の行を無損失で移す（id・status・escrow は維持。v15 には standby が存在しないため）。
"""

import sqlite3

from infra.db.schema.ddl import (
    KYOSAI_OFFER_BIDS_BIDDER_INDEX_DDL,
    KYOSAI_OFFER_BIDS_BOARD_INDEX_DDL,
    KYOSAI_OFFER_BIDS_V16_DDL,
)

_BID_COLUMNS = (
    "id, guild_id, board_frame_id, entry_frame_id, bidder, unit_price, units, "
    "escrow, won_units, status, created_at, settled_at"
)


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _already_v16(conn: sqlite3.Connection) -> bool:
    """すでに v16 形状（status の CHECK に 'standby' を含む）なら何もしない。"""
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='kyosai_offer_bids'").fetchone()
    return row is not None and "'standby'" in str(row[0])


def migrate_v15_to_v16(conn: sqlite3.Connection) -> None:
    """kyosai_offer_bids を v16 仕様で作り直し、v15 の全行をそのまま入れ直す（id は維持）。"""
    if not _table_exists(conn, "kyosai_offer_bids"):
        conn.execute(KYOSAI_OFFER_BIDS_V16_DDL)
        conn.execute(KYOSAI_OFFER_BIDS_BOARD_INDEX_DDL)
        conn.execute(KYOSAI_OFFER_BIDS_BIDDER_INDEX_DDL)
        return
    if _already_v16(conn):
        return
    rows = conn.execute(f"SELECT {_BID_COLUMNS} FROM kyosai_offer_bids").fetchall()
    conn.execute("DROP TABLE kyosai_offer_bids")
    conn.execute(KYOSAI_OFFER_BIDS_V16_DDL)
    conn.execute(KYOSAI_OFFER_BIDS_BOARD_INDEX_DDL)
    conn.execute(KYOSAI_OFFER_BIDS_BIDDER_INDEX_DDL)
    conn.executemany(
        f"INSERT INTO kyosai_offer_bids ({_BID_COLUMNS}) VALUES ({', '.join('?' * 12)})",
        [tuple(r) for r in rows],
    )
