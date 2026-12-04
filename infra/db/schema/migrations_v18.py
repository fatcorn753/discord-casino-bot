"""v17 から v18 への移行処理（#238: オファー枠の向き side に絶対バンド 'band_abs' を追加）。

テーブルを作り直して v17 の行を無損失で移す（列構成は v17 と同一）:
- side の CHECK を ('sell', 'buy', 'band') から ('sell', 'buy', 'band', 'band_abs') へ拡張
- band_abs は unit_price = NULL 固定・auction = 0 固定・min_delta >= 0（H_min >= 0）を CHECK で強制
- 既存行（sell / buy / band）はそのまま維持され、net_delta も含めて一切変えない（band_abs 行は v17 には存在しない）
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


def _is_v18(conn: sqlite3.Connection) -> bool:
    """CREATE TABLE 文の CHECK に 'band_abs'（引用符付き）があれば v18 済み。コメントの素の band_abs とは区別する。"""
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='kyosai_offer_frames'").fetchone()
    return row is not None and "'band_abs'" in str(row[0])


def migrate_v17_to_v18(conn: sqlite3.Connection) -> None:
    """kyosai_offer_frames を v18 仕様（side に band_abs を許す CHECK）で作り直し、v17 の全行をそのまま入れ直す（id も維持）。"""
    if not _table_exists(conn, "kyosai_offer_frames"):
        conn.execute(KYOSAI_OFFER_FRAMES_DDL)
        conn.execute(KYOSAI_OFFER_FRAMES_ACTIVE_INDEX_DDL)
        conn.execute(KYOSAI_OFFER_FRAMES_PARENT_INDEX_DDL)
        return
    if _is_v18(conn):
        # すでに v18 形状（user_version を古い値に戻した DB など）。index だけ整えて終える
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
