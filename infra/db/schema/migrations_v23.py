"""v22 から v23 への移行処理（#302: 絶対バンド band_abs の競り一時ガード解除）。

テーブルを作り直して v22 の行を無損失で移す（列構成は v22 と同一）:
- CHECK (auction = 0 OR side != 'band_abs') を撤廃し、band_abs でも auction = 1 を許可する
- 既存行（sell / buy / band / band_abs）は id・net_delta 含めて一切変えない
"""

import sqlite3

from infra.db.schema.ddl import (
    KYOSAI_OFFER_FRAMES_ACTIVE_INDEX_DDL,
    KYOSAI_OFFER_FRAMES_DDL,
    KYOSAI_OFFER_FRAMES_PARENT_INDEX_DDL,
)

_COLUMNS = (
    "id, guild_id, seller, parent_id, min_delta, max_delta, net_delta, unit_price, target_kind, target_user_id, "
    "expiration, status, created_at, auction, side"
)


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _is_v23(conn: sqlite3.Connection) -> bool:
    """kyosai_offer_frames の CHECK に 'band_abs' があり、かつ旧 auction=0 制約がなければ v23 済み。"""
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='kyosai_offer_frames'").fetchone()
    if row is None:
        return False
    ddl = str(row[0])
    return "'band_abs'" in ddl and "auction = 0 OR side != 'band_abs'" not in ddl


def migrate_v22_to_v23(conn: sqlite3.Connection) -> None:
    """kyosai_offer_frames を v23 仕様（band_abs の auction=1 を許す CHECK）で作り直し、既存行を無損失で移す。"""
    if not _table_exists(conn, "kyosai_offer_frames"):
        conn.execute(KYOSAI_OFFER_FRAMES_DDL)
        conn.execute(KYOSAI_OFFER_FRAMES_ACTIVE_INDEX_DDL)
        conn.execute(KYOSAI_OFFER_FRAMES_PARENT_INDEX_DDL)
        return
    if _is_v23(conn):
        conn.execute(KYOSAI_OFFER_FRAMES_ACTIVE_INDEX_DDL)
        conn.execute(KYOSAI_OFFER_FRAMES_PARENT_INDEX_DDL)
        return
    rows = conn.execute(f"SELECT {_COLUMNS} FROM kyosai_offer_frames").fetchall()
    conn.execute("DROP TABLE kyosai_offer_frames")
    conn.execute(KYOSAI_OFFER_FRAMES_DDL)
    conn.execute(KYOSAI_OFFER_FRAMES_ACTIVE_INDEX_DDL)
    conn.execute(KYOSAI_OFFER_FRAMES_PARENT_INDEX_DDL)
    conn.executemany(
        f"INSERT INTO kyosai_offer_frames ({_COLUMNS}) VALUES ({', '.join('?' * 15)})",
        [tuple(r) for r in rows],
    )
