"""定期決算イベントの記録と、裏情報メモ（#155: 共通シグナル化・2階層化・ハイブリッド価格）。数字と抽選は domain/earnings.py・domain/rumor.py。

市場は全サーバー共通なので、決算の予定はサーバーに属さない（表は infra/db/schema/tables.py の earnings、
クエリは infra/db/sql/earnings.sql）。メモは、サーバーごと・人ごと。
"""

import random
from typing import Any, cast

from domain import earnings as ea
from domain import market as market_mod
from domain import rumor as rumor_mod
from domain import shop as shop_mod
from domain.errors import Outcome, fail
from domain.ports.bridges import IBankCashFlow
from domain.ports.contracts import (
    EarningsAnnouncement,
    EarningsAnnounceRow,
    EarningsJump,
    EarningsRow,
    InsiderStock,
    RumorRow,
)
from domain.ports.repos import IEarningsRepo
from infra.db.account import AccountCore
from infra.db.base import EcoDb, ScopedRepo
from infra.db.sql_loader import sql


class EarningsRepo(ScopedRepo, IEarningsRepo):
    """定期決算の予定・裏情報メモ・帝愛市の販売。"""

    def __init__(
        self,
        db: EcoDb,
        account: AccountCore,
        bank: IBankCashFlow,
        guild_id: int = 0,
        strict: bool = False,
    ) -> None:
        super().__init__(db, guild_id, strict)
        self._account = account
        self._bank = bank

    def earnings_ensure(self, now: float, tz_hours: float, rng: random.Random | None = None) -> EarningsRow | None:
        """発表前の決算が無ければ、次の決算を決めて登録する。登録したら、その行を返す。

        登録時に「流出している噂の向き」（leak_hint）も1回だけ決める（#155 の共通シグナル）。
        """
        rng = rng or random.SystemRandom()
        with self._db.tx():
            if self._one(sql("earnings", "exists_unreleased")):
                return None
            p = ea.plan(now, tz_hours, rng)
            self._conn.execute(sql("earnings", "insert_earnings"), p)
            self._conn.execute(sql("earnings", "prune_released"), {"before_ts": now - 30 * 86400})
            return cast("EarningsRow", {**p, "announced": 0, "released": 0})

    def _leak_hint_for(self, ev: dict[str, Any], rng: random.Random) -> int:
        """その決算の「流出している噂の向き」を返す。まだ決まっていなければ（NULL）、ここで1回だけ抽選して保存する（#155）。"""
        if ev.get("leak_hint") is not None:
            return int(ev["leak_hint"])
        hint = ea.memo_direction(ev["direction"], rng, ea.SHOP_TRUTH)
        self._conn.execute(
            "UPDATE earnings SET leak_hint=? WHERE symbol=? AND release_at=?", (hint, ev["symbol"], ev["release_at"])
        )
        return hint

    def earnings_margin_jump(self, now: float) -> dict[str, float]:
        """クロスマージン Σ に織り込む決算ジャンプ分散 {銘柄: ea.margin_jump_variance()}。告知済み・未発表の決算の対象銘柄（#155）。

        告知（月曜9:00）の時点から丸ごと織り込むので、発表直前の建て増し・スナイプでは 5倍などが受け付けられなくなる。
        """
        with self._lock:
            return {
                r["symbol"]: ea.margin_jump_variance()
                for r in self._all(
                    "SELECT symbol FROM earnings WHERE released=0 AND announce_at<=? AND release_at>?",
                    (now, now),
                )
            }

    def earnings_jumps(self, now: float, seconds: float) -> list[EarningsJump]:
        """now から seconds 秒の間に発表がある決算を、オプションの値付け用の形にする（対象・発表の時刻・分散）。方向は入れない。"""
        with self._lock:
            return [
                {"symbol": r["symbol"], "jump_at": r["release_at"], "jump_var": ea.jump_variance()}
                for r in self._all(sql("earnings", "list_jumps"), {"now": now, "until_ts": now + seconds})
            ]

    def earnings_upcoming(self, now: float) -> EarningsAnnouncement | None:
        """みんなに告知ずみの、発表前の決算（対象と時刻だけ。方向と大きさは入れない）。月曜 9:00 までは None。"""
        with self._lock:
            return self._one(sql("earnings", "get_upcoming"), {"now": now})

    def earnings_to_announce(self, now: float) -> list[EarningsAnnounceRow]:
        """告知の時刻を過ぎて、まだ告知していない決算。呼ぶと、告知ずみにする。"""
        with self._db.tx():
            rows = self._all(sql("earnings", "list_to_announce"), {"now": now})
            for r in rows:
                self._conn.execute(
                    sql("earnings", "mark_announced"),
                    {"symbol": r["symbol"], "release_at": r["release_at"]},
                )
            return rows

    def earnings_release_due(self, now: float) -> list[EarningsRow]:
        """発表の時刻を過ぎた決算（まだ発表していないもの）を、発表ずみにして返す。理論価格に反映するのは、呼び出し側。"""
        with self._db.tx():
            rows = self._all(sql("earnings", "list_release_due"), {"now": now})
            for r in rows:
                self._conn.execute(
                    sql("earnings", "mark_released"),
                    {"symbol": r["symbol"], "release_at": r["release_at"]},
                )
            return rows

    def _active_rumor_locked(self, now: float) -> RumorRow | None:
        """いま漏れている噂（market_rumors は市場共通なので直接見る）。なければ None。"""
        return self._one(
            "SELECT * FROM market_rumors WHERE resolved=0 AND leak_ts<=? AND jump_at>? ORDER BY leak_ts LIMIT 1",
            (now, now),
        )

    def earnings_memo(self, user_id: int, now: float, rng: random.Random | None = None) -> ea.MemoInfo | None:
        """デイリーのあとに、確率で届く、裏情報メモ（#155: 週1の決算メモか、平時の噂メモのどちらか1枚まで）。

        - 決算メモ: 発表まで MEMO_LEAD_HOURS 以内の未発表の決算があり、抽選に当たれば届く。向きはその決算の共通シグナル（leak_hint）。
        - 噂メモ: 漏れている噂があり、決算メモの抽選に外れた場合に限り、確率で届く。向きはその噂の共通シグナル（hint）。
        いずれも、同じイベントでは1人1回まで。
        """
        rng = rng or random.SystemRandom()
        with self._db.tx():
            gid = self._g()
            ev = self._one(sql("earnings", "get_next_unreleased"), {"now": now})
            if (
                ev is not None
                and ev["release_at"] - now <= ea.MEMO_LEAD_HOURS * 3600
                and rng.random() < ea.MEMO_PROB
                and not self._one(
                    sql("earnings", "has_memo"),
                    {"symbol": ev["symbol"], "release_at": ev["release_at"], "guild_id": gid, "user_id": user_id},
                )
            ):
                hint = self._leak_hint_for(ev, rng)  # 共通シグナル（複数人で同じ・#155）
                self._conn.execute(
                    sql("earnings", "insert_memo"),
                    {
                        "symbol": ev["symbol"],
                        "release_at": ev["release_at"],
                        "guild_id": gid,
                        "user_id": user_id,
                        "hint": hint,
                    },
                )
                return ea.build_memo(
                    market_mod.BY_KEY[ev["symbol"]].name, hint, ev["release_at"], ea.MEMO_TRUTH, kind="earnings"
                )
            rumor = self._active_rumor_locked(now)
            if rumor is None or rng.random() >= rumor_mod.MEMO_PROB:
                return None
            rkey = {"symbol": rumor["symbol"], "leak_ts": rumor["leak_ts"], "guild_id": gid, "user_id": user_id}
            if self._one(
                "SELECT 1 FROM rumor_memos WHERE symbol=:symbol AND leak_ts=:leak_ts AND guild_id=:guild_id AND user_id=:user_id",
                rkey,
            ):
                return None
            self._conn.execute(
                "INSERT INTO rumor_memos (symbol, leak_ts, guild_id, user_id, hint, ts) "
                "VALUES (:symbol, :leak_ts, :guild_id, :user_id, :hint, :ts)",
                {**rkey, "hint": rumor["hint"], "ts": now},
            )
            return ea.build_memo(
                market_mod.BY_KEY[rumor["symbol"]].name, rumor["hint"], 0.0, rumor_mod.MEMO_TRUTH, kind="rumor"
            )

    def memo_history(self, user_id: int, limit: int = 25) -> list[ea.MemoHistoryEntry]:
        with self._lock:
            gid = self._g()
            rows = self._all(
                "SELECT 'earnings' AS kind, symbol, release_at, hint, price, ts FROM earnings_shop "
                "WHERE guild_id=? AND user_id=? "
                "UNION ALL "
                "SELECT 'rumor' AS kind, symbol, 0.0 AS release_at, hint, price, ts FROM rumor_shop "
                "WHERE guild_id=? AND user_id=? "
                "ORDER BY ts DESC LIMIT ?",
                (gid, user_id, gid, user_id, limit),
            )
            return [
                ea.MemoHistoryEntry(
                    info=ea.build_memo(
                        market_mod.BY_KEY[r["symbol"]].name,
                        r["hint"],
                        r["release_at"],
                        ea.SHOP_TRUTH if r["kind"] == "earnings" else rumor_mod.MEMO_TRUTH,
                        kind=r["kind"],
                    ),
                    price=r["price"],
                    ts=r["ts"],
                )
                for r in rows
            ]

    def insider_stock(self, now: float) -> InsiderStock | None:
        """帝愛市の週1決算メモの在庫。{残り, 全部の数}。発表前の決算が無ければ None（売っていない）。"""
        with self._lock:
            gid = self._g()
            ev = self._one(sql("earnings", "get_next_unreleased_key"), {"now": now})
            if ev is None:
                return None
            sold = self._scalar(
                sql("earnings", "count_shop_sold"),
                {"symbol": ev["symbol"], "release_at": ev["release_at"], "guild_id": gid},
            )
            return {"left": max(0, ea.SHOP_STOCK - sold), "total": ea.SHOP_STOCK}

    def insider_price(self, now: float) -> int | None:
        """週1決算メモの、次の1枚のオークション価格（#155: サーバーで売れた枚数 k に対し base × (1+step)^k、cap で頭打ち）。"""
        with self._lock:
            gid = self._g()
            ev = self._one(sql("earnings", "get_next_unreleased_key"), {"now": now})
            if ev is None:
                return None
            sold = self._scalar(
                sql("earnings", "count_shop_sold"),
                {"symbol": ev["symbol"], "release_at": ev["release_at"], "guild_id": gid},
            )
            base = shop_mod.BY_ID[shop_mod.INSIDER_MEMO].price
            return rumor_mod.earnings_memo_price(base, sold, ea.SHOP_STEP_PCT, ea.SHOP_PRICE_CAP)

    def insider_buy(self, user_id: int, now: float, rng: random.Random | None = None) -> Outcome[ea.MemoInfo]:
        """帝愛市で、週1の決算メモを買う（オークション価格・#155）。(成功か, 理由かメモの文)。

        告知（月曜9:00）以降しか買えない（それより前は fail "insider_not_announced"）。決算ごとに1人1枚、サーバーで SHOP_STOCK 枚まで。
        売れた枚数が増えるほど次の価格が上がる（オークション）。メモの向きはその決算の共通シグナル（leak_hint）。
        """
        rng = rng or random.SystemRandom()
        with self._db.tx():
            gid = self._g()
            self._account.ensure(gid, user_id)
            ev = self._one(sql("earnings", "get_next_unreleased"), {"now": now})
            if ev is None:
                return False, fail("insider_no_event")
            if ev["announce_at"] > now:
                return False, fail("insider_not_announced")  # 告知前の先取り購入は不可（#155）
            key = {"symbol": ev["symbol"], "release_at": ev["release_at"], "guild_id": gid, "user_id": user_id}
            if self._one(sql("earnings", "has_shop_purchase"), key):
                return False, fail("insider_already_bought")
            stock = self.insider_stock(now)
            if stock is None or stock["left"] <= 0:
                return False, fail("insider_sold_out")
            price = self.insider_price(now)
            if price is None:
                return False, fail("insider_no_event")
            debt = self._account.debt(gid, user_id)
            if debt > 0:
                return False, fail("debt_blocks", debt=debt, verb="買い物はできません")
            bal = self._account.raw_balance(gid, user_id)
            if bal < price:
                return False, fail("insufficient_balance_need", need=price, balance=bal)
            hint = self._leak_hint_for(ev, rng)  # 共通シグナル（複数人で同じ・#155）
            self._account.apply(gid, user_id, -price, "購入:裏情報メモ（帝愛市）", kind="memo_purchase")
            self._bank.bank_income_for(gid, price, now)
            self._conn.execute(
                sql("earnings", "insert_shop_purchase"), {**key, "hint": hint, "price": price, "ts": now}
            )
            return True, ea.build_memo(
                market_mod.BY_KEY[ev["symbol"]].name, hint, ev["release_at"], ea.SHOP_TRUTH, kind="earnings"
            )

    # ------------------------------------------------------------------ #
    # 平時の噂メモ（#155: サーモスタット規模に比例する基準額 × 残り在庫の逓増で、即買い）
    # ------------------------------------------------------------------ #
    def rumor_stock(self, now: float) -> InsiderStock | None:
        """平時の噂メモの在庫。漏れている噂が無ければ None。{残り, 全部の数}（サーバーごとに rumor_mod.SHOP_STOCK 枚）。"""
        with self._lock:
            gid = self._g()
            r = self._active_rumor_locked(now)
            if r is None:
                return None
            sold = self._scalar(
                "SELECT COUNT(*) FROM rumor_shop WHERE symbol=? AND leak_ts=? AND guild_id=?",
                (r["symbol"], r["leak_ts"], gid),
            )
            return {"left": max(0, rumor_mod.SHOP_STOCK - sold), "total": rumor_mod.SHOP_STOCK}

    def rumor_price(self, now: float, capacity: float) -> int | None:
        """平時の噂メモのいまの値段。基準額 = capacity（サーモスタットの長期規模 E）× SHOP_BASE_PCT、× 残り在庫の逓増（#155）。"""
        with self._lock:
            r = self._active_rumor_locked(now)
            if r is None:
                return None
            stock = self.rumor_stock(now)
            left = stock["left"] if stock else 0
            return rumor_mod.rumor_memo_price(capacity * rumor_mod.SHOP_BASE_PCT, left, rumor_mod.SHOP_STOCK)

    def rumor_buy(
        self, user_id: int, now: float, capacity: float, rng: random.Random | None = None
    ) -> Outcome[ea.MemoInfo]:
        """帝愛市で、平時の噂メモを買う。(成功か, 理由かメモの文)。噂ごとに1人1枚、サーバーで SHOP_STOCK 枚まで。

        メモの向きはその噂の共通シグナル（hint）。空騒ぎ（発動しても何も起きない）の可能性はメモの文面で示す。
        価格は tx 内で capacity（サーモスタットの長期規模 E）から再計算する（insider_buy と同じく、
        確認画面に表示された旧い価格のまま課金させない）。
        """
        rng = rng or random.SystemRandom()
        with self._db.tx():
            gid = self._g()
            self._account.ensure(gid, user_id)
            r = self._active_rumor_locked(now)
            if r is None:
                return False, fail("rumor_no_event")
            if self._one(
                "SELECT 1 FROM rumor_shop WHERE symbol=? AND leak_ts=? AND guild_id=? AND user_id=?",
                (r["symbol"], r["leak_ts"], gid, user_id),
            ):
                return False, fail("rumor_already_bought")
            stock = self.rumor_stock(now)
            if stock is None or stock["left"] <= 0:
                return False, fail("rumor_sold_out")
            price = self.rumor_price(now, capacity)
            if price is None or price <= 0:
                return False, fail("amount_must_be_positive")
            debt = self._account.debt(gid, user_id)
            if debt > 0:
                return False, fail("debt_blocks", debt=debt, verb="買い物はできません")
            bal = self._account.raw_balance(gid, user_id)
            if bal < price:
                return False, fail("insufficient_balance_need", need=price, balance=bal)
            self._account.apply(gid, user_id, -price, "購入:噂メモ（帝愛市）", kind="memo_purchase")
            self._bank.bank_income_for(gid, price, now)
            self._conn.execute(
                "INSERT INTO rumor_shop (symbol, leak_ts, guild_id, user_id, hint, price, ts) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (r["symbol"], r["leak_ts"], gid, user_id, r["hint"], price, now),
            )
            return True, ea.build_memo(
                market_mod.BY_KEY[r["symbol"]].name, r["hint"], 0.0, rumor_mod.MEMO_TRUTH, kind="rumor"
            )
