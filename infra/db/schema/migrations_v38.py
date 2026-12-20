"""v37 → v38: 会社ごとの日次基礎保証買取枠（grant_day / grant_used）と帝愛の注文（teiai_orders）の追加（#348）。"""

import sqlite3

from infra.db.schema.ddl.company import TEIAI_ORDERS_DDL


def migrate_v37_to_v38(conn: sqlite3.Connection) -> None:
    """companies に自社保証枠カラムを追加し、teiai_orders テーブルを作成する。"""
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(companies)").fetchall()}
    if "grant_day" not in cols:
        conn.execute("ALTER TABLE companies ADD COLUMN grant_day TEXT NOT NULL DEFAULT ''")
    if "grant_used" not in cols:
        conn.execute("ALTER TABLE companies ADD COLUMN grant_used INTEGER NOT NULL DEFAULT 0 CHECK (grant_used >= 0)")
    conn.execute(TEIAI_ORDERS_DDL)
