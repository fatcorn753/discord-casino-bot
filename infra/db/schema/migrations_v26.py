"""v25 から v26 への移行処理（突発イベントの上乗せに、1人あたりの合計上限を設ける）。

1人が1つのイベントから受け取った上乗せの合計を覚える表 event_bonus_used を足す。
既存の表・行は変えない（過去の上乗せは記録がないので、上限は移行後の分から数える）。
"""

import sqlite3

from infra.db.schema.ddl.discord_ui import EVENT_BONUS_USED_DDL


def migrate_v25_to_v26(conn: sqlite3.Connection) -> None:
    """event_bonus_used を作る（冪等）。"""
    conn.execute(EVENT_BONUS_USED_DDL)
