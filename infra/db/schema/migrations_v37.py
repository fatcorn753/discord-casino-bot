"""v36 → v37: イベント時の全サーバー共通な連続二面擬似板テーブル（market_event_book）の新設（#441）。"""

import sqlite3

from infra.db.schema.ddl.market import MARKET_EVENT_BOOK_DDL


def migrate_v36_to_v37(conn: sqlite3.Connection) -> None:
    """全サーバー共有のイベント擬似板状態テーブル market_event_book を作成する。"""
    conn.execute(MARKET_EVENT_BOOK_DDL)
