"""v29 から v30 への移行処理（旧 #71 出資 company_stakes の現在価値現金強制償還・#321）。

1. 残存する company_stakes の各出資について、対象会社の現在純資産（funds + invested(level) - 未償還社債元本）から
   domain.company.stake_values で現在価値を算出し、出資者の残高へ現金償還する。
2. 償還額（会社資金の範囲内）を対象会社の funds から差し引き、company_stakes 行を削除する。
3. companies.dividend_rate を 0.0 にリセットする。
"""

import sqlite3
import time

from domain import company as company_mod

REDEEM_REASON = "旧出資の現金強制償還（#321）"
REDEEM_KIND = "company_withdraw"


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _bond_principal_owed(conn: sqlite3.Connection, guild_id: int, owner_id: int) -> int:
    if not _table_exists(conn, "company_bonds"):
        return 0
    row = conn.execute(
        "SELECT COALESCE(SUM(principal), 0) FROM company_bonds WHERE guild_id=? AND owner_id=? AND status IN ('active', 'overdue')",
        (guild_id, owner_id),
    ).fetchone()
    return int(row[0]) if row else 0


def _redeem_company_stakes(conn: sqlite3.Connection, guild_id: int, owner_id: int, now: float) -> None:
    rows = conn.execute(
        "SELECT investor_id, amount FROM company_stakes WHERE guild_id=? AND owner_id=? ORDER BY investor_id",
        (guild_id, owner_id),
    ).fetchall()
    stakes = {int(r[0]): int(r[1]) for r in rows if int(r[1]) > 0}
    if not stakes:
        return
    comp = conn.execute(
        "SELECT funds, level FROM companies WHERE guild_id=? AND user_id=?",
        (guild_id, owner_id),
    ).fetchone()
    funds = int(comp[0]) if comp is not None else 0
    level = int(comp[1]) if comp is not None else 1
    bond_owed = _bond_principal_owed(conn, guild_id, owner_id)
    net_company = max(0, funds + company_mod.invested(level) - bond_owed)
    _, inv_vals = company_mod.stake_values(net_company, stakes)
    total_redeemed = sum(inv_vals.values())
    if comp is not None and total_redeemed > 0:
        deduct = min(funds, total_redeemed)
        conn.execute(
            "UPDATE companies SET funds = funds - ?, dividend_rate = 0.0 WHERE guild_id=? AND user_id=?",
            (deduct, guild_id, owner_id),
        )
    for investor_id, val in inv_vals.items():
        if val <= 0:
            continue
        acc = conn.execute(
            "SELECT balance FROM accounts WHERE guild_id=? AND user_id=?",
            (guild_id, investor_id),
        ).fetchone()
        if acc is None:
            continue
        after = int(acc[0]) + val
        conn.execute(
            "UPDATE accounts SET balance=? WHERE guild_id=? AND user_id=?",
            (after, guild_id, investor_id),
        )
        conn.execute(
            "INSERT INTO ledger (guild_id, user_id, delta, balance_after, reason, ts, kind) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (guild_id, investor_id, val, after, REDEEM_REASON, now, REDEEM_KIND),
        )
    conn.execute("DELETE FROM company_stakes WHERE guild_id=? AND owner_id=?", (guild_id, owner_id))


def migrate_v29_to_v30(conn: sqlite3.Connection) -> None:
    """既存の #71 出資を現在価値の現金で強制償還し、配当率を 0 へリセットする（冪等）。"""
    if _table_exists(conn, "company_stakes"):
        owners = conn.execute(
            "SELECT DISTINCT guild_id, owner_id FROM company_stakes ORDER BY guild_id, owner_id"
        ).fetchall()
        now = time.time()
        for guild_id, owner_id in owners:
            _redeem_company_stakes(conn, int(guild_id), int(owner_id), now)
    if _table_exists(conn, "companies"):
        conn.execute("UPDATE companies SET dividend_rate = 0.0 WHERE dividend_rate != 0.0")
