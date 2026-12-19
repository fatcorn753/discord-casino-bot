"""投資信託（ファンド運用会社）の永続化リポジトリ。

テーブル: `funds`・`fund_holdings`・`fund_positions`・`fund_nav_history`（infra/db/schema/ddl/fund.py）。
"""

import json
from typing import Any

from domain import company as company_mod
from domain import fund as fund_mod
from domain import market as market_mod
from domain import teiai
from domain.errors import Failure, Outcome, fail
from domain.ports.bridges import AddAssetPart, AssetCollector, IHouseAccount, IStatusReader
from domain.ports.contracts import FundDetail, FundSummary, FundTradeResult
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
        for sym in fund_mod.SYMBOLS:
            row = self._one(
                "SELECT price FROM market_prices WHERE symbol=? ORDER BY rowid DESC LIMIT 1",
                (sym,),
            )
            if row is not None and float(row["price"]) > 0:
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

    def buy_for(
        self, guild_id: int, owner_id: int, investor_id: int, amount: int, now: float
    ) -> Outcome[FundTradeResult]:
        if amount < fund_mod.MIN_BUY:
            return False, fail("fund_min_buy", min=fund_mod.MIN_BUY)
        with self._db.tx():
            f = self._load_fund(guild_id, owner_id)
            if f is None:
                return False, fail("fund_not_found")
            self._account.ensure(guild_id, investor_id)
            if self._status_reader.status_for(guild_id, investor_id, now) != teiai.KATAGI:
                return False, fail("fund_katagi_only")
            bal = self._account.raw_balance(guild_id, investor_id)
            if bal < amount:
                return False, fail("insufficient_balance", balance=bal)
            prices = self._prices()
            f = self._settle_fees_locked(dict(f), prices, now)
            holdings = self._holdings(guild_id, owner_id)
            aum = fund_mod.aum_of(float(f["cash"]), holdings, prices)
            nav = fund_mod.nav_per_unit(aum, float(f["total_units"]))
            if nav <= 0:
                return False, fail("fund_nav_zero")
            new_units = float(amount) / nav
            self._account.apply(guild_id, investor_id, -amount, f"ファンド購入:{f['company_name']}", kind="fund_buy")
            new_cash = float(f["cash"]) + float(amount)
            self._conn.execute(
                "UPDATE funds SET cash=?, total_units=total_units+? WHERE guild_id=? AND owner_id=?",
                (new_cash, new_units, guild_id, owner_id),
            )
            pos = self._one(
                "SELECT units, cost_basis FROM fund_positions WHERE guild_id=? AND owner_id=? AND investor_id=?",
                (guild_id, owner_id, investor_id),
            )
            if pos is None:
                self._conn.execute(
                    "INSERT INTO fund_positions (guild_id, owner_id, investor_id, units, cost_basis) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (guild_id, owner_id, investor_id, new_units, float(amount)),
                )
            else:
                self._conn.execute(
                    "UPDATE fund_positions SET units=units+?, cost_basis=cost_basis+? "
                    "WHERE guild_id=? AND owner_id=? AND investor_id=?",
                    (new_units, float(amount), guild_id, owner_id, investor_id),
                )
            return True, {
                "owner_id": owner_id,
                "name": str(f["company_name"]),
                "amount": amount,
                "units": new_units,
                "nav": nav,
                "spread_cost": 0,
            }

    def sell_for(
        self, guild_id: int, owner_id: int, investor_id: int, ratio: float, now: float
    ) -> Outcome[FundTradeResult]:
        if ratio <= 0 or ratio > 1.0:
            return False, fail("fund_bad_ratio")
        with self._db.tx():
            f = self._load_fund(guild_id, owner_id)
            if f is None:
                return False, fail("fund_not_found")
            prices = self._prices()
            f = self._settle_fees_locked(dict(f), prices, now)
            pos = self._one(
                "SELECT units, cost_basis FROM fund_positions WHERE guild_id=? AND owner_id=? AND investor_id=?",
                (guild_id, owner_id, investor_id),
            )
            if pos is None or float(pos["units"]) <= 1e-6:
                return False, fail("fund_no_position")
            owned = float(pos["units"])
            locked = float(f["owner_locked_units"]) if investor_id == owner_id else 0.0
            sellable = max(0.0, owned - locked)
            if sellable <= 1e-6:
                return False, fail("fund_owner_locked", locked=f"{locked:.2f}")
            sell_units = sellable if ratio >= 0.9999 else min(sellable, owned * ratio)
            if sell_units <= 1e-6:
                return False, fail("fund_no_position")
            holdings = self._holdings(guild_id, owner_id)
            cash = float(f["cash"])
            aum = fund_mod.aum_of(cash, holdings, prices)
            total_units = float(f["total_units"])
            nav = fund_mod.nav_per_unit(aum, total_units)
            # 真の NAV なので原理的には gross <= aum だが、浮動小数点誤差で実資産を超えて
            # 払い戻さないよう aum でクランプする（ペリカの無からの生成を防止）
            gross = min(sell_units * nav, aum)
            if cash >= gross:
                new_cash = cash - gross
                spread_cost = 0.0
            else:
                need_from_stocks = gross - cash
                stock_total = max(1e-9, aum - cash)
                sell_frac = min(1.0, need_from_stocks / stock_total)
                spread_cost = need_from_stocks * fund_mod.TRADE_SPREAD
                new_cash = 0.0
                for sym in fund_mod.SYMBOLS:
                    holdings[sym] = max(0.0, holdings.get(sym, 0.0) * (1.0 - sell_frac))
                self._save_holdings(guild_id, owner_id, holdings)
            payout = max(0, int(gross - spread_cost))
            self._conn.execute(
                "UPDATE funds SET cash=?, total_units=MAX(0.0, total_units-?) WHERE guild_id=? AND owner_id=?",
                (new_cash, sell_units, guild_id, owner_id),
            )
            rem_units = max(0.0, owned - sell_units)
            if rem_units <= 1e-6:
                self._conn.execute(
                    "DELETE FROM fund_positions WHERE guild_id=? AND owner_id=? AND investor_id=?",
                    (guild_id, owner_id, investor_id),
                )
            else:
                rem_cost = float(pos["cost_basis"]) * (rem_units / owned)
                self._conn.execute(
                    "UPDATE fund_positions SET units=?, cost_basis=? WHERE guild_id=? AND owner_id=? AND investor_id=?",
                    (rem_units, rem_cost, guild_id, owner_id, investor_id),
                )
            if spread_cost >= 1:
                self._house.house_receive_for(guild_id, int(spread_cost))
            if payout > 0:
                self._account.apply(
                    guild_id, investor_id, payout, f"ファンド解約:{f['company_name']}", kind="fund_sell"
                )
            return True, {
                "owner_id": owner_id,
                "name": str(f["company_name"]),
                "amount": payout,
                "units": sell_units,
                "nav": nav,
                "spread_cost": int(spread_cost),
            }

    def rebalance_for(
        self, guild_id: int, owner_id: int, raw_percents: dict[str, int], comment: str, now: float
    ) -> Outcome[FundSummary]:
        ok_w, res_w = fund_mod.parse_weight_percents(raw_percents)
        if not ok_w:
            assert isinstance(res_w, Failure)
            return False, res_w
        assert isinstance(res_w, dict)
        ok_c, res_c = fund_mod.check_comment(comment)
        if not ok_c:
            assert isinstance(res_c, Failure)
            return False, res_c
        assert isinstance(res_c, str)
        with self._db.tx():
            f = self._load_fund(guild_id, owner_id)
            if f is None:
                return False, fail("fund_not_found")
            last = float(f["last_rebalance"] or 0.0)
            wait = int(last + fund_mod.REBALANCE_COOLDOWN_SEC - now)
            if last > 0 and wait > 0:
                return False, fail("fund_rebalance_cooldown", mins=max(1, (wait + 59) // 60))
            prices = self._prices()
            f = self._settle_fees_locked(dict(f), prices, now)
            holdings = self._holdings(guild_id, owner_id)
            new_cash, new_holdings, spread_cost = fund_mod.rebalance_plan(float(f["cash"]), holdings, prices, res_w)
            if spread_cost >= 1:
                self._house.house_receive_for(guild_id, int(spread_cost))
            self._save_holdings(guild_id, owner_id, new_holdings)
            new_comment = res_c if res_c else str(f["comment"] or "")
            self._conn.execute(
                "UPDATE funds SET cash=?, target_weights=?, comment=?, last_rebalance=? "
                "WHERE guild_id=? AND owner_id=?",
                (new_cash, json.dumps(res_w, sort_keys=True), new_comment, now, guild_id, owner_id),
            )
            f["cash"] = new_cash
            f["target_weights"] = json.dumps(res_w, sort_keys=True)
            f["comment"] = new_comment
            f["last_rebalance"] = now
            summary = self._build_summary(f, prices, now)
            self._record_nav(guild_id, owner_id, now, summary["nav"], float(summary["aum"]))
            return True, summary

    def update_fees_for(
        self, guild_id: int, owner_id: int, mgmt_fee_pct: float, perf_fee_pct: float, now: float
    ) -> Outcome[FundSummary]:
        ok, res = fund_mod.check_fees(mgmt_fee_pct, perf_fee_pct)
        if not ok:
            assert isinstance(res, Failure)
            return False, res
        assert isinstance(res, tuple)
        mgmt, perf = res
        with self._db.tx():
            f = self._load_fund(guild_id, owner_id)
            if f is None:
                return False, fail("fund_not_found")
            prices = self._prices()
            f = self._settle_fees_locked(dict(f), prices, now)
            self._conn.execute(
                "UPDATE funds SET mgmt_fee=?, perf_fee=? WHERE guild_id=? AND owner_id=?",
                (mgmt, perf, guild_id, owner_id),
            )
            f["mgmt_fee"] = mgmt
            f["perf_fee"] = perf
            return True, self._build_summary(f, prices, now)

    def trade_asset_for(
        self, guild_id: int, owner_id: int, symbol: str, side: str, amount: int, now: float
    ) -> Outcome[FundSummary]:
        """社長用: ファンド内の現金で個別銘柄を具体的な金額（ペリカ）で売買する。"""
        if symbol not in fund_mod.SYMBOLS:
            return False, fail("fund_bad_symbol")
        if amount < 0 or (side == "buy" and amount < fund_mod.MIN_BUY):
            return False, fail("fund_min_buy", min=fund_mod.MIN_BUY)
        with self._db.tx():
            f = self._load_fund(guild_id, owner_id)
            if f is None:
                return False, fail("fund_not_found")
            prices = self._prices()
            f = self._settle_fees_locked(dict(f), prices, now)
            holdings = self._holdings(guild_id, owner_id)
            cash = float(f["cash"])
            price = float(prices.get(symbol, 0.0))
            if price <= 0:
                return False, fail("fund_bad_symbol")
            if side == "buy":
                if cash + 1e-6 < amount:
                    return False, fail("fund_cash_short", cash=int(cash), need=amount)
                spread_cost = float(amount) * fund_mod.TRADE_SPREAD
                net_buy = max(0.0, float(amount) - spread_cost)
                holdings[symbol] = holdings.get(symbol, 0.0) + net_buy / price
                cash = max(0.0, cash - float(amount))
            else:
                held_units = holdings.get(symbol, 0.0)
                held_val = held_units * price
                if held_val < 1.0:
                    return False, fail("fund_holding_short", name=fund_mod.ASSET_LABELS[symbol], held=0)
                sell_val = held_val if (amount == 0 or amount >= held_val) else float(amount)
                spread_cost = sell_val * fund_mod.TRADE_SPREAD
                sell_units = min(held_units, sell_val / price)
                holdings[symbol] = max(0.0, held_units - sell_units)
                cash += max(0.0, sell_val - spread_cost)
            if spread_cost >= 1:
                self._house.house_receive_for(guild_id, int(spread_cost))
            self._save_holdings(guild_id, owner_id, holdings)
            w = fund_mod.actual_weights(cash, holdings, prices)
            self._conn.execute(
                "UPDATE funds SET cash=?, target_weights=? WHERE guild_id=? AND owner_id=?",
                (cash, json.dumps(w, sort_keys=True), guild_id, owner_id),
            )
            f["cash"] = cash
            f["target_weights"] = json.dumps(w, sort_keys=True)
            summary = self._build_summary(f, prices, now)
            self._record_nav(guild_id, owner_id, now, summary["nav"], float(summary["aum"]))
            return True, summary

    def set_comment_for(self, guild_id: int, owner_id: int, comment: str, now: float) -> Outcome[FundSummary]:
        ok, res = fund_mod.check_comment(comment)
        if not ok:
            assert isinstance(res, Failure)
            return False, res
        assert isinstance(res, str)
        with self._db.tx():
            f = self._load_fund(guild_id, owner_id)
            if f is None:
                return False, fail("fund_not_found")
            prices = self._prices()
            f = self._settle_fees_locked(dict(f), prices, now)
            self._conn.execute(
                "UPDATE funds SET comment=? WHERE guild_id=? AND owner_id=?",
                (res, guild_id, owner_id),
            )
            f["comment"] = res
            return True, self._build_summary(f, prices, now)

    def set_sip_for(self, guild_id: int, owner_id: int, investor_id: int, amount: int, now: float) -> Outcome[int]:
        """毎日自動積立（NISA枠・スプレッド無料）を設定または解除（amount=0）する。"""
        if amount < 0 or (0 < amount < fund_mod.SIP_MIN) or amount > fund_mod.SIP_MAX:
            return False, fail("fund_sip_range", min=fund_mod.SIP_MIN, max=fund_mod.SIP_MAX)
        with self._db.tx():
            if amount == 0:
                self._conn.execute(
                    "DELETE FROM fund_sip_plans WHERE guild_id=? AND owner_id=? AND investor_id=?",
                    (guild_id, owner_id, investor_id),
                )
                return True, 0
            if self._load_fund(guild_id, owner_id) is None:
                return False, fail("fund_not_found")
            self._account.ensure(guild_id, investor_id)
            self._conn.execute(
                "INSERT INTO fund_sip_plans (guild_id, owner_id, investor_id, amount, last_day, created) "
                "VALUES (?, ?, ?, ?, '', ?) "
                "ON CONFLICT(guild_id, owner_id, investor_id) DO UPDATE SET amount=excluded.amount",
                (guild_id, owner_id, investor_id, amount, now),
            )
            return True, amount

    def _run_sip_in_tx(
        self, guild_id: int, plan: dict[str, Any], prices: dict[str, float], today: str, now: float
    ) -> None:
        oid, uid, amount = int(plan["owner_id"]), int(plan["investor_id"]), int(plan["amount"])
        self._conn.execute(
            "UPDATE fund_sip_plans SET last_day=? WHERE guild_id=? AND owner_id=? AND investor_id=?",
            (today, guild_id, oid, uid),
        )
        if self._status_reader.status_for(guild_id, uid, now) != teiai.KATAGI:
            return
        if self._account.raw_balance(guild_id, uid) < amount:
            return
        f = self._load_fund(guild_id, oid)
        if f is None:
            return
        f = self._settle_fees_locked(dict(f), prices, now)
        holdings = self._holdings(guild_id, oid)
        aum = fund_mod.aum_of(float(f["cash"]), holdings, prices)
        nav = fund_mod.nav_per_unit(aum, float(f["total_units"]))
        if nav <= 0:
            # NAV が 0 のファンドには積立できない（課金せず安全にスキップ）
            return
        new_units = float(amount) / nav
        self._account.apply(guild_id, uid, -amount, f"ファンド購入:積立NISA({f['company_name']})", kind="fund_buy")
        self._conn.execute(
            "UPDATE funds SET cash=?, total_units=total_units+? WHERE guild_id=? AND owner_id=?",
            (float(f["cash"]) + float(amount), new_units, guild_id, oid),
        )
        self._conn.execute(
            "INSERT INTO fund_positions (guild_id, owner_id, investor_id, units, cost_basis) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(guild_id, owner_id, investor_id) DO UPDATE SET "
            "units=units+excluded.units, cost_basis=cost_basis+excluded.cost_basis",
            (guild_id, oid, uid, new_units, float(amount)),
        )

    def tick_guild(self, guild_id: int, now: float) -> int:
        """定期見回り: 毎日積立（NISA枠）実行・報酬精算・10分ごとのNAV履歴記録・古い履歴の整理。"""
        recorded = 0
        today = company_mod.day_of(now, self._tz_hours)
        with self._db.tx():
            prices = self._prices()
            for plan in self._all(
                "SELECT owner_id, investor_id, amount FROM fund_sip_plans WHERE guild_id=? AND last_day < ?",
                (guild_id, today),
            ):
                self._run_sip_in_tx(guild_id, dict(plan), prices, today, now)
            rows = self._all(
                "SELECT f.*, c.name AS company_name FROM funds f "
                "JOIN companies c ON c.guild_id=f.guild_id AND c.user_id=f.owner_id "
                "WHERE f.guild_id=?",
                (guild_id,),
            )
            for r in rows:
                f = self._settle_fees_locked(dict(r), prices, now)
                oid = int(f["owner_id"])
                last_ts = self._scalar(
                    "SELECT MAX(ts) FROM fund_nav_history WHERE guild_id=? AND owner_id=?",
                    (guild_id, oid),
                )
                if last_ts is None or (now - float(last_ts)) >= fund_mod.NAV_SNAPSHOT_INTERVAL_SEC:
                    holdings = self._holdings(guild_id, oid)
                    aum = fund_mod.aum_of(float(f["cash"]), holdings, prices)
                    nav = fund_mod.nav_per_unit(aum, float(f["total_units"]))
                    self._record_nav(guild_id, oid, now, nav, aum)
                    recorded += 1
            self._conn.execute(
                "DELETE FROM fund_nav_history WHERE guild_id=? AND ts < ?",
                (guild_id, now - fund_mod.NAV_HISTORY_RETENTION_SEC),
            )
        return recorded

    def collect_fund_assets(self, guild_id: int, add: AddAssetPart) -> None:
        """各投資家（社長含む）の保有ファンド時価評価を B/S の流動資産（stocks）へ加算する。"""
        prices = self._prices()
        for f in self._all("SELECT owner_id, cash, total_units FROM funds WHERE guild_id=?", (guild_id,)):
            oid = int(f["owner_id"])
            total_units = float(f["total_units"])
            if total_units <= 1e-9:
                continue
            holdings = self._holdings(guild_id, oid)
            aum = fund_mod.aum_of(float(f["cash"]), holdings, prices)
            nav = fund_mod.nav_per_unit(aum, total_units)
            for pos in self._all(
                "SELECT investor_id, units FROM fund_positions WHERE guild_id=? AND owner_id=? AND units > 1e-6",
                (guild_id, oid),
            ):
                val = int(float(pos["units"]) * nav)
                if val > 0:
                    add(int(pos["investor_id"]), "crypto", val)


def fund_asset_collector(fund: FundRepo) -> AssetCollector:
    """保有中の投資信託を B/S（流動資産 stocks）へ計上する AssetCollector。"""

    def collect(guild_id: int, add: AddAssetPart, now: float) -> None:
        fund.collect_fund_assets(guild_id, add)

    return collect
