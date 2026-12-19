"""承認済みギルドに対する定期バックグラウンド処理の共通ヘルパー。"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any, TypeVar

import discord

from domain import approval
from domain.ports.repos import IGuildRepo

_LOG = logging.getLogger(__name__)

_T = TypeVar("_T")


def allowed_guilds(bot: discord.Client, guild_repo: IGuildRepo, config: dict[str, Any]) -> list[discord.Guild]:
    """利用が許可されている参加中ギルドの一覧を返す。"""
    return [g for g in list(bot.guilds) if approval.is_allowed(guild_repo, config, g.id, 0)]


async def run_for_allowed_guilds(
    bot: discord.Client,
    guild_repo: IGuildRepo,
    config: dict[str, Any],
    handler: Callable[[discord.Guild], Awaitable[None]],
    *,
    error_label: str,
    busy: set[int] | None = None,
    logger: logging.Logger | None = None,
) -> None:
    """承認済みギルドごとに非同期処理を順次実行し、1 ギルドの失敗で他を止めない。

    ギルドの列挙（allowed_guilds）など、各ギルドの handler の外側で起きた例外もここでログに残して
    握りつぶす。一時的な障害（SQLite ロック等）で @tasks.loop 自体が永久に止まらないようにするため。
    キャンセル（asyncio.CancelledError）だけは、呼び元（ループの停止）へそのまま返す。
    """
    log = logger or _LOG
    try:
        for guild in allowed_guilds(bot, guild_repo, config):
            if busy is not None and guild.id in busy:
                continue
            if busy is not None:
                busy.add(guild.id)
            try:
                await handler(guild)
            except Exception as exc:
                log.warning("%s: guild=%s: %r", error_label, guild.id, exc)
            finally:
                if busy is not None:
                    busy.discard(guild.id)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("%s: 定期処理が例外で中断しました（次回の定期実行は継続します）", error_label)


def run_sync_for_allowed_guilds(
    bot: discord.Client,
    guild_repo: IGuildRepo,
    config: dict[str, Any],
    handler: Callable[[discord.Guild], None],
    *,
    error_label: str,
    logger: logging.Logger | None = None,
) -> None:
    """承認済みギルドごとに同期処理を順次実行し、1 ギルドの失敗で他を止めない。"""
    log = logger or _LOG
    for guild in allowed_guilds(bot, guild_repo, config):
        try:
            handler(guild)
        except Exception as exc:
            log.warning("%s: guild=%s: %r", error_label, guild.id, exc)


def log_task_exception(task: asyncio.Task[Any], *, label: str, logger: logging.Logger | None = None) -> None:
    """`asyncio.create_task` の done_callback 用。キャンセルは無視し、それ以外の例外をログに残す。

    done_callback を付けないと、タイマー等のタスクが例外で終わっても「Task exception was never
    retrieved」止まりで、原因がログに残らない。
    """
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        (logger or _LOG).error("%s: バックグラウンドタスクが例外で終了しました: %r", label, exc)


def spawn_guarded_task(
    coro: Coroutine[Any, Any, _T], *, label: str, logger: logging.Logger | None = None
) -> asyncio.Task[_T]:
    """例外をログに残す done_callback（log_task_exception）を付けたタスクを起こす。"""
    task = asyncio.get_running_loop().create_task(coro)
    task.add_done_callback(lambda t: log_task_exception(t, label=label, logger=logger))
    return task
