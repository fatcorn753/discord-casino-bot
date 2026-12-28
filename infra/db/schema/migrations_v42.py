"""v41 → v42: からくりの呼び込み・お題・店番の、週ごとの計画（karakuri_promos）の追加。"""

import sqlite3

from infra.db.schema.ddl import karakuri


def migrate_v41_to_v42(conn: sqlite3.Connection) -> None:
    """表を 1 つ足すだけで、既存のデータには触らない。"""
    for stmt in karakuri.PROMO_STATEMENTS:
        conn.execute(stmt)
