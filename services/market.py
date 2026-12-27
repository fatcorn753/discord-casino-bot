"""証券・債券・オプション市場のアプリケーションサービス（価格進行・集計・スナップショット）。"""

import logging
import random
from collections.abc import Mapping
from typing import Any

from domain import bonds, earnings, market, market_events, rumor
from domain import options as opt
from domain import schedule_order as sched_mod
from domain.earnings import MemoInfo
from domain.errors import Failure, Outcome
from domain.options import name_of
from domain.ports.clock import IClock
from domain.ports.contracts import (
    BondQuote,
    ChartBoardRow,
    ChartPostRow,
    EarningsAnnouncement,
    EarningsAnnounceRow,
    EarningsRow,
    HoldingsSnapshot,
    InsiderStock,
    MarginPosition,
    MarginRateQuote,
    MarginStatus,
    MarketEventRow,
    OptionBuyResult,
    OptionRow,
    OptionWriteResult,
    PricePoint,
    ScheduledOrderRow,
    SpotHolding,
)
from domain.ports.repos import (
    IBankRepo,
    IBondRepo,
    ICryptoRepo,
    IEarningsRepo,
    IMarginRepo,
    IMarketDataRepo,
    IMarketEventRepo,
    IOptionRepo,
)
from domain.types import CryptoResult

_log = logging.getLogger(__name__)


