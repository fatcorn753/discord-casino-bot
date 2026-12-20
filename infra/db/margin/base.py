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
from infra.db.account import AccountCore
from infra.db.base import EcoDb, ScopedRepo
from infra.db.earnings import EarningsRepo
from infra.db.event_book import EventBookRepo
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
        event_book: EventBookRepo | None = None,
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
        self._event_book = event_book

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
            sql("margin/queries", "get_position"),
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
                sql("margin/queries", "list_positions"),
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
                    sql("margin/queries", "list_short_holders"),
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
                sql("margin/queries", "list_all_positions"),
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
                sql("margin/queries", "list_all_positions_with_fees"),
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
            sql("margin/queries", "list_active_bonds_for_collateral"),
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
                sql("margin/queries", "list_positions_with_fees"),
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
                    sql("margin/queries", "list_unpaid_fees"),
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
            sql("margin/queries", "get_active_bond_for_collateral"),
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
