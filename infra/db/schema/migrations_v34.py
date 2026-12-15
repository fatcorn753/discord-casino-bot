"""v33 から v34 への移行処理（投資信託の自動積立プラン fund_sip_plans テーブル追加）。"""

import sqlite3

from infra.db.schema.ddl.fund import FUND_SIP_PLANS_DDL


def migrate_v33_to_v34(conn: sqlite3.Connection) -> None:
    """投資信託の毎日自動積立テーブル（fund_sip_plans）を作成する（冪等）。"""
    conn.execute(FUND_SIP_PLANS_DDL)
