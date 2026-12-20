"""投資信託（ファンド運用会社）の永続化リポジトリ。

テーブル: `funds`・`fund_holdings`・`fund_positions`・`fund_nav_history`（infra/db/schema/ddl/fund.py）。
"""

import json
from typing import Any

from domain import fund as fund_mod
from domain import market as market_mod
from domain.ports.bridges import IHouseAccount, IStatusReader
from domain.ports.contracts import FundDetail, FundSummary
from domain.ports.repos import IFundRepo
from infra.db.account import AccountCore
from infra.db.base import EcoDb, ScopedRepo


class FundRepo(ScopedRepo, IFundRepo):
    """投資信託ファンドの設立・購入・解約・リバランス・日次報酬精算・NAV履歴。"""

    def __init__(
        self,
        db: EcoDb,
        account: AccountCore,
        status_reader: IStatusReader,
        house: IHouseAccount,
        *,
        tz_hours: float = 9.0,
        guild_id: int = 0,
        strict: bool = False,
    ) -> None:
        super().__init__(db, guild_id, strict)
        self._account = account
        self._status_reader = status_reader
        self._house = house
        self._tz_hours = tz_hours

    def _prices(self) -> dict[str, float]:
        out = {s.key: float(s.start) for s in market_mod.SYMBOLS}
        for row in self._all(
            "SELECT symbol, price FROM market_prices "
            "WHERE rowid IN (SELECT MAX(rowid) FROM market_prices GROUP BY symbol)"
        ):
            sym = str(row["symbol"])
            if sym in out and float(row["price"]) > 0:
                out[sym] = float(row["price"])
        return out

    def _holdings(self, guild_id: int, owner_id: int) -> dict[str, float]:
        out = dict.fromkeys(fund_mod.SYMBOLS, 0.0)
        for r in self._all(
            "SELECT symbol, units FROM fund_holdings WHERE guild_id=? AND owner_id=?",
            (guild_id, owner_id),
        ):
            if r["symbol"] in out:
                out[r["symbol"]] = float(r["units"])
        return out

    def _save_holdings(self, guild_id: int, owner_id: int, holdings: dict[str, float]) -> None:
        for sym in fund_mod.SYMBOLS:
            units = max(0.0, float(holdings.get(sym, 0.0)))
            self._conn.execute(
                "INSERT OR REPLACE INTO fund_holdings (guild_id, owner_id, symbol, units) VALUES (?, ?, ?, ?)",
                (guild_id, owner_id, sym, units),
            )

    def _load_fund(self, guild_id: int, owner_id: int) -> dict[str, Any] | None:
        return self._one(
            "SELECT f.*, c.name AS company_name FROM funds f "
            "JOIN companies c ON c.guild_id=f.guild_id AND c.user_id=f.owner_id "
            "WHERE f.guild_id=? AND f.owner_id=?",
            (guild_id, owner_id),
        )

    def _record_nav(self, guild_id: int, owner_id: int, ts: float, nav: float, aum: float) -> None:
        self._conn.execute(
            "INSERT INTO fund_nav_history (guild_id, owner_id, ts, nav, aum) VALUES (?, ?, ?, ?, ?)",
            (guild_id, owner_id, ts, nav, aum),
        )

    def _settle_fees_locked(self, f: dict[str, Any], prices: dict[str, float], now: float) -> dict[str, Any]:
        elapsed = now - float(f["fee_ts"] or f["created"])
        if elapsed < fund_mod.FEE_SETTLE_MIN_SEC:
            return f
        gid, oid = int(f["guild_id"]), int(f["owner_id"])
        holdings = self._holdings(gid, oid)
        aum = fund_mod.aum_of(float(f["cash"]), holdings, prices)
        total_units = float(f["total_units"])
        minted, new_hwm, _fee_val = fund_mod.fee_mint_units(
            aum,
            total_units,
            float(f["hwm"]),
            float(f["mgmt_fee"]),
            float(f["perf_fee"]),
            elapsed / 86400.0,
        )
        new_total = total_units + minted
        self._conn.execute(
            "UPDATE funds SET total_units=?, hwm=?, fee_ts=? WHERE guild_id=? AND owner_id=?",
            (new_total, new_hwm, now, gid, oid),
        )
        if minted > 1e-9:
            pos = self._one(
                "SELECT units, cost_basis FROM fund_positions WHERE guild_id=? AND owner_id=? AND investor_id=?",
                (gid, oid, oid),
            )
            if pos is None:
                self._conn.execute(
                    "INSERT INTO fund_positions (guild_id, owner_id, investor_id, units, cost_basis) "
                    "VALUES (?, ?, ?, ?, 0)",
                    (gid, oid, oid, minted),
                )
            else:
                self._conn.execute(
                    "UPDATE fund_positions SET units=units+? WHERE guild_id=? AND owner_id=? AND investor_id=?",
                    (minted, gid, oid, oid),
                )
        f["total_units"] = new_total
        f["hwm"] = new_hwm
        f["fee_ts"] = now
        return f

    def init_fund_in_tx(self, guild_id: int, owner_id: int, initial_cash: int, now: float) -> None:
        """トランザクション内でファンドを初期化する（設立・事業変更から呼ぶ）。初期資金は全額ファンド現金から開始する。"""
        net_aum = float(initial_cash)
        units = net_aum / fund_mod.INITIAL_NAV
        locked = units * fund_mod.OWNER_LOCK_RATIO
        empty_holdings = dict.fromkeys(fund_mod.SYMBOLS, 0.0)
        cash_only_weights = {**dict.fromkeys(fund_mod.SYMBOLS, 0.0), "cash": 1.0}
        self._conn.execute(
            "INSERT OR REPLACE INTO funds "
            "(guild_id, owner_id, cash, total_units, hwm, mgmt_fee, perf_fee, owner_locked_units, "
            " target_weights, comment, last_rebalance, fee_ts, created) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?, ?)",
            (
                guild_id,
                owner_id,
                net_aum,
                units,
                fund_mod.INITIAL_NAV,
                fund_mod.MGMT_FEE_DEFAULT,
                fund_mod.PERF_FEE_DEFAULT,
                locked,
                json.dumps(cash_only_weights, sort_keys=True),
                0.0,
                now,
                now,
            ),
        )
        self._save_holdings(guild_id, owner_id, empty_holdings)
        self._conn.execute(
            "INSERT OR REPLACE INTO fund_positions (guild_id, owner_id, investor_id, units, cost_basis) "
            "VALUES (?, ?, ?, ?, ?)",
            (guild_id, owner_id, owner_id, units, float(initial_cash)),
        )
        self._record_nav(guild_id, owner_id, now, fund_mod.INITIAL_NAV, net_aum)

    def has_external_investors_in_tx(self, guild_id: int, owner_id: int) -> bool:
        row = self._one(
            "SELECT 1 FROM fund_positions WHERE guild_id=? AND owner_id=? AND investor_id!=? AND units > 1e-6 LIMIT 1",
            (guild_id, owner_id, owner_id),
        )
        return row is not None

    def close_fund_in_tx(self, guild_id: int, owner_id: int) -> int:
        """外部投資家がいない前提でファンドを清算し、社長へ戻る現金評価額を返す。"""
        f = self._one("SELECT cash FROM funds WHERE guild_id=? AND owner_id=?", (guild_id, owner_id))
        if f is None:
            return 0
        prices = self._prices()
        holdings = self._holdings(guild_id, owner_id)
        aum = fund_mod.aum_of(float(f["cash"]), holdings, prices)
        stock_val = max(0.0, aum - float(f["cash"]))
        cost = int(stock_val * fund_mod.TRADE_SPREAD)
        if cost > 0:
            self._house.house_receive_for(guild_id, cost)
        self._conn.execute("DELETE FROM funds WHERE guild_id=? AND owner_id=?", (guild_id, owner_id))
        return max(0, int(aum) - cost)

    def dissolve_on_bankrupt_in_tx(self, guild_id: int, owner_id: int) -> int:
        """社長の自己破産時: 外部投資家へ持ち分を返金し、社長の持ち分だけを差し押さえ額として返す。"""
        f = self._one(
            "SELECT f.cash, f.total_units, c.name AS company_name FROM funds f "
            "JOIN companies c ON c.guild_id=f.guild_id AND c.user_id=f.owner_id "
            "WHERE f.guild_id=? AND f.owner_id=?",
            (guild_id, owner_id),
        )
        if f is None:
            return 0
        prices = self._prices()
        holdings = self._holdings(guild_id, owner_id)
        aum = fund_mod.aum_of(float(f["cash"]), holdings, prices)
        total_units = float(f["total_units"])
        owner_share = 0
        if total_units > 1e-9:
            nav = aum / total_units
            for pos in self._all(
                "SELECT investor_id, units FROM fund_positions WHERE guild_id=? AND owner_id=? AND units > 1e-6",
                (guild_id, owner_id),
            ):
                payout = int(float(pos["units"]) * nav)
                if payout <= 0:
                    continue
                if int(pos["investor_id"]) == owner_id:
                    owner_share += payout
                else:
                    self._account.apply(
                        guild_id,
                        int(pos["investor_id"]),
                        payout,
                        f"ファンド解散返金:{f['company_name']}",
                        kind="fund_sell",
                    )
        self._conn.execute("DELETE FROM funds WHERE guild_id=? AND owner_id=?", (guild_id, owner_id))
        return owner_share

    def _build_summary(self, f: dict[str, Any], prices: dict[str, float], now: float) -> FundSummary:
        gid, oid = int(f["guild_id"]), int(f["owner_id"])
        holdings = self._holdings(gid, oid)
        cash = float(f["cash"])
        aum = fund_mod.aum_of(cash, holdings, prices)
        total_units = float(f["total_units"])
        nav = fund_mod.nav_per_unit(aum, total_units)
        weights = fund_mod.actual_weights(cash, holdings, prices)
        target_weights = fund_mod.load_weights(str(f["target_weights"]))
        inv_cnt = int(
            self._scalar(
                "SELECT COUNT(*) FROM fund_positions WHERE guild_id=? AND owner_id=? AND units > 1e-6",
                (gid, oid),
            )
            or 0
        )
        ref = self._one(
            "SELECT nav FROM fund_nav_history WHERE guild_id=? AND owner_id=? AND ts <= ? ORDER BY ts DESC LIMIT 1",
            (gid, oid, now - 86400),
        )
        if ref is None:
            ref = self._one(
                "SELECT nav FROM fund_nav_history WHERE guild_id=? AND owner_id=? ORDER BY ts ASC LIMIT 1",
                (gid, oid),
            )
        base_nav = float(ref["nav"]) if ref is not None and float(ref["nav"]) > 0 else fund_mod.INITIAL_NAV
        chg_24h = (nav - base_nav) / base_nav * 100.0
        return {
            "owner_id": oid,
            "name": str(f["company_name"]),
            "nav": nav,
            "change_24h_pct": chg_24h,
            "aum": int(aum),
            "total_units": total_units,
            "investors": inv_cnt,
            "mgmt_fee": float(f["mgmt_fee"]),
            "perf_fee": float(f["perf_fee"]),
            "weights": weights,
            "target_weights": target_weights,
            "comment": str(f["comment"] or ""),
            "last_rebalance": float(f["last_rebalance"] or 0.0),
            "created": float(f["created"]),
        }

    def list_funds_for(self, guild_id: int, now: float) -> list[FundSummary]:
        with self._db.tx():
            prices = self._prices()
            rows = self._all(
                "SELECT f.*, c.name AS company_name FROM funds f "
                "JOIN companies c ON c.guild_id=f.guild_id AND c.user_id=f.owner_id "
                "WHERE f.guild_id=?",
                (guild_id,),
            )
            out: list[FundSummary] = []
            for r in rows:
                f = self._settle_fees_locked(dict(r), prices, now)
                out.append(self._build_summary(f, prices, now))
            out.sort(key=lambda s: (-s["aum"], -s["change_24h_pct"], s["owner_id"]))
            return out

    def detail_for(
        self, guild_id: int, owner_id: int, viewer_id: int, period_key: str, now: float
    ) -> FundDetail | None:
        with self._db.tx():
            f = self._load_fund(guild_id, owner_id)
            if f is None:
                return None
            prices = self._prices()
            f = self._settle_fees_locked(dict(f), prices, now)
            summary = self._build_summary(f, prices, now)
            _, secs = fund_mod.PERIODS.get(period_key, fund_mod.PERIODS["24h"])
            if secs > 0:
                hist_rows = self._all(
                    "SELECT ts, nav FROM fund_nav_history WHERE guild_id=? AND owner_id=? AND ts >= ? ORDER BY ts ASC",
                    (guild_id, owner_id, now - secs),
                )
            else:
                hist_rows = self._all(
                    "SELECT ts, nav FROM fund_nav_history WHERE guild_id=? AND owner_id=? ORDER BY ts ASC",
                    (guild_id, owner_id),
                )
            history = [(float(r["ts"]), float(r["nav"])) for r in hist_rows]
            if not history or (now - history[-1][0]) >= 30:
                history.append((now, summary["nav"]))
            first_nav = history[0][1] if history and history[0][1] > 0 else fund_mod.INITIAL_NAV
            period_chg = (summary["nav"] - first_nav) / first_nav * 100.0
            pos = self._one(
                "SELECT units, cost_basis FROM fund_positions WHERE guild_id=? AND owner_id=? AND investor_id=?",
                (guild_id, owner_id, viewer_id),
            )
            v_units = float(pos["units"]) if pos is not None else 0.0
            v_cost = float(pos["cost_basis"]) if pos is not None else 0.0
            v_val = int(v_units * summary["nav"])
            v_avg = (v_cost / v_units) if v_units > 1e-6 else 0.0
            v_pnl = v_val - int(v_cost) if v_units > 1e-6 else 0
            sip = self._one(
                "SELECT amount FROM fund_sip_plans WHERE guild_id=? AND owner_id=? AND investor_id=?",
                (guild_id, owner_id, viewer_id),
            )
            v_sip = int(sip["amount"]) if sip is not None else 0
            return {
                "summary": summary,
                "history": history,
                "period_change_pct": period_chg,
                "viewer_units": v_units,
                "viewer_avg_cost": v_avg,
                "viewer_value": v_val,
                "viewer_pnl": v_pnl,
                "viewer_sip_amount": v_sip,
                "owner_locked_units": float(f["owner_locked_units"]),
                "cash": float(f["cash"]),
                "holdings": self._holdings(guild_id, owner_id),
            }
