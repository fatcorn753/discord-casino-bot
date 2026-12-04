"""v18 から v19 への移行処理（#280: 週次期間課税・損益通算・損失繰越テーブルを追加）。"""

import sqlite3

from infra.db.schema.ddl.teiai import (
    TAX_LOSS_CARRY_DDL,
    TAX_REALIZED_PNL_DDL,
    TAX_SETTLEMENTS_DDL,
)


def migrate_v18_to_v19(conn: sqlite3.Connection) -> None:
    """週次期間課税用の 3 テーブル（tax_realized_pnl / tax_loss_carry / tax_settlements）を作成する。"""
    conn.execute(TAX_REALIZED_PNL_DDL)
    conn.execute(TAX_LOSS_CARRY_DDL)
    conn.execute(TAX_SETTLEMENTS_DDL)
