"""運営向けの経済・イベント・還元率・統計・履歴操作（`/運営 付与/残高設定/イベント/還元率/統計/履歴`）。"""

from typing import TYPE_CHECKING

import discord

from cogs.admin.embeds import (
    LEVEL_NAME,
    click_history_embed,
    economy_summary_embed,
    pachinko_stats_embed,
    rtp_table_embed,
    user_inspect_embed,
)
from cogs.admin.targets import event_targets, pick_channel, pick_guild, pick_member
from cogs.karakuri.embeds import alerts_embed, owner_embed
from cogs.karakuri.governor_embeds import status_embed
from cogs.shared import ui
from cogs.shared.bridges import DeferredShopTitleBridge, IEventAdminBridge, require_bridge
from cogs.shared.tasks import allowed_guilds
from domain import shop

if TYPE_CHECKING:
    from cogs.admin.cog import ApprovalCog

MAX_KARAKURI = 5  # 一度に見るサーバーの数
GOVERNOR_ROWS = 6  # 調速機の最近の判断を並べる数


async def adjust(
    cog: "ApprovalCog", interaction: discord.Interaction, guild_id: str, user_id: str, amount: int, reason: str
) -> None:
    if amount == 0:
        await ui.reply_error(interaction, "金額には 0 以外の数（増やすなら正、引くなら負）を指定してください。")
        return
    verb = "付与" if amount > 0 else "没収"
    picked = await pick_member(cog.bot, interaction, guild_id, user_id, verb)
    if picked is None:
        return
    guild, member = picked
    delta, balance = cog._admin.adjust(guild.id, member.id, amount, f"{verb}（管理）{reason}".strip())
    if amount > 0:
        body = (
            f"{guild.name} の {member.mention}（{member.display_name}）に **{ui.pelica(delta)}** を付与しました"
            f"（残高 {ui.pelica(balance)}）。"
        )
        title = "付与しました"
    else:
        body = (
            f"{guild.name} の {member.mention}（{member.display_name}）から **{ui.pelica(-delta)}** を没収しました"
            f"（残高 {ui.pelica(balance)}）。"
        )
        title = "没収しました"
    await ui.reply_ok(interaction, body + (f"\n理由: {reason}" if reason else ""), title=title)


async def inspect_user(cog: "ApprovalCog", interaction: discord.Interaction, guild_id: str, user_id: str) -> None:
    picked = await pick_member(cog.bot, interaction, guild_id, user_id, "照会")
    if picked is None:
        return
    guild, member = picked
    info = cog._admin.inspect_user(guild.id, member.id, cog._clock.now_ts())
    report = cog._labor_svc.click_report(guild.id, member.id, 24)
    label = f"{member.display_name}（`{member.id}`）"
    await interaction.response.send_message(
        embed=user_inspect_embed(guild.name, label, info, report["clicks"]),
        ephemeral=True,
    )


async def clear_status(
    cog: "ApprovalCog", interaction: discord.Interaction, guild_id: str, user_id: str, target: str
) -> None:
    if target == "title_name":
        await reset_title_name(cog, interaction, guild_id, user_id)
        return
    labels = {
        "blacklist": ("ブラックリスト", cog._admin.clear_blacklist),
        "grace": ("破産猶予", cog._admin.clear_grace),
        "escape": ("海外逃亡クールダウン", cog._admin.clear_escape_cooldown),
    }
    label, fn = labels[target]
    picked = await pick_member(cog.bot, interaction, guild_id, user_id, f"{label}を解除")
    if picked is None:
        return
    guild, member = picked
    if not fn(guild.id, member.id):
        await ui.reply_warn(
            interaction,
            f"{guild.name} の {member.mention}（{member.display_name}）に、解除対象の{label}はありませんでした。",
            title="解除するものがありません",
        )
        return
    await ui.reply_ok(
        interaction,
        f"{guild.name} の {member.mention}（{member.display_name}）の **{label}** を解除しました。",
        title=f"{label}を解除しました",
    )


async def economy_summary(cog: "ApprovalCog", interaction: discord.Interaction, guild_id: str | None) -> None:
    guild = await pick_guild(cog.bot, interaction, guild_id) if guild_id else None
    if guild_id and guild is None:
        return
    targets = [guild] if guild else allowed_guilds(cog.bot, cog._guild_repo, cog._config)
    now = cog._clock.now_ts()
    embeds = [economy_summary_embed(g.name, cog._admin.economy_summary(g.id, now)) for g in targets[:10]]
    if embeds:
        await interaction.response.send_message(embeds=embeds, ephemeral=True)
    else:
        await ui.reply_error(interaction, "対象がありません")


