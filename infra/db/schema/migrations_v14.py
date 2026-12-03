"""v13 から v14 への移行処理（#234: 共済オファー枠に売り・買いの向き side 列を足す）。

既存の枠はすべて売りオファーなので、既定値 'sell' のまま残す。列名 seller は変えず、枠の作成者として使い続ける。
"""

import sqlite3

from infra.db.schema.ddl import KYOSAI_OFFER_FRAMES_SIDE_COLUMN_DDL


def _has_col(conn: sqlite3.Connection, table: str, col: str) -> bool:
    return any(r[1] == col for r in conn.execute(f"PRAGMA table_info({table})"))


def migrate_v13_to_v14(conn: sqlite3.Connection) -> None:
    """kyosai_offer_frames に side 列を足す（表がなければ何もしない。行数・中身は変えない）。"""
    has_table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='kyosai_offer_frames'").fetchone()
    if has_table is not None and not _has_col(conn, "kyosai_offer_frames", "side"):
        conn.execute(KYOSAI_OFFER_FRAMES_SIDE_COLUMN_DDL)
