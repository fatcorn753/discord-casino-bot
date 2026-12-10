"""v28 から v29 への移行処理（相談の受付）。

相談（/相談）の受付記録 consult_tickets を足す。既存の表・行は変えない。
"""

import sqlite3

from infra.db.schema.ddl.social import CONSULT_TICKETS_DDL, CONSULT_TICKETS_INDEX_DDL


def migrate_v28_to_v29(conn: sqlite3.Connection) -> None:
    """consult_tickets を作る（冪等）。"""
    conn.execute(CONSULT_TICKETS_DDL)
    conn.execute(CONSULT_TICKETS_INDEX_DDL)
