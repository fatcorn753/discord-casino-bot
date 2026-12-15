"""相談の双方向返信（運営 ↔ 相談者の Bot 経由 DM リレー）のテスト。"""

import asyncio
import datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest

from cogs.consult.cog import ConsultCog
from cogs.consult.views import ConsultDecisionButton, UserReplyModal, user_reply_view
from domain.errors import Failure
from domain.ports.clock import IClock
from domain.ports.issues import DisabledIssueTracker
from infra.db.repositories import open_repositories
from services.consult import ConsultService

pytestmark = pytest.mark.real_scope

G, OWNER, AUTHOR, OTHER = 111, 9001, 1001, 1002


class _Clock(IClock):
    def now(self) -> datetime.datetime:
        return datetime.datetime.fromtimestamp(1_800_000_000.0)

    def today(self) -> datetime.date:
        return self.now().date()

    def offset_hours(self) -> float:
        return 9.0


class _FakeUser:
    def __init__(self, user_id: int) -> None:
        self.id = user_id
        self.sent: list[dict[str, Any]] = []

    async def send(self, **kwargs: Any) -> None:
        self.sent.append(kwargs)


class _FakeResponse:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.edited: list[dict[str, Any]] = []
        self.modals: list[Any] = []

    async def send_message(self, **kwargs: Any) -> None:
        self.sent.append(kwargs)

    async def edit_message(self, **kwargs: Any) -> None:
        self.edited.append(kwargs)

    async def send_modal(self, modal: Any) -> None:
        self.modals.append(modal)


def _interaction(user_id: int, *, in_guild: bool = False) -> Any:
    return SimpleNamespace(
        user=SimpleNamespace(id=user_id),
        guild=SimpleNamespace(id=G, name="テスト鯖") if in_guild else None,
        response=_FakeResponse(),
    )


@pytest.fixture
def consult_env():
    repos = open_repositories(":memory:", strict=True)
    svc = ConsultService(consults=repos.consults, tracker=DisabledIssueTracker(), clock=_Clock(), secret="s3cret")
    owner_user = _FakeUser(OWNER)
    author_user = _FakeUser(AUTHOR)
    users = {OWNER: owner_user, AUTHOR: author_user}
    bot = SimpleNamespace(
        get_guild=lambda gid: SimpleNamespace(id=gid, name="テスト鯖"),
        get_user=lambda uid: users.get(uid),
    )
    config = {"owner_ids": [OWNER]}
    cog = ConsultCog(cast(Any, bot), config, svc, repos.guild)
    yield cog, svc, owner_user, author_user
    repos.close()


def test_owner_reply_and_user_reply_relay(consult_env):
    async def _run() -> None:
        cog, svc, owner_user, author_user = consult_env
        ok, row = svc.submit(G, AUTHOR, "private", "相談テスト", "詳しく相談したいです")
        assert ok and not isinstance(row, Failure)
        ticket_id = row["id"]

        # 運営が返答（閉じない）→ 相談者へ「運営に返信する」ボタン付き DM が届く
        owner_ix = _interaction(OWNER)
        await cog.reply(owner_ix, ticket_id, "詳細を教えてください", close=False)
        assert len(author_user.sent) == 1
        user_view = author_user.sent[0].get("view")
        assert user_view is not None
        assert any(isinstance(item, ConsultDecisionButton) and item.act == "userreply" for item in user_view.children)

        # 本人がボタン押下 → UserReplyModal が開く
        author_btn_ix = _interaction(AUTHOR)
        await cog.handle_button(author_btn_ix, "userreply", ticket_id)
        assert len(author_btn_ix.response.modals) == 1
        assert isinstance(author_btn_ix.response.modals[0], UserReplyModal)

        # 本人が返信送信 → 運営へ返答ボタン付き DM が届き、本人にも送信確認が返る
        author_submit_ix = _interaction(AUTHOR)
        await cog.user_reply(author_submit_ix, ticket_id, "追加の状況です")
        assert len(owner_user.sent) == 1
        owner_view = owner_user.sent[0].get("view")
        assert owner_view is not None
        assert any(isinstance(item, ConsultDecisionButton) and item.act == "reply" for item in owner_view.children)
        assert len(author_submit_ix.response.sent) == 1
        assert author_submit_ix.response.sent[0]["ephemeral"] is False

        # 運営が返答して閉じる → 相談者への DM に返信ボタンは付かない
        owner_close_ix = _interaction(OWNER)
        await cog.reply(owner_close_ix, ticket_id, "対応しました", close=True)
        assert len(author_user.sent) == 2
        assert author_user.sent[1].get("view") is None

        # 閉じたあとに本人が返信ボタンを押すとエラー
        closed_btn_ix = _interaction(AUTHOR)
        await cog.handle_button(closed_btn_ix, "userreply", ticket_id)
        assert closed_btn_ix.response.modals == []
        assert len(closed_btn_ix.response.sent) == 1

    asyncio.run(_run())


def test_user_reply_blocks_non_author(consult_env):
    async def _run() -> None:
        cog, svc, owner_user, _ = consult_env
        ok, row = svc.submit(G, AUTHOR, "private", "本人限定", "他人は返信できません")
        assert ok and not isinstance(row, Failure)
        assert user_reply_view(row) is not None

        other_ix = _interaction(OTHER)
        await cog.handle_button(other_ix, "userreply", row["id"])
        assert other_ix.response.modals == []
        assert len(other_ix.response.sent) == 1

        other_submit_ix = _interaction(OTHER)
        await cog.user_reply(other_submit_ix, row["id"], "なりすまし")
        assert owner_user.sent == []

    asyncio.run(_run())
