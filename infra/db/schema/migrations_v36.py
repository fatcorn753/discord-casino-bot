"""v35 → v36: 実現損益明細テーブル（realized_pnl_entries）の新設と tax_realized_pnl の統合（#307）。"""

import datetime
import sqlite3

from domain import financials as fin
from domain import weekly
from infra.db.schema.ddl.core import (
    REALIZED_PNL_ENTRIES_DDL,
    REALIZED_PNL_TAX_WEEK_INDEX_DDL,
    REALIZED_PNL_USER_TS_INDEX_DDL,
)

_JST = datetime.timezone(datetime.timedelta(hours=9))


def _week_from_ts(ts: float) -> str:
    day = datetime.datetime.fromtimestamp(ts, tz=_JST).date()
    return weekly.week_id(day)


def _ts_from_week(week: str) -> float:
    try:
        day = datetime.date.fromisoformat(week)
    except ValueError:
        return 0.0
    return datetime.datetime.combine(day, datetime.time(), tzinfo=_JST).timestamp()


def migrate_v35_to_v36(conn: sqlite3.Connection) -> None:
    """realized_pnl_entries を作成し、既存 ledger の P/L 対象行と tax_realized_pnl を移行する。"""
    conn.execute(REALIZED_PNL_ENTRIES_DDL)
    conn.execute(REALIZED_PNL_USER_TS_INDEX_DDL)
    conn.execute(REALIZED_PNL_TAX_WEEK_INDEX_DDL)

    # 1. 既存 ledger のうち P/L 対象（収益・費用）かつ delta != 0 の行をバックフィル（非課税扱い・二重課税防止）
    ledger_rows = conn.execute(
        "SELECT l.id, l.guild_id, l.user_id, l.delta, l.reason, l.ts, l.kind "
        "FROM ledger l "
        "WHERE l.delta != 0 "
        "AND EXISTS (SELECT 1 FROM accounts a WHERE a.guild_id = l.guild_id AND a.user_id = l.user_id) "
        "ORDER BY l.id"
    ).fetchall()
    pnl_batch: list[tuple[int, int, float, str, str, int, int, str, int | None, int | None]] = []
    for row in ledger_rows:
        kind = fin.resolve_kind(str(row[6] or ""), str(row[4] or ""))
        role = fin.pl_role(kind)
        if role not in (fin.PL_REVENUE, fin.PL_EXPENSE):
            continue
        ts = float(row[5])
        pnl_batch.append(
            (
                int(row[1]),  # guild_id
                int(row[2]),  # user_id
                ts,
                _week_from_ts(ts),
                kind,
                int(row[3]),  # delta (+ revenue / - expense)
                0,  # taxable=0（既存週の課税額は tax_realized_pnl 側で保持）
                "ledger",
                None,
                int(row[0]),  # ledger_id
            )
        )
    if pnl_batch:
        conn.executemany(
            "INSERT INTO realized_pnl_entries "
            "(guild_id, user_id, ts, week, kind, amount, taxable, ref_type, ref_id, ledger_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            pnl_batch,
        )

    # 2. 既存 tax_realized_pnl を taxable=1 として移行し、旧テーブルを廃止する
    has_old = (
        conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tax_realized_pnl'").fetchone()
        is not None
    )
    if has_old:
        tax_rows = conn.execute(
            "SELECT guild_id, user_id, week, pnl FROM tax_realized_pnl WHERE pnl != 0 ORDER BY week, guild_id, user_id"
        ).fetchall()
        tax_batch = [
            (
                int(r[0]),
                int(r[1]),
                _ts_from_week(str(r[2])),
                str(r[2]),
                "legacy_tax_pnl",
                int(r[3]),
                1,
                "tax",
                None,
                None,
            )
            for r in tax_rows
        ]
        if tax_batch:
            conn.executemany(
                "INSERT INTO realized_pnl_entries "
                "(guild_id, user_id, ts, week, kind, amount, taxable, ref_type, ref_id, ledger_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                tax_batch,
            )
        conn.execute("DROP TABLE tax_realized_pnl")
