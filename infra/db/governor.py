"""調速機（domain/governor.py）が、いま効かせている段の読み取り。利息・還元率・生活費の計算から使う。

段を使う場所がリポジトリをまたぐので、`flows_reader.py` と同じく、接続を受け取る関数にしている。
"""

import sqlite3

from domain import governor
from domain.karakuri import FEATURE
from domain.ports.catalog_types.economy import GovernorLevelContract
from infra.db.base import fetch_scalar


def recorded_step(conn: sqlite3.Connection, guild_id: int, ts: float) -> int:
    """その時刻に効いていた段の記録。記録より前は 0（ふだん）。"""
    step = fetch_scalar(
        conn,
        "SELECT step FROM karakuri_steps WHERE guild_id=? AND starts_at<=? ORDER BY starts_at DESC LIMIT 1",
        (guild_id, ts),
    )
    # 設定で段の幅を狭めたあとも、残っている記録で止まらないようにする
    return min(governor.TIGHTEST, max(governor.LOOSEST, step or 0))


def effective_step(conn: sqlite3.Connection, guild_id: int, now: float) -> int:
    """いま効かせる段。「からくり」を止めているあいだは、いつでも 0。"""
    if fetch_scalar(conn, "SELECT 1 FROM features_off WHERE guild_id=? AND feature=?", (guild_id, FEATURE)):
        return 0
    return recorded_step(conn, guild_id, now)


def effective_level(conn: sqlite3.Connection, guild_id: int, now: float) -> GovernorLevelContract:
    return governor.LEVELS[effective_step(conn, guild_id, now)]
