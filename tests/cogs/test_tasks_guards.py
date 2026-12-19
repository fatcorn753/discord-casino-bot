"""バックグラウンドタスクのガードの回帰テスト（#469）。

- cogs/shared/tasks.py: run_for_allowed_guilds の外側例外ガードと create_task 用ヘルパ
- cogs/casino/manhunt_engine.py / chinchiro_engine.py: タイマーの例外ログと台帳の掃除
- cogs/casino/cog.py: CasinoCog.cog_unload によるタイマーの一括停止
"""

import asyncio
import logging
from types import SimpleNamespace
from typing import cast

import discord
import pytest

from cogs.casino import chinchiro_engine, manhunt_engine
from cogs.casino.cog import Casino
from cogs.shared import tasks
from domain.ports.repos import IGuildRepo
from tests.support import make_casino_deps, make_test_bot

G = 10


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def bot(tmp_path):
    b = make_test_bot(str(tmp_path / "t.db"))
    yield b
    b.repos.close()


def _dummy_bot() -> discord.Client:
    return cast(discord.Client, SimpleNamespace())


def _dummy_repo() -> IGuildRepo:
    return cast(IGuildRepo, SimpleNamespace())


# --------------------- run_for_allowed_guilds の外側ガード --------------------- #
def test_run_for_allowed_guilds_survives_guild_listing_error(monkeypatch, caplog):
    """allowed_guilds が一時例外を送っても、例外は外に漏れずログに残る（@tasks.loop が止まらない）。"""

    def boom(*args, **kwargs):
        raise RuntimeError("db is locked")

    monkeypatch.setattr(tasks, "allowed_guilds", boom)

    async def noop_handler(guild: discord.Guild) -> None:
        pass

    async def scenario() -> None:
        await tasks.run_for_allowed_guilds(_dummy_bot(), _dummy_repo(), {}, noop_handler, error_label="テストtick")

    with caplog.at_level(logging.ERROR):
        run(scenario())  # 例外が伝播しないこと
    assert any("テストtick" in r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR)


def test_run_for_allowed_guilds_propagates_cancellation_from_handler(monkeypatch):
    """handler のキャンセル（CancelledError）は握りつぶさず、呼び元へ返す。"""
    monkeypatch.setattr(tasks, "allowed_guilds", lambda *args, **kwargs: [SimpleNamespace(id=1)])

    async def cancel_handler(guild: discord.Guild) -> None:
        raise asyncio.CancelledError()

    async def scenario() -> None:
        await tasks.run_for_allowed_guilds(_dummy_bot(), _dummy_repo(), {}, cancel_handler, error_label="テストtick")

    with pytest.raises(asyncio.CancelledError):
        run(scenario())


def test_run_for_allowed_guilds_propagates_cancellation_from_listing(monkeypatch):
    """allowed_guilds 自体のキャンセルも、呼び元へ返す。"""

    def boom(*args, **kwargs):
        raise asyncio.CancelledError()

    monkeypatch.setattr(tasks, "allowed_guilds", boom)

    async def noop_handler(guild: discord.Guild) -> None:
        pass

    async def scenario() -> None:
        await tasks.run_for_allowed_guilds(_dummy_bot(), _dummy_repo(), {}, noop_handler, error_label="テストtick")

    with pytest.raises(asyncio.CancelledError):
        run(scenario())


# --------------------- create_task 用ヘルパ --------------------- #
def test_spawn_guarded_task_logs_exceptions_but_ignores_cancellation(caplog):
    async def scenario() -> None:
        async def boom() -> None:
            raise RuntimeError("timer failed")

        failed = tasks.spawn_guarded_task(boom(), label="テストタイマー")
        with pytest.raises(RuntimeError):
            await failed
        await asyncio.sleep(0)  # done_callback を回す

        cancelled = tasks.spawn_guarded_task(asyncio.sleep(10), label="テストタイマー")
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        await asyncio.sleep(0)

    with caplog.at_level(logging.ERROR):
        run(scenario())
    messages = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert any("テストタイマー" in m and "timer failed" in m for m in messages)
    assert sum("テストタイマー" in m for m in messages) == 1  # キャンセルした方はログしない


# --------------------- エンジンのタイマー --------------------- #
def test_manhunt_timer_exception_is_logged(monkeypatch, caplog, bot):
    """黒服狙撃のタイマー内例外が、done_callback でログに残る（無言終了しない）。"""
    deps = make_casino_deps(bot)
    real_sleep = asyncio.sleep

    async def scenario() -> None:
        match = manhunt_engine.ManhuntMatch(deps, G, 100, 1, 0.0, join_seconds=3600)

        async def boom() -> None:
            raise RuntimeError("lobby timer failed")

        monkeypatch.setattr(match, "fold_lobby_timeout", boom)
        monkeypatch.setattr(asyncio, "sleep", lambda delay: real_sleep(min(delay, 0.01)))  # タイマーを即時発火させる
        match.schedule_lobby_timeout()
        await real_sleep(0.1)

    with caplog.at_level(logging.ERROR):
        run(scenario())
    assert any("黒服狙撃" in r.getMessage() and "lobby timer failed" in r.getMessage() for r in caplog.records)


