"""破産猶予（借金が一定額を超えた人の猶予期間の管理と時間切れの強制破産）。

クエリ定義は infra/db/sql/bank/grace.sql にある。
"""

from typing import Any

from domain import teiai
from domain.ports.contracts import BankruptResult
from infra.db.sql_loader import sql

from .house import BankRepo as Base


class BankRepo(Base):
    def grace_update_for(self, guild_id: int, user_id: int, now: float) -> None:
        """借金の額に合わせて、破産猶予に入れる／外す。入るときは累積・時間減衰ペナルティに応じて猶予時間を決め、一言を残す。"""
        if self._one(sql("bank/grace", "account_exists"), (guild_id, user_id)) is None:
            return
        debt_val = self._scalar(sql("bank/grace", "select_debt"), (guild_id, user_id))
        debt = int(debt_val) if debt_val is not None else 0
        row = self._one(sql("bank/grace", "get_grace_row"), (guild_id, user_id))
        grace_until = row["grace_until"] if row is not None else None
        penalty = float(row["penalty"]) if row is not None else 0.0
        penalty_at = float(row["penalty_at"]) if row is not None else 0.0
        if debt >= teiai.GRACE_DEBT and grace_until is None:
            elapsed_days = max(0.0, now - penalty_at) / 86400.0 if penalty_at > 0 else 0.0
            decayed = teiai.decay_grace_penalty(penalty, elapsed_days)
            wealth = self._adjusted_wealth_reader(guild_id, user_id, now)
            hours = teiai.effective_grace_hours(decayed, wealth)
            until = now + hours * 3600
            self._conn.execute(
                sql("bank/grace", "upsert_grace"),
                (guild_id, user_id, until, decayed + 1.0, now),
            )
            self._grace_enter_hook(guild_id, user_id, now)
            self._notices.note_for(guild_id, user_id, "grace_entered", grace_debt=teiai.GRACE_DEBT, until=until)
        elif debt < teiai.GRACE_DEBT and grace_until is not None:
            self._conn.execute(sql("bank/grace", "clear_grace_until"), (guild_id, user_id))
            self._notices.note_for(guild_id, user_id, "grace_exited")

    def grace_clear_for(self, guild_id: int, user_id: int) -> None:
        """猶予を解除する（呼び出し側のトランザクション内で使う）。"""
        self._conn.execute(sql("bank/grace", "clear_grace_until"), (guild_id, user_id))

    def clear_grace(self, user_id: int) -> bool:
        """破産猶予を解除する（管理者用）。猶予中を解除できたら True。"""
        with self._db.tx():
            gid = self._g()
            if self._scalar(sql("bank/grace", "select_grace_until"), (gid, user_id)) is None:
                return False
            self._conn.execute(sql("bank/grace", "clear_grace_until"), (gid, user_id))
            return True

    def grace_until_for(self, guild_id: int, user_id: int) -> float | None:
        with self._lock:
            return self._scalar(sql("bank/grace", "select_grace_until"), (guild_id, user_id))

    def grace_until(self, user_id: int) -> float | None:
        return self.grace_until_for(self._g(), user_id)

    def grace_list(self) -> list[Any]:
        """破産猶予中の人 [(ユーザーID, 借金, 期限)]（期限の早い順）。"""
        with self._lock:
            return [
                (r["user_id"], r["debt"], r["grace_until"])
                for r in self._all(sql("bank/grace", "list_grace"), (self._g(),))
            ]

    def grace_expire(self, now: float) -> list[tuple[int, BankruptResult]]:
        """猶予の時間切れになった人を、強制破産させる。CDS の失効もここで済ます。[(ユーザーID, 破産の結果)] を返す。"""
        done = []
        with self._db.tx():
            gid = self._g()
            self._conn.execute(sql("bank/grace", "expire_cds"), (gid, now))
            for r in self._all(sql("bank/grace", "list_expired_grace"), (gid, now)):
                if self._account.debt(gid, r["user_id"]) < teiai.GRACE_DEBT:  # 取りこぼしの保険（外し忘れ）
                    self.grace_update_for(gid, r["user_id"], now)
                    continue
                ok, result = self._bankrupt_executor(gid, r["user_id"], True, False)
                if ok:
                    done.append((r["user_id"], result))
        return done
