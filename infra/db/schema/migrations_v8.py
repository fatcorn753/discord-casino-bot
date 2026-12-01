"""v7 から v8 への移行処理（サロゲートキーを排し複合自然キー・弱エンティティ複合キーへ移行）。"""

import sqlite3

from infra.db.schema.ddl.horse import HORSE_ENTRIES_DDL
from infra.db.schema.ddl.market import (
    EARNINGS_DDL,
    EARNINGS_MEMOS_DDL,
    EARNINGS_SHOP_DDL,
    MARKET_EVENTS_DDL,
)
from infra.db.schema.ddl.social import STREAM_BETS_DDL, STREAM_ROUNDS_DDL

_STREAM_ROUND_STATUSES = frozenset({"open", "locked", "win", "lose", "void"})


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _table_cols(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})")}


def _replace_table(conn: sqlite3.Connection, table: str, new_ddl: str, copy_sql: str) -> None:
    """RENAME による既存子テーブルの FK 書き換えを防ぐため、新テーブル作成→移行→旧削除→リネームを行う。"""
    tmp = f"{table}_v8new"
    conn.execute(f"DROP TABLE IF EXISTS {tmp}")
    conn.execute(new_ddl.replace(f"CREATE TABLE IF NOT EXISTS {table} ", f"CREATE TABLE {tmp} ", 1))
    conn.execute(copy_sql.replace(f" {table} ", f" {tmp} ", 1))
    conn.execute(f"DROP TABLE {table}")
    conn.execute(f"ALTER TABLE {tmp} RENAME TO {table}")


def _migrate_horse_entries(conn: sqlite3.Connection) -> None:
    if not _table_exists(conn, "horse_entries"):
        conn.execute(HORSE_ENTRIES_DDL)
        return
    if "id" not in _table_cols(conn, "horse_entries"):
        conn.execute("DROP INDEX IF EXISTS horse_entries_race")
        return
    _replace_table(
        conn,
        "horse_entries",
        HORSE_ENTRIES_DDL,
        "INSERT OR IGNORE INTO horse_entries "
        "(race_id, lane, horse_id, owner_id, name, coat, silks, speed, stamina, power, guts, style, form, "
        "races, wins, places, odds_win, odds_place, finish) "
        "SELECT e.race_id, e.lane, "
        "CASE WHEN e.horse_id IS NOT NULL AND EXISTS (SELECT 1 FROM horses h WHERE h.id = e.horse_id) "
        "THEN e.horse_id ELSE NULL END, "
        "CASE WHEN e.owner_id IS NOT NULL AND e.owner_id > 0 THEN e.owner_id ELSE NULL END, "
        "e.name, e.coat, e.silks, e.speed, e.stamina, e.power, e.guts, e.style, e.form, "
        "e.races, e.wins, e.places, e.odds_win, e.odds_place, e.finish "
        "FROM horse_entries e "
        "WHERE EXISTS (SELECT 1 FROM horse_races r WHERE r.id = e.race_id) AND e.lane >= 1 "
        "ORDER BY e.id",
    )
    conn.execute("DROP INDEX IF EXISTS horse_entries_race")


def _migrate_market_events(conn: sqlite3.Connection) -> None:
    if not _table_exists(conn, "market_events"):
        conn.execute(MARKET_EVENTS_DDL)
        return
    if "id" not in _table_cols(conn, "market_events"):
        return
    _replace_table(
        conn,
        "market_events",
        MARKET_EVENTS_DDL,
        "INSERT OR IGNORE INTO market_events (symbol, announce_ts, start_ts, end_ts, factor) "
        "SELECT symbol, announce_ts, start_ts, end_ts, factor FROM market_events ORDER BY id",
    )


def _copy_earnings_memos_v8(conn: sqlite3.Connection) -> None:
    if not _table_exists(conn, "earnings_memos"):
        return
    if "event_id" in _table_cols(conn, "earnings_memos"):
        conn.execute(
            "INSERT OR IGNORE INTO earnings_memos_v8new (symbol, release_at, guild_id, user_id, hint) "
            "SELECT e.symbol, e.release_at, m.guild_id, m.user_id, CASE WHEN m.hint < 0 THEN -1 ELSE 1 END "
            "FROM earnings_memos m JOIN earnings e ON e.id = m.event_id ORDER BY m.rowid"
        )
        return
    conn.execute(
        "INSERT OR IGNORE INTO earnings_memos_v8new (symbol, release_at, guild_id, user_id, hint) "
        "SELECT m.symbol, m.release_at, m.guild_id, m.user_id, CASE WHEN m.hint < 0 THEN -1 ELSE 1 END "
        "FROM earnings_memos m "
        "WHERE EXISTS (SELECT 1 FROM earnings_v8new e WHERE e.symbol = m.symbol AND e.release_at = m.release_at)"
    )


