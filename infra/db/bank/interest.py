"""無リスク金利の遷移・帝愛信託の利息支払い・キャピタルゲイン税の徴収。

クエリ定義は infra/db/sql/bank/interest.sql にある。
"""

import datetime
import random
from typing import cast

from domain import market as market_mod
from domain import rates, weekly
from infra.db.sql_loader import sql

from .flow import BankRepo as Base


class BankRepo(Base):
    # 帝愛信託の利息（#33。確定した流出として、毎時払う）

    def risk_free_per_day_for(self, guild_id: int, now: float) -> float:
        """外生短期無リスク金利 r_t（1日あたり。連続複利。CIR で毎分動く。#131）。未開始なら基準の平均金利。"""
        v = self._scalar(sql("bank/interest", "select_rf"), (guild_id,))
        return v if v is not None and v > 0 else rates.BASE_RISK_FREE_PER_DAY

    def global_risk_free_per_day(self) -> float:
        """全サーバー共通市場向けの短期無リスク金利 r_t（稼働中サーバーの平均。未開始なら長期平均。#310）。"""
        v = self._scalar(sql("bank/interest", "select_global_rf"))
        return float(v) if v is not None and v > 0 else rates.BASE_RISK_FREE_PER_DAY

    def bank_rf_tick(self, now: float, rng: random.Random | None = None) -> float:
        """外生 CIR 短期金利 r_t を非心カイ二乗厳密遷移で進める（プレイヤー操作から隔離。#131）。"""
        rng = rng if rng is not None else cast("random.Random", random)
        with self._db.tx():
            gid = self._g()
            self.bank_sync_for(gid, now)
            row = self._one(sql("bank/interest", "select_rf_ts"), (gid,))
            rf_cur = row["rf"] if row is not None else 0.0
            rf_ts = row["rf_ts"] if row is not None else 0.0
            r = rf_cur if rf_cur > 0 else rates.BASE_RISK_FREE_PER_DAY
            if rf_ts > 0 and now > rf_ts:
                r = rates.cir_step(r, (now - rf_ts) / 86400.0, rng)
            self._conn.execute(
                sql("bank/interest", "upsert_rf"),
                (gid, r, now),
            )
            return r

    def bank_reserve_for(self, guild_id: int, now: float) -> tuple[float, int, float | None]:
        """(利用可能現金, 負債 = 信託 + 社債の元本, 準備率 θ)。呼び出し側のトランザクションの中で使う。"""
        state = self.bank_sync_for(guild_id, now)
        total, bonds, _locks, available, ratio = self._reserve_for(guild_id, state["cash"], now)
        return available, total + bonds, ratio

    def bank_trust_accrue(self, now: float) -> int:
        """帝愛信託の利息を、前回からの経過時間ぶん払う（1時間たっていなければ何もしない）。払った額を返す。

        利息は銀行の確定した流出: 手元の現金から払い、足りない分は信託からは取らず（自分で自分に払うことになるため）、
        超過損失として熱浴・共済へ回す。払えた分を、信託の残高に応じて按分し、預けた人の手元へ払う。
        信託の残高へ上乗せすると、現金（資産）を減らしたうえに負債も増やす二重計上になるため、手元へ払う。
        """
        with self._db.tx():
            gid = self._g()
            self.bank_sync_for(gid, now)
            row = self._one(sql("bank/interest", "select_trust_accrual"), (gid,))
            trust_ts = row["trust_ts"] if row is not None else 0.0
            accrued = row["accrued"] if row is not None else 0.0
            if trust_ts <= 0:
                self._conn.execute(
                    sql("bank/interest", "upsert_trust_ts"),
                    (gid, now),
                )
                return 0
            hours = (now - trust_ts) / 3600
            if hours < 1:
                return 0
            deposits = self._deposits_for(gid)
            total = sum(a for _, a in deposits)
            rate = self.trust_rate_per_day_for(gid, now)
            due = total * rates.growth(rate, hours / 24) + accrued
            paid = self._outflow_for(gid, int(due), now, use_trust=False, thermo=True) if total > 0 else 0
            credited = 0
            for uid, amt in deposits:
                gain = paid * amt // total
                if gain:
                    credited += gain
                    self._account.ensure(gid, uid)
                    self._account.apply(
                        gid,
                        uid,
                        gain,
                        "帝愛信託:利息",
                        income=gain,
                        kind="trust_interest",
                        taxable=market_mod.is_taxable_category("trust_interest"),
                    )

            # 端数（按分の切り捨て）は手元へ戻し、未払いの小数は次回へ持ち越す
            if paid > credited:
                cash = self.bank_sync_for(gid, now)
                self.bank_set_for(gid, cash["cash"] + paid - credited, cash["loaned"])
            carry = max(0.0, due - int(due)) + (paid - credited if total > 0 else 0)
            self._conn.execute(
                sql("bank/interest", "upsert_trust_accrual"),
                (gid, now, carry, credited),
            )
            return credited

    def charge_gains_tax_for(self, guild_id: int, user_id: int, profit: int, taxable: bool, what: str) -> int:
        """実現損益 profit を realized_pnl_entries（taxable=1）へ記録する互換ヘルパー（#280・#307）。

        決済時の即時天引き額は常に 0 を返す。実際の課税・徴収は settle_weekly_gains_tax で行う。
        """
        del what
        if not taxable or profit == 0:
            return 0
        self._account.ensure(guild_id, user_id)
        self._account.record_pnl(
            guild_id,
            user_id,
            "legacy_tax_pnl",
            profit,
            taxable=True,
            ref_type="tax",
        )
        return 0

    def _collect_user_period_tax_for(
        self, guild_id: int, user_id: int, week: str, res: market_mod.PeriodTaxResult, now: float
    ) -> None:
        """確定した週次税額 res.tax を手元残高から徴収し、不足分は帝愛の借金（owe_for）へ回す。"""
        self._account.ensure(guild_id, user_id)
        label = weekly.week_label(week)
        bal = self._account.raw_balance(guild_id, user_id)
        paid_cash = min(bal, res.tax)
        shortfall = res.tax - paid_cash
        if paid_cash > 0:
            self._account.apply(
                guild_id,
                user_id,
                -paid_cash,
                f"帝愛のキャピタルゲイン税（{label} 課税所得{res.taxable_income:,} → 税{res.tax:,}）",
                kind="gains_tax",
            )
            self.bank_income_for(guild_id, paid_cash, now)
        if shortfall > 0:
            self._tax_shortfall_hook(guild_id, user_id, shortfall, f"帝愛のキャピタルゲイン税（{label}）")
        self._notices.note_for(
            guild_id,
            user_id,
            "weekly_gains_tax",
            label=label,
            tax=res.tax,
            net_pnl=res.net_pnl,
            carry_used=res.carry_used,
            taxable_income=res.taxable_income,
            shortfall=shortfall,
        )

    def settle_weekly_gains_tax(self, week: str, now: float) -> dict[str, int] | None:
        """指定した週（月曜 YYYY-MM-DD）の実現損益を損益通算・繰越控除して課税を確定する（べき等）。"""
        with self._db.tx():
            gid = self._g()
            if self._one("SELECT 1 FROM tax_settlements WHERE guild_id=? AND week=?", (gid, week)) is not None:
                return None
            rows = self._all(
                "SELECT user_id, SUM(amount) AS pnl FROM realized_pnl_entries "
                "WHERE guild_id=? AND week=? AND taxable=1 GROUP BY user_id HAVING pnl != 0 ORDER BY user_id",
                (gid, week),
            )
            total_tax = 0
            taxpayers = 0
            for r in rows:
                uid, net_pnl = int(r["user_id"]), int(r["pnl"])
                carry_rows = self._all(
                    "SELECT week, remaining FROM tax_loss_carry WHERE guild_id=? AND user_id=? ORDER BY week ASC",
                    (gid, uid),
                )
                carries = [(str(c["week"]), int(c["remaining"])) for c in carry_rows]
                res = market_mod.settle_period_tax(net_pnl, carries, week)
                self._conn.execute("DELETE FROM tax_loss_carry WHERE guild_id=? AND user_id=?", (gid, uid))
                for c_week, rem in res.remaining_carries:
                    self._conn.execute(
                        "INSERT INTO tax_loss_carry (guild_id, user_id, week, remaining) VALUES (?, ?, ?, ?)",
                        (gid, uid, c_week, rem),
                    )
                if res.tax > 0:
                    self._collect_user_period_tax_for(gid, uid, week, res, now)
                    total_tax += res.tax
                    taxpayers += 1
            cutoff = (
                datetime.date.fromisoformat(week) - datetime.timedelta(days=market_mod.GAINS_TAX_CARRYOVER_WEEKS * 7)
            ).isoformat()
            self._conn.execute("DELETE FROM tax_loss_carry WHERE guild_id=? AND week <= ?", (gid, cutoff))
            self._conn.execute(
                "INSERT INTO tax_settlements (guild_id, week, settled_at, total_tax, taxpayers) VALUES (?, ?, ?, ?, ?)",
                (gid, week, now, total_tax, taxpayers),
            )
            return {"total_tax": total_tax, "taxpayers": taxpayers}
