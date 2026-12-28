"""からくり（自動運営）の読み取りと、週ごとの記録。計算は domain/karakuri.py。"""

from domain.flows import FlowRow, MoneySupply
from domain.governor import Decision
from domain.karakuri import BET_KIND, WeekRecord
from domain.ports.catalog_types.economy import GovernorLevelContract
from domain.ports.repos import IKarakuriRepo
from domain.promo import EVENT, SALE, Promo
from infra.db import flows_reader
from infra.db import governor as governor_reader
from infra.db import promo as promo_reader
from infra.db.base import EcoDb, ScopedRepo

_COLUMNS = "week, supply_start, supply_end, net, structural, luck, other, players, plays"
_PROMO_COLUMNS = "kind, target, value, starts, ends"
_SHOP_REASON = "購入:"  # ショップの台帳の摘要。うしろに品の表示名が付く（infra/db/shop.py）
_EDGE = 1e-6  # flows_reader は両端を含むので、終わりの時刻ちょうどの行を次の期間へ回す


class KarakuriRepo(ScopedRepo, IKarakuriRepo):
    """お金の流れの集計（読むだけ）と、karakuri_ で始まる表の読み書き。"""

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

    def recorded_step(self, ts: float) -> int:
        with self._lock:
            return governor_reader.recorded_step(self._conn, self._g(), ts)

    def effective_level(self, now: float) -> GovernorLevelContract:
        with self._lock:
            return governor_reader.effective_level(self._conn, self._g(), now)

    def decisions(self, limit: int) -> list[Decision]:
        with self._lock:
            rows = self._all(
                "SELECT starts_at, step, proposed, live, reason, growth FROM karakuri_steps "
                "WHERE guild_id=? ORDER BY starts_at DESC LIMIT ?",
                (self._g(), limit),
            )
        return [Decision(**{**r, "live": bool(r["live"])}) for r in rows]

    def add_decision(self, decision: Decision) -> None:
        with self._db.tx() as conn:
            conn.execute(
                "INSERT INTO karakuri_steps (guild_id, starts_at, step, proposed, live, reason, growth) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    self._g(),
                    decision.starts_at,
                    decision.step,
                    decision.proposed,
                    int(decision.live),
                    decision.reason,
                    decision.growth,
                ),
            )

    def governor_live(self) -> bool:
        with self._lock:
            return self._scalar("SELECT 1 FROM karakuri_live WHERE guild_id=?", (self._g(),)) is not None

    def set_governor_live(self, live: bool) -> None:
        with self._db.tx() as conn:
            if live:
                conn.execute("INSERT OR IGNORE INTO karakuri_live (guild_id) VALUES (?)", (self._g(),))
            else:
                conn.execute("DELETE FROM karakuri_live WHERE guild_id=?", (self._g(),))

    def drop_decisions_after(self, now: float) -> None:
        with self._db.tx() as conn:
            conn.execute("DELETE FROM karakuri_steps WHERE guild_id=? AND starts_at>?", (self._g(), now))

    def players_by_hour(self, since: float, until: float, tz_hours: float) -> dict[int, int]:
        with self._lock:
            rows = self._all(
                "SELECT hours % 24 AS hour, COUNT(DISTINCT user_id || ':' || hours / 24) AS n FROM ("
                "SELECT user_id, CAST((ts + ?) / 3600 AS INTEGER) AS hours FROM ledger "
                "WHERE guild_id=? AND kind=? AND ts>=? AND ts<?) GROUP BY hour",
                (tz_hours * 3600, self._g(), BET_KIND, since, until),
            )
        return {int(r["hour"]): int(r["n"]) for r in rows}

    def last_sold(self) -> dict[str, float]:
        with self._lock:
            rows = self._all(
                "SELECT reason, MAX(ts) AS ts FROM ledger WHERE guild_id=? AND kind='shop_purchase' GROUP BY reason",
                (self._g(),),
            )
        return {str(r["reason"]).removeprefix(_SHOP_REASON): float(r["ts"]) for r in rows}

    def last_on_sale(self) -> dict[str, float]:
        with self._lock:
            rows = self._all(
                "SELECT target, MAX(ends) AS ends FROM karakuri_promos WHERE guild_id=? AND kind=? GROUP BY target",
                (self._g(), SALE),
            )
        return {str(r["target"]): float(r["ends"]) for r in rows}

    def promos(self, week: str) -> list[Promo]:
        with self._lock:
            rows = self._all(
                f"SELECT {_PROMO_COLUMNS} FROM karakuri_promos WHERE guild_id=? AND week=?", (self._g(), week)
            )
        return [Promo(**r) for r in rows]

    def add_promos(self, week: str, promos: list[Promo]) -> None:
        with self._db.tx() as conn:
            g = self._g()
            conn.executemany(
                f"INSERT INTO karakuri_promos (guild_id, week, {_PROMO_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(g, week, p.kind, p.target, p.value, p.starts, p.ends) for p in promos],
            )

    def promo_values(self, kind: str, now: float) -> dict[str, int]:
        with self._lock:
            return promo_reader.active_values(self._conn, self._g(), kind, now)

    def last_promo_event(self) -> str | None:
        with self._lock:
            return self._scalar(
                "SELECT target FROM karakuri_promos WHERE guild_id=? AND kind=? ORDER BY starts DESC LIMIT 1",
                (self._g(), EVENT),
            )

    def pending_event(self, now: float) -> Promo | None:
        with self._lock:
            row = self._one(
                f"SELECT {_PROMO_COLUMNS} FROM karakuri_promos "
                "WHERE guild_id=? AND kind=? AND opened=0 AND ends>? ORDER BY starts LIMIT 1",
                (self._g(), EVENT, now),
            )
        return Promo(**row) if row else None

    def mark_event_opened(self, event: Promo) -> None:
        with self._db.tx() as conn:
            conn.execute(
                "UPDATE karakuri_promos SET opened=1 WHERE guild_id=? AND kind=? AND target=? AND starts=?",
                (self._g(), EVENT, event.target, event.starts),
            )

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
