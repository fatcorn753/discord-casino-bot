"""帝愛共済（#34・#193・#253）— `/共済`。帝愛銀行の最後の損を負う代わりに、余剰から配当を受け取る持分。

- 総口数はサーバーごとに 10,000口で固定（#93）。新しい人は、オファー枠からの購入か帝愛の競り（`/共済 状況` パネルの「入札する」）で手に入れる
- 破産・休眠で帝愛が回収した口は、入札の競りに出す（値段は入札で決まる）
- 口は、`/共済 オファー` の Composite オファー枠ツリー（相手・口数・単価・有効期限・子枠）で提示でき、
  買い手は `/共済 板` パネルの「📥 買う板」の選択肢から枠を選ぶと開くモーダルで分割購入できる（手数料とペア日次上限は P2P と合算。#237）。
  準備率が低いときは止まる
- `/共済 動議` で、帝愛信託の上乗せ金利を変えられる。いくつも並行でき、告知チャンネルにボタンつきで出る（#94）。
  賛成が反対より多く、かつ流通口数の一定割合以上なら可決し、締めた順に後勝ちで決まる
- `/共済 状況`（口座・ガバナンス）のパネルからは帝愛の競りへの入札・動議への投票を、`/共済 板`（P2P 市場）のパネルからは
  気配板の閲覧・オファー枠の売買・待機入札の取消をその場で操作できる（#253）
- 配当・動議の締め・競り・オファー枠の失効は、1分ごとの見回りで行う
"""

import logging
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from cogs.kyosai.board_panel import BoardPanel, board_embed
from cogs.kyosai.offer_format import offer_panel_embed
from cogs.kyosai.offer_panel import OfferFramePanel
from cogs.kyosai.panel import (
    KyosaiPanel,
    MotionButton,
    auction_post,
    edit_closed_post,
    motion_embed,
    motion_result,
    motion_view,
    offer_auction_post,
    panel_embed,
)
from cogs.kyosai.panel import status_embed as status_embed  # tests からの再エクスポート
from cogs.shared import approval_guard, logthrottle, ui
from cogs.shared.announce import announce_channel
from cogs.shared.bridges import BotBridges, IKyosaiVoteBridge
from cogs.shared.messages import format_failure
from cogs.shared.tasks import run_for_allowed_guilds
from domain import kyosai
from domain.errors import Failure
from domain.ports.repos import IGuildRepo
from services.kyosai import KyosaiService

_log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from cogs.shared.bot import CasinoBot


