"""v39 → v40: からくり（自動運営）の週ごとの記録（karakuri_weeks）と通知の控え（karakuri_alerts）の追加。"""

import sqlite3

from infra.db.schema.ddl import karakuri


def migrate_v39_to_v40(conn: sqlite3.Connection) -> None:
    """表を 2 つ足すだけで、既存のデータには触らない。"""
    for stmt in karakuri.WEEK_STATEMENTS:
        conn.execute(stmt)
