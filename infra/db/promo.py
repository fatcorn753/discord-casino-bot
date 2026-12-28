"""からくりの週の計画（domain/promo.py）のうち、いま効いているものの読み取り。ミッションとショップの値段から使う。

使う場所がリポジトリをまたぐので、`governor.py` と同じく、接続を受け取る関数にしている。
"""

import sqlite3

from domain.karakuri import FEATURE
from infra.db.base import fetch_all, fetch_scalar


def active_values(conn: sqlite3.Connection, guild_id: int, kind: str, ts: float) -> dict[str, int]:
    """その時刻に効いている計画 {target: value}。「からくり」を止めているあいだは、いつでも空。"""
    if fetch_scalar(conn, "SELECT 1 FROM features_off WHERE guild_id=? AND feature=?", (guild_id, FEATURE)):
        return {}
    rows = fetch_all(
        conn,
        "SELECT target, value FROM karakuri_promos WHERE guild_id=? AND kind=? AND starts<=? AND ends>?",
        (guild_id, kind, ts, ts),
    )
    return {str(r["target"]): int(r["value"]) for r in rows}
