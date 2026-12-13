"""証券の市場価格・ストップ高安・チャート掲示。"""

from domain import market as market_mod
from domain.errors import Failure
from domain.market import DEFAULT
from domain.ports.contracts import ChartBoardRow, ChartPostRow, PricePoint
from domain.ports.repos import IMarketDataRepo
from infra.db.account import AccountCore
from infra.db.base import EcoDb, ScopedRepo


class MarketDataRepo(ScopedRepo, IMarketDataRepo):
    """銘柄の価格履歴・理論価格・張り付き状態・チャート投稿管理。"""

    def __init__(self, db: EcoDb, account: AccountCore | None = None, guild_id: int = 0, strict: bool = False) -> None:
        super().__init__(db, guild_id, strict)
        self._account = account

    def market_latest(self, symbol: str = DEFAULT) -> PricePoint | None:
        """いまの価格 (時刻, 価格, 出来事)。まだ無ければ None。時計が戻っても、最後に記録した行を最新とする。"""
        with self._lock:
            r = self._one(
                "SELECT ts, price, event FROM market_prices WHERE symbol=? ORDER BY rowid DESC LIMIT 1", (symbol,)
            )
            return (r["ts"], r["price"], r["event"]) if r else None

    def latest_prices(self) -> dict[str, float]:
        """いまの全銘柄の価格 {銘柄: 価格}。まだ価格がない銘柄は入らない。"""
        with self._lock:
            return {k: p for k in market_mod.BY_KEY if (p := (self.market_latest(k) or (0, 0, 0))[1])}

    def market_set(self, ts: float, price: float, event: int = 0, symbol: str = DEFAULT) -> None:
        with self._db.tx():
            self._conn.execute(
                "INSERT OR REPLACE INTO market_prices (symbol, ts, price, event) VALUES (?, ?, ?, ?)",
                (symbol, ts, price, event),
            )

    def market_fair_get(self, symbol: str) -> float | None:
        """裏の理論価格。まだ無ければ None。"""
        with self._lock:
            v = self._scalar("SELECT fair FROM market_fair WHERE symbol=?", (symbol,))
            return v if v is not None else None

    def market_fair_set(self, symbol: str, fair: float, pin: int, ts: float) -> None:
        with self._db.tx():
            self._conn.execute(
                "INSERT OR REPLACE INTO market_fair (symbol, fair, pin, ts) VALUES (?, ?, ?, ?)",
                (symbol, fair, pin, ts),
            )

    def market_pin(self, symbol: str) -> int:
        """いま張り付いているか（1 ストップ高 / -1 ストップ安 / 0 なし）。"""
        with self._lock:
            v = self._scalar("SELECT pin FROM market_fair WHERE symbol=?", (symbol,))
            return v if v is not None else 0

    def pin_reason(self, symbol: str, action: str) -> Failure | None:
        """張り付き中で、この売買が約定しないなら Failure を返す。通るなら None。"""
        return market_mod.pin_lock_failure(symbol, self.market_pin(symbol), action)

    def market_history(self, since: float, symbol: str = DEFAULT) -> list[PricePoint]:
        """since（UNIX時間）以降の価格の列 [(時刻, 価格, 出来事), ...]。古い順。"""
        with self._lock:
            return [
                (r["ts"], r["price"], r["event"])
                for r in self._all(
                    "SELECT ts, price, event FROM market_prices WHERE symbol=? AND ts>=? ORDER BY ts", (symbol, since)
                )
            ]

    def market_prune(self, before: float) -> None:
        with self._db.tx():
            self._conn.execute("DELETE FROM market_prices WHERE ts<?", (before,))

    def apply_corporate_action(self, symbol: str, kind: str, ratio: int, current_price: float) -> None:
        """株式分割（1:ratio）または株式併合（ratio:1）を単一トランザクションで一括適用する（#311）。"""
        if ratio < 2 or kind not in ("split", "merge"):
            return
        price_mult = (1.0 / ratio) if kind == "split" else float(ratio)
        with self._db.tx():
            # 1. 価格履歴（24h 基準価格・チャート連続性）と理論価格をスケール
            self._conn.execute(
                "UPDATE market_prices SET price = ROUND(price * ?, 2) WHERE symbol = ?",
                (price_mult, symbol),
            )
            self._conn.execute(
                "UPDATE market_fair SET fair = ROUND(fair * ?, 2) WHERE symbol = ?",
                (price_mult, symbol),
            )

            # 2. 現物保有（crypto）
            if kind == "split":
                self._conn.execute("UPDATE crypto SET units = units * ? WHERE symbol = ?", (ratio, symbol))
            else:
                for r in self._all(
                    "SELECT guild_id, user_id, units, cost FROM crypto WHERE symbol = ? AND units > 0",
                    (symbol,),
                ):
                    units, cost = int(r["units"]), int(r["cost"])
                    new_units, rem = divmod(units, ratio)
                    if rem > 0 and self._account is not None:
                        cash = round(current_price * rem / market_mod.UNIT)
                        if cash > 0:
                            self._account.apply(
                                int(r["guild_id"]),
                                int(r["user_id"]),
                                cash,
                                f"株式併合端数精算:{symbol}",
                                kind="crypto_sell",
                            )
                    if new_units == 0:
                        self._conn.execute(
                            "DELETE FROM crypto WHERE guild_id = ? AND user_id = ? AND symbol = ?",
                            (r["guild_id"], r["user_id"], symbol),
                        )
                    else:
                        new_cost = cost * new_units // units
                        self._conn.execute(
                            "UPDATE crypto SET units = ?, cost = ? WHERE guild_id = ? AND user_id = ? AND symbol = ?",
                            (new_units, new_cost, r["guild_id"], r["user_id"], symbol),
                        )

            # 3. 信用建玉（margin_positions）
            if kind == "split":
                self._conn.execute("UPDATE margin_positions SET units = units * ? WHERE symbol = ?", (ratio, symbol))
            else:
                for r in self._all(
                    "SELECT guild_id, user_id, side, units, entry_value, margin FROM margin_positions WHERE symbol = ?",
                    (symbol,),
                ):
                    units = int(r["units"])
                    entry_val = float(r["entry_value"])
                    margin = int(r["margin"])
                    side = str(r["side"])
                    new_units, rem = divmod(units, ratio)
                    if rem > 0:
                        frac = rem / units
                        rem_entry = entry_val * frac
                        rem_margin = int(margin * frac)
                        rem_val = current_price * rem / market_mod.UNIT
                        pnl = (rem_val - rem_entry) if side == "long" else (rem_entry - rem_val)
                        payout = max(0, round(rem_margin + pnl))
                        if payout > 0 and self._account is not None:
                            self._account.apply(
                                int(r["guild_id"]),
                                int(r["user_id"]),
                                payout,
                                f"株式併合端数精算:{symbol}",
                                kind="margin_close",
                            )
                    if new_units == 0:
                        self._conn.execute(
                            "DELETE FROM margin_positions WHERE guild_id = ? AND user_id = ? AND symbol = ? AND side = ?",
                            (r["guild_id"], r["user_id"], symbol, side),
                        )
                    else:
                        rem_margin = int(margin * (rem / units)) if rem > 0 else 0
                        new_entry = entry_val * (new_units / units)
                        new_margin = max(0, margin - rem_margin)
                        self._conn.execute(
                            "UPDATE margin_positions SET units = ?, entry_value = ?, margin = ? "
                            "WHERE guild_id = ? AND user_id = ? AND symbol = ? AND side = ?",
                            (new_units, new_entry, new_margin, r["guild_id"], r["user_id"], symbol, side),
                        )

            # 4. オプション（有効なもののみ）
            # コール／プットは spot・strike を price_mult 倍、units を逆倍率
            if kind == "split":
                self._conn.execute(
                    "UPDATE options SET spot = ROUND(spot * ?, 2), strike = ROUND(strike * ?, 2), "
                    "units = units * ? WHERE status = 'active' AND symbol = ? AND kind != 'pair'",
                    (price_mult, price_mult, ratio, symbol),
                )
            else:
                for r in self._all(
                    "SELECT id, guild_id, user_id, kind, units, strike FROM options "
                    "WHERE status = 'active' AND symbol = ? AND kind != 'pair'",
                    (symbol,),
                ):
                    units = int(r["units"])
                    new_units = max(1, units // ratio) if units >= ratio else 1
                    rem = units - new_units * ratio if units >= ratio else 0
                    if rem > 0 and self._account is not None:
                        strike = float(r["strike"])
                        intrinsic = (
                            max(0.0, current_price - strike)
                            if r["kind"] == "call"
                            else max(0.0, strike - current_price)
                        )
                        cash = round(intrinsic * rem / market_mod.UNIT)
                        if cash > 0:
                            self._account.apply(
                                int(r["guild_id"]),
                                int(r["user_id"]),
                                cash,
                                f"株式併合オプション端数精算:{symbol}",
                                kind="option_payout",
                            )
                    self._conn.execute(
                        "UPDATE options SET spot = ROUND(spot * ?, 2), strike = ROUND(strike * ?, 2), units = ? "
                        "WHERE id = ?",
                        (price_mult, price_mult, new_units, r["id"]),
                    )

            # ペア・ワラントは units（想定元本ペリカ）不変、該当銘柄側の spot / spot2 のみスケール
            self._conn.execute(
                "UPDATE options SET spot = ROUND(spot * ?, 2) WHERE status = 'active' AND kind = 'pair' AND symbol = ?",
                (price_mult, symbol),
            )
            self._conn.execute(
                "UPDATE option_pairs SET spot2 = ROUND(spot2 * ?, 2) "
                "WHERE symbol2 = ? AND option_id IN (SELECT id FROM options WHERE status = 'active' AND kind = 'pair')",
                (price_mult, symbol),
            )

    def swap_chart_post(
        self, channel_id: int, message_id: int, guild_id: int, period: str, ts: float, symbol: str = DEFAULT
    ) -> int | None:
        """そのチャンネルのチャートを新しいものに入れ替え（更新中にする）、前のメッセージID（無ければ None）を返す。"""
        with self._db.tx():
            prev = self._one("SELECT message_id FROM chart_posts WHERE channel_id=?", (channel_id,))
            self._conn.execute(
                "INSERT INTO chart_posts (channel_id, message_id, guild_id, period, ts, live, symbol) VALUES (?, ?, ?, ?, ?, 1, ?) "
                "ON CONFLICT(channel_id) DO UPDATE SET message_id=excluded.message_id, guild_id=excluded.guild_id, "
                "period=excluded.period, ts=excluded.ts, live=1, symbol=excluded.symbol",
                (channel_id, message_id, guild_id, period, ts, symbol),
            )
            return prev["message_id"] if prev else None

    def live_chart_posts(self) -> list[ChartPostRow]:
        """自動で更新中のチャート。"""
        with self._lock:
            return self._all("SELECT * FROM chart_posts WHERE live=1")

    def end_chart_post(self, channel_id: int) -> None:
        with self._db.tx():
            self._conn.execute("UPDATE chart_posts SET live=0 WHERE channel_id=?", (channel_id,))

    def delete_chart_post(self, channel_id: int) -> None:
        with self._db.tx():
            self._conn.execute("DELETE FROM chart_posts WHERE channel_id=?", (channel_id,))

    def delete_guild_chart_posts(self, guild_id: int) -> None:
        with self._db.tx():
            self._conn.execute("DELETE FROM chart_posts WHERE guild_id=?", (guild_id,))

    def prune_chart_posts(self, before_ts: float) -> None:
        with self._db.tx():
            self._conn.execute("DELETE FROM chart_posts WHERE ts<? AND live=0", (before_ts,))

    def list_chart_boards(self) -> list[ChartBoardRow]:
        with self._lock:
            return self._all("SELECT * FROM chart_boards")

    def delete_chart_board(self, guild_id: int) -> None:
        with self._db.tx():
            self._conn.execute("DELETE FROM chart_boards WHERE guild_id=?", (guild_id,))
