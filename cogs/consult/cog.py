"""相談 — `/相談`。運営への要望・不具合の報告・資産の相談を受け付ける。

- 種類を選ぶ → フォームに書く → プレビューを見て「送る」（ここで初めて記録される）
- 届いた相談は、Bot の持ち主へ DM で知らせる。持ち主が「公開する」を押したときだけ GitHub の issue になる
  （issue には相談番号と仮名だけを出す。だれが出したかは Bot の DB にだけ残り、`/運営 相談 照会` で見られる）
- 「運営だけに送る」は持ち主が読むだけで、issue にはしない
- 公開した issue が閉じられたら、10 分ごとの見回りで見つけて、送った人へ DM で知らせる
"""

import logging
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from cogs.consult.views import (
    ConsultDecisionButton,
    ConsultModal,
    PreviewView,
    ReplyModal,
    UserReplyModal,
    decision_view,
    preview_embed,
    safe,
    ticket_embed,
    user_reply_embed,
    user_reply_view,
)
from cogs.shared import ui
from cogs.shared.bridges import BotBridges, IConsultButtonBridge
from cogs.shared.messages import format_failure
from cogs.shared.tasks import run_for_allowed_guilds
from domain import approval, consult
from domain.errors import Failure, fail
from domain.ports.contracts import ConsultRow
from domain.ports.repos import IGuildRepo
from services.consult import ConsultService, Decision

_log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from cogs.shared.bot import CasinoBot

_DECIDED = {
    "publish": "公開しました。対応の様子は、ここで見られます: {url}",
    "keep": "運営が受け取りました（公開はしません）。",
    "reject": "今回は公開を見送りました。",
}
_CLOSED = {
    "completed": "対応が終わりました。",
    "not_planned": "今回は対応を見送りました。",
}


