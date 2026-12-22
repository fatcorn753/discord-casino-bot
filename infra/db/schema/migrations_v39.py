"""v38 → v39: PR 500 件目の記念称号を、移行時点の全口座に配る（#500）。"""

import sqlite3


def migrate_v38_to_v39(conn: sqlite3.Connection) -> None:
    """人の口座（user_id > 0。帝愛やディーラーは 0 以下）に称号を1つ足す。残高と台帳は変えない。"""
    # ID は直書きする。定数を参照すると、後の変更でこの移行の意味が変わる
    conn.execute(
        "INSERT OR IGNORE INTO inventory (guild_id, user_id, item_id, qty) "
        "SELECT guild_id, user_id, 'title_500', 1 FROM accounts WHERE user_id > 0"
    )