def test_chinchiro_timer_exception_is_logged(monkeypatch, caplog, bot):
    """チンチロ卓のタイマー内例外が、done_callback でログに残る（無言終了しない）。"""
    deps = make_casino_deps(bot)
    real_sleep = asyncio.sleep

    async def scenario() -> None:
        table = chinchiro_engine.ChinchiroTable(deps, G, 100, 1, 0.0, join_seconds=3600)

        async def boom() -> None:
            raise RuntimeError("start timer failed")

        monkeypatch.setattr(table, "play", boom)
        monkeypatch.setattr(asyncio, "sleep", lambda delay: real_sleep(min(delay, 0.01)))  # タイマーを即時発火させる
        table.schedule_start()
        await real_sleep(0.1)

    with caplog.at_level(logging.ERROR):
        run(scenario())
    assert any("チンチロ" in r.getMessage() and "start timer failed" in r.getMessage() for r in caplog.records)


# --------------------- 台帳の掃除 --------------------- #
def test_finished_matches_are_pruned_on_next_register(monkeypatch, bot):
    """決着済みの試合は、次の登録時に台帳から外される（決着直後は結果照会のため残る）。"""
    monkeypatch.setattr(manhunt_engine, "_MATCHES", {})
    deps = make_casino_deps(bot)

    async def scenario() -> None:
        old = manhunt_engine.ManhuntMatch(deps, G, 100, 1, 0.0)
        manhunt_engine.register(old, 20)
        assert manhunt_engine.match_at(G, 20) is old
        await old.fold_lobby_timeout()  # 相手が集まらず決着（FOLDED）
        assert old.finished
        assert manhunt_engine.match_at(G, 20) is old  # 決着直後は台帳に残る
        new = manhunt_engine.ManhuntMatch(deps, G, 100, 2, 0.0)
        manhunt_engine.register(new, 21)
        assert manhunt_engine.match_at(G, 20) is None  # 次の登録で掃除される
        assert manhunt_engine.match_at(G, 21) is new

    run(scenario())


def test_finished_tables_are_pruned_on_next_register(monkeypatch, bot):
    """決着済みの卓は、次の登録時に台帳から外される（決着直後は結果照会のため残る）。"""
    monkeypatch.setattr(chinchiro_engine, "_TABLES", {})
    deps = make_casino_deps(bot)

    async def scenario() -> None:
        old = chinchiro_engine.ChinchiroTable(deps, G, 100, 1, 0.0)
        chinchiro_engine.register(old, 20)
        await old.play()  # 1人だけなので卓をたたんだ（FOLDED）
        assert old.finished
        assert chinchiro_engine.table_at(G, 20) is old  # 決着直後は台帳に残る
        new = chinchiro_engine.ChinchiroTable(deps, G, 100, 2, 0.0)
        chinchiro_engine.register(new, 21)
        assert chinchiro_engine.table_at(G, 20) is None  # 次の登録で掃除される
        assert chinchiro_engine.table_at(G, 21) is new

    run(scenario())


# --------------------- CasinoCog.cog_unload --------------------- #
def test_casino_cog_unload_cancels_active_timers(monkeypatch, bot):
    """cog_unload が、稼働中の試合・卓のタイマーをキャンセルし、台帳を空にする。"""
    monkeypatch.setattr(manhunt_engine, "_MATCHES", {})
    monkeypatch.setattr(chinchiro_engine, "_TABLES", {})
    deps = make_casino_deps(bot)
    cog = Casino(bot.config, bot.services.casino, bot.services.economy, bot.services.teiai, bot.repos.guild)

    async def scenario() -> None:
        match = manhunt_engine.ManhuntMatch(deps, G, 100, 1, 0.0, join_seconds=3600)
        match.schedule_lobby_timeout()
        manhunt_engine.register(match, 20)
        table = chinchiro_engine.ChinchiroTable(deps, G, 100, 1, 0.0, join_seconds=3600)
        table.schedule_start()
        chinchiro_engine.register(table, 21)
        lobby_task = match._lobby_task
        start_task = table._task
        assert lobby_task is not None and not lobby_task.done()
        assert start_task is not None and not start_task.done()

        await cog.cog_unload()

        assert manhunt_engine._MATCHES == {}
        assert chinchiro_engine._TABLES == {}
        with pytest.raises(asyncio.CancelledError):
            await lobby_task
        with pytest.raises(asyncio.CancelledError):
            await start_task

    run(scenario())