class KyosaiCog(commands.Cog, IKyosaiVoteBridge):
    def __init__(self, bot: commands.Bot, config: dict[str, Any], kyosai_svc: KyosaiService, guild_repo: IGuildRepo):
        self.bot = bot
        self._config = config
        self._kyosai = kyosai_svc
        self._guild_repo = guild_repo

    async def cog_load(self) -> None:
        self.bot.add_dynamic_items(MotionButton)
        self.tick.start()

    async def cog_unload(self) -> None:
        self.tick.cancel()
        bridges = getattr(self.bot, "bridges", None)
        if isinstance(bridges, BotBridges):
            bridges.unregister(IKyosaiVoteBridge, self)

    group = app_commands.Group(
        name="共済", description="🏛️ 帝愛共済（配当と、最後の損の負担・口の競りと板・オファー・動議）", guild_only=True
    )

    async def _fail(self, interaction: discord.Interaction, reason: Any) -> None:
        await ui.reply_error(interaction, format_failure(reason), title="できません")

    @group.command(
        name="状況",
        description="自分の口・配当・帝愛の競り・動議を見る（入札・投票はパネルから。売買と競りへの入札は `/共済 板` でも）",
    )
    async def status(self, interaction: discord.Interaction):
        gid = ui.guild_id_of(interaction)
        uid = interaction.user.id
        await ui.send_pre_edited(
            interaction,
            embed=panel_embed(self._kyosai, gid, uid),
            view=KyosaiPanel(self._kyosai, self._guild_repo, uid, gid),
            ephemeral=True,
        )

    @group.command(
        name="板",
        description="気配板と口の売買（買う板/売る板）・帝愛の競りへの入札・待機中の入札の取消（パネルから操作）",
    )
    async def board(self, interaction: discord.Interaction):
        gid = ui.guild_id_of(interaction)
        uid = interaction.user.id
        await ui.send_pre_edited(
            interaction,
            embed=board_embed(self._kyosai, gid, uid),
            view=BoardPanel(self._kyosai, self._guild_repo, uid, gid),
            ephemeral=True,
        )

    @group.command(
        name="オファー",
        description="共済の口の売買オファー枠を管理する（作成・編集・削除はパネルから）",
    )
    async def offer_frames(self, interaction: discord.Interaction):
        gid = ui.guild_id_of(interaction)
        uid = interaction.user.id
        await ui.send_pre_edited(
            interaction,
            embed=offer_panel_embed(self._kyosai, gid, uid),
            view=OfferFramePanel(self._kyosai, self._guild_repo, uid, gid),
            ephemeral=True,
        )

    @group.command(
        name="動議", description="帝愛信託の上乗せ金利を変える動議を出す（告知チャンネルに出て、口数で決まる）"
    )
    @app_commands.rename(premium="上乗せ金利")
    @app_commands.describe(
        premium=f"1日あたりの上乗せ金利（％。0より大きく。出せるのは口を {kyosai.MOTION_MIN_UNITS:,}口 以上持つ人）"
    )
    async def propose(
        self,
        interaction: discord.Interaction,
        premium: app_commands.Range[float, 0.001, kyosai.PREMIUM_LIMIT * 100],
    ):
        gid = ui.guild_id_of(interaction)
        ok, result = self._kyosai.propose(gid, interaction.user.id, premium / 100)
        if not ok:
            return await self._fail(interaction, result)
        assert not isinstance(result, Failure)
        motion_id = result["id"]
        m = self._kyosai.motion(gid, motion_id) or result
        channel = announce_channel(interaction.guild, self._guild_repo) if interaction.guild else None
        membed, mview = motion_embed(m), motion_view(motion_id)
        if channel is not None and channel.id != interaction.channel_id:
            await ui.reply_ok(
                interaction, f"動議 #{motion_id} を {channel.mention} に告知しました。", title="🗳️ 動議を出しました"
            )
            try:
                msg = await ui.send_channel(channel, embed=membed, view=mview)
                if msg is not None:
                    await ui.pre_edit_message(msg, embed=membed, view=mview)
            except discord.HTTPException as exc:
                logthrottle.warn(("kyosai", gid), f"共済の動議を告知できません: guild={gid}: {exc!r}")
                msg = await interaction.followup.send(embed=membed, view=mview, wait=True)
                await ui.pre_edit_message(msg, embed=membed, view=mview)
        else:
            await ui.send_pre_edited(interaction, embed=membed, view=mview)
            msg = await interaction.original_response()
        if msg is not None and getattr(msg, "id", None):
            self._kyosai.set_motion_message(gid, motion_id, msg.channel.id, msg.id)
            await ui.pin_message(msg, log_key=("kyosai-pin", gid), label=f"共済の動議 #{motion_id}")

    # ------------------------------ 動議の告知ボタン ------------------------------ #
    async def handle_vote(self, interaction: discord.Interaction, yes: bool, motion_id: int) -> None:
        if not await approval_guard.feature_guard(interaction, self._guild_repo, "kyosai"):
            return
        gid = ui.guild_id_of(interaction)

        ok, result = self._kyosai.vote(gid, interaction.user.id, yes, motion_id)
        if not ok:
            closed = self._kyosai.motion(gid, motion_id)
            if closed is not None and closed["status"] != "open":
                # 締めたあとのボタン（再起動の前に出た投稿など）: 投稿を結果に書き換えて、ボタンとピン留めを外す
                await interaction.response.edit_message(embed=motion_embed(closed), view=None)
                if getattr(interaction, "message", None) is not None:
                    await ui.unpin_message(
                        interaction.message, log_key=("kyosai-unpin", gid), label=f"共済の動議 #{motion_id}"
                    )
                await interaction.followup.send(f"動議 #{motion_id} は締め切られています。", ephemeral=True)
                return
            await ui.reply_error(interaction, format_failure(result), title="できません")
            return
        m = self._kyosai.motion(gid, motion_id)
        if m is not None:
            await interaction.response.edit_message(embed=motion_embed(m))
            await interaction.followup.send(
                f"動議 #{motion_id} に **{'賛成' if yes else '反対'}** を入れました。", ephemeral=True
            )
        else:
            await interaction.response.send_message(f"**{'賛成' if yes else '反対'}** を入れました。", ephemeral=True)

    # ------------------------------ 見回り（毎分） ------------------------------ #
    @tasks.loop(minutes=1)
    async def tick(self):
        await run_for_allowed_guilds(
            self.bot, self._guild_repo, self._config, self._tick_guild, error_label="帝愛共済の見回りに失敗"
        )

    @tick.before_loop
    async def _before(self):
        await self.bot.wait_until_ready()

    async def _tick_guild(self, guild: discord.Guild) -> None:
        dividend, motions, auctions, offer_auctions = self._kyosai.tick(guild.id)
        if dividend:
            _log.info(f"共済の配当: guild={guild.id} {dividend}")
        for m in motions:
            await edit_closed_post(guild, m)
        posts = (
            [motion_result(m) for m in motions]
            + [p for p in map(auction_post, auctions) if p is not None]
            + [p for p in map(offer_auction_post, offer_auctions) if p is not None]
        )
        if not posts:
            return
        channel = announce_channel(guild, self._guild_repo)
        if channel is None:
            return
        for title, text in posts:
            try:
                await ui.send_channel(channel, embed=ui.embed(title, text))
            except discord.HTTPException as exc:
                logthrottle.warn(("kyosai", guild.id), f"共済の告知を投稿できません: guild={guild.id}: {exc!r}")


async def setup(bot: "CasinoBot") -> None:
    cog = KyosaiCog(bot, bot.config, bot.services.kyosai, bot.repos.guild)
    await bot.add_cog(cog)
    bot.bridges.register(IKyosaiVoteBridge, cog)
