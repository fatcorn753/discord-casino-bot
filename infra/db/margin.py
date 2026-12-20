"""信用取引（空売り・信用買い）・クロスマージン・金利・ロスカット。

クエリ定義は infra/db/sql/margin.sql にある。
"""

import logging
import math
from collections.abc import Mapping
from typing import Any

from domain import bonds as bonds_mod
from domain import market as market_mod
from domain import rates
from domain import rumor as rumor_mod
from domain.errors import Failure, fail
from domain.market import DEFAULT
from domain.ports.bridges import (
    GainsTaxCollector,
    IBankCashFlow,
    IDebtOps,
    INoticeSink,
    ISpotCollateralReader,
    NoOpDebtOps,
    NoOpNoticeSink,
    NoOpSpotCollateralReader,
)
from domain.ports.contracts import MarginPosition, MarginRateQuote, MarginStatus
from domain.ports.repos import IMarginRepo
from domain.types import CryptoResult
from infra.db.account import AccountCore
from infra.db.base import EcoDb, ScopedRepo, validate_guild_id
from infra.db.earnings import EarningsRepo
from infra.db.market import MarketDataRepo
from infra.db.market_events import MarketEventRepo
from infra.db.sql_loader import sql

_log = logging.getLogger(__name__)


class MarginRepo(ScopedRepo, IMarginRepo):
    """空売り・信用買い・維持率管理・信用金利・連鎖ロスカット。"""

    SHORT_LEVERAGES = market_mod.SHORT_LEVERAGES
    MARGIN_LEVERAGES = SHORT_LEVERAGES
    SIDE_NAME = market_mod.SIDE_NAME

    def __init__(
        self,
        db: EcoDb,
        account: AccountCore,
        market: MarketDataRepo,
        bank: IBankCashFlow,
        tax: GainsTaxCollector,
        notices: INoticeSink | None = None,
        crypto: ISpotCollateralReader | None = None,
        debt: IDebtOps | None = None,
        market_events: MarketEventRepo | None = None,
        earnings: EarningsRepo | None = None,
        guild_id: int = 0,
        strict: bool = False,
    ) -> None:
        super().__init__(db, guild_id, strict)
        self._account = account
        self._market = market
        self._bank = bank
        self._tax = tax
        self._notices: INoticeSink = notices or NoOpNoticeSink()
        self._crypto: ISpotCollateralReader = crypto or NoOpSpotCollateralReader()
        self._debt: IDebtOps = debt or NoOpDebtOps()
        self._market_events = market_events
        self._earnings = earnings

    def _spread_for(self, symbol: str) -> float:
        """いまの情報漏洩度（#155 の PIN）に応じた動的売買スプレッド。建てる/閉じるときの取引額にかかる（スナイプ防止）。"""
        if self._market_events is None:
            return 0.0
        pin = self._market_events.pin_map(self._now()).get(symbol, 0.0)
        return rumor_mod.trade_spread_rate(pin)

    def _jump_map(self) -> dict[str, float]:
        """クロスマージン Σ に織り込む決算ジャンプ分散（告知後の対象銘柄・#155）。"""
        if self._earnings is None:
            return {}
        return self._earnings.earnings_margin_jump(self._now())

    def _margin_position_for(self, guild_id: int, user_id: int, symbol: str, side: str) -> MarginPosition:
        r = self._one(
            sql("margin", "get_position"),
            (guild_id, user_id, symbol, side),
        )
        return (r["units"], r["entry_value"], r["margin"]) if r else (0, 0.0, 0)

    def margin_position(self, user_id: int, symbol: str, side: str) -> MarginPosition:
        """(口数, 建てた総額, 担保)。建てていなければ (0, 0.0, 0)。"""
        with self._lock:
            return self._margin_position_for(self._g(), user_id, symbol, side)

    def short_position(self, user_id: int, symbol: str = DEFAULT) -> MarginPosition:
        return self.margin_position(user_id, symbol, "short")

    def long_position(self, user_id: int, symbol: str = DEFAULT) -> MarginPosition:
        return self.margin_position(user_id, symbol, "long")

    def margin_positions_for(self, guild_id: int, user_id: int) -> list[tuple[str, str, int, float, int]]:
        """建てている信用取引すべて [(side, 銘柄, 口数, 建てた総額, 担保), ...]（空売り・信用買いの両方）。"""
        return [
            (r["side"], r["symbol"], r["units"], r["entry_value"], r["margin"])
            for r in self._all(
                sql("margin", "list_positions"),
                (guild_id, user_id),
            )
        ]

    def margin_positions(self, user_id: int) -> list[tuple[str, str, int, float, int]]:
        with self._lock:
            return self.margin_positions_for(self._g(), user_id)

    def short_positions(self, user_id: int) -> list[tuple[str, int, float, int]]:
        """建てている空売り [(銘柄, 口数, 建てた総額, 担保), ...]（全銘柄）。"""
        return [row[1:] for row in self.margin_positions(user_id) if row[0] == "short"]

    def long_positions(self, user_id: int) -> list[tuple[str, int, float, int]]:
        """建てている信用買い [(銘柄, 口数, 建てた総額, 担保), ...]（全銘柄）。"""
        return [row[1:] for row in self.margin_positions(user_id) if row[0] == "long"]

    def short_holders(self, limit: int = 10, symbol: str = DEFAULT) -> list[tuple[int, int, int]]:
        """[(ユーザーID, 口数, 建てた総額)] 建てている口数が多い順。チャートの表示用。"""
        with self._lock:
            return [
                (r["user_id"], r["units"], r["entry_value"])
                for r in self._all(
                    sql("margin", "list_short_holders"),
                    (self._g(), symbol, limit),
                )
            ]

    def margin_equity(self) -> dict[int, int]:
        """このサーバーの {ユーザーID: 信用取引の評価額（担保 + 含み損益。建玉ごとに、0未満にはしない。全銘柄・両方向の合計）}。総資産に足す。"""
        with self._lock:
            out: dict[int, int] = {}
            self.collect_values(self._g(), out)
            return out

    def collect_shortfalls(self, guild_id: int, totals: dict[int, int]) -> None:
        """担保を超えて膨らんだ含み損（マイナスの評価額）を、人ごとにマイナスで足す（負債として B/S に出す）。"""
        with self._lock:
            prices = self._market.latest_prices()
            rows = self._all(
                sql("margin", "list_all_positions"),
                (guild_id,),
            )
            for r in rows:
                if r["symbol"] not in prices:
                    continue
                pnl = market_mod.margin_pnl(r["side"], r["units"], r["entry_value"], prices[r["symbol"]])
                if (value := r["margin"] + pnl) < 0:
                    totals[r["user_id"]] = totals.get(r["user_id"], 0) + value

    def collect_values(self, guild_id: int, totals: dict[int, int]) -> None:
        with self._lock:
            prices = self._market.latest_prices()
            rows = self._all(
                sql("margin", "list_all_positions_with_fees"),
                (guild_id,),
            )
            for r in rows:
                if r["symbol"] not in prices:
                    continue
                pnl = market_mod.margin_pnl(r["side"], r["units"], r["entry_value"], prices[r["symbol"]])
                net = round(r["margin"] + pnl - float(r["unpaid_fee"]))
                totals[r["user_id"]] = totals.get(r["user_id"], 0) + max(0, net)

    def _bond_collateral_value_for(
        self, row: Mapping[str, Any], rf: float, surplus: float, now: float, *, credit_exposure: float = 0.0
    ) -> float:
        """その債券 1 件の担保評価額（掛目つき）。保護買いは 0、ジャンク債は HJB 理論時価×掛目、それ以外は元本×掛目。"""
        hair = market_mod.COLLATERAL_HAIRCUT.get(row["kind"], 0.0)
        kind = bonds_mod.KINDS[row["kind"]]
        if kind.is_protection or hair <= 0.0:
            return 0.0
        if not kind.sellable or kind.default_pct <= 0:
            return float(row["principal"]) * hair
        face = row["face_value"]
        if face is None:
            face = bonds_mod.maturity_payout(kind, int(row["principal"]), row["rate"])
        remaining_days = max(0.0, (float(row["due"]) - now) / 86400.0)
        sale = rates.bond_sale_payout(kind, float(face), rf, surplus, remaining_days, credit_exposure=credit_exposure)
        return sale * hair

    def _bond_collateral_for(self, guild_id: int, user_id: int, now: float) -> float:
        """保有中の債券すべての担保評価額の合計（#190・#286: ジャンク債も時価ベースで評価する）。"""
        rows = self._all(
            sql("margin", "list_active_bonds_for_collateral"),
            (guild_id, user_id),
        )
        if not rows:
            return 0.0
        rf = self._bank.risk_free_per_day_for(guild_id, now)
        surplus = self._bank.excess_reserve_for(guild_id, now)
        credit_exp = self._bank.credit_exposure_for(guild_id, now)
        return math.fsum(self._bond_collateral_value_for(r, rf, surplus, now, credit_exposure=credit_exp) for r in rows)

    def _collateral_value_for(self, guild_id: int, user_id: int, prices: Mapping[str, float]) -> float:
        """代用有価証券の評価（現物は売った手取り×掛目、債券は時価または元本×掛目。#190）。信用取引の担保には数えない。"""
        hair = market_mod.COLLATERAL_HAIRCUT
        total = 0.0
        for symbol, units, _cost in self._crypto.holdings_for(guild_id, user_id):
            if symbol in prices:
                total += market_mod.sell_quote(units, prices[symbol])[0] * hair["spot"]
        total += self._bond_collateral_for(guild_id, user_id, self._now())
        return total

    def _margin_positions_with_fees_for(
        self, guild_id: int, user_id: int
    ) -> list[tuple[str, str, int, float, int, float]]:
        return [
            (r["side"], r["symbol"], r["units"], r["entry_value"], r["margin"], float(r["unpaid_fee"]))
            for r in self._all(
                sql("margin", "list_positions_with_fees"),
                (guild_id, user_id),
            )
        ]

    def _margin_status_locked_for(
        self,
        guild_id: int,
        user_id: int,
        prices: Mapping[str, float],
        add: tuple[str, str, float, float] | None = None,
        drop_collateral: float = 0.0,
        jump: Mapping[str, float] | None = None,
    ) -> MarginStatus:
        """口座の維持率。add=(side, 銘柄, 建玉額, 預ける担保) を足した場合、drop_collateral を担保から引いた場合の仮の値も出せる。

        jump は {銘柄: Σ に上乗せする決算ジャンプ分散}（#155: 告知後の決算対象銘柄。発表前の必要証拠金を引き上げる）。
        """
        exposure: dict[str, float] = {}
        equity = 0.0
        for side, symbol, units, entry, margin, unpaid_fee in self._margin_positions_with_fees_for(guild_id, user_id):
            if symbol not in prices:
                continue
            now_val = units * prices[symbol] / market_mod.UNIT
            exposure[symbol] = exposure.get(symbol, 0.0) + (now_val if side == "long" else -now_val)
            equity += margin + market_mod.margin_pnl(side, units, entry, prices[symbol]) - unpaid_fee
        if add is not None:
            side, symbol, notional, margin = add
            exposure[symbol] = exposure.get(symbol, 0.0) + (notional if side == "long" else -notional)
            equity += margin
        collateral = max(0.0, self._collateral_value_for(guild_id, user_id, prices) - drop_collateral)
        equity += collateral
        required = market_mod.required_margin(exposure, jump)
        return {
            "equity": equity,
            "required": required,
            "collateral": collateral,
            "ratio": equity / required if required > 0 else None,
        }

    def margin_status(self, user_id: int, prices: Mapping[str, float] | None = None) -> MarginStatus:
        """口座の維持率 {equity, required, collateral, ratio}。建玉がなければ ratio は None。読み取り専用。"""
        with self._lock:
            return self._margin_status_locked_for(
                self._g(), user_id, prices or self._market.latest_prices(), jump=self._jump_map()
            )

    def margin_ratio_for(self, guild_id: int, user_id: int) -> float | None:
        with self._lock:
            return self._margin_status_locked_for(
                guild_id, user_id, self._market.latest_prices(), jump=self._jump_map()
            )["ratio"]

    def margin_unpaid_fees(self, user_id: int) -> dict[tuple[str, str], float]:
        """各建玉の未払い金利・逆日歩残高 {(side, symbol): unpaid_fee}。"""
        with self._lock:
            return {
                (r["side"], r["symbol"]): float(r["unpaid_fee"])
                for r in self._all(
                    sql("margin", "list_unpaid_fees"),
                    (self._g(), user_id),
                )
            }

    def margin_rates_info(self, now: float) -> MarginRateQuote:
        """現在の信用金利・空売り実質リベート/逆日歩の一覧（表示用。#129・#155・#315）。"""
        with self._db.tx():
            gid = self._g()
            r_t = self._bank.risk_free_per_day_for(gid, now)
            surplus = self._bank.excess_reserve_for(gid, now)
            r_eff = rates.effective_short_rate(r_t, surplus)
            long_rate = market_mod.long_borrow_rate_per_day(r_eff)
            pins_leak = self._market_events.pin_map(now) if self._market_events is not None else {}
            leak_add: dict[str, float] = {}
            long_rates: dict[str, float] = {}
            borrow_fees: dict[str, float] = {}
            rebates_1x: dict[str, float] = {}
            for sym in market_mod.SYMBOLS:
                pin = self._market.market_pin(sym.key)
                extra = rumor_mod.borrow_pin_rate_per_day(pins_leak.get(sym.key, 0.0))
                leak_add[sym.key] = extra
                long_rates[sym.key] = long_rate + extra
                fee = market_mod.short_borrow_fee_per_day(sym.key, r_t, r_eff, pin=pin) + extra
                borrow_fees[sym.key] = fee
                rebates_1x[sym.key] = r_t - fee
            return {
                "r_t": r_t,
                "r_eff": r_eff,
                "long_rate": long_rate,
                "long_rates": long_rates,
                "leak_add": leak_add,
                "short_borrow_fee": borrow_fees,
                "short_rebate_1x": rebates_1x,
                "surplus": surplus,
                "tight": surplus < rates.LIQ_PARAMS.capacity,
            }

    # --- IMarginCollateralGuard --- #
    def check_spot_sell(
        self, guild_id: int, user_id: int, symbol: str, units: int | None, have: int, price: float
    ) -> Failure | None:
        if have <= 0 or not self.margin_positions_for(guild_id, user_id):
            return None
        sold = have if units is None else min(units, have)
        drop = market_mod.sell_quote(sold, price)[0] * market_mod.COLLATERAL_HAIRCUT["spot"]
        after = self._margin_status_locked_for(
            guild_id,
            user_id,
            {**self._market.latest_prices(), symbol: price},
            drop_collateral=drop,
            jump=self._jump_map(),
        )
        if after["ratio"] is not None and after["ratio"] < market_mod.OPEN_RATIO:
            return fail("crypto_collateral_locked", ratio=after["ratio"], open_ratio=market_mod.OPEN_RATIO)
        return None

    def check_bond_cancel(self, guild_id: int, user_id: int, bond_id: int) -> Failure | None:
        """その債券を売ると担保からいくら減るか（#190: 時価×掛目）を計算し、維持率が下がりすぎるなら拒否する。"""
        row = self._one(
            sql("margin", "get_active_bond_for_collateral"),
            (bond_id, guild_id, user_id),
        )
        if row is None or not self.margin_positions_for(guild_id, user_id):
            return None
        now = self._now()
        rf = self._bank.risk_free_per_day_for(guild_id, now)
        surplus = self._bank.excess_reserve_for(guild_id, now)
        drop = self._bond_collateral_value_for(row, rf, surplus, now)
        after = self._margin_status_locked_for(
            guild_id, user_id, self._market.latest_prices(), drop_collateral=drop, jump=self._jump_map()
        )
        if after["ratio"] is not None and after["ratio"] < market_mod.OPEN_RATIO:
            return fail("crypto_collateral_locked", ratio=after["ratio"], open_ratio=market_mod.OPEN_RATIO)
        return None

    def _margin_open(
        self, user_id: int, side: str, units: int, price: float, leverage: int, symbol: str
    ) -> CryptoResult:
        """units 口を建てる。担保 = 総額 ÷ レバレッジ（切り上げ）を、残高から預かる。口座の維持率が OPEN_RATIO を下回る建玉は受け付けない。"""
        label = self.SIDE_NAME[side]
        with self._db.tx():
            gid = self._g()
            self._account.ensure(gid, user_id)
            if leverage not in self.MARGIN_LEVERAGES or units < 1 or price <= 0:
                return CryptoResult(False, fail("invalid_spec"))
            if side == "long" and (reason := self._market.pin_reason(symbol, "open_long")):
                return CryptoResult(False, reason, balance=self._account.raw_balance(gid, user_id))
            debt = self._account.debt(gid, user_id)
            if debt > 0:
                return CryptoResult(
                    False,
                    fail("margin_debt_blocks", debt=debt, label=label),
                    balance=self._account.raw_balance(gid, user_id),
                )
            other = "long" if side == "short" else "short"
            if self._margin_position_for(gid, user_id, symbol, other)[0] > 0:
                return CryptoResult(
                    False,
                    fail(
                        "margin_opposite_open",
                        name=market_mod.BY_KEY[symbol].name,
                        other_label=self.SIDE_NAME[other],
                    ),
                    balance=self._account.raw_balance(gid, user_id),
                )
            notional = units * price / market_mod.UNIT
            margin = math.ceil(round(notional / leverage, 6))
            fee = math.ceil(
                round(notional * self._spread_for(symbol), 6)
            )  # 動的売買スプレッド（#155: PIN 連動。スナイプ防止）
            bal = self._account.raw_balance(gid, user_id)
            if margin < market_mod.SHORT_MIN_MARGIN:
                return CryptoResult(
                    False,
                    fail(
                        "margin_min_collateral",
                        min_margin=market_mod.SHORT_MIN_MARGIN,
                        leverage=leverage,
                        min_total=(market_mod.SHORT_MIN_MARGIN - 1) * leverage + 1,
                        balance=bal,
                    ),
                    balance=bal,
                )
            if bal < margin + fee:
                return CryptoResult(
                    False,
                    fail("margin_insufficient_collateral", need=margin + fee, balance=bal),
                    balance=bal,
                )
            prices = {**self._market.latest_prices(), symbol: price}
            after = self._margin_status_locked_for(
                gid, user_id, prices, add=(side, symbol, notional, margin), jump=self._jump_map()
            )
            if after["ratio"] is not None and after["ratio"] < market_mod.OPEN_RATIO:
                return CryptoResult(
                    False,
                    fail("margin_ratio_too_low", ratio=after["ratio"], open_ratio=market_mod.OPEN_RATIO),
                    balance=bal,
                )
            name = market_mod.BY_KEY[symbol].name
            self._account.apply(
                gid,
                user_id,
                -margin,
                f"{name}{label}担保:{market_mod.lots(units)}@{market_mod.fmt(price)}（{leverage}倍）",
                kind="margin_deposit",
            )
            if fee > 0:  # 動的スプレッドは帝愛銀行の収入（往復で取られるので、発表直前のスナイプは回避できない・#155）
                self._account.apply(gid, user_id, -fee, f"{name}{label}の売買スプレッド", kind="margin_spread")
                self._bank.bank_income_for(gid, fee, self._now())
            self._conn.execute(
                sql("margin", "upsert_position"),
                (gid, user_id, symbol, side, units, notional, margin),
            )
            return CryptoResult(True, units=units, money=margin, balance=self._account.raw_balance(gid, user_id))

    def short_open(self, user_id: int, units: int, price: float, leverage: int, symbol: str = DEFAULT) -> CryptoResult:
        """units 口を売り建てる。"""
        return self._margin_open(user_id, "short", units, price, leverage, symbol)

    def long_open(self, user_id: int, units: int, price: float, leverage: int, symbol: str = DEFAULT) -> CryptoResult:
        """units 口を信用で買い建てる。"""
        return self._margin_open(user_id, "long", units, price, leverage, symbol)

    def margin_close_locked_for(
        self,
        guild_id: int,
        user_id: int,
        side: str,
        units: int | None,
        price: float,
        label: str,
        symbol: str = DEFAULT,
        owe: bool = False,
        taxable: bool = False,
        *,
        fee_free: bool = False,
    ) -> CryptoResult:
        """建玉を units 口、決済する（None なら全部）。担保 + 損益 − 未払い金利が戻る。不足時は owe_for で取り立てる。

        fee_free=True は資産の回収の強制決済用で、スプレッドも未払い金利も取らない（帝愛の手元に入れない）。
        """
        row = self._one(
            sql("margin", "get_position_with_fee"),
            (guild_id, user_id, symbol, side),
        )
        have = int(row["units"]) if row else 0
        if have <= 0 or row is None:
            return CryptoResult(False, fail("margin_not_open", label=self.SIDE_NAME[side]))
        entry_value = float(row["entry_value"])
        margin = int(row["margin"])
        unpaid_fee = float(row["unpaid_fee"])
        units = have if units is None else units
        if units < 1 or units > have:
            return CryptoResult(False, fail("margin_close_range", max_lots=market_mod.lots(have)))
        whole = units == have
        part_margin = margin if whole else round(margin * units / have)
        part_entry = entry_value if whole else entry_value * units / have
        part_unpaid = unpaid_fee if whole else unpaid_fee * units / have
        unpaid_int = 0 if fee_free else int(round(part_unpaid))
        pnl = market_mod.margin_pnl(side, units, part_entry, price)
        spread = 0.0 if fee_free else self._spread_for(symbol)
        fee = math.ceil(round(units * price / market_mod.UNIT * spread, 6))  # 動的スプレッド（#155）
        net_before_tax = part_margin + pnl - unpaid_int - fee
        payout_gross = max(0, net_before_tax)
        paid_fee_now = min(unpaid_int, max(0, part_margin + pnl)) if unpaid_int > 0 else 0
        remaining_fee_claim = max(0, unpaid_int - paid_fee_now)
        if paid_fee_now > 0:
            self._bank.bank_income_for(guild_id, paid_fee_now, self._now())
        if fee > 0:
            self._bank.bank_income_for(guild_id, min(fee, max(0, part_margin + pnl - paid_fee_now)), self._now())
        if payout_gross:
            self._account.apply(
                guild_id,
                user_id,
                payout_gross,
                f"{label}:{market_mod.lots(units)}@{market_mod.fmt(price)}",
                kind="margin_close",
            )
        net_pnl = pnl - unpaid_int - fee  # 課税対象は、未払い金利とスプレッドを控除した純利益（#467）
        tax = self._tax(
            guild_id,
            user_id,
            net_pnl,
            taxable and market_mod.is_taxable_category("margin"),
            self.SIDE_NAME[side] + "決済",
        )
        payout = max(0, payout_gross - tax)
        if whole:
            self._conn.execute(
                sql("margin", "delete_position"),
                (guild_id, user_id, symbol, side),
            )
        else:
            self._conn.execute(
                sql("margin", "reduce_position"),
                (units, part_entry, part_margin, part_unpaid, guild_id, user_id, symbol, side),
            )
        shortfall = -net_before_tax
        if (
            owe and shortfall > 0
        ):  # 担保を超える損失・未払い金利は、手元の現金や現物から取り立てて、足りなければ借金になる
            self._debt.owe_for(
                guild_id,
                user_id,
                shortfall,
                f"{self.SIDE_NAME[side]}の損失",
                bank_claim=min(shortfall, remaining_fee_claim),
            )
        return CryptoResult(
            True,
            units=units,
            money=payout,
            balance=self._account.raw_balance(guild_id, user_id),
            profit=net_pnl if owe else payout + tax - part_margin,
            tax=tax,
        )

    def margin_close(
        self, user_id: int, side: str, units: int | None, price: float, symbol: str = DEFAULT
    ) -> CryptoResult:
        """units 口を決済する（None なら全部）。担保 + 損益が戻る。担保を超えた損失は、借金になりうる。"""
        with self._db.tx():
            gid = self._g()
            self._account.ensure(gid, user_id)
            if reason := self._market.pin_reason(symbol, "close_long" if side == "long" else "cover_short"):
                return CryptoResult(False, reason, balance=self._account.raw_balance(gid, user_id))
            return self.margin_close_locked_for(
                gid, user_id, side, units, price, f"{self.SIDE_NAME[side]}決済", symbol, owe=True, taxable=True
            )

    def short_close(self, user_id: int, units: int | None, price: float, symbol: str = DEFAULT) -> CryptoResult:
        return self.margin_close(user_id, "short", units, price, symbol)

    def long_close(self, user_id: int, units: int | None, price: float, symbol: str = DEFAULT) -> CryptoResult:
        return self.margin_close(user_id, "long", units, price, symbol)

    def _losscut_user_locked_for(self, guild_id: int, user_id: int, prices: Mapping[str, float]) -> list[Any]:
        """維持率が LOSSCUT_RATIO を下回る間、含み損の大きい建玉から順に、全部決済する（連鎖ロスカット）。[(銘柄, 向き, 損失)]。"""
        cut = []
        while True:
            status = self._margin_status_locked_for(guild_id, user_id, prices, jump=self._jump_map())
            if status["ratio"] is None or status["ratio"] >= market_mod.LOSSCUT_RATIO:
                break
            rows = [r for r in self.margin_positions_for(guild_id, user_id) if r[1] in prices]
            if not rows:
                break
            side, symbol, units, entry, _margin = min(
                rows, key=lambda r: (market_mod.margin_pnl(r[0], r[2], r[3], prices[r[1]]), r[1], r[0])
            )
            res = self.margin_close_locked_for(
                guild_id, user_id, side, None, prices[symbol], f"{self.SIDE_NAME[side]}ロスカット", symbol, owe=True
            )
            if not res.ok:
                break
            self._notices.note_for(
                guild_id,
                user_id,
                "margin_losscut",
                losscut_ratio=market_mod.LOSSCUT_RATIO,
                symbol_name=market_mod.BY_KEY[symbol].name,
                side_label=self.SIDE_NAME[side],
                profit=res.profit,
            )
            cut.append((symbol, side, -res.profit))
        return cut

    def margin_cut_map(self, prices: Mapping[str, float] | None = None) -> list[tuple[str, str, float, int]]:
        """このサーバーの、信用建玉のロスカット水準の地図 [(銘柄, 向き, ロスカットされる価格, 建玉額), ...]。"""
        out = []
        with self._lock:
            gid = self._g()
            prices = prices or self._market.latest_prices()
            uids = {r["user_id"] for r in self._all(sql("margin", "list_position_user_ids"), (gid,))}
            positions = [
                (uid, side, symbol, units)
                for uid in uids
                for side, symbol, units, _entry, _margin in self.margin_positions_for(gid, uid)
                if symbol in prices
            ]
            jump = self._jump_map()
            for uid, side, symbol, units in positions:
                spot = prices[symbol]
                notional = units * spot / market_mod.UNIT
                sign = -1 if side == "long" else 1

                def broken(
                    move: float, uid: int = uid, symbol: str = symbol, spot: float = spot, sign: int = sign
                ) -> bool:
                    status = self._margin_status_locked_for(
                        gid, uid, {**prices, symbol: spot * (1 + sign * move)}, jump=jump
                    )
                    return status["ratio"] is not None and status["ratio"] < market_mod.LOSSCUT_RATIO

                if not broken(0.5):
                    continue
                lo, hi = 0.0, 0.5
                for _ in range(18):
                    mid = (lo + hi) / 2
                    lo, hi = (lo, mid) if broken(mid) else (mid, hi)
                out.append((symbol, side, spot * (1 + sign * hi), notional))
        return out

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
                sql("margin", "reset_interest_at"),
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
            sql("margin", "apply_interest"),
            (charge, accrued, unpaid, now, *key),
        )
        charge_event: tuple[int, int, str, str, int] | None = None
        if charge > 0:
            name = market_mod.BY_KEY[symbol].name
            self._account.ledger(
                raw_gid,
                user_id,
                0,
                self._account.raw_balance(raw_gid, user_id),
                f"帝愛の信用金利（{self.SIDE_NAME[side]} {name}）担保から-{charge:,}",
                kind="margin_interest_memo",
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
                    sql("margin", "add_short_rebate"),
                    (paid, gid, uid, sym),
                )
                name = market_mod.BY_KEY[sym].name
                self._account.ledger(
                    gid,
                    uid,
                    0,
                    self._account.raw_balance(gid, uid),
                    f"帝愛の空売りリベート（{name}）担保へ+{paid:,}",
                    kind="margin_rebate_memo",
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
            rows = self._all(sql("margin", "list_open_positions_all_guilds"))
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
                {(r["guild_id"], r["user_id"]) for r in self._all(sql("margin", "list_all_position_accounts"))}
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
        payout = paid_fee = shortfall = 0
        rem_fee_share = 0.0
        if rem > 0:
            rem_entry = entry_val * (rem / units)
            rem_val = current_price * rem / market_mod.UNIT
            pnl = (rem_val - rem_entry) if side == "long" else (rem_entry - rem_val)
            gross = round(rem_margin + pnl)
            rem_fee_share = unpaid_fee * (rem / units)
            unpaid_int = int(round(rem_fee_share))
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
            self._account.apply(guild_id, user_id, payout, f"株式併合端数精算:{symbol}", kind="margin_close")
        if shortfall > 0:
            self._debt.owe_for(guild_id, user_id, shortfall, f"株式併合端数精算:{symbol}", bank_claim=shortfall)
