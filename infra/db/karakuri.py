"""からくり（自動運営）の読み取りと、週ごとの記録。計算は domain/karakuri.py。"""

from domain.flows import FlowRow, MoneySupply
from domain.karakuri import BET_KIND, WeekRecord
from domain.ports.repos import IKarakuriRepo
from infra.db import flows_reader
from infra.db.base import EcoDb, ScopedRepo

_COLUMNS = "week, supply_start, supply_end, net, structural, luck, other, players, plays"
_EDGE = 1e-6  # flows_reader は両端を含むので、終わりの時刻ちょうどの行を次の期間へ回す


class KarakuriRepo(ScopedRepo, IKarakuriRepo):
    """お金の流れの集計（読むだけ）と、karakuri_weeks・karakuri_alerts の読み書き。"""

    def __init__(self, db: EcoDb, guild_id: int = 0, strict: bool = False) -> None:
        super().__init__(db, guild_id, strict)

    def flow_rows(self, since: float, until: float) -> tuple[FlowRow, ...]:
        with self._lock:
            return flows_reader.read_flow_rows(self._conn, self._g(), since, until - _EDGE)

    def house_grants(self, since: float, until: float, tz_hours: float) -> int:
        with self._lock:
            return flows_reader.read_house_grants(self._conn, self._g(), since, until - _EDGE, tz_hours)

    def supply(self) -> MoneySupply:
        with self._lock:
            return flows_reader.read_supply(self._conn, self._g())

    def players(self, since: float, until: float) -> int:
        with self._lock:
            return int(
                self._scalar(
                    "SELECT COUNT(DISTINCT user_id) FROM ledger WHERE guild_id=? AND kind=? AND ts>=? AND ts<?",
                    (self._g(), BET_KIND, since, until),
                )
            )

    def first_ts(self) -> float | None:
        with self._lock:
            return self._scalar("SELECT MIN(ts) FROM ledger WHERE guild_id=?", (self._g(),))

    def holdings(self) -> dict[int, int]:
        with self._lock:
            g = self._g()
            rows = self._all(
                "SELECT user_id, SUM(v) AS total FROM ("
                "SELECT user_id, MAX(balance, 0) AS v FROM accounts WHERE guild_id=? "
                "UNION ALL SELECT user_id, amount FROM teiai_deposits WHERE guild_id=? "
                "UNION ALL SELECT user_id, funds FROM companies WHERE guild_id=?) GROUP BY user_id",
                (g, g, g),
            )
        return {int(r["user_id"]): int(r["total"]) for r in rows}

    def user_kind_nets(self, since: float, until: float) -> list[tuple[int, str, int]]:
        with self._lock:
            rows = self._all(
                "SELECT user_id, kind, SUM(delta) AS net FROM ledger "
                "WHERE guild_id=? AND ts>=? AND ts<? GROUP BY user_id, kind",
                (self._g(), since, until),
            )
        return [(int(r["user_id"]), str(r["kind"]), int(r["net"])) for r in rows]

    def weeks(self, limit: int) -> list[WeekRecord]:
        with self._lock:
            rows = self._all(
                f"SELECT {_COLUMNS} FROM karakuri_weeks WHERE guild_id=? ORDER BY week DESC LIMIT ?",
                (self._g(), limit),
            )
        return [WeekRecord(**r) for r in rows]

    def add_week(self, record: WeekRecord) -> bool:
        with self._db.tx() as conn:
            cur = conn.execute(
                f"INSERT OR IGNORE INTO karakuri_weeks (guild_id, {_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    self._g(),
                    record.week,
                    record.supply_start,
                    record.supply_end,
                    record.net,
                    record.structural,
                    record.luck,
                    record.other,
                    record.players,
                    record.plays,
                ),
            )
            return cur.rowcount > 0

    def alerted(self, week: str) -> set[str]:
        with self._lock:
            rows = self._all("SELECT key FROM karakuri_alerts WHERE guild_id=? AND week=?", (self._g(), week))
        return {str(r["key"]) for r in rows}

    def mark_alerted(self, week: str, keys: list[str]) -> None:
        with self._db.tx() as conn:
            g = self._g()
            conn.executemany(
                "INSERT OR IGNORE INTO karakuri_alerts (guild_id, week, key) VALUES (?, ?, ?)",
                [(g, week, key) for key in keys],
            )
            conn.execute(
                "DELETE FROM karakuri_alerts WHERE guild_id=? AND week<?", (g, week)
            )  # 過ぎた週の控えは要らない
