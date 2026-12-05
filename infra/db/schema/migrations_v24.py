"""v23 から v24 への移行処理（会社側からの発信: お知らせ IR と決算速報）。

companies に日次の締め（売上・費用・純益）、お知らせの日、決算速報の設定と投稿済みの印の列を足す。
既存の行は列の既定値（速報はオフ・未締め）で始まり、会社資金など既存の値は一切変えない。
"""

import sqlite3

# (列名, 型と制約)。順序は COMPANIES_DDL の末尾と同じ（新規 DB と移行後の DB で列順をそろえる）
_COLUMNS: tuple[tuple[str, str], ...] = (
    ("day_sales", "INTEGER NOT NULL DEFAULT 0 CHECK (day_sales >= 0)"),
    ("day_costs", "INTEGER NOT NULL DEFAULT 0 CHECK (day_costs >= 0)"),
    ("close_day", "TEXT NOT NULL DEFAULT ''"),
    ("close_sales", "INTEGER NOT NULL DEFAULT 0 CHECK (close_sales >= 0)"),
    ("close_profit", "INTEGER NOT NULL DEFAULT 0"),
    ("ir_day", "TEXT NOT NULL DEFAULT ''"),
    ("flash_on", "INTEGER NOT NULL DEFAULT 0 CHECK (flash_on IN (0, 1))"),
    ("flash_posted_day", "TEXT NOT NULL DEFAULT ''"),
)


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def migrate_v23_to_v24(conn: sqlite3.Connection) -> None:
    """companies に IR・決算速報の列を足す（冪等。足りない列だけ足す）。"""
    if not _table_exists(conn, "companies"):
        return
    cols = {r[1] for r in conn.execute("PRAGMA table_info(companies)").fetchall()}
    for name, decl in _COLUMNS:
        if name not in cols:
            conn.execute(f"ALTER TABLE companies ADD COLUMN {name} {decl}")
