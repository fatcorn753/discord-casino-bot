"""証券の現物保有・売買。"""

from domain import market as market_mod
from domain import rumor as rumor_mod
from domain.errors import fail
from domain.market import DEFAULT
from domain.ports.bridges import GainsTaxCollector, IMarginCollateralGuard, NoOpMarginCollateralGuard
from domain.ports.contracts import SpotHolding
from domain.ports.repos import ICryptoRepo
from domain.types import CryptoResult
from infra.db.account import AccountCore
from infra.db.base import EcoDb, ScopedRepo
from infra.db.event_book import EventBookRepo
from infra.db.market import MarketDataRepo
from infra.db.market_events import MarketEventRepo


class CryptoRepo(ScopedRepo, ICryptoRepo):
    """現物証券の保有照会・売買・キャピタルゲイン課税。"""

    def __init__(
        self,
        db: EcoDb,
        account: AccountCore,
        market: MarketDataRepo,
        tax: GainsTaxCollector,
        collateral_guard: IMarginCollateralGuard | None = None,
        market_events: MarketEventRepo | None = None,
        event_book: EventBookRepo | None = None,
        guild_id: int = 0,
        strict: bool = False,
    ) -> None:
        super().__init__(db, guild_id, strict)
        self._account = account
        self._market = market
        self._tax = tax
        self._collateral_guard: IMarginCollateralGuard = collateral_guard or NoOpMarginCollateralGuard()
        self._market_events = market_events
        self._event_book = event_book

    def _spread_for(self, symbol: str) -> float:
        """いまの情報漏洩度（#155 の PIN）に応じた動的売買スプレッド（取引額にかかる割合）。時計が回っていなければ 0。"""
        if self._market_events is None:
            return 0.0
        pin = self._market_events.pin_map(self._now()).get(symbol, 0.0)
        return rumor_mod.trade_spread_rate(pin)

    def _crypto_holding_for(self, guild_id: int, user_id: int, symbol: str = DEFAULT) -> SpotHolding:
        r = self._one(
            "SELECT units, cost FROM crypto WHERE guild_id=? AND user_id=? AND symbol=?",
            (guild_id, user_id, symbol),
        )
        return (r["units"], r["cost"]) if r else (0, 0)

    def crypto_holding(self, user_id: int, symbol: str = DEFAULT) -> SpotHolding:
        """(保有口数, 買うのにかかった総額)。読み取り専用。"""
        with self._lock:
            return self._crypto_holding_for(self._g(), user_id, symbol)

    def holdings_for(self, guild_id: int, user_id: int) -> list[tuple[str, int, int]]:
        """持っている現物 [(銘柄, 口数, 買った総額), ...]（全銘柄）。"""
        with self._lock:
            return [
                (r["symbol"], r["units"], r["cost"])
                for r in self._all(
                    "SELECT symbol, units, cost FROM crypto WHERE guild_id=? AND user_id=? AND units>0 ORDER BY symbol",
                    (guild_id, user_id),
                )
            ]

    def holdings(self, user_id: int) -> list[tuple[str, int, int]]:
        return self.holdings_for(self._g(), user_id)

    def crypto_holders(self, limit: int = 10, symbol: str = DEFAULT) -> list[tuple[int, int, int]]:
        """このサーバーのその銘柄の保有者 [(user_id, 口数, 買った総額), ...]。買った額の大きい順。"""
        with self._lock:
            return [
                (r["user_id"], r["units"], r["cost"])
                for r in self._all(
                    "SELECT user_id, units, cost FROM crypto WHERE guild_id=? AND symbol=? AND units>0 "
                    "ORDER BY cost DESC, user_id LIMIT ?",
                    (self._g(), symbol, limit),
                )
            ]

    def crypto_values(self) -> dict[int, int]:
        """このサーバーの {ユーザーID: 現物（全銘柄）の評価額}。売ったときの手取りで、価格がまだない銘柄は数えない。"""
        with self._lock:
            values: dict[int, int] = {}
            self.collect_values(self._g(), values)
            return values

    def collect_values(self, guild_id: int, totals: dict[int, int]) -> None:
        with self._lock:
            prices = self._market.latest_prices()
            for r in self._all("SELECT user_id, symbol, units FROM crypto WHERE guild_id=? AND units>0", (guild_id,)):
                if r["symbol"] in prices:
                    totals[r["user_id"]] = (
                        totals.get(r["user_id"], 0) + market_mod.sell_quote(r["units"], prices[r["symbol"]])[0]
                    )

    def crypto_buy(self, user_id: int, amount: int, price: float, symbol: str = DEFAULT) -> CryptoResult:
        """amount ペリカの範囲で、price の価格で買えるだけ買う（手数料込み）。"""
        with self._db.tx():
            gid = self._g()
            self._account.ensure(gid, user_id)
            if amount <= 0 or price <= 0:
                return CryptoResult(False, fail("crypto_invalid_amount"))
            if reason := self._market.pin_reason(symbol, "buy_spot"):
                return CryptoResult(False, reason, balance=self._account.raw_balance(gid, user_id))
            debt = self._account.debt(gid, user_id)
            if debt > 0:
                return CryptoResult(
                    False,
                    fail("debt_blocks", debt=debt, verb="買えません"),
                    balance=self._account.raw_balance(gid, user_id),
                )
            bal = self._account.raw_balance(gid, user_id)
            if bal < amount:
                return CryptoResult(
                    False,
                    fail("crypto_insufficient_balance", balance=bal),
                    balance=bal,
                )
            spread = self._spread_for(symbol)
            exec_price = price
            eb_res = (
                self._event_book.apply_spot_buy_locked(symbol, price, amount, spread, self._now())
                if self._event_book is not None
                else None
            )
            if eb_res is not None:
                units, total, fee, qr = eb_res
                exec_price = qr.exec_price
            else:
                units, total, fee = market_mod.buy_quote(amount, price, spread)
            if units < 1:
                return CryptoResult(False, fail("crypto_amount_too_small"), balance=bal)
            self._account.apply(
                gid,
                user_id,
                -total,
                f"{market_mod.BY_KEY[symbol].name}購入:{market_mod.lots(units)}@{market_mod.fmt(exec_price)}",
                kind="crypto_buy",
            )
            self._conn.execute(
                "INSERT INTO crypto (guild_id, user_id, symbol, units, cost) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(guild_id, user_id, symbol) DO UPDATE SET units=units+excluded.units, cost=cost+excluded.cost",
                (gid, user_id, symbol, units, total),
            )
            return CryptoResult(
                True,
                units=units,
                money=total,
                fee=fee,
                balance=self._account.raw_balance(gid, user_id),
                price=exec_price,
            )

    def crypto_sell(self, user_id: int, units: int | None, price: float, symbol: str = DEFAULT) -> CryptoResult:
        """units 口を売る（None なら全部）。受け取る額は手数料を引いたもの。"""
        with self._db.tx():
            gid = self._g()
            if reason := self._market.pin_reason(symbol, "sell_spot"):
                return CryptoResult(False, reason)
            have, _ = self._crypto_holding_for(gid, user_id, symbol)
            if have > 0:
                reason = self._collateral_guard.check_spot_sell(gid, user_id, symbol, units, have, price)
                if reason:
                    return CryptoResult(False, reason)
            return self.crypto_sell_locked_for(gid, user_id, units, price, symbol, taxable=True)

    def crypto_sell_locked_for(
        self,
        guild_id: int,
        user_id: int,
        units: int | None,
        price: float,
        symbol: str = DEFAULT,
        taxable: bool = False,
        *,
        fee_free: bool = False,
    ) -> CryptoResult:
        """crypto_sell の本体（呼び出し側が、ロックとトランザクションの中で使う）。taxable=True なら、利益に税がかかる。

        fee_free=True は資産の回収の強制売却用で、手数料もスプレッドも取らない。
        """
        name = market_mod.BY_KEY[symbol].name
        have, cost = self._crypto_holding_for(guild_id, user_id, symbol)
        if have <= 0:
            return CryptoResult(False, fail("crypto_not_held", name=name))
        units = have if units is None else units
        if units < 1 or units > have:
            return CryptoResult(False, fail("crypto_sell_range", max_lots=market_mod.lots(have)))
        exec_price = price
        if fee_free:
            proceeds, fee = market_mod.sell_gross(units, price), 0
        else:
            if self._event_book is not None:
                signed_notional = -(units * price / market_mod.UNIT)
                eb_hit = self._event_book.apply_flow_locked(symbol, price, signed_notional, self._now())
                if eb_hit is not None:
                    exec_price = eb_hit[1].exec_price
            proceeds, fee = market_mod.sell_quote(units, exec_price, self._spread_for(symbol))
        if proceeds < 1 and units != have:
            return CryptoResult(False, fail("crypto_proceeds_too_small"))
        removed = (
            cost if units == have else round(cost * units / have)
        )  # 端数の按分は四捨五入（切り捨てだと取得額が少しずつ残る）
        self._account.ensure(guild_id, user_id)
        profit = proceeds - removed
        self._account.apply(
            guild_id,
            user_id,
            proceeds,
            f"{name}売却:{market_mod.lots(units)}@{market_mod.fmt(exec_price)}",
            kind="crypto_sell",
            pnl=(
                "crypto_sell_pnl",
                profit,
                taxable and market_mod.is_taxable_category("spot"),
                "crypto",
                None,
            ),
        )
        tax = 0
        if units == have:
            self._conn.execute(
                "DELETE FROM crypto WHERE guild_id=? AND user_id=? AND symbol=?", (guild_id, user_id, symbol)
            )
        else:
            self._conn.execute(
                "UPDATE crypto SET units=units-?, cost=cost-? WHERE guild_id=? AND user_id=? AND symbol=?",
                (units, removed, guild_id, user_id, symbol),
            )
        return CryptoResult(
            True,
            units=units,
            money=proceeds - tax,
            fee=fee,
            balance=self._account.raw_balance(guild_id, user_id),
            profit=proceeds - removed,
            tax=tax,
            price=exec_price,
        )

    def apply_corporate_action(self, symbol: str, kind: str, ratio: int, current_price: float) -> None:
        """株式分割・株式併合を現物保有（crypto）へ反映する（#311）。"""
        with self._db.tx():
            if kind == "split":
                self._conn.execute("UPDATE crypto SET units = units * ? WHERE symbol = ?", (ratio, symbol))
                return
            rows = self._all(
                "SELECT guild_id, user_id, units, cost FROM crypto WHERE symbol = ? AND units > 0", (symbol,)
            )
            for r in rows:
                self._merge_spot_row(r, symbol, ratio, current_price)

    def _merge_spot_row(self, r: dict, symbol: str, ratio: int, current_price: float) -> None:
        units, cost = int(r["units"]), int(r["cost"])
        new_units, rem = divmod(units, ratio)
        cash = round(current_price * rem / market_mod.UNIT) if rem > 0 else 0
        if cash > 0:
            self._account.apply(
                int(r["guild_id"]), int(r["user_id"]), cash, f"株式併合端数精算:{symbol}", kind="crypto_sell"
            )
        if new_units == 0:
            self._conn.execute(
                "DELETE FROM crypto WHERE guild_id = ? AND user_id = ? AND symbol = ?",
                (r["guild_id"], r["user_id"], symbol),
            )
            return
        new_cost = cost * new_units // units
        self._conn.execute(
            "UPDATE crypto SET units = ?, cost = ? WHERE guild_id = ? AND user_id = ? AND symbol = ?",
            (new_units, new_cost, r["guild_id"], r["user_id"], symbol),
        )
