"""v26 から v27 への移行処理（名前を変えられる限定称号の、人ごとの名前）。

回収の記念称号（domain/shop.py の NAMED_TITLE）の名前と、名前を変えた回数を覚える表 title_names を足す。
既存の表・行は変えない（まだ誰もこの称号を持っていない。配るのは回収の移行で行う）。
"""

import sqlite3

from infra.db.schema.ddl.shop import TITLE_NAMES_DDL


def migrate_v26_to_v27(conn: sqlite3.Connection) -> None:
    """title_names を作る（冪等）。"""
    conn.execute(TITLE_NAMES_DDL)
