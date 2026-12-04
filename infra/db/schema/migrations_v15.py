"""v14 から v15 への移行処理（#255: オファー枠を符号付き相対バンド [L, U] + net_delta の v15 仕様へ再構築）。

テーブルを作り直して v14 の行を無損失で移す:
- target_kind = 'private' → side='band'・target_kind='public'・target_user_id=NULL・unit_price=NULL で、
  売り由来なら min_delta=-units, max_delta=0、買い由来なら min_delta=0, max_delta=units（進行中の親競り盤は auction=1 のまま）
- それ以外の side='sell' → min_delta=-units, max_delta=0、side='buy' → min_delta=0, max_delta=units
- すべて net_delta=0（v14 には約定累積の列がないため）
"""

import sqlite3

from infra.db.schema.ddl import (
    KYOSAI_OFFER_FRAMES_ACTIVE_INDEX_DDL,
    KYOSAI_OFFER_FRAMES_DDL,
    KYOSAI_OFFER_FRAMES_PARENT_INDEX_DDL,
)


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _converted_row(row: sqlite3.Row) -> tuple:
    """v14 の1行を v15 の INSERT 引数へ変換する。"""
    units = int(row["units"])
    side = str(row["side"]) if "side" in row.keys() else "sell"
    target_kind = str(row["target_kind"])
    if target_kind == "private":
        if side == "buy":
            min_delta, max_delta = 0, units
        else:
            min_delta, max_delta = -units, 0
        return (
            int(row["id"]),
            int(row["guild_id"]),
            int(row["seller"]),
            row["parent_id"],
            min_delta,
            max_delta,
            0,
            None,
            "public",
            None,
            row["expiration"],
            row["status"],
            row["created_at"],
            int(row["auction"]),
            "band",
        )
    if side == "buy":
        min_delta, max_delta = 0, units
    else:
        min_delta, max_delta = -units, 0
    return (
        int(row["id"]),
        int(row["guild_id"]),
        int(row["seller"]),
        row["parent_id"],
        min_delta,
        max_delta,
        0,
        row["unit_price"],
        target_kind,
        row["target_user_id"],
        row["expiration"],
        row["status"],
        row["created_at"],
        int(row["auction"]),
        side,
    )


def migrate_v14_to_v15(conn: sqlite3.Connection) -> None:
    """kyosai_offer_frames を v15 仕様で作り直し、v14 の全行を変換して入れ直す（id は維持）。"""
    if not _table_exists(conn, "kyosai_offer_frames"):
        conn.execute(KYOSAI_OFFER_FRAMES_DDL)
        conn.execute(KYOSAI_OFFER_FRAMES_ACTIVE_INDEX_DDL)
        conn.execute(KYOSAI_OFFER_FRAMES_PARENT_INDEX_DDL)
        return
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(kyosai_offer_frames)")}
    if "min_delta" in cols:
        # すでに v15 形状（user_version を古い値に戻した DB など）。index だけ整えて終える
        conn.execute(KYOSAI_OFFER_FRAMES_ACTIVE_INDEX_DDL)
        conn.execute(KYOSAI_OFFER_FRAMES_PARENT_INDEX_DDL)
        return
    rows = conn.execute(
        "SELECT id, guild_id, seller, parent_id, units, unit_price, target_kind, target_user_id, "
        "expiration, status, created_at, auction, side FROM kyosai_offer_frames"
    ).fetchall()
    conn.execute("DROP TABLE kyosai_offer_frames")
    conn.execute(KYOSAI_OFFER_FRAMES_DDL)
    conn.execute(KYOSAI_OFFER_FRAMES_ACTIVE_INDEX_DDL)
    conn.execute(KYOSAI_OFFER_FRAMES_PARENT_INDEX_DDL)
    conn.executemany(
        "INSERT INTO kyosai_offer_frames "
        "(id, guild_id, seller, parent_id, min_delta, max_delta, net_delta, unit_price, target_kind, target_user_id, "
        "expiration, status, created_at, auction, side) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [_converted_row(r) for r in rows],
    )
