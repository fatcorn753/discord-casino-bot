"""証券の市場価格・ストップ高安・チャート掲示。"""

from collections.abc import Callable, Sequence
from typing import cast

from domain import market as market_mod
from domain import schedule_order as sched_mod
from domain.errors import Failure, Outcome, fail
from domain.market import DEFAULT
from domain.ports.contracts import ChartBoardRow, ChartPostRow, PricePoint, ScheduledOrderRow
from domain.ports.repos import IMarketDataRepo
from infra.db.base import EcoDb, ScopedRepo

CorporateActionHook = Callable[[str, str, int, float], None]

# 予約注文の実行中クレーム（#466）: status の CHECK 制約を変えずに排他するため、
# result_msg に一時的なマーカーを記録する。未約定注文の一覧 UI は result_msg を表示しないため不可視。
_CLAIM_PREFIX = "claim:"
# クレームのリース秒数。実行中にプロセスが落ちてマーカーが残っても、この時間が過ぎれば再クレームしてやり直す
_CLAIM_LEASE_SECONDS = 300.0


class MarketDataRepo(ScopedRepo, IMarketDataRepo):
    """銘柄の価格履歴・理論価格・張り付き状態・チャート投稿管理。"""

    def __init__(
        self,
        db: EcoDb,
        *,
        corporate_action_hooks: Sequence[CorporateActionHook] = (),
        guild_id: int = 0,
        strict: bool = False,
    ) -> None:
        super().__init__(db, guild_id, strict)
        self._corporate_action_hooks = tuple(corporate_action_hooks)

    def market_latest(self, symbol: str = DEFAULT) -> PricePoint | None:
        """いまの価格 (時刻, 価格, 出来事)。まだ無ければ None。時計が戻っても、最後に記録した行を最新とする。"""
        with self._lock:
            # +symbol は、索引を使わせない印。索引で絞ると、その銘柄の全行を並べ替えてから1行を取るので遅い。
            # 新しい行から順に見れば、数行で見つかる（どの銘柄も、毎回いっしょに記録するため）
            r = self._one(
                "SELECT ts, price, event FROM market_prices WHERE +symbol=? ORDER BY rowid DESC LIMIT 1", (symbol,)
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
            self._conn.execute(
                "UPDATE market_prices SET price = ROUND(price * ?, 2) WHERE symbol = ?",
                (price_mult, symbol),
            )
            self._conn.execute(
                "UPDATE market_fair SET fair = ROUND(fair * ?, 2) WHERE symbol = ?",
                (price_mult, symbol),
            )
            for hook in self._corporate_action_hooks:
                hook(symbol, kind, ratio, current_price)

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

    # ------------------------------ 時間指定（予約）注文（#438） ------------------------------ #
    def scheduled_order_create(
        self,
        guild_id: int,
        user_id: int,
        channel_id: int,
        action: str,
        symbol: str,
        amount: int,
        leverage: int,
        execute_at: float,
        now: float,
    ) -> Outcome[ScheduledOrderRow]:
        with self._db.tx():
            cnt = int(
                self._scalar(
                    "SELECT COUNT(*) FROM scheduled_orders WHERE guild_id=? AND user_id=? AND status='pending'",
                    (guild_id, user_id),
                )
                or 0
            )
            if cnt >= sched_mod.MAX_PENDING:
                return False, fail("schedule_limit", max=sched_mod.MAX_PENDING)
            cur = self._conn.execute(
                "INSERT INTO scheduled_orders "
                "(guild_id, user_id, channel_id, action, symbol, amount, leverage, execute_at, status, result_msg, created) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', '', ?)",
                (guild_id, user_id, channel_id, action, symbol, amount, leverage, execute_at, now),
            )
            row = self._one("SELECT * FROM scheduled_orders WHERE id=?", (cur.lastrowid,))
            assert row is not None
            return True, cast("ScheduledOrderRow", row)

    def scheduled_orders_for_user(self, guild_id: int, user_id: int) -> list[ScheduledOrderRow]:
        with self._lock:
            return cast(
                "list[ScheduledOrderRow]",
                self._all(
                    "SELECT * FROM scheduled_orders WHERE guild_id=? AND user_id=? AND status='pending' "
                    "ORDER BY execute_at ASC, id ASC",
                    (guild_id, user_id),
                ),
            )

    def _claimed_at(self, result_msg: str) -> float | None:
        """result_msg が実行中クレームのマーカーなら、その時刻を返す（マーカーでなければ None）。"""
        if not result_msg.startswith(_CLAIM_PREFIX):
            return None
        try:
            return float(result_msg[len(_CLAIM_PREFIX) :])
        except ValueError:
            return None

    def scheduled_order_cancel(self, guild_id: int, user_id: int, order_id: int) -> bool:
        with self._db.tx():
            row = self._one(
                "SELECT status, result_msg FROM scheduled_orders WHERE id=? AND guild_id=? AND user_id=?",
                (order_id, guild_id, user_id),
            )
            if row is None or row["status"] != "pending":
                return False
            msg = str(row["result_msg"] or "")
            claimed_at = self._claimed_at(msg)
            if claimed_at is not None and self._now() - claimed_at < _CLAIM_LEASE_SECONDS:
                return False  # いま約定処理がクレーム中。約定後の 'cancelled' を防ぐ
            cur = self._conn.execute(
                "UPDATE scheduled_orders SET status='cancelled', result_msg='' "
                "WHERE id=? AND status='pending' AND result_msg=?",
                (order_id, msg),
            )
            return cur.rowcount > 0

    def scheduled_orders_due(self, now: float) -> list[ScheduledOrderRow]:
        """約定時刻に達した予約注文を、排他クレームして返す（#466）。

        1 つの tx 内で 'pending' の行の result_msg をクレームマーカーに条件付き更新し、
        更新できた行だけを返す。ほかの実行がクレーム中（リース内のマーカーあり）の注文は返さない。
        リースを過ぎたマーカーはクラッシュの取り残しとみなし、再クレームする。
        """
        with self._db.tx():
            rows = self._all(
                "SELECT * FROM scheduled_orders WHERE status='pending' AND execute_at <= ? "
                "ORDER BY execute_at ASC, id ASC",
                (now,),
            )
            claimed: list[ScheduledOrderRow] = []
            for r in rows:
                msg = str(r["result_msg"] or "")
                claimed_at = self._claimed_at(msg)
                if claimed_at is not None and now - claimed_at < _CLAIM_LEASE_SECONDS:
                    continue  # ほかの実行がクレーム中
                token = f"{_CLAIM_PREFIX}{now}"
                cur = self._conn.execute(
                    "UPDATE scheduled_orders SET result_msg=? WHERE id=? AND status='pending' AND result_msg=?",
                    (token, r["id"], msg),
                )
                if cur.rowcount > 0:
                    claimed.append(cast("ScheduledOrderRow", {**r, "result_msg": token}))
            return claimed

    def scheduled_order_finish(self, order_id: int, status: str, result_msg: str) -> None:
        """クレームした注文の完了更新。クレームマーカーが付いた 'pending' の行だけを確定する。"""
        with self._db.tx():
            self._conn.execute(
                "UPDATE scheduled_orders SET status=?, result_msg=? "
                "WHERE id=? AND status='pending' AND result_msg LIKE ?",
                (status, result_msg[:300], order_id, f"{_CLAIM_PREFIX}%"),
            )