def _copy_earnings_shop_v8(conn: sqlite3.Connection) -> None:
    if not _table_exists(conn, "earnings_shop"):
        return
    if "event_id" in _table_cols(conn, "earnings_shop"):
        conn.execute(
            "INSERT OR IGNORE INTO earnings_shop_v8new (symbol, release_at, guild_id, user_id, hint, price, ts) "
            "SELECT e.symbol, e.release_at, s.guild_id, s.user_id, "
            "CASE WHEN s.hint < 0 THEN -1 ELSE 1 END, MAX(0, s.price), s.ts "
            "FROM earnings_shop s JOIN earnings e ON e.id = s.event_id ORDER BY s.rowid"
        )
        return
    conn.execute(
        "INSERT OR IGNORE INTO earnings_shop_v8new (symbol, release_at, guild_id, user_id, hint, price, ts) "
        "SELECT s.symbol, s.release_at, s.guild_id, s.user_id, "
        "CASE WHEN s.hint < 0 THEN -1 ELSE 1 END, MAX(0, s.price), s.ts "
        "FROM earnings_shop s "
        "WHERE EXISTS (SELECT 1 FROM earnings_v8new e WHERE e.symbol = s.symbol AND e.release_at = s.release_at)"
    )


def _migrate_earnings_group(conn: sqlite3.Connection) -> None:
    if not _table_exists(conn, "earnings"):
        conn.execute(EARNINGS_DDL)
        conn.execute(EARNINGS_MEMOS_DDL)
        conn.execute(EARNINGS_SHOP_DDL)
        return
    if "id" not in _table_cols(conn, "earnings"):
        conn.execute(EARNINGS_MEMOS_DDL)
        conn.execute(EARNINGS_SHOP_DDL)
        return
    conn.execute("DROP TABLE IF EXISTS earnings_memos_v8new")
    conn.execute("DROP TABLE IF EXISTS earnings_shop_v8new")
    conn.execute("DROP TABLE IF EXISTS earnings_v8new")
    conn.execute(EARNINGS_DDL.replace("CREATE TABLE IF NOT EXISTS earnings ", "CREATE TABLE earnings_v8new ", 1))
    conn.execute(
        EARNINGS_MEMOS_DDL.replace(
            "CREATE TABLE IF NOT EXISTS earnings_memos ", "CREATE TABLE earnings_memos_v8new ", 1
        )
    )
    conn.execute(
        EARNINGS_SHOP_DDL.replace("CREATE TABLE IF NOT EXISTS earnings_shop ", "CREATE TABLE earnings_shop_v8new ", 1)
    )
    conn.execute(
        "INSERT OR IGNORE INTO earnings_v8new (symbol, announce_at, release_at, direction, size, announced, released) "
        "SELECT symbol, announce_at, release_at, CASE WHEN direction < 0 THEN -1 ELSE 1 END, size, "
        "CASE WHEN announced != 0 THEN 1 ELSE 0 END, CASE WHEN released != 0 THEN 1 ELSE 0 END "
        "FROM earnings ORDER BY id"
    )
    _copy_earnings_memos_v8(conn)
    _copy_earnings_shop_v8(conn)
    if _table_exists(conn, "earnings_memos"):
        conn.execute("DROP TABLE earnings_memos")
    if _table_exists(conn, "earnings_shop"):
        conn.execute("DROP TABLE earnings_shop")
    conn.execute("DROP TABLE earnings")
    conn.execute("ALTER TABLE earnings_v8new RENAME TO earnings")
    conn.execute("ALTER TABLE earnings_memos_v8new RENAME TO earnings_memos")
    conn.execute("ALTER TABLE earnings_shop_v8new RENAME TO earnings_shop")


