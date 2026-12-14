"""海外逃亡: 成否の抽選・カタギ時間回復タイマー・送金クーリングオフ（#422）。

クエリ定義は infra/db/sql/debt/escape.sql にある。
"""

import random
from typing import cast

from domain import teiai
from domain.errors import Failure, Outcome, fail
from domain.ports.contracts import EscapeResult
from infra.db.sql_loader import sql

from .repay import DebtRepo as Base


class DebtRepo(Base):
    def escape_recovery_status(self, user_id: int, now: float | None = None) -> tuple[float, float]:
        """(次回解禁までに必要な残りカタギ秒, 残存回復タイマー秒 R) を返す。読み取り専用（#422）。"""
        ts = self._now() if now is None else now
        with self._lock:
            recovery_left, unlock_at, _ = self._compute_escape_recovery_for(self._g(), user_id, ts)
        return teiai.escape_wait_seconds(recovery_left, unlock_at), recovery_left

    def escape_left(self, user_id: int) -> int:
        """海外逃亡がいま解禁されているか（1: 挑戦可 / 0: 回復待ち）。互換用・読み取り専用。"""
        wait, _ = self.escape_recovery_status(user_id)
        return 1 if wait <= 0.0 else 0

    def clear_escape_cooldown(self, user_id: int) -> bool:
        """海外逃亡のクールダウン・回復タイマーを解除する（管理者用）。解除できたら True。"""
        with self._db.tx():
            cur = self._conn.execute(sql("debt/escape", "delete_escape"), (self._g(), user_id))
            return cur.rowcount > 0

    def escape_attempt(self, user_id: int, now: float, rng: random.Random | None = None) -> Outcome[EscapeResult]:
        """海外逃亡。(成功か, 理由か結果の辞書) を返す。"""
        rng = rng or cast("random.Random", random)
        with self._db.tx():
            gid = self._g()
            self._account.ensure(gid, user_id)
            if self.status_for(gid, user_id, now) == teiai.BANKRUPT:
                return False, fail("escape_bankrupt_blocked")
            debt = self._account.debt(gid, user_id)
            if debt < teiai.ESCAPE_MIN_DEBT:
                return False, fail("escape_min_debt", min_debt=teiai.ESCAPE_MIN_DEBT)
            if teiai.ESCAPE_TRANSFER_COOLDOWN_DAYS > 0:
                last_tx = self._scalar(sql("debt/escape", "last_transfer_out_ts"), (gid, user_id))
                if last_tx is not None:
                    tx_ready = float(last_tx) + teiai.ESCAPE_TRANSFER_COOLDOWN_DAYS * 86400.0
                    if now < tx_ready:
                        return False, fail(
                            "escape_transfer_cooldown",
                            ready=tx_ready,
                            days=teiai.ESCAPE_TRANSFER_COOLDOWN_DAYS,
                        )
            recovery_left, unlock_at = self._sync_escape_recovery_for(gid, user_id, now)
            wait = teiai.escape_wait_seconds(recovery_left, unlock_at)
            if wait > 0.0:
                return False, fail(
                    "escape_recovery_wait",
                    wait_hours=wait / 3600.0,
                    recovery_hours=recovery_left / 3600.0,
                )
            row = self._one(sql("debt/escape", "get_escape_row"), (gid, user_id))
            last_attempt_at = row["last_attempt_at"] if row is not None else None
            ready = (last_attempt_at or 0) + teiai.ESCAPE_COOLDOWN_HOURS * 3600
            if now < ready:
                return False, fail("escape_cooldown", ready=ready)
            new_r, new_u = teiai.next_escape_recovery(recovery_left)
            self._conn.execute(
                sql("debt/escape", "upsert_escape_attempt"),
                (gid, user_id, now, new_r, new_u, None),
            )
            if rng.random() < teiai.ESCAPE_CHANCE:
                ok, result = self.bankrupt_for(gid, user_id, escape=True)
                if not ok:
                    assert isinstance(result, Failure)
                    return False, result
                assert not isinstance(result, Failure)
                # 逃亡成功後は完済（借金0）だがブラックリスト期間中はカタギ時間カウントを開始しない
                self._sync_escape_recovery_for(gid, user_id, now)
                escaped: EscapeResult = {
                    "escaped": True,
                    "fine": 0,
                    "debt": self._account.debt(gid, user_id),
                    "bankrupt": result,
                }
                return True, escaped
            fine = max(teiai.ESCAPE_FINE_MIN, int(debt * teiai.ESCAPE_FINE_RATE))
            self._account.add_debt_principal(gid, user_id, fine)
            self._account.ledger(
                gid,
                user_id,
                0,
                self._account.raw_balance(gid, user_id),
                f"海外逃亡に失敗（罰金 {fine:,}ペリカが借金に加わる）",
                kind="escape_fine_memo",
            )
            self.after_debt_change(gid, user_id, now=now)
            failed: EscapeResult = {
                "escaped": False,
                "fine": fine,
                "debt": self._account.debt(gid, user_id),
                "bankrupt": None,
            }
            return True, failed
