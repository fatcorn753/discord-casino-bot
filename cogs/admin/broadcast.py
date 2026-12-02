"""お知らせを複数サーバーの告知チャンネルへ送る処理。/運営 お知らせ と manage.py announce で共有する。"""

import io
from collections.abc import Iterable

import discord

from cogs.admin.embeds import announce_embed
from cogs.shared import ui
from cogs.shared.announce import announce_channel
from domain.ports.repos import IGuildRepo


def destination(guild: discord.Guild, guild_repo: IGuildRepo, channel=None):
    """送り先のチャンネル。指定がなければ告知チャンネル。投稿できなければ None。"""
    return channel or announce_channel(guild, guild_repo.for_guild(guild.id))


async def broadcast(
    guilds: Iterable[discord.Guild],
    guild_repo: IGuildRepo,
    title: str,
    body: str,
    *,
    filename: str = "",
    data: bytes = b"",
    channel=None,
) -> tuple[list[str], list[str]]:
    """各サーバーへ送り、(送れたサーバー名, 送れなかった理由) を返す。1 サーバーの失敗で他を止めない。"""
    done: list[str] = []
    failed: list[str] = []
    for guild in guilds:
        target = destination(guild, guild_repo, channel)
        if target is None:
            failed.append(f"{guild.name}（投稿できるチャンネルがありません）")
            continue
        try:
            file = discord.File(io.BytesIO(data), filename=filename) if data else discord.utils.MISSING
            await ui.send_channel(
                target,
                embed=announce_embed(title, body, filename if data else ""),
                file=file,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            done.append(guild.name)
        except discord.HTTPException as exc:
            failed.append(f"{guild.name}（{exc}）")
    return done, failed
