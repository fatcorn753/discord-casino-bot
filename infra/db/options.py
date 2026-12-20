"""オプション（爆騰コール・暴落プット・ペア・ワラント）とオプション売りの、購入・満期の決済・満期前の売却。

表の定義は infra/db/schema/tables.py の options。値付けと数字は domain/options.py。
相手は帝愛銀行（infra/db/bank.py）。クエリ定義は infra/db/sql/options.sql にある。
"""

import math
from collections.abc import Callable, Mapping
from typing import Any

from domain import event_book as eb
from domain import market as market_mod
from domain import options as opt
from domain.errors import Failure, Outcome, fail
from domain.options import name_of as name_of
from domain.ports.bridges import (
    GainsTaxCollector,
    IBankCashFlow,
    IDebtOps,
    IOptionHoldings,
    NoOpDebtOps,
    noop_gains_tax_collector,
)
from domain.ports.contracts import HoldingBook, OptionBuyResult, OptionRow, OptionSettleRow, OptionWriteResult
from domain.ports.repos import IOptionRepo
from infra.db.account import AccountCore
from infra.db.base import EcoDb, ScopedRepo
from infra.db.earnings import EarningsRepo
from infra.db.event_book import EventBookRepo
from infra.db.market import MarketDataRepo
from infra.db.market_events import MarketEventRepo
from infra.db.sql_loader import sql


def _bisect_event_units(amount: int, hi_units: int, rate_of: Callable[[int], float]) -> int:
    """予算 amount に収まる最大口数を二分探索で求める（イベント擬似板の単調価格曲線用）。"""
    lo, hi = 0, hi_units
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if math.ceil(round(mid * rate_of(mid), 6)) <= amount:
            lo = mid
        else:
            hi = mid - 1
    return lo


