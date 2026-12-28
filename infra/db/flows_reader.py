"""経済の流れ（`manage.py flows`）の読み取り専用クエリ。DB には一切書かない。"""

import sqlite3
from dataclasses import dataclass

from domain.company import day_of
from domain.flows import GAME_KINDS, FlowRow, MoneySupply

# kind が空の旧行は reason でフォールバック分類するため、reason も束ねる。ゲームはゲーム名を取るため同様
_REASON_KINDS = ("", *sorted(GAME_KINDS))


@dataclass(frozen=True)
class GuildFlowData:
    guild_id: int
    rows: tuple[FlowRow, ...]
    active_users: int
    supply: MoneySupply
    house_grants: int  # 期間内の帝愛の買取枠の使用額（台帳に出ない蛇口）


def open_readonly(path: str) -> sqlite3.Connection:
    """書き込みを SQLite の側で禁じた接続を開く（マイグレーションも走らない）。"""
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def guild_names(conn: sqlite3.Connection) -> dict[int, str]:
    """`servers` コマンドと同じ guild_status から、サーバー名を取る。"""
    rows = conn.execute("SELECT guild_id, name FROM guild_status").fetchall()
    return {int(r["guild_id"]): str(r["name"] or "") for r in rows}


def _guild_ids(conn: sqlite3.Connection, since: float, until: float, guild_id: int | None) -> list[int]:
    if guild_id is not None:
        return [guild_id]
    rows = conn.execute(
        "SELECT DISTINCT guild_id FROM ledger WHERE ts>=? AND ts<=? ORDER BY guild_id", (since, until)
    ).fetchall()
    return [int(r["guild_id"]) for r in rows]


def read_flow_rows(conn: sqlite3.Connection, guild_id: int, since: float, until: float) -> tuple[FlowRow, ...]:
    """期間内（両端を含む）の台帳を kind ごとに束ねた行。"""
    marks = ",".join("?" for _ in _REASON_KINDS)
    rows = conn.execute(
        "SELECT kind, "
        f"CASE WHEN kind IN ({marks}) THEN reason ELSE '' END AS reason, "
        "COALESCE(SUM(CASE WHEN delta>0 THEN delta ELSE 0 END), 0) AS pos, "
        "COALESCE(SUM(CASE WHEN delta<0 THEN delta ELSE 0 END), 0) AS neg, "
        "COUNT(*) AS n "
        "FROM ledger WHERE guild_id=? AND ts>=? AND ts<=? GROUP BY kind, 2",
        (*_REASON_KINDS, guild_id, since, until),
    ).fetchall()
    return tuple(FlowRow(str(r["kind"]), str(r["reason"]), int(r["pos"]), int(r["neg"]), int(r["n"])) for r in rows)


def _scalar(conn: sqlite3.Connection, query: str, params: tuple[float | str, ...]) -> int:
    row = conn.execute(query, params).fetchone()
    return int(row[0] or 0)


def read_supply(conn: sqlite3.Connection, guild_id: int) -> MoneySupply:
    """いまのお金の総量 M の内訳。現金は負の残高を 0 とみなす。"""
    cash = _scalar(conn, "SELECT SUM(MAX(balance, 0)) FROM accounts WHERE guild_id=?", (guild_id,))
    deposits = _scalar(conn, "SELECT SUM(amount) FROM teiai_deposits WHERE guild_id=?", (guild_id,))
    funds = _scalar(conn, "SELECT SUM(funds) FROM companies WHERE guild_id=?", (guild_id,))
    return MoneySupply(cash, deposits, funds)


def read_house_grants(conn: sqlite3.Connection, guild_id: int, since: float, until: float, tz_hours: float) -> int:
    """期間にかかる日（現地時間の日付。会社の日付と同じ切り替え）の、帝愛の買取枠の使用額の合計。

    day は日単位なので、期間の最初と最後の日は 1 日分まるごと含む。
    """
    return _scalar(
        conn,
        "SELECT SUM(used) FROM teiai_house_grants WHERE guild_id=? AND day>=? AND day<=?",
        (guild_id, day_of(since, tz_hours), day_of(until, tz_hours)),
    )


def read_guild(conn: sqlite3.Connection, guild_id: int, since: float, until: float, tz_hours: float) -> GuildFlowData:
    """1 サーバーの期間内の台帳の束ねた行・アクティブ人数・いまのお金の総量 M を読む。"""
    active = _scalar(
        conn,
        "SELECT COUNT(DISTINCT user_id) FROM ledger WHERE guild_id=? AND ts>=? AND ts<=?",
        (guild_id, since, until),
    )
    return GuildFlowData(
        guild_id,
        read_flow_rows(conn, guild_id, since, until),
        active,
        read_supply(conn, guild_id),
        read_house_grants(conn, guild_id, since, until, tz_hours),
    )


def read_all(
    conn: sqlite3.Connection, since: float, until: float, guild_id: int | None, tz_hours: float
) -> list[GuildFlowData]:
    """期間内に台帳の記録があるサーバー（guild_id 指定ならそのサーバーだけ）を読む。"""
    return [read_guild(conn, gid, since, until, tz_hours) for gid in _guild_ids(conn, since, until, guild_id)]
