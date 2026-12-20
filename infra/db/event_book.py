"""イベント時の全サーバー共通な連続二面擬似板の永続化と集約（#441）。

表の定義は infra/db/schema/ddl/market.py の market_event_book。
市場は全サーバー共通なので、板状態もサーバー・ユーザー・メモ購入記録に一切紐づけない。
"""

from __future__ import annotations

from domain import event_book as eb
from domain import market as market_mod
from domain import rates, thermostat, yield_curve
from domain.ports.repos import IEventBookRepo
from infra.db.base import EcoDb, ScopedRepo


class EventBookRepo(ScopedRepo, IEventBookRepo):
    """全サーバー共通のイベント擬似板状態・経済規模集約リポジトリ。"""

    def __init__(self, db: EcoDb, guild_id: int = 0, strict: bool = False) -> None:
        super().__init__(db, guild_id, strict)

    def active_spec_locked(self, symbol: str, now: float) -> eb.EventSignalSpec | None:
        """指定銘柄で現在アクティブな方向シグナル付きイベント仕様を返す（ロック・tx 内用）。なければ None。"""
        specs: list[eb.EventSignalSpec] = []
        for r in self._all(
            "SELECT symbol, release_at FROM earnings "
            "WHERE symbol=? AND released=0 AND announce_at<=? AND release_at>? "
            "ORDER BY release_at",
            (symbol, now, now),
        ):
            specs.append(eb.earnings_spec(str(r["symbol"]), float(r["release_at"]), now))
        for r in self._all(
            "SELECT symbol, leak_ts FROM market_rumors "
            "WHERE symbol=? AND resolved=0 AND leak_ts<=? AND jump_at>? "
            "ORDER BY leak_ts",
            (symbol, now, now),
        ):
            specs.append(eb.rumor_spec(str(r["symbol"]), float(r["leak_ts"]), now))
        return eb.combine_specs(symbol, specs)

    def active_spec(self, symbol: str, now: float) -> eb.EventSignalSpec | None:
        with self._lock:
            return self.active_spec_locked(symbol, now)

    def liquidity_context_locked(self, now: float) -> eb.LiquidityContext:
        """稼働サーバーのサーモスタット長期キャパシティ E_global、平均 r_t、加重平均 r_eff を読み取り専用で集約する。

        稼働サーバー条件:
          - capacity > E_MIN + 1e-6 または load > 1e-6、もしくは直近 active_guild_days 日以内に更新がある。
        稼働サーバーが 0 件（初期化直後や単体テスト）のときは E_global = E_MIN、r_t = r_eff = BASE_RISK_FREE_PER_DAY。
        """
        active_window = eb.ACTIVE_GUILD_DAYS * 86400.0
        thermo_rows = self._all("SELECT guild_id, load, capacity, ts FROM teiai_thermostat")
        active_e: dict[int, float] = {}
        for r in thermo_rows:
            gid = int(r["guild_id"])
            load = float(r["load"])
            cap = float(r["capacity"])
            ts = float(r["ts"])
            is_active = (cap > thermostat.E_MIN + 1e-6) or (load > 1e-6) or (ts > 0.0 and (now - ts) <= active_window)
            if not is_active:
                continue
            dt_days = max(0.0, (now - ts) / 86400.0) if ts > 0.0 else 0.0
            decayed = thermostat.decay(thermostat.State(load=load, capacity=max(cap, thermostat.E_MIN)), dt_days)
            active_e[gid] = max(float(thermostat.E_MIN), decayed.capacity)

        if not active_e:
            rf_row = self._one("SELECT AVG(rf) AS avg_rf FROM teiai_trust WHERE rf > 0")
            rf = (
                float(rf_row["avg_rf"])
                if (rf_row and rf_row["avg_rf"] is not None)
                else market_mod.BASE_RISK_FREE_PER_DAY
            )
            return eb.LiquidityContext(e_global=float(thermostat.E_MIN), r_t=rf, r_eff=rf)

        e_global = sum(active_e.values())
        gids = tuple(active_e.keys())
        placeholders = ",".join("?" for _ in gids)

        rf_by_gid = {
            int(r["guild_id"]): float(r["rf"])
            for r in self._all(
                f"SELECT guild_id, rf FROM teiai_trust WHERE rf > 0 AND guild_id IN ({placeholders})", gids
            )
        }
        cash_by_gid = {
            int(r["guild_id"]): float(r["cash"])
            for r in self._all(f"SELECT guild_id, cash FROM teiai_bank WHERE guild_id IN ({placeholders})", gids)
        }
        dep_by_gid = {
            int(r["guild_id"]): (float(r["total_dep"]), float(r["unseasoned_dep"]))
            for r in self._all(
                f"SELECT guild_id, COALESCE(SUM(amount), 0) AS total_dep, "
                f"COALESCE(SUM(unseasoned_amount), 0) AS unseasoned_dep "
                f"FROM teiai_deposits WHERE guild_id IN ({placeholders}) GROUP BY guild_id",
                gids,
            )
        }
        bonds_by_gid: dict[int, list[tuple[float, float]]] = {}
        for r in self._all(
            f"SELECT guild_id, COALESCE(face_value, principal) AS face, due "
            f"FROM bonds WHERE status='active' AND guild_id IN ({placeholders})",
            gids,
        ):
            gid = int(r["guild_id"])
            tau_days = max(0.0, (float(r["due"]) - now) / 86400.0)
            bonds_by_gid.setdefault(gid, []).append((float(r["face"]), tau_days))

        weighted_rt = 0.0
        weighted_reff = 0.0
        for gid, eg in active_e.items():
            rt_g = rf_by_gid.get(gid, market_mod.BASE_RISK_FREE_PER_DAY)
            cash_g = cash_by_gid.get(gid)
            if cash_g is None:
                reff_g = rt_g
            else:
                dep_total, dep_unseasoned = dep_by_gid.get(gid, (0.0, 0.0))
                bonds_g = bonds_by_gid.get(gid, [])
                surplus_g = yield_curve.excess_reserve(
                    cash_g, 0.0, dep_total, bonds_g, rates.LIQ_PARAMS, unseasoned_deposits=dep_unseasoned
                )
                reff_g = rates.effective_short_rate(rt_g, surplus_g)
            weighted_rt += eg * rt_g
            weighted_reff += eg * max(rt_g, reff_g)

        return eb.LiquidityContext(
            e_global=max(float(thermostat.E_MIN), e_global),
            r_t=weighted_rt / e_global,
            r_eff=weighted_reff / e_global,
        )

    def state_locked(self, spec: eb.EventSignalSpec, now: float) -> eb.BookState:
        """現在のイベント板状態を読み出す（未作成なら中立状態 L=0, I=0）。"""
        row = self._one(
            "SELECT log_odds, inventory, updated_at FROM market_event_book WHERE event_key=?",
            (spec.event_key,),
        )
        if row is None:
            return eb.BookState(log_odds=0.0, inventory=0.0, updated_at=now)
        return eb.BookState(
            log_odds=float(row["log_odds"]),
            inventory=float(row["inventory"]),
            updated_at=float(row["updated_at"]),
        )

    def save_state_locked(self, spec: eb.EventSignalSpec, state: eb.BookState) -> None:
        """更新後のイベント板状態を保存する（トランザクション内用）。"""
        self._conn.execute(
            "INSERT INTO market_event_book (event_key, symbol, log_odds, inventory, updated_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(event_key) DO UPDATE SET "
            "symbol=excluded.symbol, log_odds=excluded.log_odds, "
            "inventory=excluded.inventory, updated_at=excluded.updated_at",
            (spec.event_key, spec.symbol, state.log_odds, state.inventory, state.updated_at),
        )

    def quote_locked(
        self, symbol: str, spot: float, signed_notional: float, now: float
    ) -> tuple[eb.EventSignalSpec, eb.QuoteResult] | None:
        """読み取り専用でイベント擬似板の約定見積もりを返す。イベント外なら None。"""
        spec = self.active_spec_locked(symbol, now)
        if spec is None:
            return None
        state = self.state_locked(spec, now)
        liq = self.liquidity_context_locked(now)
        return spec, eb.execution_quote(spot, signed_notional, state, spec, liq, now)

    def quote(
        self, symbol: str, spot: float, signed_notional: float, now: float
    ) -> tuple[eb.EventSignalSpec, eb.QuoteResult] | None:
        with self._lock:
            return self.quote_locked(symbol, spot, signed_notional, now)

    def spot_buy_quote(
        self, symbol: str, spot: float, amount: int, spread: float, now: float
    ) -> tuple[int, int, int, eb.QuoteResult] | None:
        """現物買いの読み取り専用見積もり。イベント外なら None。"""
        with self._lock:
            spec = self.active_spec_locked(symbol, now)
            if spec is None:
                return None
            state = self.state_locked(spec, now)
            liq = self.liquidity_context_locked(now)
            return eb.spot_buy_quote(amount, spot, spread, state, spec, liq, now)

    def apply_flow_locked(
        self, symbol: str, spot: float, signed_notional: float, now: float
    ) -> tuple[eb.EventSignalSpec, eb.QuoteResult] | None:
        """トランザクション内でフローをイベント板へ適用・永続化する。イベント外なら None。"""
        spec = self.active_spec_locked(symbol, now)
        if spec is None:
            return None
        state = self.state_locked(spec, now)
        liq = self.liquidity_context_locked(now)
        result = eb.execution_quote(spot, signed_notional, state, spec, liq, now)
        self.save_state_locked(spec, result.next_state)
        return spec, result

    def apply_spot_buy_locked(
        self, symbol: str, spot: float, amount: int, spread: float, now: float
    ) -> tuple[int, int, int, eb.QuoteResult] | None:
        """トランザクション内で現物買いをイベント板へ適用・永続化する。イベント外なら None。"""
        spec = self.active_spec_locked(symbol, now)
        if spec is None:
            return None
        state = self.state_locked(spec, now)
        liq = self.liquidity_context_locked(now)
        units, total, fee, result = eb.spot_buy_quote(amount, spot, spread, state, spec, liq, now)
        if units >= 1:
            self.save_state_locked(spec, result.next_state)
        return units, total, fee, result

    def prune(self, now: float) -> None:
        """一定期間を過ぎた古いイベント板レコードを削除する。"""
        with self._db.tx():
            self._conn.execute(
                "DELETE FROM market_event_book WHERE updated_at < ?",
                (now - eb.KEEP_DAYS * 86400.0,),
            )
