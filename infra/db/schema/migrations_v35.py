"""v34 から v35 への移行処理（証券の時間指定予約注文 scheduled_orders テーブル追加）。"""

import sqlite3

from infra.db.schema.ddl.market import SCHEDULED_ORDERS_DDL, SCHEDULED_ORDERS_INDEX_DDL


def migrate_v34_to_v35(conn: sqlite3.Connection) -> None:
    """証券の時間指定予約注文テーブル（scheduled_orders）を作成する（冪等）。"""
    conn.execute(SCHEDULED_ORDERS_DDL)
    conn.execute(SCHEDULED_ORDERS_INDEX_DDL)
