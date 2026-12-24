"""サンタの箱の引き直し（合計 3 回・確定まで渡さない・二重に渡さない）。"""

import asyncio
import inspect
import random
from unittest.mock import AsyncMock, MagicMock

import pytest

from cogs.santa.cog import MAX_DRAWS, BoxView, BuyView, SantaCog
from domain import santa
from infra.db.repositories import open_repositories
from services.shop import ShopService

KEY = (1, 10)


def _interaction():
    it = MagicMock()
    it.guild_id, it.user.id = KEY
    it.response.is_done.return_value = False
    it.response.send_message = AsyncMock()
    it.response.edit_message = AsyncMock()
    it.edit_original_response = AsyncMock()
    it.followup.send = AsyncMock()
    return it


def _cog():
    svc = MagicMock()
    svc.santa_status.return_value = "ok"
    svc.santa_claim.return_value = "ok"
    svc.santa_extra_left.return_value = 0
    return SantaCog(svc, rng=random.Random(1), frame_seconds=0), svc


def test_nothing_is_given_until_accepted():
    asyncio.run(_test_nothing_is_given_until_accepted())


async def _test_nothing_is_given_until_accepted():
    cog, svc = _cog()
    first = _interaction()
    await cog.open_box(first, "願い")
    svc.santa_claim.assert_not_called()
    await cog.accept(_interaction(), KEY)
    await cog.accept(_interaction(), KEY)
    svc.santa_claim.assert_called_once()


def test_earlier_draws_stay_on_screen():
    asyncio.run(_test_earlier_draws_stay_on_screen())


async def _test_earlier_draws_stay_on_screen():
    cog, _svc = _cog()
    it = _interaction()
    await cog.open_box(it, "願い")
    first = cog.sessions[KEY].prize.label
    await cog.redraw(it, KEY)
    second = cog.sessions[KEY].prize.label
    assert f"1 回目: ~~{first}~~" in it.edit_original_response.await_args.kwargs["embed"].description
    await cog.redraw(it, KEY)  # 3 回目は自動で受け取り
    received = it.edit_original_response.await_args.kwargs["embed"].description
    assert f"1 回目: ~~{first}~~" in received
    assert f"2 回目: ~~{second}~~" in received


def test_third_draw_is_given_automatically():
    asyncio.run(_test_third_draw_is_given_automatically())


async def _test_third_draw_is_given_automatically():
    cog, svc = _cog()
    first = _interaction()
    await cog.open_box(first, "願い")
    for _ in range(MAX_DRAWS):
        await cog.redraw(_interaction(), KEY)
    svc.santa_claim.assert_called_once()


def test_reopening_does_not_reset_the_count():
    asyncio.run(_test_reopening_does_not_reset_the_count())


async def _test_reopening_does_not_reset_the_count():
    cog, _ = _cog()
    await cog.open_box(_interaction(), "願い")
    await cog.redraw(_interaction(), KEY)
    await cog.open_box(_interaction(), "別の願い")
    assert cog.sessions[KEY].draws == 2


def test_timeout_gives_only_from_the_latest_screen():
    asyncio.run(_test_timeout_gives_only_from_the_latest_screen())


async def _test_timeout_gives_only_from_the_latest_screen():
    cog, svc = _cog()
    await cog.open_box(_interaction(), "願い")
    old = cog.sessions[KEY].view
    await cog.redraw(_interaction(), KEY)
    assert old is not None
    await cog.expire(KEY, old)
    svc.santa_claim.assert_not_called()
    latest = cog.sessions[KEY].view
    assert latest is not None
    await cog.expire(KEY, latest)
    svc.santa_claim.assert_called_once()


def test_only_the_owner_can_press():
    asyncio.run(_test_only_the_owner_can_press())


async def _test_only_the_owner_can_press():
    cog, _ = _cog()
    view = BoxView(cog, KEY[1])
    other = _interaction()
    other.user.id = 999
    assert await view.interaction_check(_interaction())
    assert not await view.interaction_check(other)


def test_wish_is_shown_only_when_chosen():
    asyncio.run(_test_wish_is_shown_only_when_chosen())


async def _test_wish_is_shown_only_when_chosen():
    for public in (False, True):
        cog, _ = _cog()
        it = _interaction()
        await cog.open_box(it, "ひみつの願い", public)
        embed = it.edit_original_response.await_args.kwargs["embed"]
        assert ("ひみつの願い" in embed.description) is public


@pytest.mark.real_scope
def test_buying_an_extra_box_works_through_the_real_service(tmp_path):
    asyncio.run(_test_buying_an_extra_box(tmp_path))


async def _test_buying_an_extra_box(tmp_path):
    eco = open_repositories(str(tmp_path / "t.db"), strict=True)
    gid, uid = KEY
    eco.db.conn.execute(
        "INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 20000, ?)",
        (gid, uid, santa.STARTS_AT - 1),
    )
    clock = MagicMock()
    clock.now_ts.return_value = santa.ENDS_AT - 60
    args = {name: MagicMock() for name in inspect.signature(ShopService).parameters}
    svc = ShopService(**{**args, "shop_repo": eco.shop, "clock": clock})
    cog = SantaCog(svc, rng=random.Random(1), frame_seconds=0)

    it = _interaction()
    await cog.open_box(it, "願い")
    await cog.accept(it, KEY)
    buy_view = it.response.edit_message.await_args.kwargs["view"]
    assert isinstance(buy_view, BuyView)  # 受け取った画面から、そのまま買える
    await cog.buy(it, KEY)
    assert isinstance(it.followup.send.await_args.kwargs["view"], BoxView)
    assert "embed" not in it.response.edit_message.await_args.kwargs  # 前の結果は書き換えない

    clock.now_ts.return_value = santa.ENDS_AT + 60  # 払った箱は、終了後でも開けられる
    assert svc.santa_status(gid, uid) == "ok"
    await cog.open_box(it, "願い")
    await cog.accept(it, KEY)
    assert svc.santa_status(gid, uid) == "ended"
    assert svc.santa_buy(gid, uid) == "ended"  # 終了後は、もう買えない