def _populate_stream_rounds_v8(conn: sqlite3.Connection) -> dict[int, tuple[int, int]]:
    rows = conn.execute(
        "SELECT r.id, r.stream_id, r.label, r.status, r.created, r.settled "
        "FROM stream_rounds r "
        "WHERE EXISTS (SELECT 1 FROM streams s WHERE s.id = r.stream_id) "
        "ORDER BY r.stream_id, r.id"
    ).fetchall()
    next_no: dict[int, int] = {}
    round_map: dict[int, tuple[int, int]] = {}
    inserts: list[tuple[int, int, str, str, float, float]] = []
    for r in rows:
        old_id, stream_id = int(r[0]), int(r[1])
        round_no = next_no.get(stream_id, 0) + 1
        next_no[stream_id] = round_no
        round_map[old_id] = (stream_id, round_no)
        status = str(r[3]) if str(r[3]) in _STREAM_ROUND_STATUSES else "void"
        inserts.append((stream_id, round_no, str(r[2]), status, float(r[4]), float(r[5])))
    if inserts:
        conn.executemany(
            "INSERT INTO stream_rounds_v8new (stream_id, round_no, label, status, created, settled) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            inserts,
        )
    return round_map


def _populate_stream_bets_v8(conn: sqlite3.Connection, round_map: dict[int, tuple[int, int]]) -> None:
    if not _table_exists(conn, "stream_bets"):
        return
    if "round_id" not in _table_cols(conn, "stream_bets"):
        conn.execute(
            "INSERT OR IGNORE INTO stream_bets_v8new (stream_id, round_no, user_id, side, amount) "
            "SELECT b.stream_id, b.round_no, b.user_id, "
            "CASE WHEN b.side IN ('win', 'lose') THEN b.side ELSE 'win' END, MAX(1, b.amount) "
            "FROM stream_bets b "
            "WHERE EXISTS (SELECT 1 FROM stream_rounds_v8new r WHERE r.stream_id = b.stream_id AND r.round_no = b.round_no)"
        )
        return
    inserts: list[tuple[int, int, int, str, int]] = []
    for r in conn.execute("SELECT round_id, user_id, side, amount FROM stream_bets ORDER BY rowid").fetchall():
        mapped = round_map.get(int(r[0]))
        if mapped is None:
            continue
        stream_id, round_no = mapped
        side = str(r[2]) if str(r[2]) in ("win", "lose") else "win"
        inserts.append((stream_id, round_no, int(r[1]), side, max(1, int(r[3]))))
    if inserts:
        conn.executemany(
            "INSERT OR IGNORE INTO stream_bets_v8new (stream_id, round_no, user_id, side, amount) VALUES (?, ?, ?, ?, ?)",
            inserts,
        )


def _migrate_stream_rounds_group(conn: sqlite3.Connection) -> None:
    if not _table_exists(conn, "stream_rounds"):
        conn.execute(STREAM_ROUNDS_DDL)
        conn.execute(STREAM_BETS_DDL)
        return
    cols = _table_cols(conn, "stream_rounds")
    if "id" not in cols and "round_no" in cols:
        conn.execute(STREAM_BETS_DDL)
        return
    conn.execute("DROP TABLE IF EXISTS stream_bets_v8new")
    conn.execute("DROP TABLE IF EXISTS stream_rounds_v8new")
    conn.execute(
        STREAM_ROUNDS_DDL.replace("CREATE TABLE IF NOT EXISTS stream_rounds ", "CREATE TABLE stream_rounds_v8new ", 1)
    )
    conn.execute(
        STREAM_BETS_DDL.replace("CREATE TABLE IF NOT EXISTS stream_bets ", "CREATE TABLE stream_bets_v8new ", 1)
    )
    round_map = _populate_stream_rounds_v8(conn)
    _populate_stream_bets_v8(conn, round_map)
    if _table_exists(conn, "stream_bets"):
        conn.execute("DROP TABLE stream_bets")
    conn.execute("DROP TABLE stream_rounds")
    conn.execute("ALTER TABLE stream_rounds_v8new RENAME TO stream_rounds")
    conn.execute("ALTER TABLE stream_bets_v8new RENAME TO stream_bets")


def migrate_v7_to_v8(conn: sqlite3.Connection) -> None:
    """サロゲートキーを排し、複合自然キー・弱エンティティ複合キーへ移行する。"""
    _migrate_horse_entries(conn)
    _migrate_market_events(conn)
    _migrate_earnings_group(conn)
    _migrate_stream_rounds_group(conn)
