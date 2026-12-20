"""相談（/相談）のアプリケーションサービス。

流れ: 本人がプレビューを見て送る → 持ち主が「公開する / 運営だけに残す / 却下」を選ぶ → 公開のときだけ GitHub issue にする。
「運営だけに送る」は持ち主が読むだけで、issue にはしない。issue が閉じられたら、送った人へ知らせる（Cog が DM する）。
"""

import asyncio
from typing import Literal

from domain import consult
from domain.errors import Failure, Outcome, fail
from domain.ports.clock import IClock
from domain.ports.contracts import ConsultRow
from domain.ports.issues import IIssueTracker
from domain.ports.repos import IConsultRepo

Decision = Literal["publish", "keep", "reject"]


class ConsultService:
    def __init__(self, consults: IConsultRepo, tracker: IIssueTracker, clock: IClock, secret: str) -> None:
        self._consults = consults
        self._tracker = tracker
        self._clock = clock
        self._secret = secret
        self._locks: dict[int, asyncio.Lock] = {}

    def _lock_for(self, ticket_id: int) -> asyncio.Lock:
        """チケットごとの直列化ロック（#466: decide の issue 作成待ちと hide・close の競合を防ぐ）。"""
        lock = self._locks.get(ticket_id)
        if lock is None:
            lock = self._locks[ticket_id] = asyncio.Lock()
        return lock

    def publishable(self) -> bool:
        """GitHub への公開の設定（トークン・仮名の鍵）がそろっているか。"""
        return self._tracker.enabled() and bool(self._secret)

    def clean(self, title: str, body: str) -> tuple[str, str]:
        """送る前のプレビューに出す、整えたあとの題名と本文。"""
        return (
            consult.clean(title, consult.TITLE_MAX, multiline=False),
            consult.clean(body, consult.BODY_MAX, multiline=True),
        )

    def submit(self, guild_id: int, user_id: int, kind: str, title: str, body: str) -> Outcome[ConsultRow]:
        """受け付ける。公開できる種類は持ち主の判断待ち（pending）、運営だけに送るものは受付中（open）にする。"""
        if kind not in consult.KINDS:
            return False, fail("consult_bad_kind")
        title, body = self.clean(title, body)
        if not title or len(body) < consult.BODY_MIN:
            return False, fail("consult_empty", min=consult.BODY_MIN)
        status = "open" if kind == consult.PRIVATE else "pending"
        ok, result = self._consults.for_guild(guild_id).consult_create(
            user_id,
            kind,
            title,
            body,
            self._clock.now_ts(),
            status=status,
            daily_max=consult.DAILY_MAX,
            window=consult.WINDOW_SECONDS,
        )
        if isinstance(result, Failure):
            return False, result
        assert ok
        row = self._consults.consult_find(result)
        assert row is not None
        return True, row

    def find(self, ticket_id: int) -> ConsultRow | None:
        return self._consults.consult_find(ticket_id)

    def recent(self, limit: int, status: str | None = None) -> list[ConsultRow]:
        return self._consults.consult_recent(limit, status)

    async def decide(self, ticket_id: int, decision: Decision) -> Outcome[ConsultRow]:
        """持ち主の判断。公開は issue を作れたときだけ確定し、作れなければ判断待ちに戻す。"""
        async with self._lock_for(ticket_id):
            row = self._consults.consult_find(ticket_id)
            if row is None:
                return False, fail("consult_not_found")
            if decision == "publish" and row["kind"] == consult.PRIVATE:
                return False, fail("consult_private")
            if decision == "publish" and not self.publishable():
                return False, fail("consult_no_github")
            after = "rejected" if decision == "reject" else "open"
            now = self._clock.now_ts()
            if not self._consults.consult_transition(ticket_id, "pending", after, now):
                return False, fail("consult_already", status=row["status"])
            if decision == "publish":
                alias = consult.pseudonym(self._secret, row["guild_id"], row["user_id"])
                ref = await self._tracker.create(
                    consult.issue_title(ticket_id, row["kind"], row["title"]),
                    consult.issue_body(ticket_id, row["kind"], alias, row["title"], row["body"]),
                    [consult.LABEL, consult.KINDS[row["kind"]]],
                )
                if ref is None:
                    self._consults.consult_transition(ticket_id, "open", "pending", now)
                    return False, fail("consult_publish_failed")
                current = self._consults.consult_find(ticket_id)
                if current is None or current["status"] != "open":
                    # create の待明中に状態が変わっていた（ロックで直列化しているが二重確認・#466）。
                    # 作った issue は非表示にして閉じ、隠れた行には紐付けない
                    await self._tracker.hide(
                        ref.number, f"[相談 {consult.ticket_code(ticket_id)}] （非表示）", consult.HIDDEN_BODY
                    )
                    return False, fail("consult_already", status=current["status"] if current else "unknown")
                self._consults.consult_set_issue(ticket_id, ref.number, ref.url)
            updated = self._consults.consult_find(ticket_id)
            assert updated is not None
            return True, updated

    def close(self, ticket_id: int) -> Outcome[ConsultRow]:
        """返答して閉じる（済みにする）。公開済みの相談は、issue を閉じれば見回りで済みになるので、ここでは閉じない。"""
        row = self._consults.consult_find(ticket_id)
        if row is None:
            return False, fail("consult_not_found")
        if row["issue_number"] is not None:
            return False, fail("consult_close_on_github")
        if row["status"] not in ("pending", "open") or not self._consults.consult_transition(
            ticket_id, row["status"], "closed", self._clock.now_ts()
        ):
            return False, fail("consult_already", status=row["status"])
        updated = self._consults.consult_find(ticket_id)
        assert updated is not None
        return True, updated

    async def hide(self, ticket_id: int) -> Outcome[ConsultRow]:
        """運営による非表示。公開済みなら issue の題名と本文を差し替えて閉じる。」"""
        async with self._lock_for(ticket_id):
            row = self._consults.consult_find(ticket_id)
            if row is None:
                return False, fail("consult_not_found")
            if row["status"] not in ("pending", "open", "closed"):
                return False, fail("consult_already", status=row["status"])
            if row["issue_number"] is not None:
                title = f"[相談 {consult.ticket_code(ticket_id)}] （非表示）"
                if not await self._tracker.hide(row["issue_number"], title, consult.HIDDEN_BODY):
                    return False, fail("consult_publish_failed")
            if not self._consults.consult_transition(ticket_id, row["status"], "hidden", self._clock.now_ts()):
                return False, fail("consult_already", status=row["status"])
            updated = self._consults.consult_find(ticket_id)
            assert updated is not None
            return True, updated

    async def sync_closed(self, guild_id: int) -> list[tuple[ConsultRow, str]]:
        """このサーバーの公開中の相談のうち、issue が閉じられたものを済みにする。(行, 閉じた理由) を返す。"""
        scoped = self._consults.for_guild(guild_id)
        rows = scoped.consult_open_issues()
        if not rows:
            return []
        closed = await self._tracker.closed_since(min(r["created"] for r in rows) - 60, consult.LABEL)
        if not closed:
            return []
        reasons = {c.number: c.reason for c in closed}
        now = self._clock.now_ts()
        done: list[tuple[ConsultRow, str]] = []
        for row in rows:
            number = row["issue_number"]
            if number in reasons and scoped.consult_transition(row["id"], "open", "closed", now):
                done.append((row, reasons[number]))
        return done
