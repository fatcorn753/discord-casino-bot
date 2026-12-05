"""会社側からの発信（お知らせ IR・決算速報）を、告知チャンネルへ投稿する部品。

お知らせと速報の設定は、パネル（cogs/company/views.py）のボタンだけで行う。日次の決算速報と配当率変更の速報は
cogs/company/cog.py から、増築の速報はパネルから出す。
告知チャンネルは倒産の告知と同じ `announce_channel`。投稿はすべて allowed_mentions=NONE（社長を通知しない）。
"""

import logging
from collections.abc import Callable

import discord

from cogs.company.embeds import closing_flash_embed, dividend_flash_embed, ir_embed, upgrade_flash_embed
from cogs.shared import ui
from cogs.shared.announce import announce_channel
from domain.errors import Failure, Outcome, fail
from domain.ports.contracts import CompanyView
from domain.ports.repos import IGuildRepo
from services.company import CompanyService

_log = logging.getLogger(__name__)
NONE = discord.AllowedMentions.none()


class CompanyBroadcaster:
    def __init__(self, company: CompanyService, guild_repo: IGuildRepo) -> None:
        self._company = company
        self._guild_repo = guild_repo

    def _channel(self, guild: discord.Guild | None) -> discord.abc.GuildChannel | None:
        return announce_channel(guild, self._guild_repo) if guild is not None else None

    async def publish_ir(self, guild: discord.Guild | None, guild_id: int, user_id: int, body: str) -> Outcome[int]:
        """お知らせを告知チャンネルへ出す。(成功か, Failure か残りの会社資金)。

        告知チャンネルを先に確かめ、投稿できたときだけ広報費を引く。投稿のあとで引けなかったとき
        （同時に2回押したなど）は、投稿を消して失敗にする。
        """
        channel = self._channel(guild)
        if channel is None:
            return False, fail("company_ir_no_channel")
        ok, draft = self._company.ir_prepare(guild_id, user_id, body)
        if not ok:
            assert isinstance(draft, Failure)
            return False, draft
        assert not isinstance(draft, Failure)
        try:
            message = await ui.send_channel(channel, embed=ir_embed(draft), allowed_mentions=NONE)
        except discord.HTTPException as exc:
            _log.warning("お知らせの投稿に失敗: guild=%s: %r", guild_id, exc)
            return False, fail("company_ir_post_failed")
        ok, result = self._company.ir_commit(guild_id, user_id)
        if not ok and message is not None:
            try:
                await message.delete()
            except discord.HTTPException as exc:
                _log.warning("引けなかったお知らせの削除に失敗: guild=%s: %r", guild_id, exc)
        return ok, result

    async def _flash(
        self,
        guild: discord.Guild | None,
        guild_id: int,
        user_id: int,
        build: Callable[[CompanyView], discord.Embed],
    ) -> None:
        """速報オンの会社だけ、いまの会社の状態から作った速報を投稿する。"""
        c = self._company.get(guild_id, user_id)
        if c is None or not c.get("flash_on"):
            return
        channel = self._channel(guild)
        if channel is None:
            return
        try:
            await ui.send_channel(channel, embed=build(c), allowed_mentions=NONE)
        except discord.HTTPException as exc:
            _log.warning("速報の投稿に失敗: guild=%s: %r", guild_id, exc)

    async def flash_upgrade(self, guild: discord.Guild | None, guild_id: int, user_id: int) -> None:
        """増築の速報（速報オンの会社だけ）。"""
        await self._flash(guild, guild_id, user_id, upgrade_flash_embed)

    async def flash_dividend(self, guild: discord.Guild | None, guild_id: int, user_id: int) -> None:
        """配当率変更の速報（速報オンの会社だけ）。"""
        await self._flash(guild, guild_id, user_id, dividend_flash_embed)

    async def post_closings(self, guild: discord.Guild) -> None:
        """速報オンの会社の、まだ出していない日次の決算を投稿する。チャンネルが無ければ取り出さない（あとで出す）。"""
        channel = self._channel(guild)
        if channel is None:
            return
        for flash in self._company.take_flashes(guild.id):
            try:
                await ui.send_channel(channel, embed=closing_flash_embed(flash), allowed_mentions=NONE)
            except discord.HTTPException as exc:
                _log.warning("決算速報の投稿に失敗: guild=%s: %r", guild.id, exc)
