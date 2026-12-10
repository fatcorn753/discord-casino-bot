"""相談（/相談）の受付 → 持ち主の判断 → issue の公開・非表示・閉じた issue の見回り（実際の SQLite と偽の GitHub）。"""

import asyncio
import datetime

import pytest

from domain import consult
from domain.errors import Failure, Outcome
from domain.ports.clock import IClock
from domain.ports.contracts import ConsultRow
from domain.ports.issues import ClosedIssue, DisabledIssueTracker, IIssueTracker, IssueRef
from infra.db.repositories import open_repositories
from services.consult import ConsultService

pytestmark = pytest.mark.real_scope

G, G2, U, U2 = 111, 222, 1001, 1002
ZWSP, RLO = chr(0x200B), chr(0x202E)  # ゼロ幅スペース・右から左への上書き


class Clock(IClock):
    def __init__(self) -> None:
        self.ts = 1_800_000_000.0

    def now(self) -> datetime.datetime:
        return datetime.datetime.fromtimestamp(self.ts)

    def today(self) -> datetime.date:
        return self.now().date()

    def offset_hours(self) -> float:
        return 9.0


class FakeTracker(IIssueTracker):
    def __init__(self) -> None:
        self.created: list[tuple[str, str, list[str]]] = []
        self.hidden: list[tuple[int, str, str]] = []
        self.closed: list[ClosedIssue] = []
        self.fail = False

    def enabled(self) -> bool:
        return True

    async def create(self, title: str, body: str, labels: list[str]) -> IssueRef | None:
        if self.fail:
            return None
        self.created.append((title, body, labels))
        n = len(self.created)
        return IssueRef(number=n, url=f"https://example.invalid/issues/{n}")

    async def closed_since(self, since: float, label: str) -> list[ClosedIssue] | None:
        return list(self.closed)

    async def hide(self, number: int, title: str, body: str) -> bool:
        self.hidden.append((number, title, body))
        return not self.fail


@pytest.fixture
def env():
    repos = open_repositories(":memory:", strict=True)
    clock, tracker = Clock(), FakeTracker()
    svc = ConsultService(consults=repos.consults, tracker=tracker, clock=clock, secret="s3cret")
    yield svc, tracker, clock
    repos.close()


def _row(outcome: Outcome[ConsultRow]) -> ConsultRow:
    ok, row = outcome
    assert ok and not isinstance(row, Failure), row
    return row


def _code(outcome: Outcome[ConsultRow]) -> str:
    ok, reason = outcome
    assert not ok and isinstance(reason, Failure)
    return reason.code


def _status(svc: ConsultService, ticket_id: int) -> str:
    row = svc.find(ticket_id)
    assert row is not None
    return row["status"]


def _submit(svc: ConsultService, kind: str = "bug", guild: int = G, user: int = U) -> ConsultRow:
    return _row(svc.submit(guild, user, kind, f"ボタンが{ZWSP}効かない", f"押しても何も起きません{RLO}"))


def test_submit_cleans_text_and_waits_for_owner(env):
    svc, tracker, _ = env
    row = _submit(svc)
    assert row["status"] == "pending" and row["issue_number"] is None
    assert row["title"] == "ボタンが効かない" and row["body"] == "押しても何も起きません"
    assert tracker.created == []  # 持ち主が押すまで、GitHub には何も出ない


def test_private_is_open_right_away_and_cannot_be_published(env):
    svc, tracker, _ = env
    row = _submit(svc, kind=consult.PRIVATE)
    assert row["status"] == "open"
    assert _code(asyncio.run(svc.decide(row["id"], "publish"))) == "consult_private"
    assert tracker.created == []


def test_rate_limit_per_user_per_24h(env):
    svc, _, clock = env
    for _ in range(consult.DAILY_MAX):
        _submit(svc)
    assert _code(svc.submit(G, U, "bug", "もう1件", "まだあります")) == "consult_too_many"
    _submit(svc, user=U2)  # ほかの人は出せる
    _submit(svc, guild=G2)  # ほかのサーバーでも出せる
    clock.ts += consult.WINDOW_SECONDS + 1
    _submit(svc)


def test_rejects_empty_and_unknown_kind(env):
    svc, _, _ = env
    assert _code(svc.submit(G, U, "bug", ZWSP, "内容はあります")) == "consult_empty"
    assert _code(svc.submit(G, U, "hack", "題", "内容はあります")) == "consult_bad_kind"