class OptionRepo(ScopedRepo, IOptionRepo, IOptionHoldings):
    """オプションの売買と決済。"""

    def __init__(
        self,
        db: EcoDb,
        account: AccountCore,
        market: MarketDataRepo,
        market_events: MarketEventRepo,
        earnings: EarningsRepo,
        bank: IBankCashFlow,
        debt: IDebtOps | None = None,
        guild_id: int = 0,
        strict: bool = False,
        *,
        tax: GainsTaxCollector | None = None,
        event_book: EventBookRepo | None = None,
    ) -> None:
        super().__init__(db, guild_id, strict)
        self._account = account
        self._market = market
        self._market_events = market_events
        self._earnings = earnings
        self._bank = bank
        self._debt: IDebtOps = debt or NoOpDebtOps()
        self._tax: GainsTaxCollector = tax or noop_gains_tax_collector
        self._event_book = event_book

    def _single_event_quote_locked(
        self,
        kind: str,
        action: str,
        symbol: str,
        spot: float,
        strike: float,
        units: int,
        seconds: float,
        now: float,
        events: list[Any],
        rf: float,
    ) -> tuple[float, eb.EventSignalSpec, eb.QuoteResult] | None:
        """単銘柄オプションのイベント擬似板見積もり（#441）。イベント外なら None。"""
        if self._event_book is None:
            return None
        spec = self._event_book.active_spec_locked(symbol, now)
        if spec is None:
            return None
        tot_var = opt.total_variance(symbol, seconds, now, events)
        forward = spot * opt.forward_factor(symbol, seconds, rf)
        q_eq = eb.equivalent_option_notional(kind, action, spot, forward, strike, units, tot_var)
        hit = self._event_book.quote_locked(symbol, spot, q_eq, now)
        if hit is None:
            return None
        spec, qr = hit
        fn = opt.ask_per_unit_event if action in ("buy", "buyback") else opt.bid_per_unit_event
        per_unit = fn(
            kind,
            symbol,
            spot,
            strike,
            seconds,
            now,
            events,
            risk_free_per_day=rf,
            p_hint_up=qr.posterior_up_avg,
            truth=spec.truth,
            real_prob=spec.real_prob,
            mean_tanh=spec.mean_tanh,
            jump_var=spec.jump_var,
            inventory_mult=qr.inventory_mult_avg,
        )
        return per_unit, spec, qr

    def _pair_event_quote_locked(
        self,
        action: str,
        a: str,
        b: str,
        rel_a: float,
        rel_b: float,
        notional: int,
        seconds: float,
        now: float,
        events: list[Any],
        rf: float,
    ) -> tuple[float, list[tuple[eb.EventSignalSpec, eb.QuoteResult]]] | None:
        """ペア・ワラントのイベント擬似板見積もり（#441）。A・B ともにイベント外なら None。"""
        if self._event_book is None:
            return None
        spec_a = self._event_book.active_spec_locked(a, now)
        spec_b = self._event_book.active_spec_locked(b, now)
        if spec_a is None and spec_b is None:
            return None
        pair_var = opt.pair_variance(a, b, seconds, now, events)
        fa = rel_a * opt.forward_factor(a, seconds, rf)
        fb = rel_b * opt.forward_factor(b, seconds, rf)
        q_a, q_b = eb.equivalent_pair_notional(action, notional, fa, fb, pair_var)
        updates: list[tuple[eb.EventSignalSpec, eb.QuoteResult]] = []
        mult_a, mult_b = 1.0, 1.0
        prices = self._market.latest_prices()
        if spec_a is not None:
            hit_a = self._event_book.quote_locked(a, prices.get(a, 1.0), q_a, now)
            if hit_a is not None:
                mult_a = hit_a[1].avg_multiplier
                updates.append(hit_a)
        if spec_b is not None:
            hit_b = self._event_book.quote_locked(b, prices.get(b, 1.0), q_b, now)
            if hit_b is not None:
                mult_b = hit_b[1].avg_multiplier
                updates.append(hit_b)
        if action == "buy":
            rate = opt.pair_ask_rate(a, b, seconds, now, events, risk_free_per_day=rf, mult_a=mult_a, mult_b=mult_b)
        else:
            rate = opt.pair_bid_rate(
                a, b, rel_a, rel_b, seconds, now, events, risk_free_per_day=rf, mult_a=mult_a, mult_b=mult_b
            )
        return rate, updates

    def _option_events(self, now: float) -> list[Any]:
        """オプションの値付けに入れる出来事: ボラティリティ予告 + 満期までにある決算の発表（OPTION_HOURS の間）+ 各銘柄の情報漏洩度 π（#155）。"""
        pins = [{"symbol": k, "pin": v} for k, v in self._market_events.pin_map(now).items()]
        return (
            self._market_events.market_events(now) + self._earnings.earnings_jumps(now, opt.OPTION_HOURS * 3600) + pins
        )

    def _price_at(self, symbol: str, ts: float) -> float | None:
        """ts 以前の、最後の価格（満期の価格）。その前の記録がなければ、いまの価格。"""
        v = self._scalar(sql("options", "price_at"), (symbol, ts))
        if v is not None:
            return v
        return self._market.latest_prices().get(symbol)

    def _quote_buy_pair_locked(
        self,
        symbol: str,
        symbol2: str,
        spot: float,
        amount: int,
        seconds: float,
        now: float,
        events: list[Any],
        rf: float,
    ) -> tuple[Failure | None, float, int, int, list[tuple[eb.EventSignalSpec, eb.QuoteResult]]]:
        """ペア・ワラント購入の口数・費用・板更新リストを計算する。"""
        strike = spot
        hit0 = self._pair_event_quote_locked("buy", symbol, symbol2, 1.0, 1.0, 0, seconds, now, events, rf)
        if hit0 is None:
            per_unit = opt.pair_ask_rate(symbol, symbol2, seconds, now, events, risk_free_per_day=rf)
            ok_u, quoted = opt.units_for_budget(amount, per_unit)
            if not ok_u:
                assert isinstance(quoted, Failure)
                return quoted, strike, 0, 0, []
            assert isinstance(quoted, int)
            return None, strike, quoted, math.ceil(round(quoted * per_unit, 6)), []
        ok_hi, hi_units = opt.units_for_budget(amount, hit0[0])
        if not ok_hi:
            assert isinstance(hi_units, Failure)
            return hi_units, strike, 0, 0, []
        assert isinstance(hi_units, int)

        def rate_of(u: int) -> float:
            mh = self._pair_event_quote_locked("buy", symbol, symbol2, 1.0, 1.0, u, seconds, now, events, rf)
            assert mh is not None
            return mh[0]

        units = _bisect_event_units(amount, hi_units, rate_of)
        if units < 1:
            return None, strike, 0, 0, []
        final_hit = self._pair_event_quote_locked("buy", symbol, symbol2, 1.0, 1.0, units, seconds, now, events, rf)
        assert final_hit is not None
        return None, strike, units, math.ceil(round(units * final_hit[0], 6)), final_hit[1]

    def _quote_buy_single_locked(
        self,
        kind: str,
        symbol: str,
        spot: float,
        amount: int,
        seconds: float,
        now: float,
        events: list[Any],
        rf: float,
        strike_pct: float | None,
    ) -> tuple[Failure | None, float, int, int, list[tuple[eb.EventSignalSpec, eb.QuoteResult]]]:
        """単銘柄オプション購入の口数・費用・板更新リストを計算する。"""
        strike = opt.strike_for(kind, spot, opt.default_strike_pct(symbol) if strike_pct is None else strike_pct)
        if strike <= 0:
            return fail("option_target_pct_range", max_pct=opt.MAX_TARGET_PCT), strike, 0, 0, []
        if not opt.is_reachable_strike(kind, strike):
            return (
                fail("option_strike_unreachable", min_price=market_mod.MIN_PRICE, max_price=market_mod.MAX_PRICE),
                strike,
                0,
                0,
                [],
            )
        hit0 = self._single_event_quote_locked(kind, "buy", symbol, spot, strike, 0, seconds, now, events, rf)
        if hit0 is None:
            per_unit = opt.ask_per_unit(kind, symbol, spot, strike, seconds, now, events, risk_free_per_day=rf)
            ok_u, quoted = opt.units_for_budget(amount, per_unit)
            if not ok_u:
                assert isinstance(quoted, Failure)
                return quoted, strike, 0, 0, []
            assert isinstance(quoted, int)
            return None, strike, quoted, math.ceil(round(quoted * per_unit, 6)), []
        ok_hi, hi_units = opt.units_for_budget(amount, hit0[0])
        if not ok_hi:
            assert isinstance(hi_units, Failure)
            return hi_units, strike, 0, 0, []
        assert isinstance(hi_units, int)

        def rate_of(u: int) -> float:
            mh = self._single_event_quote_locked(kind, "buy", symbol, spot, strike, u, seconds, now, events, rf)
            assert mh is not None
            return mh[0]

        units = _bisect_event_units(amount, hi_units, rate_of)
        if units < 1:
            return None, strike, 0, 0, []
        final_hit = self._single_event_quote_locked(kind, "buy", symbol, spot, strike, units, seconds, now, events, rf)
        assert final_hit is not None
        return None, strike, units, math.ceil(round(units * final_hit[0], 6)), [(final_hit[1], final_hit[2])]

    def option_buy_quote(
        self,
        kind: str,
        symbol: str,
        amount: int,
        now: float,
        symbol2: str | None = None,
        strike_pct: float | None = None,
    ) -> tuple[Failure | None, float, int, int]:
        """オプション買いの確認画面用見積もり（イベント擬似板込み・読み取り専用）。(Failure|None, strike, units, cost)。"""
        with self._lock:
            gid = self._g()
            prices = self._market.latest_prices()
            spot = prices.get(symbol)
            if spot is None:
                return fail("market_no_price"), 0.0, 0, 0
            seconds, events = opt.OPTION_HOURS * 3600, self._option_events(now)
            rf = self._bank.risk_free_per_day_for(gid, now)
            if kind == opt.PAIR:
                if symbol2 is None or symbol2 not in prices:
                    return fail("market_no_price"), spot, 0, 0
                err, strike, units, cost, _ = self._quote_buy_pair_locked(
                    symbol, symbol2, spot, amount, seconds, now, events, rf
                )
                return err, strike, units, cost
            err, strike, units, cost, _ = self._quote_buy_single_locked(
                kind, symbol, spot, amount, seconds, now, events, rf, strike_pct
            )
            return err, strike, units, cost

    def option_write_quote(
        self,
        kind: str,
        symbol: str,
        amount: int,
        now: float,
        strike_pct: float | None = None,
    ) -> tuple[Failure | None, float, int, int, int, str | None]:
        """オプション売りの確認画面用見積もり（イベント擬似板込み・読み取り専用）。(Failure|None, strike, units, margin, premium, elevation)。"""
        with self._lock:
            gid = self._g()
            spot = self._market.latest_prices().get(symbol)
            if spot is None:
                return fail("market_no_price"), 0.0, 0, 0, 0, None
            strike = opt.strike_for(kind, spot, opt.default_strike_pct(symbol) if strike_pct is None else strike_pct)
            if strike <= 0:
                return fail("option_target_pct_range", max_pct=opt.MAX_TARGET_PCT), strike, 0, 0, 0, None
            if not opt.is_reachable_strike(kind, strike):
                return (
                    fail("option_strike_unreachable", min_price=market_mod.MIN_PRICE, max_price=market_mod.MAX_PRICE),
                    strike,
                    0,
                    0,
                    0,
                    None,
                )
            seconds, events = opt.OPTION_HOURS * 3600, self._option_events(now)
            rf = self._bank.risk_free_per_day_for(gid, now)
            per_margin = opt.margin_per_unit(kind, symbol, spot, strike, seconds, now, events)
            ok_units, quoted = opt.units_for_budget(amount, per_margin)
            if not ok_units:
                assert isinstance(quoted, Failure)
                return quoted, strike, 0, 0, 0, None
            assert isinstance(quoted, int)
            ev_write = self._single_event_quote_locked(
                kind, "write", symbol, spot, strike, quoted, seconds, now, events, rf
            )
            bid = (
                ev_write[0]
                if ev_write is not None
                else opt.bid_per_unit(kind, symbol, spot, strike, seconds, now, events, risk_free_per_day=rf)
            )
            elevation = opt.margin_elevation_kind(kind, symbol, spot, strike, seconds, now, events)
            return (
                None,
                strike,
                quoted,
                math.ceil(round(quoted * per_margin, 6)),
                max(0, int(bid * quoted)),
                elevation,
            )

    def option_buy(
        self,
        user_id: int,
        kind: str,
        symbol: str,
        amount: int,
        now: float,
        symbol2: str | None = None,
        strike_pct: float | None = None,
    ) -> Outcome[OptionBuyResult]:
        """amount（掛け金）の範囲で、買えるだけ買う。ペア・ワラントは、symbol が symbol2 より上がると当たり。"""
        if kind not in opt.KINDS or symbol not in market_mod.BY_KEY:
            return False, fail("invalid_spec")
        if kind == opt.PAIR and (symbol2 is None or symbol2 not in market_mod.BY_KEY or symbol2 == symbol):
            return False, fail("option_pair_same_symbol")
        if strike_pct is not None and not opt.is_valid_strike_pct(strike_pct):
            return False, fail("option_target_pct_range", max_pct=opt.MAX_TARGET_PCT)
        with self._db.tx():
            gid = self._g()
            self._account.ensure(gid, user_id)
            if amount < opt.MIN_PREMIUM:
                return False, fail("option_min_premium", min_premium=opt.MIN_PREMIUM)
            debt = self._account.debt(gid, user_id)
            if debt > 0:
                return False, fail("debt_blocks", debt=debt, verb="買えません")
            if kind == opt.PAIR:
                assert symbol2 is not None
                if reason := self._market.pin_reason(symbol, "buy_pair_long"):
                    return False, reason
                if reason := self._market.pin_reason(symbol2, "buy_pair_short"):
                    return False, reason
            else:
                pin_action = "buy_call" if kind == opt.CALL else "buy_put"
                if reason := self._market.pin_reason(symbol, pin_action):
                    return False, reason
            prices = self._market.latest_prices()
            spot = prices.get(symbol)
            spot2 = prices.get(symbol2) if kind == opt.PAIR and symbol2 is not None else None
            if spot is None or (kind == opt.PAIR and spot2 is None):
                return False, fail("market_no_price")
            seconds, events = opt.OPTION_HOURS * 3600, self._option_events(now)
            rf = self._bank.risk_free_per_day_for(gid, now)
            if kind == opt.PAIR:
                assert symbol2 is not None
                err, strike, units, cost, book_updates = self._quote_buy_pair_locked(
                    symbol, symbol2, spot, amount, seconds, now, events, rf
                )
            else:
                err, strike, units, cost, book_updates = self._quote_buy_single_locked(
                    kind, symbol, spot, amount, seconds, now, events, rf, strike_pct
                )
            if err is not None:
                return False, err
            if units < 1:
                return False, fail("option_buy_too_small")
            bal = self._account.raw_balance(gid, user_id)
            if bal < cost:
                return False, fail("option_insufficient_balance", cost=cost, balance=bal)
            if self._event_book is not None:
                for spec, qr in book_updates:
                    self._event_book.save_state_locked(spec, qr.next_state)
            label = opt.KINDS[kind][0]
            self._account.apply(gid, user_id, -cost, f"{label}購入:{market_mod.BY_KEY[symbol].name}", kind="option_buy")
            self._bank.bank_income_for(gid, cost, now)
            expiry = now + seconds
            cur = self._conn.execute(
                sql("options", "insert_option_long"),
                (gid, user_id, kind, symbol, strike, units, cost, expiry, spot, now),
            )
            option_id = cur.lastrowid
            assert option_id is not None
            if kind == opt.PAIR and symbol2 is not None and spot2 is not None:
                self._conn.execute(
                    sql("options", "insert_option_pair"),
                    (option_id, symbol2, spot2),
                )
            return True, {
                "id": option_id,
                "units": units,
                "cost": cost,
                "strike": strike,
                "expiry": expiry,
                "spot": spot,
                "spot2": spot2,
            }

    def option_write(
        self,
        user_id: int,
        kind: str,
        symbol: str,
        amount: int,
        now: float,
        strike_pct: float | None = None,
    ) -> Outcome[OptionWriteResult]:
        """帝愛に売って、プレミアムを先にもらう（オプション売り）。amount は預ける証拠金の上限。(成功か, 理由か {...}) を返す。"""
        if kind not in opt.SHORT_NAMES or symbol not in market_mod.BY_KEY:
            return False, fail("invalid_spec")
        if strike_pct is not None and not opt.is_valid_strike_pct(strike_pct):
            return False, fail("option_target_pct_range", max_pct=opt.MAX_TARGET_PCT)
        with self._db.tx():
            gid = self._g()
            self._account.ensure(gid, user_id)
            if amount < opt.MIN_PREMIUM:
                return False, fail("option_min_margin", min_premium=opt.MIN_PREMIUM)
            debt = self._account.debt(gid, user_id)
            if debt > 0:
                return False, fail("debt_blocks", debt=debt, verb="売れません")
            pin_action = "write_call" if kind == opt.CALL else "write_put"
            if reason := self._market.pin_reason(symbol, pin_action):
                return False, reason
            spot = self._market.latest_prices().get(symbol)
            if spot is None:
                return False, fail("market_no_price")
            strike = opt.strike_for(kind, spot, opt.default_strike_pct(symbol) if strike_pct is None else strike_pct)
            if strike <= 0:
                return False, fail("option_target_pct_range", max_pct=opt.MAX_TARGET_PCT)
            if not opt.is_reachable_strike(kind, strike):
                return False, fail(
                    "option_strike_unreachable",
                    min_price=market_mod.MIN_PRICE,
                    max_price=market_mod.MAX_PRICE,
                )
            seconds, events = opt.OPTION_HOURS * 3600, self._option_events(now)
            rf = self._bank.risk_free_per_day_for(gid, now)
            per_margin = opt.margin_per_unit(kind, symbol, spot, strike, seconds, now, events)
            ok_units, quoted = opt.units_for_budget(amount, per_margin)
            if not ok_units:
                assert isinstance(quoted, Failure)
                return False, quoted
            assert isinstance(quoted, int)
            units = quoted
            if units < 1:
                return False, fail("option_write_too_small")
            margin = math.ceil(round(units * per_margin, 6))
            ev_write = self._single_event_quote_locked(
                kind, "write", symbol, spot, strike, units, seconds, now, events, rf
            )
            if ev_write is not None:
                bid = ev_write[0]
            else:
                bid = opt.bid_per_unit(kind, symbol, spot, strike, seconds, now, events, risk_free_per_day=rf)
            premium = max(0, int(bid * units))
            bal = self._account.raw_balance(gid, user_id)
            if bal < margin:
                return False, fail("margin_insufficient_collateral", need=margin, balance=bal)
            available = int(self._bank.bank_sync_for(gid, now)["cash"] - self._bank.bank_locks_for(gid, now))
            if premium > available:
                return False, fail("option_bank_no_cash")
            if ev_write is not None and self._event_book is not None:
                self._event_book.save_state_locked(ev_write[1], ev_write[2].next_state)
            self._account.apply(
                gid,
                user_id,
                -margin,
                f"{opt.SHORT_NAMES[kind]}の証拠金:{market_mod.BY_KEY[symbol].name}",
                kind="option_margin",
            )
            paid = self._bank.bank_pay_for(gid, premium, now)
            if paid:
                self._account.apply(
                    gid,
                    user_id,
                    paid,
                    f"{opt.SHORT_NAMES[kind]}のプレミアム:{market_mod.BY_KEY[symbol].name}",
                    kind="option_premium",
                )
            expiry = now + seconds
            cur = self._conn.execute(
                sql("options", "insert_option_short"),
                (gid, user_id, kind, symbol, strike, units, paid, expiry, spot, now),
            )
            option_id = cur.lastrowid
            assert option_id is not None
            self._conn.execute(
                sql("options", "insert_short_margin"),
                (option_id, margin),
            )
            return True, {
                "id": option_id,
                "units": units,
                "premium": paid,
                "margin": margin,
                "strike": strike,
                "expiry": expiry,
                "spot": spot,
            }

    def _option_close_cost_with_updates(
        self, row: OptionRow, now: float, prices: Mapping[str, float]
    ) -> tuple[int, list[tuple[eb.EventSignalSpec, eb.QuoteResult]]]:
        """オプション売りの買い戻し費用と、確定時に適用すべきイベント板更新一覧を返す。"""
        spot = prices.get(row["symbol"])
        if spot is None:
            return 0, []
        if row["expiry"] <= now:
            return opt.intrinsic(row["kind"], row["units"], spot, row["strike"]), []
        rf = self._bank.risk_free_per_day_for(int(row["guild_id"]), now)
        events = self._option_events(now)
        seconds = row["expiry"] - now
        ev_hit = self._single_event_quote_locked(
            row["kind"], "buyback", row["symbol"], spot, row["strike"], row["units"], seconds, now, events, rf
        )
        if ev_hit is not None:
            return math.ceil(round(ev_hit[0] * row["units"], 6)), [(ev_hit[1], ev_hit[2])]
        ask = opt.ask_per_unit(
            row["kind"],
            row["symbol"],
            spot,
            row["strike"],
            seconds,
            now,
            events,
            risk_free_per_day=rf,
        )
        return math.ceil(round(ask * row["units"], 6)), []

    def option_close_cost(self, row: OptionRow, now: float, prices: Mapping[str, float]) -> int:
        """オプション売りを、いま買い戻すのにかかる額（買値。満期を過ぎていれば、満期の配当そのもの）。"""
        return self._option_close_cost_with_updates(row, now, prices)[0]

    def _option_long_value_with_updates(
        self, row: OptionRow, now: float, prices: Mapping[str, float]
    ) -> tuple[int, list[tuple[eb.EventSignalSpec, eb.QuoteResult]]]:
        """買いオプションの途中売却額と、確定時に適用すべきイベント板更新一覧を返す。"""
        spot = prices.get(row["symbol"])
        if spot is None:
            return 0, []
        updates: list[tuple[eb.EventSignalSpec, eb.QuoteResult]] = []
        if row["kind"] == opt.PAIR:
            symbol2 = row["symbol2"]
            row_spot2 = row["spot2"]
            if symbol2 is None or row_spot2 is None:
                return 0, []
            spot2 = prices.get(symbol2)
            if spot2 is None:
                return 0, []
            if row["expiry"] <= now:
                value = opt.pair_intrinsic(row["units"], row["spot"], row_spot2, spot, spot2)
            else:
                rf = self._bank.risk_free_per_day_for(int(row["guild_id"]), now)
                events = self._option_events(now)
                seconds = row["expiry"] - now
                pair_hit = self._pair_event_quote_locked(
                    "sell",
                    row["symbol"],
                    symbol2,
                    spot / row["spot"],
                    spot2 / row_spot2,
                    row["units"],
                    seconds,
                    now,
                    events,
                    rf,
                )
                if pair_hit is not None:
                    rate, updates = pair_hit
                else:
                    rate = opt.pair_bid_rate(
                        row["symbol"],
                        symbol2,
                        spot / row["spot"],
                        spot2 / row_spot2,
                        seconds,
                        now,
                        events,
                        risk_free_per_day=rf,
                    )
                value = int(rate * row["units"])
        elif row["expiry"] <= now:
            value = opt.intrinsic(row["kind"], row["units"], spot, row["strike"])
        else:
            rf = self._bank.risk_free_per_day_for(int(row["guild_id"]), now)
            events = self._option_events(now)
            seconds = row["expiry"] - now
            ev_hit = self._single_event_quote_locked(
                row["kind"], "sell", row["symbol"], spot, row["strike"], row["units"], seconds, now, events, rf
            )
            if ev_hit is not None:
                bid = ev_hit[0]
                updates = [(ev_hit[1], ev_hit[2])]
            else:
                bid = opt.bid_per_unit(
                    row["kind"],
                    row["symbol"],
                    spot,
                    row["strike"],
                    seconds,
                    now,
                    events,
                    risk_free_per_day=rf,
                )
            value = int(bid * row["units"])
        return min(value, row["premium"] * opt.PAYOUT_CAP_MULT), updates

    def option_value(self, row: OptionRow, now: float, prices: Mapping[str, float]) -> int:
        """いま手放したときの価値。買いは売値の手取り（満期を過ぎていれば、満期の価格での配当）。オプション売りは、証拠金 − 買い戻しの費用（マイナスもある）。"""
        if row["side"] == "short":
            return row["margin"] - self.option_close_cost(row, now, prices)
        return self._option_long_value_with_updates(row, now, prices)[0]

    def option_values(self) -> dict[int, int]:
        """{ユーザーID: 持っているオプションの評価額の合計}（このサーバー。ランキングの総資産に含める。オプション売りの分は、マイナスになりうる）。"""
        with self._lock:
            out: dict[int, int] = {}
            self.collect_values(self._g(), out)
            return out

    def collect_values(self, guild_id: int, totals: dict[int, int]) -> None:
        with self._lock:
            now, prices = self._now(), self._market.latest_prices()
            for r in self._all(sql("options", "list_active_options"), (guild_id,)):
                totals[r["user_id"]] = totals.get(r["user_id"], 0) + self.option_value(r, now, prices)

    def option_list(self, user_id: int, recent: int = 5) -> HoldingBook:
        """有効なもの（満期が近い順）と、最近決着したもの（新しい順）。"""
        with self._lock:
            rows = self._all(sql("options", "list_options"), (self._g(), user_id))
        active = sorted((r for r in rows if r["status"] == "active"), key=lambda r: r["expiry"])
        done = [r for r in reversed(rows) if r["status"] != "active"][:recent]
        return {"active": active, "done": done}

    def active_option_ids_for(self, guild_id: int, user_id: int) -> list[int]:
        """持っている（status='active' の）建玉の ID（古い順）。呼び出し側のトランザクションの中で使う。"""
        return [
            r["id"]
            for r in self._all(
                sql("options", "list_active_option_ids"),
                (guild_id, user_id),
            )
        ]

    def option_close_locked_for(
        self,
        guild_id: int,
        user_id: int,
        option_id: int,
        now: float,
        *,
        taxable: bool = False,
        fee_free: bool = False,
    ) -> Outcome[int]:
        """fee_free=True は資産の回収の強制決済用で、銀行（とサーモスタット）を通さずに公正な価格で決済する。"""
        row = self._one(
            sql("options", "get_active_option"),
            (option_id, guild_id, user_id),
        )
        if row is None:
            return False, fail("option_not_found")
        prices = self._market.latest_prices()
        opt_taxable = taxable and market_mod.is_taxable_category("options")
        if row["side"] == "short":
            cost, updates = self._option_close_cost_with_updates(row, now, prices)
            if not fee_free and self._event_book is not None:
                for spec, qr in updates:
                    self._event_book.save_state_locked(spec, qr.next_state)
            back = row["margin"] - cost
            if not fee_free:
                self._bank.bank_income_for(guild_id, cost, now)  # 買い戻しの費用は、銀行に入る
            # 先に決済済みにする（超えた分の支払いで差し押さえが走っても、同じ建玉を、もう一度買い戻そうとしない）
            self._conn.execute(sql("options", "mark_sold"), (max(0, back), option_id))
            short_pnl = row["premium"] + back - row["margin"]
            if back > 0:
                self._account.apply(
                    guild_id,
                    user_id,
                    back,
                    f"{name_of(row)}の買い戻し（証拠金の戻り）",
                    kind="option_buyback",
                    pnl=("option_pnl", short_pnl, opt_taxable, "option", option_id),
                )
            else:
                if back < 0:  # 買い戻しの費用が証拠金を超えた分は、強制執行と借金で払う
                    self._debt.owe_for(guild_id, user_id, -back, f"{name_of(row)}の買い戻し")
                self._account.record_pnl(
                    guild_id,
                    user_id,
                    "option_pnl",
                    short_pnl,
                    taxable=opt_taxable,
                    ref_type="option",
                    ref_id=option_id,
                )
            return True, back
        value, updates = self._option_long_value_with_updates(row, now, prices)
        if not fee_free and self._event_book is not None:
            for spec, qr in updates:
                self._event_book.save_state_locked(spec, qr.next_state)
        if fee_free:
            paid = max(0, value)
        else:
            paid = self._bank.bank_pay_for(guild_id, value, now) if value > 0 else 0
        long_pnl = paid - row["premium"]
        if paid:
            self._account.apply(
                guild_id,
                user_id,
                paid,
                f"{name_of(row)}売却:{market_mod.BY_KEY[row['symbol']].name}",
                kind="option_sell",
                pnl=("option_pnl", long_pnl, opt_taxable, "option", option_id),
            )
        else:
            self._account.record_pnl(
                guild_id,
                user_id,
                "option_pnl",
                long_pnl,
                taxable=opt_taxable,
                ref_type="option",
                ref_id=option_id,
            )
        self._conn.execute(sql("options", "mark_sold"), (paid, option_id))
        return True, paid

    def option_sell(self, user_id: int, option_id: int, now: float) -> Outcome[int]:
        """満期の前に手放す。買いは売値で売り、オプション売りは買値で買い戻す。(成功か, 理由か 受け取った額（オプション売りは、証拠金の戻り。マイナスは、借金にした額）) を返す。"""
        with self._db.tx():
            gid = self._g()
            self._account.ensure(gid, user_id)
            held = self._one(
                sql("options", "get_active_option_side"),
                (option_id, gid, user_id),
            )
            # 張り付き中の途中売却・買い戻しロック（#314: 買い手・売り手不在側を止める）
            if held and held["kind"] in (opt.CALL, opt.PUT):
                if held["side"] == "short":
                    pin_action = "cover_call" if held["kind"] == opt.CALL else "cover_put"
                else:
                    pin_action = "sell_call" if held["kind"] == opt.CALL else "sell_put"
                if reason := self._market.pin_reason(held["symbol"], pin_action):
                    return False, reason
            return self.option_close_locked_for(gid, user_id, option_id, now, taxable=True)

    def option_settle(self, now: float) -> list[OptionSettleRow]:
        """満期を過ぎたオプションを決済する（このサーバー全員分）。決済した行（status と paid つき）を返す。"""
        out: list[OptionSettleRow] = []
        with self._db.tx():
            gid = self._g()
            due: list[tuple[OptionRow, float, int]] = []
            rows: list[OptionRow] = self._all(sql("options", "list_due_options"), (gid, now))
            for r in rows:
                final = self._price_at(r["symbol"], r["expiry"])
                symbol2 = r["symbol2"] if r["kind"] == opt.PAIR else None
                final2 = self._price_at(symbol2, r["expiry"]) if symbol2 is not None else None
                if final is None or (r["kind"] == opt.PAIR and final2 is None):
                    continue  # 満期の価格が読めない建玉は、今回は決済しない
                match r["kind"]:
                    case opt.PAIR:
                        assert final2 is not None and r["spot2"] is not None
                        gross = opt.pair_intrinsic(r["units"], r["spot"], r["spot2"], final, final2)
                    case _:
                        gross = opt.intrinsic(r["kind"], r["units"], final, r["strike"])
                if r["side"] != "short":
                    gross = min(gross, r["premium"] * opt.PAYOUT_CAP_MULT)
                due.append((r, final, gross))
            # 同時刻の満期は、売り手からの入金と買い手への支払いを純額にして、サーモスタットに1回だけ通す
            # （1件ずつ通すと、建玉の id 順で burn・bailout が変わるため）。入金を先に済ませ、支払いは
            # bank_pay_batch_for でまとめて払う（信託の第一損失のあとで、超過損失の分だけ熱浴が肩代わりする。#33）
            inflow = sum(g for r, _, g in due if r["side"] == "short")
            longs = [(r, g) for r, _, g in due if r["side"] != "short"]
            paid_of: dict[int, int] = {}
            shortfalls: list[tuple[int, int, str]] = []
            for r, final, gross in sorted(due, key=lambda d: d[0]["side"] != "short"):  # 売り手（入金）が先
                if r["side"] != "short" and not paid_of:
                    pays = self._bank.bank_pay_batch_for(gid, [g for _, g in longs], now, offset=inflow)
                    paid_of = {lr["id"]: p for (lr, _), p in zip(longs, pays, strict=True)}
                self._account.ensure(gid, r["user_id"])
                status = "exercised" if gross > 0 else "expired"
                opt_taxable = market_mod.is_taxable_category("options")
                match r["side"]:
                    case "short":
                        paid = max(0, r["margin"] - gross)  # 証拠金の戻り
                        self._bank.bank_income_for(gid, gross, now, thermo=False)
                        short_pnl = r["premium"] - gross
                        if paid:
                            self._account.apply(
                                gid,
                                r["user_id"],
                                paid,
                                f"{name_of(r)}の満期（証拠金の戻り）",
                                kind="option_expiry",
                                pnl=("option_pnl", short_pnl, opt_taxable, "option", r["id"]),
                            )
                        else:
                            self._account.record_pnl(
                                gid,
                                r["user_id"],
                                "option_pnl",
                                short_pnl,
                                taxable=opt_taxable,
                                ref_type="option",
                                ref_id=r["id"],
                            )
                        if gross > r["margin"]:  # 損失が証拠金を超えた分は、全建玉の確定後に強制執行と借金で払う
                            shortfalls.append((r["user_id"], gross - r["margin"], f"{name_of(r)}の損失"))
                    case _:
                        paid = paid_of[r["id"]]
                        long_pnl = paid - r["premium"]
                        if paid:
                            self._account.apply(
                                gid,
                                r["user_id"],
                                paid,
                                f"{name_of(r)}の配当:{market_mod.BY_KEY[r['symbol']].name}",
                                income=max(0, paid - r["premium"]),
                                kind="option_payout",
                                pnl=("option_pnl", long_pnl, opt_taxable, "option", r["id"]),
                            )
                        else:
                            self._account.record_pnl(
                                gid,
                                r["user_id"],
                                "option_pnl",
                                long_pnl,
                                taxable=opt_taxable,
                                ref_type="option",
                                ref_id=r["id"],
                            )
                self._conn.execute(sql("options", "settle_option"), (status, paid, final, r["id"]))
                out.append({**r, "status": status, "paid": paid, "final": final, "gross": gross})
            if not longs and inflow:
                self._bank.bank_thermo_batch_for(gid, inflow, now)
            # 同一バッチの満期建玉をすべて確定させてから強制執行する（処理中の建玉が差し押さえで二重決済されるのを防ぐ）
            for uid, shortage, reason in shortfalls:
                self._debt.owe_for(gid, uid, shortage, reason)
        return sorted(out, key=lambda o: o["id"])

    def apply_corporate_action(self, symbol: str, kind: str, ratio: int, current_price: float) -> None:
        """株式分割・株式併合を有効なオプション（options / option_pairs）へ反映する（#311）。"""
        price_mult = (1.0 / ratio) if kind == "split" else float(ratio)
        with self._db.tx():
            if kind == "split":
                self._conn.execute(
                    "UPDATE options SET spot = ROUND(spot * ?, 2), strike = ROUND(strike * ?, 2), "
                    "units = units * ? WHERE status = 'active' AND symbol = ? AND kind != 'pair'",
                    (price_mult, price_mult, ratio, symbol),
                )
            else:
                rows = self._all(
                    "SELECT o.id, o.guild_id, o.user_id, o.kind, o.side, o.units, o.strike, "
                    "COALESCE(sm.margin, 0) AS margin FROM options AS o "
                    "LEFT JOIN option_short_margins AS sm ON o.id = sm.option_id "
                    "WHERE o.status = 'active' AND o.symbol = ? AND o.kind != 'pair'",
                    (symbol,),
                )
                for r in rows:
                    self._merge_option_row(r, symbol, ratio, price_mult, current_price)
            # ペア・ワラントは想定元本 units 不変、該当銘柄側の spot / spot2 のみスケール
            self._conn.execute(
                "UPDATE options SET spot = ROUND(spot * ?, 2) WHERE status = 'active' AND kind = 'pair' AND symbol = ?",
                (price_mult, symbol),
            )
            self._conn.execute(
                "UPDATE option_pairs SET spot2 = ROUND(spot2 * ?, 2) "
                "WHERE symbol2 = ? AND option_id IN (SELECT id FROM options WHERE status = 'active' AND kind = 'pair')",
                (price_mult, symbol),
            )

    def _merge_option_row(self, r: dict, symbol: str, ratio: int, price_mult: float, current_price: float) -> None:
        """1行分の株式併合反映。端数はイントリンシック価値で現金精算し、端数だけの建玉は消却する（#467）。

        従来は units < ratio の建玉を units = 1 のまま残していたため、strike だけが ratio 倍になり
        想定元本が実質 ratio 倍に膨張していた。買い建玉の端数は保有者へ現金精算し、売り建玉の端数は
        イントリンシック価値での買い戻しとして証拠金から精算する（不足は借金）。建玉の更新・消却を
        先に済ませてから精算する（先に owe_for すると、強制執行がこの建玉を二重に決済してしまう）。
        """
        units = int(r["units"])
        new_units, rem = divmod(units, ratio)
        strike = float(r["strike"])
        guild_id, user_id = int(r["guild_id"]), int(r["user_id"])
        cash = 0
        back = 0
        if rem > 0:
            intrinsic = max(0.0, current_price - strike) if r["kind"] == "call" else max(0.0, strike - current_price)
            cash = round(intrinsic * rem / market_mod.UNIT)
        part_margin = 0
        if r["side"] == "short":
            margin = int(r["margin"])
            part_margin = round(margin * rem / units) if rem > 0 else 0
            back = part_margin - cash
        if new_units == 0:
            # 端数のみの建玉は、精算して消却する（units = 1 のまま残すと想定元本が膨張する・#467）
            paid = max(0, back) if r["side"] == "short" else cash
            status = "exercised" if cash > 0 else "expired"
            self._conn.execute(sql("options", "settle_option"), (status, paid, current_price, r["id"]))
            if r["side"] == "short" and rem > 0:
                # 建玉ごと消却するので、証拠金の行も落とす（margin > 0 制約があるため 0 には更新できない）
                self._conn.execute("DELETE FROM option_short_margins WHERE option_id = ?", (r["id"],))
        else:
            self._conn.execute(
                "UPDATE options SET spot = ROUND(spot * ?, 2), strike = ROUND(strike * ?, 2), units = ? WHERE id = ?",
                (price_mult, price_mult, new_units, r["id"]),
            )
            if r["side"] == "short" and rem > 0:
                self._conn.execute(
                    "UPDATE option_short_margins SET margin = ? WHERE option_id = ?",
                    (max(1, int(r["margin"]) - part_margin), r["id"]),
                )
        if r["side"] == "short":
            if back > 0:
                self._account.apply(
                    guild_id, user_id, back, f"株式併合オプション端数精算:{symbol}", kind="option_buyback"
                )
            elif back < 0:
                self._debt.owe_for(guild_id, user_id, -back, f"株式併合オプション端数精算:{symbol}")
        elif cash > 0:
            self._account.apply(
                guild_id,
                user_id,
                cash,
                f"株式併合オプション端数精算:{symbol}",
                kind="option_payout",
            )