async def karakuri_stats(cog: "ApprovalCog", interaction: discord.Interaction, guild_id: str | None) -> None:
    svc = cog._karakuri
    if svc is None:
        return await ui.reply_error(interaction, "からくりが接続されていません。")
    guild = await pick_guild(cog.bot, interaction, guild_id) if guild_id else None
    if guild_id and guild is None:
        return
    targets = [guild] if guild else allowed_guilds(cog.bot, cog._guild_repo, cog._config)
    if not targets:
        return await ui.reply_error(interaction, "対象がありません")
    await interaction.response.defer(ephemeral=True)  # 台帳を何週間分も読むので、先に受け付けだけ返す
    embeds = []
    for g in targets[:MAX_KARAKURI]:
        embeds.append(owner_embed(g.name, svc.last_seven_days(g.id), "からくり 直近7日", svc.history(g.id, 6)))
        if found := svc.alerts(g.id):
            embeds.append(alerts_embed(g.name, found))
        if cog._governor is not None:
            status = cog._governor.status(g.id, GOVERNOR_ROWS)
            embeds.append(status_embed(g.name, status, svc.clock.offset_hours()))
    for embed in embeds:  # 1 通の埋め込みの合計 6,000 字を超えないように、分けて送る
        await interaction.followup.send(embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


async def grant(
    cog: "ApprovalCog", interaction: discord.Interaction, guild_id: str, user_id: str, amount: int, reason: str
) -> None:
    picked = await pick_member(cog.bot, interaction, guild_id, user_id, "付与")
    if picked is None:
        return
    guild, member = picked
    balance = cog._admin.grant(guild.id, member.id, amount, f"付与（管理）{reason}".strip())
    await ui.reply_ok(
        interaction,
        f"{guild.name} の {member.mention}（{member.display_name}）に **{ui.pelica(amount)}** を付与しました（残高 {ui.pelica(balance)}）。"
        + (f"\n理由: {reason}" if reason else ""),
        title="付与しました",
    )


async def set_balance(
    cog: "ApprovalCog", interaction: discord.Interaction, guild_id: str, user_id: str, amount: int, reason: str
) -> None:
    picked = await pick_member(cog.bot, interaction, guild_id, user_id, "設定")
    if picked is None:
        return
    guild, member = picked
    before, after, debt_before, debt_after = cog._admin.set_balance(
        guild.id, member.id, amount, f"残高の設定（管理）{reason}".strip()
    )
    await ui.reply_ok(
        interaction,
        f"{guild.name} の {member.mention}（{member.display_name}）の残高を "
        f"**{ui.pelica(before)} → {ui.pelica(after)}** にしました（差額は台帳に残ります）。"
        + (f"\n帝愛の借金: **{ui.pelica(debt_before)} → {ui.pelica(debt_after)}**" if amount < 0 else "")
        + (f"\n理由: {reason}" if reason else ""),
        title="残高を設定しました",
    )


async def reset_title_name(cog: "ApprovalCog", interaction: discord.Interaction, guild_id: str, user_id: str) -> None:
    picked = await pick_member(cog.bot, interaction, guild_id, user_id, "初期名に戻す")
    if picked is None:
        return
    guild, member = picked
    initial = shop.title_text(shop.BY_ID[shop.NAMED_TITLE])
    if not cog._admin.reset_title_name(guild.id, member.id):
        await ui.reply_warn(
            interaction,
            f"{guild.name} の {member.mention}（{member.display_name}）の称号は、すでに初期名（{initial}）です。",
            title="戻すものがありません",
        )
        return
    await interaction.response.defer(ephemeral=True)
    problem, _others = await DeferredShopTitleBridge(cog.bot).sync_title_nick(member.id, guild, member)
    await interaction.followup.send(
        embed=ui.ok_embed(
            "称号の名前を戻しました",
            f"{guild.name} の {member.mention}（{member.display_name}）の称号を **{initial}** に戻しました。"
            + (f"\n⚠️ ニックネームには反映できませんでした: {problem}" if problem else ""),
        ),
        ephemeral=True,
    )


async def event_start(
    cog: "ApprovalCog",
    interaction: discord.Interaction,
    game: str,
    minutes: int,
    boost: int,
    guild_id: str | None,
    channel_id: str | None,
) -> None:
    picked = await pick_guild(cog.bot, interaction, guild_id) if guild_id else None
    if guild_id and picked is None:
        return
    ok, channel = await pick_channel(interaction, picked, channel_id)
    if not ok:
        return
    targets = event_targets(cog.bot, cog._guild_repo, cog._config, guild_id)
    if not targets:
        await ui.reply_error(interaction, "許可されているサーバーがありません。", title="開く先がありません")
        return
    event_bridge = await require_bridge(interaction, cog.bot, IEventAdminBridge, "イベント機能", cog._event_bridge)
    if event_bridge is None:
        return
    await interaction.response.defer(ephemeral=True)
    lines = [(await event_bridge.start_manual(g, game, boost, minutes, channel))[1] for g in targets]
    await interaction.followup.send(
        embed=ui.ok_embed(f"特別イベントを開きました（{len(targets)}サーバー）", "\n".join(lines)[:3900]),
        ephemeral=True,
    )


async def event_stop(cog: "ApprovalCog", interaction: discord.Interaction, guild_id: str | None) -> None:
    if guild_id and await pick_guild(cog.bot, interaction, guild_id) is None:
        return
    event_bridge = await require_bridge(interaction, cog.bot, IEventAdminBridge, "イベント機能", cog._event_bridge)
    if event_bridge is None:
        return
    await interaction.response.defer(ephemeral=True)
    lines = [
        (await event_bridge.stop_manual(g))[1] for g in event_targets(cog.bot, cog._guild_repo, cog._config, guild_id)
    ]
    await interaction.followup.send(
        embed=ui.embed("特別イベントを終わらせました", "\n".join(lines)[:3900] or "対象がありません。", ui.INFO),
        ephemeral=True,
    )


def _rtp_embed(cog: "ApprovalCog", guild: discord.Guild) -> discord.Embed:
    view = cog._governor.view(guild.id) if cog._governor is not None else None
    shift = view.level.rtp if view is not None else 0
    return rtp_table_embed(cog._admin.rtp_levels(guild.id), f"🎚️ {guild.name} の還元率", shift)


async def rtp_set(cog: "ApprovalCog", interaction: discord.Interaction, guild_id: str, game: str, level: int) -> None:
    guild = await pick_guild(cog.bot, interaction, guild_id)
    if guild is None:
        return
    changed = cog._admin.rtp_set(guild.id, None if game == "*" else game, level)
    await interaction.response.send_message(
        embeds=[
            ui.ok_embed(
                "還元率のレベルを変えました",
                f"{guild.name}: {'、'.join(changed)} → レベル {level}（{LEVEL_NAME[level]}）",
            ),
            _rtp_embed(cog, guild),
        ],
        ephemeral=True,
    )


async def rtp_list(cog: "ApprovalCog", interaction: discord.Interaction, guild_id: str | None) -> None:
    guild = await pick_guild(cog.bot, interaction, guild_id) if guild_id else None
    if guild_id and guild is None:
        return
    targets = [guild] if guild else allowed_guilds(cog.bot, cog._guild_repo, cog._config)
    embeds = [_rtp_embed(cog, g) for g in targets[:10]]
    if embeds:
        await interaction.response.send_message(embeds=embeds, ephemeral=True)
    else:
        await ui.reply_error(interaction, "対象がありません")


async def pachinko_stats(
    cog: "ApprovalCog", interaction: discord.Interaction, guild_id: str | None, days: int | None
) -> None:
    guild = None
    if guild_id:
        guild = await pick_guild(cog.bot, interaction, guild_id)
        if guild is None:
            return
    since = cog._clock.now_ts() - days * 86400 if days else None
    data = cog._admin.pachinko_stats(guild.id if guild else None, since)
    scope = (guild.name if guild else "全サーバー") + (f"・過去{days}日" if days else "・全期間")
    await interaction.response.send_message(embed=pachinko_stats_embed(data, scope), ephemeral=True)


async def click_history(
    cog: "ApprovalCog", interaction: discord.Interaction, guild_id: str, user_id: str, hours: int
) -> None:
    picked = await pick_member(cog.bot, interaction, guild_id, user_id, "確認")
    if picked is None:
        return
    guild, member = picked
    report = cog._labor_svc.click_report(guild.id, member.id, hours)
    tz = cog._labor_svc.clock.offset_hours()
    await interaction.response.send_message(
        embed=click_history_embed(f"{guild.name} の {member.display_name}", report, tz, hours), ephemeral=True
    )
