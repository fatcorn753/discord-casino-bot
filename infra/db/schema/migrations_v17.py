"""v16 から v17 への移行処理（#239 Phase A: 逆競りの売り入札と譲渡ロック）。

- kyosai_offer_bids に side（'buy' = 売り競りへの買い入札／'sell' = 逆競りへの売り入札）と
  locked_units（売り入札の譲渡ロック口数）を追加し、整合 CHECK を付けたテーブルへ再構築する。
  既存行は side='buy'・locked_units=0 で無損失に移す（v16 には売り入札が存在しないため）。
- kyosai_offer_frames の auction の side 制限 CHECK を撤廃したテーブルへ再構築する
  （Phase A で buy 枠の逆競りを許すため。Phase B の混合バンド競りもこの形状で足りる確定設計）。

どちらもテーブルを作り直して全行を id を維持したまま入れ直す（無損失）。
"""

import sqlite3

from infra.db.schema.ddl import (
    KYOSAI_OFFER_BIDS_BIDDER_INDEX_DDL,
    KYOSAI_OFFER_BIDS_BOARD_INDEX_DDL,
    KYOSAI_OFFER_BIDS_DDL,
    KYOSAI_OFFER_BIDS_SELL_LOCK_INDEX_DDL,
    KYOSAI_OFFER_FRAMES_ACTIVE_INDEX_DDL,
    KYOSAI_OFFER_FRAMES_DDL,
    KYOSAI_OFFER_FRAMES_PARENT_INDEX_DDL,
)

_BID_COLUMNS = (
    "id, guild_id, board_frame_id, entry_frame_id, bidder, unit_price, units, "
    "escrow, won_units, status, created_at, settled_at"
)
_FRAME_COLUMNS = (
    "id, guild_id, seller, parent_id, min_delta, max_delta, net_delta, unit_price, "
    "target_kind, target_user_id, expiration, status, created_at, auction, side"
)


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})")}


def _already_v17_bids(conn: sqlite3.Connection) -> bool:
    """すでに v17 形状（locked_units 列がある）なら何もしない。"""
    return "locked_units" in _columns(conn, "kyosai_offer_bids")


def _already_v17_frames(conn: sqlite3.Connection) -> bool:
    """すでに v17 形状（auction の side 制限 CHECK がない）なら何もしない。"""
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='kyosai_offer_frames'").fetchone()
    return row is not None and "auction = 0 OR side" not in str(row[0])


def _rebuild_table(conn: sqlite3.Connection, table: str, columns: str, ddl: str, rows: list[tuple]) -> None:
    placeholders = ", ".join("?" * len(columns.split(",")))
    conn.execute(f"DROP TABLE {table}")
    conn.execute(ddl)
    conn.executemany(f"INSERT INTO {table} ({columns}) VALUES ({placeholders})", rows)


def migrate_v16_to_v17(conn: sqlite3.Connection) -> None:
    """kyosai_offer_frames / kyosai_offer_bids を v17 仕様で作り直し、v16 の全行をそのまま入れ直す（id は維持）。

    入札行は side='buy'・locked_units=0 の既定値で移る（CHECK: standby は escrow=0 のままなので適合する）。
    """
    if _table_exists(conn, "kyosai_offer_frames") and not _already_v17_frames(conn):
        rows = [tuple(r) for r in conn.execute(f"SELECT {_FRAME_COLUMNS} FROM kyosai_offer_frames").fetchall()]
        _rebuild_table(conn, "kyosai_offer_frames", _FRAME_COLUMNS, KYOSAI_OFFER_FRAMES_DDL, rows)
        conn.execute(KYOSAI_OFFER_FRAMES_ACTIVE_INDEX_DDL)
        conn.execute(KYOSAI_OFFER_FRAMES_PARENT_INDEX_DDL)
    if not _table_exists(conn, "kyosai_offer_bids"):
        conn.execute(KYOSAI_OFFER_BIDS_DDL)
        conn.execute(KYOSAI_OFFER_BIDS_BOARD_INDEX_DDL)
        conn.execute(KYOSAI_OFFER_BIDS_BIDDER_INDEX_DDL)
        conn.execute(KYOSAI_OFFER_BIDS_SELL_LOCK_INDEX_DDL)
        return
    if _already_v17_bids(conn):
        return
    rows = [tuple(r) for r in conn.execute(f"SELECT {_BID_COLUMNS} FROM kyosai_offer_bids").fetchall()]
    _rebuild_table(conn, "kyosai_offer_bids", _BID_COLUMNS, KYOSAI_OFFER_BIDS_DDL, rows)
    conn.execute(KYOSAI_OFFER_BIDS_BOARD_INDEX_DDL)
    conn.execute(KYOSAI_OFFER_BIDS_BIDDER_INDEX_DDL)
    conn.execute(KYOSAI_OFFER_BIDS_SELL_LOCK_INDEX_DDL)
