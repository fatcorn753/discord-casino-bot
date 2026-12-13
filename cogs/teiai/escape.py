"""海外逃亡チャンス！！: 船の ASCII アートが進んで、数秒後に「成功！」か「失敗！」が出る（cogs/teiai/panel.py から使う）。

当たり外れは、押した時点で infra/db/debt/ の escape_attempt が決める。ここは見せ方だけ（読み込まれる Cog ではない）。
"""

import asyncio

import discord

from cogs.shared import ui
from cogs.shared.confirm import confirm_action
from cogs.shared.messages import format_failure
from cogs.teiai.texts import (
    ESCAPE_FRAME_SECONDS as FRAME_SECONDS,
)
from cogs.teiai.texts import (
    FAIL_ART as FAIL_ART,
)
from cogs.teiai.texts import (
    PROGRESS as PROGRESS,
)
from cogs.teiai.texts import (
    SHIP as SHIP,
)
from cogs.teiai.texts import (
    SUCCESS_ART as SUCCESS_ART,
)
from cogs.teiai.texts import (
    WAVES as WAVES,
)
from domain import teiai
from domain.errors import Failure
from services.teiai import TeiaiService


def ship_frame(step: int) -> str:
    indent = " " * (1 + step * 2)
    lines = [indent + row for row in SHIP]
    return "\n".join(lines + [WAVES[step % 2], WAVES[(step + 1) % 2]])


def block(text: str) -> str:
    return f"```\n{text.strip(chr(10))}\n```"


async def post_public(
    interaction: discord.Interaction, embed: discord.Embed
) -> discord.Message | discord.WebhookMessage:
    """チャンネルに公開で投稿する。パネルは本人にだけ見える（ephemeral）ので、その followup は本人にしか見えない。

    そのため followup ではなくチャンネルへ直接送る。送れない（権限なし・DM）ときだけ followup に落とす。
    """
    channel = interaction.channel
    if isinstance(channel, discord.abc.Messageable):
        try:
            return await channel.send(embed=embed)
        except discord.HTTPException:
            pass
    return await interaction.followup.send(embed=embed, wait=True)


async def run_escape(
    interaction: discord.Interaction,
    teiai_svc: TeiaiService,
    after_success,
) -> None:
    """確認 → 当たり外れを決める → 船のアニメーション → 結果。公開メッセージで見せる。"""
    uid, gid = interaction.user.id, ui.guild_id_of(interaction)
    debt = teiai_svc.debt_of(gid, uid)
    wait_sec, rec_sec = teiai_svc.escape_recovery_status(gid, uid)
    recovery_note = (
        f"いま挑戦できます（完全回復までの残存タイマー: {rec_sec / 3600:.1f}時間）"
        if wait_sec <= 0
        else f"解禁までカタギ時間であと **{wait_sec / 3600:.1f}時間**（残存タイマー: {rec_sec / 3600:.1f}時間）"
    )
    ok = await confirm_action(
        interaction,
        "海外逃亡を試しますか？",
        f"成功率は **{teiai.ESCAPE_CHANCE:.0%}**（{recovery_note}）。\n"
        "・**成功**: 全財産とショップの全品を**置いていき**、帝愛の借金が**全額ゼロ**になります"
        f"（貸付は免責・貸付や種銭・信用は{teiai.BLACKLIST_DAYS}日のブラックリスト）。\n"
        f"・**失敗**: 罰金（借金の**{teiai.ESCAPE_FINE_RATE:.0%}**・最低{teiai.ESCAPE_FINE_MIN:,}ペリカ）が借金に加わります。\n"
        f"・実行すると回復タイマーが伸び、借金・延滞・BL なしの**カタギ時間**で半分消化すると次回が解禁されます"
        f"（直近{teiai.ESCAPE_TRANSFER_COOLDOWN_DAYS}日以内に送金があると不可）。\n"
        f"いまの借金: {ui.pelica(debt)}",
        "逃亡する！",
    )
    if ok is not True:
        return
    done, result = teiai_svc.escape_attempt(gid, uid)
    if not done:
        return await ui.reply_error(interaction, format_failure(result), title="逃亡できません")
    assert not isinstance(result, Failure)
    name = interaction.user.display_name
    title = f"🚢 {name} が、海外逃亡を試みる！！"
    first = ui.embed(title, f"{PROGRESS[0]}\n{block(ship_frame(0))}", ui.INFO)
    message = await post_public(interaction, first)
    for step in range(1, len(PROGRESS)):
        await asyncio.sleep(FRAME_SECONDS)
        await message.edit(embed=ui.embed(title, f"{PROGRESS[step]}\n{block(ship_frame(step))}", ui.INFO))
    await asyncio.sleep(FRAME_SECONDS)
    if result["escaped"]:
        b = result["bankrupt"]
        assert b is not None  # 成功時は自己破産の結果が入っている
        text = (
            f"{block(SUCCESS_ART)}\n**成功！！** 帝愛の借金は、**ゼロ**になりました。\n"
            f"置いてきた財産: {ui.pelica(b['seized'])}（帝愛への配当 {ui.pelica(b['senior_paid'])}・"
            f"貸付への配当 {ui.pelica(b['junior_paid'])}・免責になった貸付 {ui.pelica(b['forgiven'])}）"
        )
        embed = ui.embed(f"🎉 {name} の海外逃亡、成功！！", text, ui.OK)
    else:
        text = (
            f"{block(FAIL_ART)}\n**失敗…！** 沿岸警備隊に捕まりました。\n"
            f"罰金 {ui.pelica(result['fine'])} が借金に加わり、借金は {ui.pelica(result['debt'])} になりました。\n"
            "次に試すには、完済（借金・延滞・ブラックリストなし）の状態でカタギ時間を積み、回復タイマーを半分まで消化する必要があります。"
        )
        embed = ui.embed(f"🚨 {name} の海外逃亡、失敗…", text, ui.ERROR)
    await message.edit(embed=embed)
    teiai_svc.take_notices(gid, uid)
    if result["escaped"]:
        await after_success(interaction)
