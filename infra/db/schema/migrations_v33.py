"""v32 から v33 への移行処理（投資信託ファンドのテーブル追加）。"""

import sqlite3

from infra.db.schema.ddl import fund as fund_ddl


def migrate_v32_to_v33(conn: sqlite3.Connection) -> None:
    """投資信託（funds / fund_holdings / fund_positions / fund_nav_history）の表を作成する（冪等）。"""
    for stmt in fund_ddl.STATEMENTS:
        conn.execute(stmt)
