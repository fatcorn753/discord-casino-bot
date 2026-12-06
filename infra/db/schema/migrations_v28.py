"""v27 から v28 への移行処理（資産の回収の実行履歴）。

一回きりの資産の回収（manage.py recall --apply）の実行履歴 recall_runs と、人ごとの記録 recall_users を足す。
既存の表・行は変えない（回収そのものは移行ではなく、manage.py から持ち主が流す）。
"""

import sqlite3

from infra.db.schema.ddl.core import RECALL_RUNS_DDL, RECALL_USERS_DDL


def migrate_v27_to_v28(conn: sqlite3.Connection) -> None:
    """recall_runs と recall_users を作る（冪等）。"""
    conn.execute(RECALL_RUNS_DDL)
    conn.execute(RECALL_USERS_DDL)
