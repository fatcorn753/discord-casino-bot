"""v12 から v13 への移行処理（演出の装備の枠をゲームごとに分ける）。

旧 skin_table（パチンコ・ブラックジャック共用の枠）は skin_pachinko へ移す。ブラックジャックの演出は売らなくなるので、
ブラックジャックの枠へは何も移さない。枠の CHECK 制約を変えるため、表を作り直す。
"""

import sqlite3

_NEW_DDL = """
    CREATE TABLE user_equipment_v13 (
        guild_id INTEGER NOT NULL,
        user_id  INTEGER NOT NULL,
        slot     TEXT NOT NULL CHECK (slot IN (
            'title', 'card_color', 'card_icon',
            'skin_dice', 'skin_pachinko', 'skin_blackjack', 'skin_slot', 'skin_roulette'
        )),
        item_id  TEXT NOT NULL,
        PRIMARY KEY (guild_id, user_id, slot)
    )"""


def migrate_v12_to_v13(conn: sqlite3.Connection) -> None:
    """装備の行数は変えない（skin_table の行は、枠の名前だけが skin_pachinko に変わる）。"""
    conn.execute("DROP TABLE IF EXISTS user_equipment_v13")
    conn.execute(_NEW_DDL)
    conn.execute(
        "INSERT INTO user_equipment_v13 (guild_id, user_id, slot, item_id) "
        "SELECT guild_id, user_id, CASE slot WHEN 'skin_table' THEN 'skin_pachinko' ELSE slot END, item_id "
        "FROM user_equipment"
    )
    conn.execute("DROP TABLE user_equipment")
    conn.execute("ALTER TABLE user_equipment_v13 RENAME TO user_equipment")
