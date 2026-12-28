"""`/運営 機能`: サーバーごとに、賭け事や仕組みを止める・再開する・一覧する。"""

from typing import TYPE_CHECKING

import discord

from cogs.admin.targets import parse_user_id, pick_guild
from cogs.karakuri.governor_embeds import status_embed
from cogs.shared import ui
from cogs.shared.tasks import allowed_guilds
from domain import features, karakuri

if TYPE_CHECKING:
    from cogs.admin.cog import ApprovalCog


def features_embed(guild_name: str, off: set[str]) -> discord.Embed:
    lines = [f"{'⏸️ 停止中' if key in off else '▶️ 稼働中'}　{name}" for key, name in features.FEATURES.items()]
    return ui.embed(f"🎛️ {guild_name} の機能", "\n".join(lines))


async def feature_set(
    cog: "ApprovalCog", interaction: discord.Interaction, guild_id: str, feature: str, on: bool
) -> None:
    guild = await pick_guild(cog.bot, interaction, guild_id)
    if guild is None:
        return
    keys = list(features.FEATURES) if feature == "*" else [feature]
    for key in keys:
        cog._guild_repo.set_feature(guild.id, key, on)
    # 再開した瞬間に、前の調整が予告なしで戻ってこないように、記録もふだんの設定へ戻す
    restored = not on and karakuri.FEATURE in keys and cog._governor is not None and cog._governor.reset(guild.id)
    names = "すべての機能" if feature == "*" else features.label(feature)
    text = (
        f"{guild.name}: **{names}** を再開しました。"
        if on
        else f"{guild.name}: **{names}** を止めました。新しく始めることだけを止めます。"
        "止める前に始めたもの（賭け金を預かった大会・レース・建玉など）は、いつもどおり精算します。"
    )
    if restored:
        text += "\n🎚️ 調速機が動かしていた（または予告していた）利息・生活費・還元率は、ふだんの設定に戻しました。みんなへの告知は出していません。"
    await interaction.response.send_message(
        embeds=[
            ui.ok_embed("▶️ 再開しました" if on else "⏸️ 止めました", text),
            features_embed(guild.name, cog._guild_repo.features_off(guild.id)),
        ],
        ephemeral=True,
    )


async def governor_mode(cog: "ApprovalCog", interaction: discord.Interaction, guild_id: str, live: bool) -> None:
    svc = cog._governor
    if svc is None:
        return await ui.reply_error(interaction, "調速機が接続されていません。")
    guild = await pick_guild(cog.bot, interaction, guild_id)
    if guild is None:
        return
    if left := svc.set_live(guild.id, live):
        return await ui.reply_error(
            interaction, f"お試しの案が、あと {left} 回たりません。毎週の案を見てから、本番にしてください。"
        )
    text = (
        "次の判断から、告知チャンネルで予告して、次の月曜 0:00 に動かします。"
        if live
        else "利息・生活費・還元率を、ふだんの設定に戻しました。これからは案だけを知らせます。"
    )
    await interaction.response.send_message(
        embeds=[
            ui.ok_embed("▶️ 調速機を本番にしました" if live else "🧪 調速機をお試しにしました", text),
            status_embed(guild.name, svc.status(guild.id, 3), svc.clock.offset_hours()),
        ],
        ephemeral=True,
    )


async def feature_list(cog: "ApprovalCog", interaction: discord.Interaction, guild_id: str | None) -> None:
    guild = await pick_guild(cog.bot, interaction, guild_id) if guild_id else None
    if guild_id and guild is None:
        return
    targets = [guild] if guild else allowed_guilds(cog.bot, cog._guild_repo, cog._config)
    embeds = [features_embed(g.name, cog._guild_repo.features_off(g.id)) for g in targets[:10]]
    if embeds:
        await interaction.response.send_message(embeds=embeds, ephemeral=True)
    else:
        await ui.reply_error(interaction, "対象がありません")


async def clear_sessions(cog: "ApprovalCog", interaction: discord.Interaction, user_id: str | None) -> None:
    sessions = cog._sessions
    if sessions is None:
        await ui.reply_error(interaction, "セッション管理が接続されていません。")
        return
    if user_id is None:
        active = sessions.active_users()
        if not active:
            await ui.reply_ok(interaction, "現在ロック中のセッションはありません。", title="セッション一覧")
            return
        cleared = sessions.force_clear(None)
        mentions = "、".join(f"<@{u}>" for u in active[:20])
        await ui.reply_ok(
            interaction,
            f"ロック中だった **{cleared}人** のセッションを強制解除しました。\n対象: {mentions}",
            title="セッションを解除しました",
        )
        return
    uid = parse_user_id(user_id)
    if uid is None:
        await ui.reply_error(interaction, "ユーザーIDを数字で指定してください。")
        return
    cleared = sessions.force_clear(uid)
    if cleared:
        await ui.reply_ok(
            interaction, f"<@{uid}> のセッションロックを強制解除しました。", title="セッションを解除しました"
        )
    else:
        await ui.reply_warn(interaction, f"<@{uid}> は現在セッションロック中ではありません。", title="対象がありません")
