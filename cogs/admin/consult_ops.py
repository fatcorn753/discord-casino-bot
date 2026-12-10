"""運営向けの相談の操作（`/運営 相談 照会/一覧/非表示`）。だれが出したかを見られるのは、持ち主だけ。"""

from typing import TYPE_CHECKING

import discord

from cogs.consult.views import STATUS_LABEL, decision_view, safe, ticket_embed
from cogs.shared import ui
from cogs.shared.messages import format_failure
from domain import consult
from domain.errors import Failure

if TYPE_CHECKING:
    from cogs.admin.cog import ApprovalCog

_LIST_LIMIT = 15


def _ticket(text: str) -> int | None:
    return consult.parse_ticket(text)


def _hidden(interaction: discord.Interaction) -> bool:
    """サーバーでは本人だけに見せる（送った人が出るため）。DM ではほかに見る人がいないので、残る形で出す。"""
    return interaction.guild is not None


async def show(cog: "ApprovalCog", interaction: discord.Interaction, ticket: str) -> None:
    """1 件を、送った人とサーバーつきで見せる。判断待ちなら判断ボタンも出す。"""
    ticket_id = _ticket(ticket)
    row = cog._consult.find(ticket_id) if ticket_id is not None and cog._consult else None
    if row is None:
        return await ui.reply_error(interaction, "その番号の相談はありません。", title="見つかりません")
    guild = cog.bot.get_guild(row["guild_id"])
    embed = ticket_embed(row, guild_name=guild.name if guild else "", show_user=True)
    view = decision_view(row, cog._consult.publishable()) if cog._consult else None
    if view is None:
        await interaction.response.send_message(embed=embed, ephemeral=_hidden(interaction))
    else:
        await interaction.response.send_message(embed=embed, view=view, ephemeral=_hidden(interaction))


async def listing(cog: "ApprovalCog", interaction: discord.Interaction, status: str | None) -> None:
    rows = cog._consult.recent(_LIST_LIMIT, status) if cog._consult else []
    if not rows:
        return await ui.reply_warn(interaction, "該当する相談はありません。", title="相談の一覧")
    lines = [
        f"`{consult.ticket_code(r['id'])}` {STATUS_LABEL.get(r['status'], r['status'])}・"
        f"{consult.KINDS.get(r['kind'], r['kind'])}・<@{r['user_id']}>・{safe(r['title'])}"
        for r in rows
    ]
    await ui.reply_embed(
        interaction,
        ui.embed(f"📮 相談の一覧（新しい順・{len(rows)}件）", "\n".join(lines)),
        ephemeral=_hidden(interaction),
    )


async def hide(cog: "ApprovalCog", interaction: discord.Interaction, ticket: str) -> None:
    ticket_id = _ticket(ticket)
    if ticket_id is None or cog._consult is None:
        return await ui.reply_error(interaction, "その番号の相談はありません。", title="見つかりません")
    await interaction.response.defer(ephemeral=True)  # GitHub への送信が 3 秒を超えることがある
    ok, result = await cog._consult.hide(ticket_id)
    if not ok:
        return await ui.reply_error(interaction, format_failure(result))
    assert not isinstance(result, Failure)
    text = f"相談 {consult.ticket_code(ticket_id)} を非表示にしました。" + (
        "公開していた issue は、題名と本文を差し替えて閉じました。" if result["issue_number"] is not None else ""
    )
    await interaction.followup.send(embed=ui.ok_embed("非表示にしました", text), ephemeral=True)
