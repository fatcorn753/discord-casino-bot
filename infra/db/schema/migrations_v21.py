"""スキーマ v20 -> v21: 業績連動型の会社債テーブル（#273）を追加する。"""

import sqlite3

from infra.db.schema.ddl.company import COMPANY_BOND_OFFERS_DDL, COMPANY_BONDS_DDL


def migrate_v20_to_v21(conn: sqlite3.Connection) -> None:
    """company_bond_offers / company_bonds テーブルを作成する（冪等）。"""
    conn.execute(COMPANY_BOND_OFFERS_DDL)
    conn.execute(COMPANY_BONDS_DDL)
