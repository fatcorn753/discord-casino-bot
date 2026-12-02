"""v11 から v12 への移行処理（抽選のビンゴ形式: raffle.kind 列と raffle_entries.card 列の追加）。"""

import sqlite3


def _has_col(conn: sqlite3.Connection, table: str, col: str) -> bool:
    return any(r[1] == col for r in conn.execute(f"PRAGMA table_info({table})"))


def migrate_v11_to_v12(conn: sqlite3.Connection) -> None:
    """既存の抽選は「くじ」のまま。参加者のカードは空（NULL）で足す。"""
    if not _has_col(conn, "raffle", "kind"):
        conn.execute(
            "ALTER TABLE raffle ADD COLUMN kind TEXT NOT NULL DEFAULT 'lottery' CHECK (kind IN ('lottery', 'bingo'))"
        )
    if not _has_col(conn, "raffle_entries", "card"):
        conn.execute("ALTER TABLE raffle_entries ADD COLUMN card TEXT")
