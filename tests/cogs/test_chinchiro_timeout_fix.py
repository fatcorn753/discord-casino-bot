"""Issue #465 の回帰テスト: チンチロのタイムアウトが、振りの演出中の出目を潰さないこと。"""

import asyncio
from types import SimpleNamespace

import pytest

from cogs.casino import chinchiro as play_ch
from cogs.casino import common
from domain.games import chinchiro as ch
from domain.types import INITIAL_BALANCE
from tests.fakes import as_interaction, must
from tests.support import make_casino_deps, make_test_bot


@pytest.fixture
def bot(tmp_path):
    return make_test_bot(db_path=str(tmp_path / "t.db"))


class FakeResponse:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.edits: list[dict] = []

    def is_done(self) -> bool:
        return False

    async def send_message(self, *args, **kw) -> None:
        self.sent.append(kw)

    async def edit_message(self, **kw) -> None:
        self.edits.append(kw)


class FakeInteraction:
    def __init__(self, uid: int = 1) -> None:
        self.user = SimpleNamespace(id=uid, display_name="テスト")
        self.guild_id = 10
        self.response = FakeResponse()
        self.message = None
        self.edits: list[dict] = []

    async def edit_original_response(self, **kw) -> None:
        self.edits.append(kw)


class SleepGate:
    """最初の asyncio.sleep だけを、release されるまで止める（振りの演出の途中を再現する）。"""

    def __init__(self, real_sleep) -> None:
        self._real_sleep = real_sleep
        self.calls = 0
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def __call__(self, delay, *args, **kw) -> None:
        self.calls += 1
        if self.calls == 1:
            self.entered.set()
            await self.release.wait()
        else:
            await self._real_sleep(0)


async def make_chinchiro_view(bot, bet: int, dealer_dice):
    ctx = must(await common.start_game(as_interaction(FakeInteraction()), make_casino_deps(bot), bet, "チンチロ"))
    return ctx, play_ch.ChinchiroView(ctx, as_interaction(FakeInteraction()), [(dealer_dice, ch.classify(dealer_dice))])


def assert_clean(bot, uid: int = 1) -> None:
    assert bot.repos.db.conn.execute("SELECT COUNT(*) FROM escrow").fetchone()[0] == 0
    assert not bot.sessions.is_active(uid)


def test_chinchiro_timeout_does_not_discard_an_in_time_roll(bot, monkeypatch):
    """振りの演出中にタイムアウトが来ても、期限内に振った出目は破棄されずに精算される（#465）。"""
    real_sleep = asyncio.sleep

    async def _run() -> None:
        gate = SleepGate(real_sleep)
        monkeypatch.setattr(asyncio, "sleep", gate)
        monkeypatch.setattr(play_ch.rules, "roll_dice", lambda rng: (1, 1, 1))  # 子はピンゾロ（5倍）
        ctx, view = await make_chinchiro_view(bot, 300, (2, 2, 4))  # 親は「4の目」
        it = FakeInteraction()

        roll_task = asyncio.create_task(view._roll(as_interaction(it)))
        await gate.entered.wait()  # いま、振りの演出（sleep）の途中
        timeout_task = asyncio.create_task(view.on_timeout())
        await real_sleep(0)
        await real_sleep(0)
        assert not ctx.done and not view.player_rolls  # タイムアウトは、振りの結果を待っている

        gate.release.set()
        await roll_task
        await timeout_task

        assert ctx.done and view.player_rolls == [((1, 1, 1), ch.classify((1, 1, 1)))]
        # ピンゾロで勝ち: +300×5（振りが潰されて目なし扱いの -300 にはならない）
        assert bot.repos.wallet.balance(1) == INITIAL_BALANCE + 1500
        assert_clean(bot)

    asyncio.run(_run())


def test_chinchiro_timeout_waits_for_roll_then_settles_with_the_recorded_roll(bot, monkeypatch):
    """目なしの振り直し中にタイムアウトが来ても、その出目を記録し、残りを代わりに振って精算する（#465）。"""
    real_sleep = asyncio.sleep

    async def _run() -> None:
        gate = SleepGate(real_sleep)
        monkeypatch.setattr(asyncio, "sleep", gate)
        monkeypatch.setattr(play_ch.rules, "roll_dice", lambda rng: (1, 2, 4))  # 目なし（振り直し）
        ctx, view = await make_chinchiro_view(bot, 300, (2, 2, 4))  # 親は「4の目」
        it = FakeInteraction()

        roll_task = asyncio.create_task(view._roll(as_interaction(it)))
        await gate.entered.wait()
        timeout_task = asyncio.create_task(view.on_timeout())
        await real_sleep(0)
        await real_sleep(0)
        assert not ctx.done

        gate.release.set()
        await roll_task  # 目なしで残り回数があるので、_roll 自身は精算せず振り直し画面を出す
        await timeout_task  # 待っていたタイムアウトが、残り2回を代わりに振って精算する
        assert ctx.done and len(view.player_rolls) == ch.MAX_ROLLS  # 振った出目も破棄されずに記録されている
        assert bot.repos.wallet.balance(1) == INITIAL_BALANCE - 300  # 目なし対「4の目」で負け
        assert_clean(bot)

    asyncio.run(_run())