def test_publish_creates_anonymous_issue_once(env):
    svc, tracker, _ = env
    row = _submit(svc)
    published = _row(asyncio.run(svc.decide(row["id"], "publish")))
    assert published["status"] == "open" and published["issue_number"] == 1
    title, body, labels = tracker.created[0]
    assert title.startswith(f"[相談 {consult.ticket_code(row['id'])}] 不具合: ")
    assert labels == [consult.LABEL, "不具合"]
    assert str(U) not in body and str(G) not in body  # ID は出さない
    assert consult.pseudonym("s3cret", G, U) in body
    assert _code(asyncio.run(svc.decide(row["id"], "publish"))) == "consult_already"  # 2 回目は通らない
    assert len(tracker.created) == 1


def test_publish_failure_returns_to_pending(env):
    svc, tracker, _ = env
    row = _submit(svc)
    tracker.fail = True
    assert _code(asyncio.run(svc.decide(row["id"], "publish"))) == "consult_publish_failed"
    assert _status(svc, row["id"]) == "pending"
    tracker.fail = False
    assert _row(asyncio.run(svc.decide(row["id"], "publish")))["status"] == "open"


def test_keep_and_reject(env):
    svc, tracker, _ = env
    a, b = _submit(svc), _submit(svc, user=U2)
    _row(asyncio.run(svc.decide(a["id"], "keep")))
    _row(asyncio.run(svc.decide(b["id"], "reject")))
    assert _status(svc, a["id"]) == "open" and _status(svc, b["id"]) == "rejected"
    assert tracker.created == []
    assert [r["id"] for r in svc.recent(10, "rejected")] == [b["id"]]


def test_no_github_settings_cannot_publish():
    repos = open_repositories(":memory:", strict=True)
    try:
        svc = ConsultService(consults=repos.consults, tracker=DisabledIssueTracker(), clock=Clock(), secret="x")
        assert not svc.publishable()
        row = _submit(svc)
        assert _code(asyncio.run(svc.decide(row["id"], "publish"))) == "consult_no_github"
        assert _status(svc, row["id"]) == "pending"
        no_secret = ConsultService(consults=repos.consults, tracker=FakeTracker(), clock=Clock(), secret="")
        assert not no_secret.publishable()
    finally:
        repos.close()


def test_hide_replaces_public_issue(env):
    svc, tracker, _ = env
    row = _submit(svc)
    _row(asyncio.run(svc.decide(row["id"], "publish")))
    assert _row(asyncio.run(svc.hide(row["id"])))["status"] == "hidden"
    number, title, body = tracker.hidden[0]
    assert number == 1 and "非表示" in title and body == consult.HIDDEN_BODY
    assert _code(asyncio.run(svc.hide(row["id"]))) == "consult_already"


def test_sync_closed_marks_done_once_and_only_in_that_guild(env):
    svc, tracker, _ = env
    mine, other = _submit(svc), _submit(svc, guild=G2)
    _row(asyncio.run(svc.decide(mine["id"], "publish")))
    _row(asyncio.run(svc.decide(other["id"], "publish")))
    tracker.closed = [ClosedIssue(number=1, reason="completed"), ClosedIssue(number=2, reason="not_planned")]
    done = asyncio.run(svc.sync_closed(G))
    assert [(r["id"], reason) for r, reason in done] == [(mine["id"], "completed")]
    assert _status(svc, mine["id"]) == "closed" and _status(svc, other["id"]) == "open"
    assert asyncio.run(svc.sync_closed(G)) == []  # 2 回目は知らせない


def test_close_marks_done_only_when_not_on_github(env):
    svc, _, _ = env
    pending = _submit(svc, user=1)
    private = _submit(svc, kind=consult.PRIVATE, user=2)
    published = _submit(svc, user=3)
    _row(asyncio.run(svc.decide(published["id"], "publish")))
    assert _row(svc.close(pending["id"]))["status"] == "closed"
    assert _row(svc.close(private["id"]))["status"] == "closed"
    assert _code(svc.close(pending["id"])) == "consult_already"  # 2 回目は通らない
    assert _code(svc.close(published["id"])) == "consult_close_on_github"  # GitHub で閉じる
    assert _code(svc.close(9999)) == "consult_not_found"
