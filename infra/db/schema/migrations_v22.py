"""スキーマ v21 -> v22: 個人別破産 CDS を廃止し、サーバー全体 CDX トランチテーブル（#287）を追加する。"""

import sqlite3

from infra.db.schema.ddl.teiai import CDX_EPOCHS_DDL, CDX_POSITIONS_DDL


def migrate_v21_to_v22(conn: sqlite3.Connection) -> None:
    """cdx_epochs / cdx_positions テーブルを作成し、未決着の個人別 CDS があれば無効化する（冪等）。"""
    conn.execute(CDX_EPOCHS_DDL)
    conn.execute(CDX_POSITIONS_DDL)
    conn.execute("UPDATE cds SET status = 'void' WHERE status = 'active'")
