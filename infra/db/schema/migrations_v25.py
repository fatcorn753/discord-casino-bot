"""v24 から v25 への移行処理（地下闘技場の廃止: 未精算の賭けを払い戻し、表を削除する）。

1. 精算が終わっていない大会（status が done 以外）に、プレイヤーが賭けて未精算（settled = 0）の分を、
   賭けた本人へ全額払い戻す。準決勝の賭けは決勝へ進む時点で精算済みなので、二重には払わない。
   台帳の kind は既存の arena_payout を使う（新しい kind を増やさず、財務表示の分類もそのまま効く）。
   払い戻しは収入ではないので、借金の天引きは行わない。
2. arena_bets / arena_npc_bets / arena_fighters / arena_tournaments を索引ごと削除する。
   NPC 観客の賭け（arena_npc_bets）は仮想の金額で実在の残高に結びつかないため、払い戻さない。
"""

import sqlite3
import time

REFUND_REASON = "闘技場:廃止による払い戻し"
REFUND_KIND = "arena_payout"

_ARENA_TABLES = ("arena_bets", "arena_npc_bets", "arena_fighters", "arena_tournaments")
_ARENA_INDEXES = (
    "idx_arena_bets",
    "idx_arena_bets_user",
    "idx_arena_npc_bets",
    "idx_arena_fighters",
    "idx_arena_tournaments_day",
)


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _refund_open_bets(conn: sqlite3.Connection) -> None:
    if not (_table_exists(conn, "arena_bets") and _table_exists(conn, "arena_tournaments")):
        return
    rows = conn.execute(
        "SELECT t.guild_id, b.user_id, SUM(b.amount) FROM arena_bets b "
        "JOIN arena_tournaments t ON t.id = b.tournament_id "
        "WHERE t.status != 'done' AND b.settled = 0 AND b.user_id > 0 AND b.amount > 0 "
        "GROUP BY t.guild_id, b.user_id ORDER BY t.guild_id, b.user_id"
    ).fetchall()
    now = time.time()
    for guild_id, user_id, total in rows:
        acc = conn.execute(
            "SELECT balance FROM accounts WHERE guild_id=? AND user_id=?", (guild_id, user_id)
        ).fetchone()
        if acc is None:  # 口座が消えている人には払い戻し先がない
            continue
        after = int(acc[0]) + int(total)
        conn.execute("UPDATE accounts SET balance=? WHERE guild_id=? AND user_id=?", (after, guild_id, user_id))
        conn.execute(
            "INSERT INTO ledger (guild_id, user_id, delta, balance_after, reason, ts, kind) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (guild_id, user_id, int(total), after, REFUND_REASON, now, REFUND_KIND),
        )


def migrate_v24_to_v25(conn: sqlite3.Connection) -> None:
    """未精算の闘技場の賭けを払い戻してから、闘技場の表と索引をすべて削除する（冪等）。"""
    _refund_open_bets(conn)
    for name in _ARENA_INDEXES:
        conn.execute(f"DROP INDEX IF EXISTS {name}")
    for name in _ARENA_TABLES:
        conn.execute(f"DROP TABLE IF EXISTS {name}")
