"""v31 から v32 への移行処理（地下作業員の 4 役職リニューアルに伴う契約中作業員の返金リセット）。

旧作業員（見習い・坑夫・職人・監督）を契約中のユーザーに対し、旧契約料を全額返金して
labor_workers をクリアする（冪等）。
"""

import sqlite3
import time

OLD_CONTRACT_FEES: dict[str, int] = {
    "apprentice": 150,
    "miner": 520,
    "craftsman": 1160,
    "foreman": 640,
}

REFUND_REASON = "地下作業:作業員リニューアルに伴う契約料の返金"
REFUND_KIND = "labor_contract"


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def migrate_v31_to_v32(conn: sqlite3.Connection) -> None:
    """契約中の旧作業員の契約料を残高へ返金し、labor_workers を空にする。"""
    if not _table_exists(conn, "labor_workers"):
        return
    rows = conn.execute("SELECT guild_id, user_id, kind FROM labor_workers ORDER BY guild_id, user_id, id").fetchall()
    if not rows:
        return
    refunds: dict[tuple[int, int], int] = {}
    for gid, uid, kind in rows:
        fee = OLD_CONTRACT_FEES.get(str(kind), 0)
        if fee > 0:
            key = (int(gid), int(uid))
            refunds[key] = refunds.get(key, 0) + fee
    now = time.time()
    for (gid, uid), total in refunds.items():
        acc = conn.execute(
            "SELECT balance FROM accounts WHERE guild_id=? AND user_id=?",
            (gid, uid),
        ).fetchone()
        if acc is None:
            continue
        after = int(acc[0]) + total
        conn.execute(
            "UPDATE accounts SET balance=? WHERE guild_id=? AND user_id=?",
            (after, gid, uid),
        )
        conn.execute(
            "INSERT INTO ledger (guild_id, user_id, delta, balance_after, reason, ts, kind) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (gid, uid, total, after, REFUND_REASON, now, REFUND_KIND),
        )
    conn.execute("DELETE FROM labor_workers")
