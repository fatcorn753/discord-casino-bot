"""v40 → v41: からくりの調速機の判断の記録（karakuri_steps）と、本番にしたサーバー（karakuri_live）の追加。"""

import sqlite3

from infra.db.schema.ddl import karakuri


def migrate_v40_to_v41(conn: sqlite3.Connection) -> None:
    """表を 2 つ足すだけで、既存のデータには触らない。"""
    for stmt in karakuri.GOVERNOR_STATEMENTS:
        conn.execute(stmt)