class MarketService:
    """市場価格の進行・ボラティリティ/決算更新・保有スナップショットを提供する。"""

    def __init__(
        self,
        market_data: IMarketDataRepo,
        market_events_repo: IMarketEventRepo,
        earnings_repo: IEarningsRepo,
        crypto: ICryptoRepo,
        margin: IMarginRepo,
        bonds_repo: IBondRepo,
        options_repo: IOptionRepo,
        clock: IClock,
        bank: IBankRepo | None = None,
        event_book: Any | None = None,
    ) -> None:
        self._market = market_data
        self._market_events = market_events_repo
        self._earnings = earnings_repo
        self._crypto = crypto
        self._margin = margin
        self._bonds = bonds_repo
        self._options = options_repo
        self.clock = clock
        self._bank = bank
        self._event_book = event_book

    def latest_price(self, symbol: str = market.DEFAULT) -> float:
        latest = self._market.market_latest(symbol)
        if latest is None:
            start = market.BY_KEY[symbol].start
            self._market.market_set(self.clock.now_ts(), start, 0, symbol)
            return start
        return latest[1]

    def latest_prices(self) -> dict[str, float]:
        return {s.key: self.latest_price(s.key) for s in market.SYMBOLS}

    def risk_free_per_day(self, guild_id: int) -> float:
        """指定サーバーの現在の短期無リスク金利 r_t（1日あたり連続複利。#312）。"""
        if self._bank is None:
            return market.BASE_RISK_FREE_PER_DAY
        return self._bank.risk_free_per_day_for(guild_id, self.clock.now_ts())

    def day_reference(self, now: float) -> dict[str, float]:
        """値幅制限の基準になる約24時間前の価格 {銘柄: 価格}。"""
        out: dict[str, float] = {}
        for sym in market.SYMBOLS:
            hist = self._market.market_history(now - 86400, sym.key)
            if hist:
                out[sym.key] = hist[0][1]
        return out

    def step_prices(self, earnings_results: list[EarningsRow], rng: random.Random) -> tuple[dict[str, float], int]:
        """全銘柄の価格を1ステップ進め、(新価格辞書, 有事フラグ) を返す。平時の噂（#155）の抽選・発動もここで行う。"""
        current = self.latest_prices()
        fair = {k: self._market.market_fair_get(k) or p for k, p in current.items()}
        last_ts = max((self._market.market_latest(k) or (0,))[0] for k in current)
        now = self.clock.now_ts()
        announced = self._market_events.event_step(now, rng)
        if announced is not None:
            _log.info(
                f"ボラティリティ予告: {announced['symbol']} {market_events.LEAD_MIN}分後から{market_events.DURATION_MIN}分"
            )
        rumor_new = self._market_events.rumor_step(now, rng)
        if rumor_new is not None:
            _log.info(f"噂が漏れ始めた: {rumor_new['symbol']}（発動時刻は非公開・#155）")
        self._earnings.earnings_ensure(now, self.clock.offset_hours())
        rf = self._bank.global_risk_free_per_day() if self._bank is not None else market.BASE_RISK_FREE_PER_DAY
        new_fair, event = market.next_prices(fair, rng, self._market_events.vol_multipliers(now), risk_free_per_day=rf)
        for r in self._market_events.rumor_jumps_due(now):  # 噂の発動（#155）。本物ならジャンプ、空騒ぎなら動かない
            if r["real"]:
                hit = new_fair[r["symbol"]] * rumor.jump_factor(r["direction"], r["size"])
                new_fair[r["symbol"]] = min(market.MAX_PRICE, max(market.MIN_PRICE, round(hit, 2)))
                _log.info(f"噂が本物だった: {r['symbol']} がジャンプ（向き {r['direction']}・大きさ {r['size']}）")
        for r in self._earnings.earnings_release_due(now):
            hit = new_fair[r["symbol"]] * earnings.factor(r["direction"], r["size"])
            new_fair[r["symbol"]] = min(market.MAX_PRICE, max(market.MIN_PRICE, round(hit, 2)))
            earnings_results.append(r)
        ref = self.day_reference(now)
        new = {k: round(v, 2) for k, v in market.limit_to_day(new_fair, ref).items()}
        pins = market.pin_states(new_fair, ref)
        ts = max(self.clock.now_ts(), last_ts + 0.001)
        for key, p in new.items():
            pin = pins.get(key, 0)
            self._market.market_set(ts, p, event, key)
            self._market.market_fair_set(key, new_fair[key], pin, ts)
            action = market.corporate_action_for(key, p, pin)
            if action is not None:
                self._market.apply_corporate_action(key, action.kind, action.ratio, p)
                new[key] = round(p * action.price_mult, 2)
                _log.info(f"コーポレートアクション実行: {key} {action.kind} (ratio={action.ratio}) {p} -> {new[key]}")
        return new, event

    def histories(self, minutes: int, now: float | None = None) -> dict[str, list[PricePoint]]:
        now = self.clock.now_ts() if now is None else now
        since = now - minutes * 60
        return {s.key: self._market.market_history(since, s.key) for s in market.SYMBOLS}

    def positions(self, guild_id: int, uid: int) -> list[tuple[str, str]]:
        """決済可能な持ち物 [(コード, 表示ラベル), ...]。現物・信用は割合で、オプション・債券は全部だけ決済できる。"""
        crypto_g = self._crypto.for_guild(guild_id)
        margin_g = self._margin.for_guild(guild_id)
        options_g = self._options.for_guild(guild_id)
        bonds_g = self._bonds.for_guild(guild_id)
        out: list[tuple[str, str]] = []
        for symbol, _units, _cost in crypto_g.holdings(uid):
            out.append((f"spot:{symbol}", f"{market.BY_KEY[symbol].emoji} {market.BY_KEY[symbol].name} 現物"))
        for side, symbol, *_ in margin_g.margin_positions(uid):
            name = market.BY_KEY[symbol]
            out.append((f"{side}:{symbol}", f"{name.emoji} {name.name} {market.SIDE_NAME[side]}"))
        for r in options_g.option_list(uid)["active"]:
            short = r["side"] == "short"
            icon = "🎰" if short else opt.KINDS[r["kind"]][1]
            out.append((f"opt:{r['id']}", f"{icon} {name_of(r)} #{r['id']} {'買い戻し' if short else '売却'}"))
        for r in bonds_g.bond_list(uid)["active"]:
            k = bonds.KINDS[r["kind"]]
            if k.sellable:
                out.append((f"bond:{r['id']}", f"{k.emoji} {k.name} #{r['id']} 売却"))
        return out

    def holdings_snapshot(self, guild_id: int, uid: int, rng: random.Random) -> HoldingsSnapshot:
        """保有画面表示用に満期債券・オプションを決済したうえで全保有スナップショットを返す。"""
        now = self.clock.now_ts()
        crypto_g = self._crypto.for_guild(guild_id)
        margin_g = self._margin.for_guild(guild_id)
        bonds_g = self._bonds.for_guild(guild_id)
        options_g = self._options.for_guild(guild_id)
        bonds_g.bond_settle(now, rng)
        options_g.option_settle(now)
        prices = self.latest_prices()
        options = options_g.option_list(uid)
        spots = {symbol: (units, cost) for symbol, units, cost in crypto_g.holdings(uid)}
        margins = {
            (side, symbol): (units, entry, margin)
            for side, symbol, units, entry, margin in margin_g.margin_positions(uid)
        }
        bond_data = bonds_g.bond_list(uid)
        option_quotes = {
            r["id"]: (
                options_g.option_close_cost(r, now, prices)
                if r["side"] == "short"
                else options_g.option_value(r, now, prices)
            )
            for r in options["active"]
        }
        bond_quotes = {
            r["id"]: bonds_g.bond_price(r, now) for r in bond_data["active"] if bonds.KINDS[r["kind"]].sellable
        }
        margin_status = margin_g.margin_status(uid, prices) if margins else None
        margin_unpaid = margin_g.margin_unpaid_fees(uid)
        margin_rates = margin_g.margin_rates_info(now)
        exec_prices = {
            ("spot", symbol): self.expected_price(symbol, prices[symbol], units, -1)
            for symbol, (units, _cost) in spots.items()
        } | {
            (side, symbol): self.expected_price(symbol, prices[symbol], units, 1 if side == "short" else -1)
            for (side, symbol), (units, _entry, _margin) in margins.items()
        }
        return {
            "prices": prices,
            "spots": spots,
            "margins": margins,
            "options": options,
            "bond_data": bond_data,
            "option_quotes": option_quotes,
            "bond_quotes": bond_quotes,
            "margin_status": margin_status,
            "margin_unpaid": margin_unpaid,
            "margin_rates": margin_rates,
            "exec_prices": exec_prices,
            "spreads": {symbol: self.trade_spread_rate(symbol) for symbol in spots},
        }

    # ------------------------------ 定時処理・チャート掲示（Cog の tick から） ------------------------------ #
    def accrue_and_losscut(self, now: float, prices: dict[str, float]) -> list[tuple[int, int, str, str, int]]:
        """信用取引の金利を付け、維持率を割った建玉を強制決済する。決済した (guild, user, symbol, side, loss) の一覧。"""
        self._margin.margin_interest(now)
        return self._margin.margin_losscut(prices)

    def prune(self, before: float) -> None:
        """古い価格の記録・チャート掲示の記録・解決済みイベント板の記録を消す。"""
        self._market.market_prune(before)
        self._market.prune_chart_posts(before)
        if self._event_book is not None:
            self._event_book.prune(self.clock.now_ts())

    def event_book_quote(self, symbol: str, spot: float, signed_notional: float) -> Any | None:
        """イベント擬似板の読み取り専用見積もり（#441）。イベント外なら None。"""
        if self._event_book is None:
            return None
        return self._event_book.quote(symbol, spot, signed_notional, self.clock.now_ts())

    def expected_price(self, symbol: str, price: float, units: int, sign: int) -> float:
        """units 口をいま売買したときの約定価格の見込み（sign: 買い +1 / 売り -1）。決算・噂の間は市況の価格からずれる。"""
        hit = self.event_book_quote(symbol, price, sign * units * price / market.UNIT)
        return price if hit is None else hit[1].exec_price

    def event_book_spot_buy_quote(self, symbol: str, spot: float, amount: int) -> Any | None:
        """イベント擬似板を使った現物買いの読み取り専用見積もり（#441）。イベント外なら None。"""
        if self._event_book is None:
            return None
        spread = self.trade_spread_rate(symbol)
        return self._event_book.spot_buy_quote(symbol, spot, amount, spread, self.clock.now_ts())

    def settle_maturities(self, guild_id: int, now: float, rng: random.Random) -> None:
        """満期の債券の入金・倒産抽選と、満期のオプションの決済。"""
        self._bonds.for_guild(guild_id).bond_settle(now, rng)
        self._options.for_guild(guild_id).option_settle(now)

    def market_history(self, since: float, symbol: str) -> list[PricePoint]:
        return self._market.market_history(since, symbol)

    def market_pin(self, symbol: str) -> int:
        return self._market.market_pin(symbol)

    def market_events(self, now: float) -> list[MarketEventRow]:
        return self._market_events.market_events(now)

    def option_events(self, now: float) -> list[Any]:
        """オプションの値付けに含める出来事（ボラティリティ予告 + 満期までの決算ジャンプ + 各銘柄の情報漏洩度 π・#155）。"""
        pins = [{"symbol": k, "pin": v} for k, v in self._market_events.pin_map(now).items()]
        return (
            list(self._market_events.market_events(now))
            + list(self._earnings.earnings_jumps(now, opt.OPTION_HOURS * 3600))
            + pins
        )

    def rumors(self, now: float) -> list:
        """漏れている噂と直近の噂（#155）。表示用（発動時刻は出さない）。"""
        return self._market_events.rumors(now)

    def pin_map(self, now: float) -> dict[str, float]:
        """銘柄ごとの情報漏洩度 π（#155）。"""
        return self._market_events.pin_map(now)

    def trade_spread_rate(self, symbol: str) -> float:
        """その銘柄のいまの動的売買スプレッド率（0.0〜。#155）。"""
        now = self.clock.now_ts()
        return rumor.trade_spread_rate(self._market_events.pin_map(now).get(symbol, 0.0))

    def trade_spread_pct(self, symbol: str) -> float:
        """その銘柄のいまの動的売買スプレッド（％表示用。0なら出さない）。"""
        return self.trade_spread_rate(symbol) * 100

    def earnings_margin_jump(self, now: float) -> dict[str, float]:
        """クロスマージンに織り込まれている決算ジャンプ分散 {銘柄: jump}（告知後の対象銘柄・#155）。"""
        return self._earnings.earnings_margin_jump(now)

    def earnings_upcoming(self, now: float) -> EarningsAnnouncement | None:
        return self._earnings.earnings_upcoming(now)

    def earnings_to_announce(self, now: float) -> list[EarningsAnnounceRow]:
        return self._earnings.earnings_to_announce(now)

    # ------------------------------ 裏情報メモ（#155） ------------------------------ #
    def insider_stock(self, guild_id: int) -> InsiderStock | None:
        return self._earnings.for_guild(guild_id).insider_stock(self.clock.now_ts())

    def insider_price(self, guild_id: int) -> int | None:
        """週1決算メモの、次の1枚のオークション価格（売れた枚数で逓増）。"""
        return self._earnings.for_guild(guild_id).insider_price(self.clock.now_ts())

    def insider_buy(self, guild_id: int, user_id: int) -> Outcome[MemoInfo]:
        return self._earnings.for_guild(guild_id).insider_buy(user_id, self.clock.now_ts())

    def rumor_stock(self, guild_id: int) -> InsiderStock | None:
        return self._earnings.for_guild(guild_id).rumor_stock(self.clock.now_ts())

    def rumor_price(self, guild_id: int, capacity: float) -> int | None:
        """平時の噂メモのいまの値段（サーモスタットの長期規模 E × 基準割合 × 残り在庫の逓増）。"""
        return self._earnings.for_guild(guild_id).rumor_price(self.clock.now_ts(), capacity)

    def rumor_buy(self, guild_id: int, user_id: int, capacity: float) -> Outcome[MemoInfo]:
        """平時の噂メモを買う。価格はリポジトリが tx 内で capacity から再計算する。"""
        return self._earnings.for_guild(guild_id).rumor_buy(user_id, self.clock.now_ts(), capacity)

    def crypto_holders(self, guild_id: int, rows: int, symbol: str) -> list[tuple[int, int, int]]:
        return self._crypto.for_guild(guild_id).crypto_holders(rows, symbol)

    def short_holders(self, guild_id: int, rows: int, symbol: str) -> list[tuple[int, int, int]]:
        return self._margin.for_guild(guild_id).short_holders(rows, symbol)

    def margin_cut_map(self, guild_id: int, prices: dict[str, float]) -> list[tuple[str, str, float, int]]:
        return self._margin.for_guild(guild_id).margin_cut_map(prices)

    def live_chart_posts(self) -> list[ChartPostRow]:
        return self._market.live_chart_posts()

    def swap_chart_post(
        self, channel_id: int, message_id: int, guild_id: int, period: str, now: float, symbol: str
    ) -> int | None:
        return self._market.swap_chart_post(channel_id, message_id, guild_id, period, now, symbol)

    def end_chart_post(self, channel_id: int) -> None:
        self._market.end_chart_post(channel_id)

    def delete_chart_post(self, channel_id: int) -> None:
        self._market.delete_chart_post(channel_id)

    def delete_guild_chart_posts(self, guild_id: int) -> None:
        self._market.delete_guild_chart_posts(guild_id)

    def list_chart_boards(self) -> list[ChartBoardRow]:
        return self._market.list_chart_boards()

    def delete_chart_board(self, guild_id: int) -> None:
        self._market.delete_chart_board(guild_id)

    # ------------------------------ 現物 ------------------------------ #
    def crypto_holding(self, guild_id: int, uid: int, symbol: str) -> SpotHolding:
        return self._crypto.for_guild(guild_id).crypto_holding(uid, symbol)

    def crypto_buy(self, guild_id: int, uid: int, amount: int, price: float, symbol: str) -> CryptoResult:
        return self._crypto.for_guild(guild_id).crypto_buy(uid, amount, price, symbol)

    def crypto_sell(self, guild_id: int, uid: int, units: int | None, price: float, symbol: str) -> CryptoResult:
        return self._crypto.for_guild(guild_id).crypto_sell(uid, units, price, symbol)

    # ------------------------------ 信用取引 ------------------------------ #
    def margin_position(self, guild_id: int, uid: int, symbol: str, side: str) -> MarginPosition:
        return self._margin.for_guild(guild_id).margin_position(uid, symbol, side)

    def margin_open(
        self, guild_id: int, uid: int, side: str, units: int, price: float, leverage: int, symbol: str
    ) -> CryptoResult:
        """side が "short" なら空売り、それ以外は信用買いを建てる。"""
        repo = self._margin.for_guild(guild_id)
        return (repo.short_open if side == "short" else repo.long_open)(uid, units, price, leverage, symbol)

    def margin_close(
        self, guild_id: int, uid: int, side: str, units: int | None, price: float, symbol: str
    ) -> CryptoResult:
        return self._margin.for_guild(guild_id).margin_close(uid, side, units, price, symbol)

    def margin_status(self, guild_id: int, uid: int, prices: Mapping[str, float]) -> MarginStatus:
        return self._margin.for_guild(guild_id).margin_status(uid, prices)

    def margin_rates_info(self, guild_id: int, now: float | None = None) -> MarginRateQuote:
        ts = self.clock.now_ts() if now is None else now
        return self._margin.for_guild(guild_id).margin_rates_info(ts)

    # ------------------------------ オプション ------------------------------ #
    def option_buy_quote(
        self,
        guild_id: int,
        kind: str,
        symbol: str,
        amount: int,
        *,
        symbol2: str | None = None,
        strike_pct: float | None = None,
    ) -> tuple[Failure | None, float, int, int]:
        """オプション買いの確認画面用見積もり（イベント擬似板込み・#441）。"""
        repo = self._options.for_guild(guild_id)
        quote_fn = getattr(repo, "option_buy_quote", None)
        if quote_fn is not None:
            return quote_fn(kind, symbol, amount, self.clock.now_ts(), symbol2=symbol2, strike_pct=strike_pct)
        # スタブ/モック環境向けフォールバック
        now = self.clock.now_ts()
        price = self.latest_price(symbol)
        seconds = opt.OPTION_HOURS * 3600
        events = self.option_events(now)
        rf = self.risk_free_per_day(guild_id)
        if kind == opt.PAIR and symbol2 is not None:
            per = opt.pair_ask_rate(symbol, symbol2, seconds, now, events, risk_free_per_day=rf)
            strike = price
        else:
            strike = opt.strike_for(kind, price, opt.default_strike_pct(symbol) if strike_pct is None else strike_pct)
            per = opt.ask_per_unit(kind, symbol, price, strike, seconds, now, events, risk_free_per_day=rf)
        ok_units, quoted = opt.units_for_budget(amount, per)
        if not ok_units:
            assert isinstance(quoted, Failure)
            return quoted, strike, 0, 0
        assert isinstance(quoted, int)
        import math

        return None, strike, quoted, math.ceil(round(quoted * per, 6))

    def option_buy(
        self,
        guild_id: int,
        uid: int,
        kind: str,
        symbol: str,
        amount: int,
        *,
        symbol2: str | None = None,
        strike_pct: float | None = None,
    ) -> Outcome[OptionBuyResult]:
        return self._options.for_guild(guild_id).option_buy(
            uid, kind, symbol, amount, self.clock.now_ts(), symbol2=symbol2, strike_pct=strike_pct
        )

    def option_write_quote(
        self,
        guild_id: int,
        kind: str,
        symbol: str,
        amount: int,
        *,
        strike_pct: float | None = None,
    ) -> tuple[Failure | None, float, int, int, int, str | None]:
        """オプション売りの確認画面用見積もり（イベント擬似板込み・#441）。"""
        repo = self._options.for_guild(guild_id)
        quote_fn = getattr(repo, "option_write_quote", None)
        if quote_fn is not None:
            return quote_fn(kind, symbol, amount, self.clock.now_ts(), strike_pct=strike_pct)
        import math

        now = self.clock.now_ts()
        price = self.latest_price(symbol)
        seconds = opt.OPTION_HOURS * 3600
        events = self.option_events(now)
        rf = self.risk_free_per_day(guild_id)
        strike = opt.strike_for(kind, price, opt.default_strike_pct(symbol) if strike_pct is None else strike_pct)
        per_margin = opt.margin_per_unit(kind, symbol, price, strike, seconds, now, events)
        ok_units, quoted = opt.units_for_budget(amount, per_margin)
        if not ok_units:
            assert isinstance(quoted, Failure)
            return quoted, strike, 0, 0, 0, None
        assert isinstance(quoted, int)
        bid = opt.bid_per_unit(kind, symbol, price, strike, seconds, now, events, risk_free_per_day=rf)
        elevation = opt.margin_elevation_kind(kind, symbol, price, strike, seconds, now, events)
        return (
            None,
            strike,
            quoted,
            math.ceil(round(quoted * per_margin, 6)),
            max(0, int(bid * quoted)),
            elevation,
        )

    def option_write(
        self, guild_id: int, uid: int, kind: str, symbol: str, amount: int, *, strike_pct: float | None = None
    ) -> Outcome[OptionWriteResult]:
        return self._options.for_guild(guild_id).option_write(
            uid, kind, symbol, amount, self.clock.now_ts(), strike_pct=strike_pct
        )

    def option_settle(self, guild_id: int, now: float) -> None:
        self._options.for_guild(guild_id).option_settle(now)

    def active_options(self, guild_id: int, uid: int) -> list[OptionRow]:
        return self._options.for_guild(guild_id).option_list(uid)["active"]

    def option_close_cost(self, guild_id: int, row: OptionRow, now: float, prices: dict[str, float]) -> int:
        return self._options.for_guild(guild_id).option_close_cost(row, now, prices)

    def option_value(self, guild_id: int, row: OptionRow, now: float, prices: dict[str, float]) -> int:
        return self._options.for_guild(guild_id).option_value(row, now, prices)

    def option_sell(self, guild_id: int, uid: int, option_id: int) -> Outcome[int]:
        return self._options.for_guild(guild_id).option_sell(uid, option_id, self.clock.now_ts())

    # ------------------------------ 債券 ------------------------------ #
    def bond_settle(self, guild_id: int, now: float, rng: random.Random) -> None:
        self._bonds.for_guild(guild_id).bond_settle(now, rng)

    def bond_buy(self, guild_id: int, uid: int, kind: str, amount: int, now: float) -> Outcome[str]:
        return self._bonds.for_guild(guild_id).bond_buy(uid, kind, amount, now)

    def bond_quote(self, guild_id: int, kind: str, amount: int, now: float) -> BondQuote:
        return self._bonds.for_guild(guild_id).bond_quote(kind, amount, now)

    def bond_cancel(self, guild_id: int, uid: int, bond_id: int) -> Outcome[int]:
        return self._bonds.for_guild(guild_id).bond_cancel(uid, bond_id)

    # ------------------------------ 時間指定（予約）注文（#438） ------------------------------ #
    def schedule_order(
        self,
        guild_id: int,
        user_id: int,
        channel_id: int,
        action: str,
        symbol: str,
        amount: int,
        leverage: int,
        schedule_text: str,
    ) -> Outcome[ScheduledOrderRow]:
        now = self.clock.now_ts()
        ok, parsed = sched_mod.parse_schedule(schedule_text, now, self.clock.offset_hours())
        if not ok:
            assert isinstance(parsed, Failure)
            return False, parsed
        assert isinstance(parsed, float)
        return self._market.scheduled_order_create(
            guild_id, user_id, channel_id, action, symbol, amount, leverage, parsed, now
        )

    def list_scheduled_orders(self, guild_id: int, user_id: int) -> list[ScheduledOrderRow]:
        return self._market.scheduled_orders_for_user(guild_id, user_id)

    def cancel_scheduled_order(self, guild_id: int, user_id: int, order_id: int) -> bool:
        return self._market.scheduled_order_cancel(guild_id, user_id, order_id)

    def _run_one_scheduled(self, order: ScheduledOrderRow, prices: Mapping[str, float]) -> tuple[bool, str]:
        gid, uid, sym = order["guild_id"], order["user_id"], order["symbol"]
        price = float(prices.get(sym, 0.0))
        if price <= 0 or sym not in market.BY_KEY:
            return False, "銘柄の価格を取得できませんでした。"
        act, amt, lev = order["action"], order["amount"], order["leverage"]
        if act == "buy_spot":
            res = self.crypto_buy(gid, uid, amt, price, sym)
            err = res.reason.code if isinstance(res.reason, Failure) else (res.reason or "購入失敗")
            return res.ok, (f"現物買い約定: {market.lots(res.units)} @ {market.pel(price)}" if res.ok else err)
        if act == "sell_spot":
            held = self.crypto_holding(gid, uid, sym)[0]
            if held <= 0:
                return False, "保有している現物がありません。"
            units = None if amt >= 100 else max(1, held * amt // 100)
            res = self.crypto_sell(gid, uid, units, price, sym)
            err = res.reason.code if isinstance(res.reason, Failure) else (res.reason or "売却失敗")
            return res.ok, (f"現物売り約定: {market.lots(res.units)} @ {market.pel(price)}" if res.ok else err)
        if act in ("margin_long", "margin_short"):
            side = "short" if act == "margin_short" else "long"
            units = int(amt * lev * market.UNIT / price)
            if units <= 0:
                return False, "金額が小さすぎて建てられませんでした。"
            res = self.margin_open(gid, uid, side, units, price, lev, sym)
            err = res.reason.code if isinstance(res.reason, Failure) else (res.reason or "信用注文失敗")
            return res.ok, (
                f"{market.SIDE_NAME[side]}約定: {market.lots(res.units)}（{lev}倍）@ {market.pel(price)}"
                if res.ok
                else err
            )
        side = "short" if act == "margin_close_short" else "long"
        held_margin = self.margin_position(gid, uid, sym, side)[0]
        if held_margin <= 0:
            return False, f"決済する{market.SIDE_NAME[side]}ポジションがありません。"
        units = None if amt >= 100 else max(1, held_margin * amt // 100)
        res = self.margin_close(gid, uid, side, units, price, sym)
        err = res.reason.code if isinstance(res.reason, Failure) else (res.reason or "決済失敗")
        return res.ok, (
            f"{market.SIDE_NAME[side]}決済約定: {market.lots(res.units)} @ {market.pel(price)}" if res.ok else err
        )

    def execute_due_scheduled_orders(
        self, now: float, prices: Mapping[str, float]
    ) -> list[tuple[ScheduledOrderRow, bool, str]]:
        """約定時刻に達した予約注文を実行し、(注文, 成功か, 結果文) のリストを返す。

        対象の注文はリポジトリが排他クレーム済み（#466）。約定処理が例外で終わっても完了更新を
        必ず行い、次回 tick での二重約定を防ぐ。
        """
        out: list[tuple[ScheduledOrderRow, bool, str]] = []
        for order in self._market.scheduled_orders_due(now):
            try:
                ok, msg = self._run_one_scheduled(order, prices)
            except Exception as e:  # 完了更新を必ず行うため、ここでは記録して握りつぶす
                _log.exception("予約注文の約定処理で例外: id=%s", order["id"])
                ok, msg = False, f"約定処理でエラーが発生しました（{type(e).__name__}）。"
            self._market.scheduled_order_finish(order["id"], "executed" if ok else "failed", msg)
            out.append((order, ok, msg))
        return out