class ConsultCog(commands.Cog, IConsultButtonBridge):
    def __init__(self, bot: commands.Bot, config: dict[str, Any], consult_svc: ConsultService, guild_repo: IGuildRepo):
        self.bot = bot
        self._config = config
        self._consult = consult_svc
        self._guild_repo = guild_repo

    async def cog_load(self) -> None:
        self.bot.add_dynamic_items(ConsultDecisionButton)
        self.tick.start()

    async def cog_unload(self) -> None:
        self.tick.cancel()
        bridges = getattr(self.bot, "bridges", None)
        if isinstance(bridges, BotBridges):
            bridges.unregister(IConsultButtonBridge, self)

    @app_commands.command(
        name="相談", description="📮 運営への要望・不具合の報告・資産の相談（確認のあと公開。名前は出ません）"
    )
    @app_commands.guild_only()
    @app_commands.rename(kind="種類")
    @app_commands.describe(kind="何についての相談か（「運営だけに送る」は公開しません）")
    @app_commands.choices(kind=[app_commands.Choice(name=label, value=key) for key, label in consult.KINDS.items()])
    async def consult_cmd(self, interaction: discord.Interaction, kind: app_commands.Choice[str]):
        await interaction.response.send_modal(ConsultModal(self, kind.value))

    async def preview(self, interaction: discord.Interaction, kind: str, title: str, body: str) -> None:
        """フォームの内容を整えて、送る前に本人へ見せる。"""
        title, body = self._consult.clean(title, body)
        if not title or len(body) < consult.BODY_MIN:
            return await ui.reply_error(
                interaction, f"題名と、{consult.BODY_MIN}文字以上の内容を書いてください。", title="送れません"
            )
        view = PreviewView(self, interaction.user.id, kind, title, body)
        await ui.send_pre_edited(interaction, embed=preview_embed(kind, title, body), view=view, ephemeral=True)

    async def send(self, interaction: discord.Interaction, kind: str, title: str, body: str) -> None:
        """プレビューの「送る」。記録して、持ち主へ知らせる。"""
        ok, result = self._consult.submit(ui.guild_id_of(interaction), interaction.user.id, kind, title, body)
        if not ok:
            embed = ui.error_embed("送れません", format_failure(result))
            await interaction.response.edit_message(embed=embed, view=None)
            return
        assert not isinstance(result, Failure)
        code = consult.ticket_code(result["id"])
        follow = (
            "運営だけが読みます。"
            if kind == consult.PRIVATE
            else "運営が確認してから公開します（名前は出ません）。公開したら DM でお知らせします。"
        )
        embed = ui.embed(
            "📮 相談を受け付けました",
            f"相談番号 **{code}**\n{follow}\n補足があれば下のボタンから運営へ追加で送れます。",
            ui.OK,
        )
        await interaction.response.edit_message(embed=embed, view=user_reply_view(result))
        await self._notify_owners(result)

    async def _send_to_owners(self, embed: discord.Embed, view: discord.ui.View | None, ticket_id: int) -> bool:
        delivered = False
        for owner_id in approval.owner_ids(self._config):
            try:
                user = self.bot.get_user(owner_id) or await self.bot.fetch_user(owner_id)
                if view is None:
                    await user.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
                else:
                    msg = await user.send(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
                    await ui.pre_edit_message(msg, embed=embed, view=view)
                delivered = True
            except discord.HTTPException as exc:
                _log.warning("相談 %s を持ち主へ知らせられませんでした: %r", ticket_id, exc)
        return delivered

    async def _notify_owners(self, row: ConsultRow) -> None:
        guild = self.bot.get_guild(row["guild_id"])
        embed = ticket_embed(row, guild_name=guild.name if guild else "", show_user=True)
        view = decision_view(row, self._consult.publishable())
        await self._send_to_owners(embed, view, row["id"])

    async def _dm(self, user_id: int, text: str, *, view: discord.ui.View | None = None) -> bool:
        """送った人への DM。届いたか（DM を閉じている人には届かない。相談の記録は残る）。"""
        try:
            user = self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
            if view is None:
                await user.send(embed=ui.embed("📮 相談", text), allowed_mentions=discord.AllowedMentions.none())
            else:
                dm_embed = ui.embed("📮 相談", text)
                msg = await user.send(embed=dm_embed, view=view, allowed_mentions=discord.AllowedMentions.none())
                await ui.pre_edit_message(msg, embed=dm_embed, view=view)
        except discord.HTTPException:
            return False
        return True

    async def decide(self, ticket_id: int, decision: Decision) -> tuple[bool, str, ConsultRow | None]:
        """持ち主の判断（DM のボタンと `/運営 相談 判断` で共有）。(成功か, 説明, 判断後の行)。"""
        ok, result = await self._consult.decide(ticket_id, decision)
        if not ok:
            return False, format_failure(result), None
        assert not isinstance(result, Failure)
        code = consult.ticket_code(ticket_id)
        await self._dm(
            result["user_id"],
            f"相談 **{code}** を" + _DECIDED[decision].format(url=result["issue_url"]),
            view=user_reply_view(result),
        )
        return True, f"相談 {code}: {_DECIDED[decision].format(url=result['issue_url'])}", result

    async def handle_button(self, interaction: discord.Interaction, act: str, ticket_id: int) -> None:
        if act == "userreply":
            await self._open_user_reply(interaction, ticket_id)
            return
        if interaction.user.id not in approval.owner_ids(self._config):
            return await ui.reply_error(
                interaction, "この操作は Bot の持ち主だけができます。", title="権限がありません"
            )
        if act in ("reply", "replyclose"):
            await interaction.response.send_modal(ReplyModal(self, ticket_id, act == "replyclose"))
            return
        await interaction.response.defer()  # GitHub への送信が 3 秒を超えることがある
        decision: Decision = "publish" if act == "publish" else "keep" if act == "keep" else "reject"
        ok, text, row = await self.decide(ticket_id, decision)
        if not ok or row is None:
            return await ui.reply_error(interaction, text)
        guild = self.bot.get_guild(row["guild_id"])
        embed = ticket_embed(row, guild_name=guild.name if guild else "", show_user=True)
        await interaction.edit_original_response(embed=embed, view=decision_view(row, self._consult.publishable()))

    async def _open_user_reply(self, interaction: discord.Interaction, ticket_id: int) -> None:
        row = self._consult.find(ticket_id)
        if row is None:
            return await ui.reply_error(interaction, format_failure(fail("consult_not_found")))
        if interaction.user.id != row["user_id"]:
            return await ui.reply_error(
                interaction, "この相談を送った本人だけが返信できます。", title="権限がありません"
            )
        if row["status"] not in ("pending", "open"):
            return await ui.reply_error(
                interaction, "この相談は終了しているため、返信できません。", title="返信できません"
            )
        await interaction.response.send_modal(UserReplyModal(self, ticket_id))

    async def user_reply(self, interaction: discord.Interaction, ticket_id: int, text: str) -> None:
        """相談者からの返信を Bot 経由で持ち主へ DM で届ける。"""
        row = self._consult.find(ticket_id)
        if row is None:
            return await ui.reply_error(interaction, format_failure(fail("consult_not_found")))
        if interaction.user.id != row["user_id"]:
            return await ui.reply_error(
                interaction, "この相談を送った本人だけが返信できます。", title="権限がありません"
            )
        if row["status"] not in ("pending", "open"):
            return await ui.reply_error(
                interaction, "この相談は終了しているため、返信できません。", title="返信できません"
            )
        text = consult.clean(text, consult.REPLY_MAX, multiline=True)
        if not text:
            return await ui.reply_error(interaction, "返信が空です。", title="送れません")
        guild = self.bot.get_guild(row["guild_id"])
        owner_embed = user_reply_embed(row, text, guild_name=guild.name if guild else "")
        delivered = await self._send_to_owners(owner_embed, decision_view(row, self._consult.publishable()), ticket_id)
        code = consult.ticket_code(ticket_id)
        note = (
            "運営へ届けました。" if delivered else "⚠️ 運営への DM 送信に失敗しました。時間をおいて再度お試しください。"
        )
        embed = ui.embed(
            f"💬 相談 {code} に返信しました", f"{note}\n\n{safe(text)}"[:4000], ui.OK if delivered else ui.WARN
        )
        view = user_reply_view(row)
        ephemeral = interaction.guild is not None
        if view is None:
            await interaction.response.send_message(embed=embed, ephemeral=ephemeral)
        else:
            await ui.send_pre_edited(interaction, embed=embed, view=view, ephemeral=ephemeral)

    async def reply(self, interaction: discord.Interaction, ticket_id: int, text: str, close: bool) -> None:
        """持ち主の返答を、送った人へ DM で届ける。close なら済みにする。返答文は持ち主の DM のカードに残す。"""
        row = self._consult.find(ticket_id)
        if row is None:
            return await ui.reply_error(interaction, format_failure(fail("consult_not_found")))
        text = consult.clean(text, consult.REPLY_MAX, multiline=True)
        if not text:
            return await ui.reply_error(interaction, "返答が空です。", title="送れません")
        if close:
            ok, result = self._consult.close(ticket_id)
            if not ok:
                return await ui.reply_error(interaction, format_failure(result))
            assert not isinstance(result, Failure)
            row = result
        code = consult.ticket_code(ticket_id)
        head = f"相談 **{code}**「{safe(row['title'])}」に、運営から返答がありました。"
        tail = (
            "\n\nこの相談は、これで済みにしました。" if close else "\n\n続けて返信したいときは下のボタンから送れます。"
        )
        delivered = await self._dm(row["user_id"], f"{head}\n\n{safe(text)}{tail}", view=user_reply_view(row))
        guild = self.bot.get_guild(row["guild_id"])
        embed = ticket_embed(row, guild_name=guild.name if guild else "", show_user=True)
        embed.add_field(
            name="返答" + ("（DM で届けました）" if delivered else "（⚠️ DM が届きませんでした）"),
            value=safe(text)[:1024],
            inline=False,
        )
        await interaction.response.edit_message(embed=embed, view=decision_view(row, self._consult.publishable()))

    @tasks.loop(minutes=10)
    async def tick(self) -> None:
        if not self._consult.publishable():
            return
        await run_for_allowed_guilds(
            self.bot, self._guild_repo, self._config, self._tick_guild, error_label="相談の issue の見回りに失敗"
        )

    @tick.before_loop
    async def _before_tick(self) -> None:
        await self.bot.wait_until_ready()

    async def _tick_guild(self, guild: discord.Guild) -> None:
        for row, reason in await self._consult.sync_closed(guild.id):
            text = _CLOSED.get(reason, "閉じられました。")
            await self._dm(row["user_id"], f"相談 **{consult.ticket_code(row['id'])}** の{text}\n{row['issue_url']}")


async def setup(bot: "CasinoBot") -> None:
    cog = ConsultCog(bot, bot.config, bot.services.consult, bot.repos.guild)
    await bot.add_cog(cog)
    bot.bridges.register(IConsultButtonBridge, cog)
