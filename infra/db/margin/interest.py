"""信用取引の金利・逆日歩・一括ロスカット・株式分割/併合（コーポレートアクション）。"""

import logging
from collections.abc import Mapping
from typing import Any

from domain import market as market_mod
from domain import rates
from domain import rumor as rumor_mod
from infra.db.base import validate_guild_id
from infra.db.sql_loader import sql

from .trading import MarginRepo as Base

_log = logging.getLogger(__name__)


class MarginRepo(Base):
    def _guild_rate_context(
        self,
        guild_id: int,
        now: float,
        pins: Mapping[str, int],
    ) -> tuple[float, float, dict[str, float]]:
        r_t = self._bank.risk_free_per_day_for(guild_id, now)
        surplus = self._bank.excess_reserve_for(guild_id, now)
        r_eff = rates.effective_short_rate(r_t, surplus)
        borrow_fees = {
            sym.key: market_mod.short_borrow_fee_per_day(sym.key, r_t, r_eff, pin=pins.get(sym.key, 0))
            for sym in market_mod.SYMBOLS
        }
        return r_t, r_eff, borrow_fees

    def _interest_for_position(
        self,
        raw_gid: int,
        row: dict[str, Any],
        now: float,
        prices: Mapping[str, float],
        r_t: float,
        r_long: float,
        borrow_fees: Mapping[str, float],
        leak_add: Mapping[str, float] | None = None,
    ) -> tuple[int, tuple[int, str, int] | None, tuple[int, int, str, str, int] | None]:
        """1建玉分の信用金利・空売りリベート・未払い繰越をDBへ反映する。"""
        side = str(row["side"])
        symbol = str(row["symbol"])
        user_id = int(row["user_id"])
        key = (raw_gid, user_id, symbol, side)
        interest_at = float(row["interest_at"])
        if interest_at <= 0.0:
            self._conn.execute(
                sql("margin/queries", "reset_interest_at"),
                (now, *key),
            )
            return 0, None, None
        dt_days = max(0.0, now - interest_at) / 86400.0
        margin = int(row["margin"])
        entry_value = float(row["entry_value"])
        if side == "long":
            net_fee_day = market_mod.margin_interest_base("long", entry_value, margin) * (
                r_long + (leak_add or {}).get(symbol, 0.0)
            )
        else:
            notional = (int(row["units"]) * prices[symbol] / market_mod.UNIT) if symbol in prices else entry_value
            net_fee_day = market_mod.short_net_fee_per_day(r_t, borrow_fees[symbol], margin, notional)
        accrued = float(row["accrued"]) + net_fee_day * dt_days
        unpaid = float(row["unpaid_fee"])
        charge = 0
        rebate_payout: tuple[int, str, int] | None = None
        if accrued >= market_mod.INTEREST_MIN_CHARGE:
            due = int(accrued)
            accrued -= due
            charge = min(due, margin)
            unpaid += due - charge
        elif accrued <= -market_mod.INTEREST_MIN_CHARGE:
            rebate = int(-accrued)
            accrued += rebate
            offset_unpaid = min(float(rebate), unpaid)
            unpaid -= offset_unpaid
            rebate_cash = int(rebate - offset_unpaid)
            if rebate_cash > 0:
                rebate_payout = (user_id, symbol, rebate_cash)
        self._conn.execute(
            sql("margin/queries", "apply_interest"),
            (charge, accrued, unpaid, now, *key),
        )
        charge_event: tuple[int, int, str, str, int] | None = None
        if charge > 0:
            name = market_mod.BY_KEY[symbol].name
            ledger_id = self._account.ledger(
                raw_gid,
                user_id,
                0,
                self._account.raw_balance(raw_gid, user_id),
                f"帝愛の信用金利（{self.SIDE_NAME[side]} {name}）担保から-{charge:,}",
                kind="margin_interest_memo",
            )
            self._account.record_pnl(
                raw_gid,
                user_id,
                "margin_interest",
                -charge,
                taxable=False,
                ref_type="margin",
                ledger_id=ledger_id,
            )
            charge_event = (raw_gid, user_id, symbol, side, charge)
        return charge, rebate_payout, charge_event

    def _settle_guild_interest(
        self,
        raw_gid: int,
        guild_rows: list[dict[str, Any]],
        now: float,
        prices: Mapping[str, float],
        pins: Mapping[str, int],
        leak_add: Mapping[str, float] | None = None,
    ) -> list[tuple[int, int, str, str, int]]:
        """1サーバー分の信用金利徴収とリベート支払を純額サーモスタットで精算する。

        leak_add は {銘柄: 情報漏洩度 π の逆選択分 π·λ·I（#155）}。信用買いの借入金利と空売りの品貸料に上乗せする（非負なので無裁定の並びは保たれる）。
        """
        r_t, r_eff, borrow_fees = self._guild_rate_context(raw_gid, now, pins)
        borrow_fees = {k: v + (leak_add or {}).get(k, 0.0) for k, v in borrow_fees.items()}
        r_long = market_mod.long_borrow_rate_per_day(r_eff)
        try:
            gid = validate_guild_id(raw_gid)
            valid_gid = True
        except ValueError:
            gid = raw_gid
            valid_gid = False
        events: list[tuple[int, int, str, str, int]] = []
        inflow_total = 0
        rebate_payouts: list[tuple[int, str, int]] = []
        for row in guild_rows:
            charge, rebate_payout, charge_event = self._interest_for_position(
                raw_gid, row, now, prices, r_t, r_long, borrow_fees, leak_add
            )
            if not valid_gid:
                continue
            inflow_total += charge
            if charge_event is not None:
                events.append(charge_event)
            if rebate_payout is not None:
                rebate_payouts.append(rebate_payout)
        if not valid_gid:
            return events
        if inflow_total > 0:
            self._bank.bank_income_for(gid, inflow_total, now, thermo=False)
        if rebate_payouts:
            paid_list = self._bank.bank_pay_batch_for(
                gid, [amt for _, _, amt in rebate_payouts], now, offset=float(inflow_total)
            )
            for (uid, sym, _req), paid in zip(rebate_payouts, paid_list, strict=True):
                if paid <= 0:
                    continue
                self._conn.execute(
                    sql("margin/queries", "add_short_rebate"),
                    (paid, gid, uid, sym),
                )
                name = market_mod.BY_KEY[sym].name
                ledger_id = self._account.ledger(
                    gid,
                    uid,
                    0,
                    self._account.raw_balance(gid, uid),
                    f"帝愛の空売りリベート（{name}）担保へ+{paid:,}",
                    kind="margin_rebate_memo",
                )
                self._account.record_pnl(
                    gid,
                    uid,
                    "margin_rebate",
                    paid,
                    taxable=False,
                    ref_type="margin",
                    ledger_id=ledger_id,
                )
                events.append((gid, uid, sym, "short", -paid))
        elif inflow_total > 0:
            self._bank.bank_thermo_batch_for(gid, float(inflow_total), now)
        return events

    def margin_interest(self, now: float) -> list[tuple[int, int, str, str, int]]:
        """全サーバーの建玉に信用金利（買い借入金利・空売り現金証拠金リベートと逆日歩）を反映する。

        未払い金利は切り捨て消滅させず `unpaid_fee` として保持し、有効証拠金から控除・決済時に取り立てる（#129）。
        同時刻の流入（金利・逆日歩）と支払（リベート）は純額で 1 回だけサーモスタットに通す（#156）。
        """
        done: list[tuple[int, int, str, str, int]] = []
        with self._db.tx():
            prices = self._market.latest_prices()
            pins = {sym.key: self._market.market_pin(sym.key) for sym in market_mod.SYMBOLS}
            leak_map = self._market_events.pin_map(now) if self._market_events is not None else {}
            leak_add = {k: rumor_mod.borrow_pin_rate_per_day(v) for k, v in leak_map.items()}
            rows = self._all(sql("margin/queries", "list_open_positions_all_guilds"))
            by_guild: dict[int, list[dict[str, Any]]] = {}
            for r in rows:
                by_guild.setdefault(int(r["guild_id"]), []).append(r)
            for raw_gid, guild_rows in by_guild.items():
                done.extend(self._settle_guild_interest(raw_gid, guild_rows, now, prices, pins, leak_add))
        return done

    def margin_losscut(self, prices: Mapping[str, float]) -> list[tuple[int, int, str, str, int]]:
        """全サーバーの口座を調べ、維持率が LOSSCUT_RATIO を下回る口座を、連鎖ロスカットする。"""
        done = []
        with self._db.tx():
            accounts = sorted(
                {(r["guild_id"], r["user_id"]) for r in self._all(sql("margin/queries", "list_all_position_accounts"))}
            )
            for guild_id, user_id in accounts:
                try:
                    gid = validate_guild_id(guild_id)
                except ValueError:
                    _log.warning("出どころ不明の建玉は、ロスカットできません: guild=%s user=%s", guild_id, user_id)
                    continue
                for symbol, side, loss in self._losscut_user_locked_for(gid, user_id, prices):
                    done.append((gid, user_id, symbol, side, loss))
        return done

    def apply_corporate_action(self, symbol: str, kind: str, ratio: int, current_price: float) -> None:
        """株式分割・株式併合を信用建玉（margin_positions）へ反映する（#311）。"""
        with self._db.tx():
            if kind == "split":
                self._conn.execute("UPDATE margin_positions SET units = units * ? WHERE symbol = ?", (ratio, symbol))
                return
            rows = self._all(
                "SELECT guild_id, user_id, side, units, entry_value, margin, unpaid_fee "
                "FROM margin_positions WHERE symbol = ?",
                (symbol,),
            )
            for r in rows:
                self._merge_margin_row(r, symbol, ratio, current_price)

    def _merge_margin_row(self, r: dict, symbol: str, ratio: int, current_price: float) -> None:
        """1建玉分の株式併合反映。端数は現在値で現金精算し、端数に帰属する未払い金利も精算する（#467）。

        従来は unpaid_fee を取得していなかったため、端数消滅（new_units == 0）で建玉が削除される際に
        未払い金利が帳消しになっていた。残る建玉には、端数を除いた割合の unpaid_fee だけを残す
        （端数分の金利を、残った建玉に押し付けない）。建玉の更新・削除を先に済ませてから精算する
        （先に owe_for すると、強制執行がこの建玉を併合後の価格で二重に決済してしまう）。
        """
        units = int(r["units"])
        entry_val = float(r["entry_value"])
        margin = int(r["margin"])
        unpaid_fee = float(r["unpaid_fee"])
        side = str(r["side"])
        guild_id, user_id = int(r["guild_id"]), int(r["user_id"])
        new_units, rem = divmod(units, ratio)
        rem_margin = int(margin * (rem / units)) if rem > 0 else 0
        payout = paid_fee = shortfall = rem_pnl = 0
        rem_fee_share = 0.0
        if rem > 0:
            rem_entry = entry_val * (rem / units)
            rem_val = current_price * rem / market_mod.UNIT
            pnl = (rem_val - rem_entry) if side == "long" else (rem_entry - rem_val)
            gross = round(rem_margin + pnl)
            rem_fee_share = unpaid_fee * (rem / units)
            unpaid_int = int(round(rem_fee_share))
            rem_pnl = round(pnl) - unpaid_int
            payout = max(0, gross - unpaid_int)
            paid_fee = min(unpaid_int, max(0, gross))
            shortfall = unpaid_int - paid_fee  # 担保・損益で払いきれない未払い金利
        if new_units == 0:
            self._conn.execute(
                "DELETE FROM margin_positions WHERE guild_id = ? AND user_id = ? AND symbol = ? AND side = ?",
                (r["guild_id"], r["user_id"], symbol, side),
            )
        else:
            self._conn.execute(
                "UPDATE margin_positions SET units = ?, entry_value = ?, margin = ?, unpaid_fee = ? "
                "WHERE guild_id = ? AND user_id = ? AND symbol = ? AND side = ?",
                (
                    new_units,
                    entry_val * (new_units / units),
                    max(0, margin - rem_margin),
                    max(0.0, unpaid_fee - rem_fee_share),
                    r["guild_id"],
                    r["user_id"],
                    symbol,
                    side,
                ),
            )
        if paid_fee > 0:
            self._bank.bank_income_for(guild_id, paid_fee, self._now())
        if payout > 0:
            self._account.apply(
                guild_id,
                user_id,
                payout,
                f"株式併合端数精算:{symbol}",
                kind="margin_close",
                pnl=("margin_close_pnl", rem_pnl, False, "margin", None) if rem_pnl else None,
            )
        elif rem_pnl:
            self._account.record_pnl(guild_id, user_id, "margin_close_pnl", rem_pnl, taxable=False, ref_type="margin")
        if shortfall > 0:
            self._debt.owe_for(guild_id, user_id, shortfall, f"株式併合端数精算:{symbol}", bank_claim=shortfall)
