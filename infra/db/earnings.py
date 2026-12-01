"""定期決算イベントの記録と、裏情報メモ（#155: 共通シグナル化・2階層化・ハイブリッド価格）。数字と抽選は domain/earnings.py・domain/rumor.py。

市場は全サーバー共通なので、決算の予定はサーバーに属さない（表は infra/db/schema/ddl/market.py の earnings）。メモは、サーバーごと・人ごと。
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
            if self._one("SELECT 1 FROM earnings WHERE released=0 LIMIT 1"):
                return None
            p = ea.plan(now, tz_hours, rng)
            cur = self._conn.execute(
                "INSERT INTO earnings (symbol, announce_at, release_at, direction, size, leak_hint) VALUES (?, ?, ?, ?, ?, ?)",
                (p["symbol"], p["announce_at"], p["release_at"], p["direction"], p["size"], p["leak_hint"]),
            )
            self._conn.execute("DELETE FROM earnings WHERE released=1 AND release_at<?", (now - 30 * 86400,))
            return cast(EarningsRow, {**p, "id": cur.lastrowid})

    def _leak_hint_for(self, ev: dict[str, Any], rng: random.Random) -> int:
        """その決算の「流出している噂の向き」を返す。まだ決まっていなければ（NULL）、ここで1回だけ抽選して保存する（#155）。"""
        if ev.get("leak_hint") is not None:
            return int(ev["leak_hint"])
        hint = ea.memo_direction(ev["direction"], rng, ea.SHOP_TRUTH)
        self._conn.execute("UPDATE earnings SET leak_hint=? WHERE id=?", (hint, ev["id"]))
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
                for r in self._all(
                    "SELECT symbol, release_at FROM earnings WHERE released=0 AND release_at>? AND release_at<=?",
                    (now, now + seconds),
                )
            ]

    def earnings_upcoming(self, now: float) -> EarningsAnnouncement | None:
        """みんなに告知ずみの、発表前の決算（対象と時刻だけ。方向と大きさは入れない）。月曜 9:00 までは None。"""
        with self._lock:
            return self._one(
                "SELECT id, symbol, announce_at, release_at FROM earnings WHERE released=0 AND announce_at<=? "
                "ORDER BY release_at LIMIT 1",
                (now,),
            )

    def earnings_to_announce(self, now: float) -> list[EarningsAnnounceRow]:
        """告知の時刻を過ぎて、まだ告知していない決算。呼ぶと、告知ずみにする。"""
        with self._db.tx():
            rows = self._all(
                "SELECT id, symbol, release_at FROM earnings WHERE released=0 AND announced=0 AND announce_at<=?",
                (now,),
            )
            for r in rows:
                self._conn.execute("UPDATE earnings SET announced=1 WHERE id=?", (r["id"],))
            return rows

    def earnings_release_due(self, now: float) -> list[EarningsRow]:
        """発表の時刻を過ぎた決算（まだ発表していないもの）を、発表ずみにして返す。理論価格に反映するのは、呼び出し側。"""
        with self._db.tx():
            rows = self._all("SELECT * FROM earnings WHERE released=0 AND release_at<=? ORDER BY release_at", (now,))
            for r in rows:
                self._conn.execute("UPDATE earnings SET released=1 WHERE id=?", (r["id"],))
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
            ev = self._one(
                "SELECT id, symbol, direction, release_at, leak_hint FROM earnings WHERE released=0 AND release_at>? "
                "ORDER BY release_at LIMIT 1",
                (now,),
            )
            if (
                ev is not None
                and ev["release_at"] - now <= ea.MEMO_LEAD_HOURS * 3600
                and rng.random() < ea.MEMO_PROB
                and not self._one(
                    "SELECT 1 FROM earnings_memos WHERE event_id=? AND guild_id=? AND user_id=?",
                    (ev["id"], gid, user_id),
                )
            ):
                hint = self._leak_hint_for(ev, rng)  # 共通シグナル（複数人で同じ・#155）
                self._conn.execute(
                    "INSERT INTO earnings_memos (event_id, guild_id, user_id, hint) VALUES (?, ?, ?, ?)",
                    (ev["id"], gid, user_id, hint),
                )
                return ea.build_memo(
                    market_mod.BY_KEY[ev["symbol"]].name, hint, ev["release_at"], ea.MEMO_TRUTH, kind="earnings"
                )
            rumor = self._active_rumor_locked(now)
            if rumor is None or rng.random() >= rumor_mod.MEMO_PROB:
                return None
            if self._one(
                "SELECT 1 FROM rumor_memos WHERE rumor_id=? AND guild_id=? AND user_id=?",
                (rumor["id"], gid, user_id),
            ):
                return None
            self._conn.execute(
                "INSERT INTO rumor_memos (rumor_id, guild_id, user_id, hint, ts) VALUES (?, ?, ?, ?, ?)",
                (rumor["id"], gid, user_id, rumor["hint"], now),
            )
            return ea.build_memo(
                market_mod.BY_KEY[rumor["symbol"]].name, rumor["hint"], 0.0, rumor_mod.MEMO_TRUTH, kind="rumor"
            )

    def insider_stock(self, now: float) -> InsiderStock | None:
        """帝愛市の週1決算メモの在庫。{残り, 全部の数}。発表前の決算が無ければ None（売っていない）。"""
        with self._lock:
            gid = self._g()
            ev = self._one(
                "SELECT id FROM earnings WHERE released=0 AND release_at>? ORDER BY release_at LIMIT 1", (now,)
            )
            if ev is None:
                return None
            sold = self._scalar("SELECT COUNT(*) FROM earnings_shop WHERE event_id=? AND guild_id=?", (ev["id"], gid))
            return {"left": max(0, ea.SHOP_STOCK - sold), "total": ea.SHOP_STOCK}

    def insider_price(self, now: float) -> int | None:
        """週1決算メモの、次の1枚のオークション価格（#155: サーバーで売れた枚数 k に対し base × (1+step)^k、cap で頭打ち）。"""
        with self._lock:
            gid = self._g()
            ev = self._one(
                "SELECT id FROM earnings WHERE released=0 AND release_at>? ORDER BY release_at LIMIT 1", (now,)
            )
            if ev is None:
                return None
            sold = self._scalar("SELECT COUNT(*) FROM earnings_shop WHERE event_id=? AND guild_id=?", (ev["id"], gid))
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
            ev = self._one(
                "SELECT id, symbol, direction, release_at, announce_at, leak_hint FROM earnings "
                "WHERE released=0 AND release_at>? ORDER BY release_at LIMIT 1",
                (now,),
            )
            if ev is None:
                return False, fail("insider_no_event")
            if ev["announce_at"] > now:
                return False, fail("insider_not_announced")  # 告知前の先取り購入は不可（#155）
            if self._one(
                "SELECT 1 FROM earnings_shop WHERE event_id=? AND guild_id=? AND user_id=?",
                (ev["id"], gid, user_id),
            ):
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
            self._account.apply(gid, user_id, -price, "購入:裏情報メモ（帝愛市）")
            self._bank.bank_income_for(gid, price, now)
            self._conn.execute(
                "INSERT INTO earnings_shop (event_id, guild_id, user_id, hint, price, ts) VALUES (?, ?, ?, ?, ?, ?)",
                (ev["id"], gid, user_id, hint, price, now),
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
            sold = self._scalar("SELECT COUNT(*) FROM rumor_shop WHERE rumor_id=? AND guild_id=?", (r["id"], gid))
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

    def rumor_buy(self, user_id: int, now: float, price: int, rng: random.Random | None = None) -> Outcome[ea.MemoInfo]:
        """帝愛市で、平時の噂メモを買う。(成功か, 理由かメモの文)。噂ごとに1人1枚、サーバーで SHOP_STOCK 枚まで。

        メモの向きはその噂の共通シグナル（hint）。空騒ぎ（発動しても何も起きない）の可能性はメモの文面で示す。
        """
        rng = rng or random.SystemRandom()
        with self._db.tx():
            gid = self._g()
            self._account.ensure(gid, user_id)
            r = self._active_rumor_locked(now)
            if r is None:
                return False, fail("rumor_no_event")
            if self._one(
                "SELECT 1 FROM rumor_shop WHERE rumor_id=? AND guild_id=? AND user_id=?",
                (r["id"], gid, user_id),
            ):
                return False, fail("rumor_already_bought")
            stock = self.rumor_stock(now)
            if stock is None or stock["left"] <= 0:
                return False, fail("rumor_sold_out")
            debt = self._account.debt(gid, user_id)
            if debt > 0:
                return False, fail("debt_blocks", debt=debt, verb="買い物はできません")
            bal = self._account.raw_balance(gid, user_id)
            if bal < price:
                return False, fail("insufficient_balance_need", need=price, balance=bal)
            self._account.apply(gid, user_id, -price, "購入:噂メモ（帝愛市）")
            self._bank.bank_income_for(gid, price, now)
            self._conn.execute(
                "INSERT INTO rumor_shop (rumor_id, guild_id, user_id, hint, price, ts) VALUES (?, ?, ?, ?, ?, ?)",
                (r["id"], gid, user_id, r["hint"], price, now),
            )
            return True, ea.build_memo(
                market_mod.BY_KEY[r["symbol"]].name, r["hint"], 0.0, rumor_mod.MEMO_TRUTH, kind="rumor"
            )
