"""v30 から v31 への移行処理（teiai_escapes へカタギ時間回復タイマー列を追加・#422）。"""

import sqlite3

_COLUMNS: tuple[tuple[str, str], ...] = (
    ("recovery_left", "REAL NOT NULL DEFAULT 0.0 CHECK (recovery_left >= 0)"),
    ("unlock_at", "REAL NOT NULL DEFAULT 0.0 CHECK (unlock_at >= 0)"),
    ("katagi_since", "REAL"),
)


def migrate_v30_to_v31(conn: sqlite3.Connection) -> None:
    """teiai_escapes に recovery_left / unlock_at / katagi_since 列を追加する（冪等）。"""
    exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='teiai_escapes'").fetchone()
    if exists is None:
        return
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(teiai_escapes)")}
    for name, col_def in _COLUMNS:
        if name not in cols:
            conn.execute(f"ALTER TABLE teiai_escapes ADD COLUMN {name} {col_def}")
