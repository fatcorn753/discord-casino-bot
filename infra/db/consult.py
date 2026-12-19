"""相談（/相談）の受付記録。だれが出したかは、この表にだけ残す（公開する issue には仮名しか出さない）。

表の定義は infra/db/schema/ddl/social.py（consult_tickets）。文字の整え方・上限は domain/consult.py。
"""

from domain.errors import Outcome, fail
from domain.ports.contracts import ConsultRow
from domain.ports.repos import IConsultRepo
from infra.db.base import ScopedRepo

_COLS = "id, guild_id, user_id, kind, title, body, created, issue_number, issue_url, status, closed"
_ENDED = ("closed", "hidden", "rejected")


class ConsultRepo(ScopedRepo, IConsultRepo):
    """相談の受付・公開した issue の記録・状態の移り変わり。"""

    def consult_create(
        self,
        user_id: int,
        kind: str,
        title: str,
        body: str,
        now: float,
        *,
        status: str,
        daily_max: int,
        window: float,
    ) -> Outcome[int]:
        """受け付ける。(成功か, 相談番号 か Failure)。window 秒のうちに daily_max 件出していたら断る。"""
        with self._db.tx():
            gid = self._g()
            recent = self._scalar(
                "SELECT COUNT(*) FROM consult_tickets WHERE guild_id=? AND user_id=? AND created>?",
                (gid, user_id, now - window),
            )
            if recent >= daily_max:
                return False, fail("consult_too_many", max=daily_max)
            cur = self._conn.execute(
                "INSERT INTO consult_tickets (guild_id, user_id, kind, title, body, created, status) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (gid, user_id, kind, title, body, now, status),
            )
            ticket_id = cur.lastrowid
            assert ticket_id is not None
            return True, ticket_id

    def consult_set_issue(self, ticket_id: int, number: int, url: str) -> None:
        with self._db.tx():
            self._conn.execute(
                "UPDATE consult_tickets SET issue_number=?, issue_url=? WHERE id=?", (number, url, ticket_id)
            )

    def consult_find(self, ticket_id: int) -> ConsultRow | None:
        with self._lock:
            return self._one(f"SELECT {_COLS} FROM consult_tickets WHERE id=?", (ticket_id,))

    def consult_recent(self, limit: int, status: str | None = None) -> list[ConsultRow]:
        with self._lock:
            if status is None:
                return self._all(f"SELECT {_COLS} FROM consult_tickets ORDER BY id DESC LIMIT ?", (limit,))
            return self._all(
                f"SELECT {_COLS} FROM consult_tickets WHERE status=? ORDER BY id DESC LIMIT ?", (status, limit)
            )

    def consult_open_issues(self) -> list[ConsultRow]:
        with self._lock:
            return self._all(
                f"SELECT {_COLS} FROM consult_tickets "
                "WHERE guild_id=? AND status='open' AND issue_number IS NOT NULL ORDER BY id",
                (self._g(),),
            )

    def consult_transition(self, ticket_id: int, before: str, after: str, now: float) -> bool:
        closed = now if after in _ENDED else None
        with self._db.tx():
            cur = self._conn.execute(
                "UPDATE consult_tickets SET status=?, closed=? WHERE id=? AND status=?",
                (after, closed, ticket_id, before),
            )
            return cur.rowcount > 0
