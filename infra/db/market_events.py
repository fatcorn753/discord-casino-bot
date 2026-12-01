"""市場イベント（ボラティリティ予告・平時の噂）と情報漏洩度（PIN）の記録と抽選（#155）。

市場は全サーバー共通なので、イベントもサーバーに属さない（表は infra/db/schema/ddl/market.py の market_events / market_rumors / market_pin）。
数字は domain/market_events.py と domain/rumor.py。
"""

import random
from typing import cast

from domain import market
from domain import market_events as ev_mod
from domain import rumor as rumor_mod
from domain.ports.contracts import MarketEventPlan, MarketEventRow, RumorRow
from domain.ports.repos import IMarketEventRepo
from infra.db.base import EcoDb, ScopedRepo


class MarketEventRepo(ScopedRepo, IMarketEventRepo):
    """ボラティリティ予告の抽選・取り出し。"""

    def __init__(self, db: EcoDb, guild_id: int = 0, strict: bool = False) -> None:
        super().__init__(db, guild_id, strict)

    def market_events(self, now: float) -> list[MarketEventRow]:
        """終わっていないイベントと、直近に終わったもの（古い順）。"""
        with self._lock:
            return self._all(
                "SELECT * FROM market_events WHERE end_ts>=? ORDER BY start_ts", (now - ev_mod.COOLDOWN_MIN * 60,)
            )

    def vol_multipliers(self, now: float) -> dict[str, float]:
        """いま発生中のイベントによる、銘柄ごとの値動きの倍率 {銘柄: 倍率}（なければ空）。"""
        events = self.market_events(now)
        out = {}
        for ev in events:
            m = ev_mod.multiplier(events, ev["symbol"], now)
            if m > 1.0:
                out[ev["symbol"]] = m
        return out

    def event_step(
        self, now: float, rng: random.Random | None = None, force: MarketEventPlan | None = None
    ) -> MarketEventRow | None:
        """1分ごとに呼ぶ。終わっていないイベントも、終わって COOLDOWN_MIN 分以内のものもなければ、確率で新しい予告を出す。出したらその行を返す。"""
        rng = rng or random.SystemRandom()
        with self._db.tx():
            self._conn.execute("DELETE FROM market_events WHERE end_ts<?", (now - ev_mod.KEEP_DAYS * 86400,))
            recent = self._one("SELECT 1 FROM market_events WHERE end_ts>=? LIMIT 1", (now - ev_mod.COOLDOWN_MIN * 60,))
            if force is None and (recent or rng.random() >= ev_mod.ANNOUNCE_PROB):
                return None
            plan = force or ev_mod.plan_event(now, rng)
            cur = self._conn.execute(
                "INSERT INTO market_events (symbol, announce_ts, start_ts, end_ts, factor) VALUES (?, ?, ?, ?, ?)",
                (plan["symbol"], plan["announce_ts"], plan["start_ts"], plan["end_ts"], plan["factor"]),
            )
            return cast(MarketEventRow, {**plan, "id": cur.lastrowid})

    # ------------------------------------------------------------------ #
    # 平時の噂（非公開材料）と情報漏洩度 PIN（#155）
    # ------------------------------------------------------------------ #
    def _step_base_x_locked(self, now: float, rng: random.Random) -> None:
        """銘柄ごとの基底の漏洩強度 x を、いまの時刻まで CIR 風に進めて保存する。"""
        for sym in market.SYMBOLS:
            row = self._one("SELECT x, updated_at FROM market_pin WHERE symbol=?", (sym.key,))
            if row is None:
                x, ts = rumor_mod.BASE_X_MEAN, now
            else:
                x = rumor_mod.base_x_step(row["x"], (now - row["updated_at"]) / 86400.0, rng.gauss(0, 1))
                ts = now
            self._conn.execute(
                "INSERT OR REPLACE INTO market_pin (symbol, x, updated_at) VALUES (?, ?, ?)", (sym.key, x, ts)
            )

    def rumor_step(self, now: float, rng: random.Random | None = None) -> RumorRow | None:
        """1分ごとに呼ぶ。基底の漏洩強度 x を進め、確率で新しい噂を始める。始めたらその行を返す。"""
        rng = rng or random.SystemRandom()
        with self._db.tx():
            self._conn.execute(
                "DELETE FROM market_rumors WHERE resolved=1 AND jump_at<?", (now - rumor_mod.KEEP_DAYS * 86400,)
            )
            self._step_base_x_locked(now, rng)
            recent = self._one(
                "SELECT 1 FROM market_rumors WHERE resolved=0 AND leak_ts>=? LIMIT 1",
                (now - rumor_mod.COOLDOWN_MIN * 60,),
            )
            if recent or rng.random() >= rumor_mod.PROB_PER_MIN:
                return None
            plan = rumor_mod.plan_rumor(now, rng, [s.key for s in market.SYMBOLS])
            cur = self._conn.execute(
                "INSERT INTO market_rumors (symbol, leak_ts, jump_at, direction, size, real, hint, resolved) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 0)",
                (
                    plan["symbol"],
                    plan["leak_ts"],
                    plan["jump_at"],
                    plan["direction"],
                    plan["size"],
                    plan["real"],
                    plan["hint"],
                ),
            )
            return cast(RumorRow, {**plan, "id": cur.lastrowid, "resolved": 0})

    def rumors(self, now: float) -> list[RumorRow]:
        """漏れている噂と、直近 KEEP_DAYS 日以内に終わった噂（古い順）。"""
        with self._lock:
            return self._all(
                "SELECT * FROM market_rumors WHERE (resolved=0 AND leak_ts<=?) OR jump_at>=? ORDER BY leak_ts",
                (now, now - rumor_mod.KEEP_DAYS * 86400),
            )

    def rumor_jumps_due(self, now: float) -> list[RumorRow]:
        """発動時刻を過ぎた未発動の噂を、発動ずみにして返す。"""
        with self._db.tx():
            rows = self._all("SELECT * FROM market_rumors WHERE resolved=0 AND jump_at<=? ORDER BY jump_at", (now,))
            for r in rows:
                self._conn.execute("UPDATE market_rumors SET resolved=1 WHERE id=?", (r["id"],))
            return rows

    def active_rumor(self, now: float) -> RumorRow | None:
        """いま漏れている噂を1つ（いちばん古いもの）。なければ None。"""
        with self._lock:
            return self._one(
                "SELECT * FROM market_rumors WHERE resolved=0 AND leak_ts<=? AND jump_at>? ORDER BY leak_ts LIMIT 1",
                (now, now),
            )

    def pin_map(self, now: float) -> dict[str, float]:
        """銘柄ごとの情報漏洩度 π = x/(1+x)。x = 基底 x（market_pin）＋ 噂リーク中の leak_x ＋ 告知後の決算対象の earnings_x。

        market_pin に行が無ければ π=0（まだ時計が回っていない間は追加コストなし）。
        """
        with self._lock:
            base = {r["symbol"]: r["x"] for r in self._all("SELECT symbol, x FROM market_pin")}
            leaking: dict[str, float] = {}
            for r in self._all(
                "SELECT symbol FROM market_rumors WHERE resolved=0 AND leak_ts<=? AND jump_at>?", (now, now)
            ):
                leaking[r["symbol"]] = leaking.get(r["symbol"], 0.0) + rumor_mod.LEAK_X
            earnings_syms = {
                r["symbol"]
                for r in self._all(
                    "SELECT symbol FROM earnings WHERE released=0 AND announce_at<=? AND release_at>?",
                    (now, now),
                )
            }
        out = {}
        for sym in market.SYMBOLS:
            x = base.get(sym.key, 0.0) + leaking.get(sym.key, 0.0)
            if sym.key in earnings_syms:
                x += rumor_mod.EARNINGS_X
            out[sym.key] = rumor_mod.pin_of(x)
        return out
