"""ファンドの購入・解約・リバランス・報酬設定・個別銘柄売買・コメント更新。"""

import json
from typing import Any

from domain import fund as fund_mod
from domain import teiai
from domain.errors import Failure, Outcome, fail
from domain.ports.contracts import FundSummary, FundTradeResult

from .base import FundRepo as Base


class FundRepo(Base):
    def _mint_buy_locked(
        self,
        guild_id: int,
        f: dict[str, Any],
        investor_id: int,
        amount: int,
        prices: dict[str, float],
        now: float,
        note: str,
    ) -> tuple[float, float] | None:
        """トランザクション内で報酬精算→現金引落→ファンド口数発行を行う。NAV<=0 なら None。"""
        owner_id = int(f["owner_id"])
        settled = self._settle_fees_locked(dict(f), prices, now)
        holdings = self._holdings(guild_id, owner_id)
        aum = fund_mod.aum_of(float(settled["cash"]), holdings, prices)
        nav = fund_mod.nav_per_unit(aum, float(settled["total_units"]))
        if nav <= 0:
            return None
        new_units = float(amount) / nav
        self._account.apply(guild_id, investor_id, -amount, note, kind="fund_buy")
        self._conn.execute(
            "UPDATE funds SET cash=?, total_units=total_units+? WHERE guild_id=? AND owner_id=?",
            (float(settled["cash"]) + float(amount), new_units, guild_id, owner_id),
        )
        self._conn.execute(
            "INSERT INTO fund_positions (guild_id, owner_id, investor_id, units, cost_basis) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(guild_id, owner_id, investor_id) DO UPDATE SET "
            "units=units+excluded.units, cost_basis=cost_basis+excluded.cost_basis",
            (guild_id, owner_id, investor_id, new_units, float(amount)),
        )
        return new_units, nav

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
            minted = self._mint_buy_locked(
                guild_id,
                dict(f),
                investor_id,
                amount,
                self._prices(),
                now,
                f"ファンド購入:{f['company_name']}",
            )
            if minted is None:
                return False, fail("fund_nav_zero")
            new_units, nav = minted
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
