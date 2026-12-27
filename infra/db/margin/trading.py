"""信用取引・空売りの建玉オープン・決済・ロスカット・カットマップ。"""

import logging
import math
from collections.abc import Mapping
from typing import Any

from domain import market as market_mod
from domain.errors import fail
from domain.market import DEFAULT
from domain.types import CryptoResult
from infra.db.sql_loader import sql

from .base import MarginRepo as Base

_log = logging.getLogger(__name__)


class MarginRepo(Base):
    def _margin_open(
        self, user_id: int, side: str, units: int, price: float, leverage: int, symbol: str
    ) -> CryptoResult:
        """units 口を建てる。預かり額 = 総額 ÷ レバレッジ（切り上げ）を残高から預かり、うちスプレッド分を差し引いた額を担保として記録する。口座の維持率が OPEN_RATIO を下回る建玉は受け付けない。"""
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
            now = self._now()
            exec_price = price
            eb_quote = None
            if self._event_book is not None:
                sign = 1.0 if side == "long" else -1.0
                signed_notional = sign * (units * price / market_mod.UNIT)
                eb_quote = self._event_book.quote_locked(symbol, price, signed_notional, now)
                if eb_quote is not None:
                    exec_price = eb_quote[1].exec_price
            notional = units * exec_price / market_mod.UNIT
            margin = math.ceil(round(notional / leverage, 6))  # 預かり総額（スプレッド込み）
            fee = math.ceil(
                round(notional * self._spread_for(symbol), 6)
            )  # 動的売買スプレッド（#155: PIN 連動。スナイプ防止）。預かり額から差し引く
            net_margin = margin - fee  # 実質担保（スプレッド控除後）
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
            if bal < margin:
                return CryptoResult(
                    False,
                    fail("margin_insufficient_collateral", need=margin, balance=bal),
                    balance=bal,
                )
            prices = {**self._market.latest_prices(), symbol: price}
            after = self._margin_status_locked_for(
                gid, user_id, prices, add=(side, symbol, notional, net_margin), jump=self._jump_map()
            )
            if after["ratio"] is not None and after["ratio"] < market_mod.OPEN_RATIO:
                return CryptoResult(
                    False,
                    fail("margin_ratio_too_low", ratio=after["ratio"], open_ratio=market_mod.OPEN_RATIO),
                    balance=bal,
                )
            if eb_quote is not None and self._event_book is not None:
                self._event_book.save_state_locked(eb_quote[0], eb_quote[1].next_state)
            name = market_mod.BY_KEY[symbol].name
            self._account.apply(
                gid,
                user_id,
                -net_margin,
                f"{name}{label}担保:{market_mod.lots(units)}@{market_mod.fmt(exec_price)}（{leverage}倍）",
                kind="margin_deposit",
            )
            if fee > 0:  # 動的スプレッドは預かり額から差し引き、帝愛銀行の収入とする（往復で取られる・#155）
                self._account.apply(gid, user_id, -fee, f"{name}{label}の売買スプレッド", kind="margin_spread")
                self._bank.bank_income_for(gid, fee, now)
            self._conn.execute(
                sql("margin/queries", "upsert_position"),
                (gid, user_id, symbol, side, units, notional, net_margin),
            )
            return CryptoResult(
                True, units=units, money=margin, balance=self._account.raw_balance(gid, user_id), price=exec_price
            )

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
            sql("margin/queries", "get_position_with_fee"),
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
        exec_price = price
        if not fee_free and self._event_book is not None:
            close_sign = -1.0 if side == "long" else 1.0
            signed_notional = close_sign * (units * price / market_mod.UNIT)
            eb_hit = self._event_book.apply_flow_locked(symbol, price, signed_notional, self._now())
            if eb_hit is not None:
                exec_price = eb_hit[1].exec_price
        pnl = market_mod.margin_pnl(side, units, part_entry, exec_price)
        spread = 0.0 if fee_free else self._spread_for(symbol)
        fee = math.ceil(round(units * exec_price / market_mod.UNIT * spread, 6))  # 動的スプレッド（#155）
        net_before_tax = part_margin + pnl - unpaid_int - fee
        payout_gross = max(0, net_before_tax)
        paid_fee_now = min(unpaid_int, max(0, part_margin + pnl)) if unpaid_int > 0 else 0
        remaining_fee_claim = max(0, unpaid_int - paid_fee_now)
        if paid_fee_now > 0:
            self._bank.bank_income_for(guild_id, paid_fee_now, self._now())
        if fee > 0:
            self._bank.bank_income_for(guild_id, min(fee, max(0, part_margin + pnl - paid_fee_now)), self._now())
        net_pnl = pnl - unpaid_int - fee  # 課税対象は、未払い金利とスプレッドを控除した純利益（#467）
        margin_taxable = taxable and market_mod.is_taxable_category("margin")
        if payout_gross:
            self._account.apply(
                guild_id,
                user_id,
                payout_gross,
                f"{label}:{market_mod.lots(units)}@{market_mod.fmt(exec_price)}",
                kind="margin_close",
                pnl=("margin_close_pnl", net_pnl, margin_taxable, "margin", None),
            )
        else:
            self._account.record_pnl(
                guild_id,
                user_id,
                "margin_close_pnl",
                net_pnl,
                taxable=margin_taxable,
                ref_type="margin",
            )
        tax = 0
        payout = max(0, payout_gross - tax)
        if whole:
            self._conn.execute(
                sql("margin/queries", "delete_position"),
                (guild_id, user_id, symbol, side),
            )
        else:
            self._conn.execute(
                sql("margin/queries", "reduce_position"),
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
            price=exec_price,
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
            uids = {r["user_id"] for r in self._all(sql("margin/queries", "list_position_user_ids"), (gid,))}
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
