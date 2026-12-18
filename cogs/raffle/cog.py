"""抽選 — 毎日の自動開催と、Bot の持ち主の開催（`/運営 抽選 …`）。参加費を先に預かり、締切に全額を当選者へ渡す。参加はボタン。

- 形式は「くじ」（参加者から1人）と「ビンゴ」（最初に1列揃えた人。同じ球なら山分け）。自動開催は日ごとに交互。
- ビンゴは締切の時点で当選者を決めて精算し、そのあと参加者全員に開始を知らせ、全員のカードを1人1通で出して、
  球を1つずつ実況する（結果を先に漏らさない）。球のたびに、その数字を持つカードの投稿だけを書き換える。
- 参加費は全員同じ額（掛金）。集めた参加費の全額（手数料なし）が当選者へ渡る。
- 参加者が2人に満たないとき、中止したときは、全員に全額を返す。
- 開催状況と参加者は DB に保存する。Bot が再起動しても、ボタンは動き、締切を過ぎていれば起動後に締める。
- ミッション・連勝・週間ランキング・突発イベントには数えない。
"""

import asyncio
import logging
import random
from collections.abc import Awaitable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeVar

import discord
from discord.ext import commands, tasks

from cogs.raffle.embeds import (
    bingo_card_post_embed,
    bingo_frame_embed,
    bingo_start_embed,
    card_embed,
    mention_chunks,
)
from cogs.raffle.embeds import cancelled_embed as cancelled_embed  # （result_embed はテストも参照）
from cogs.raffle.embeds import raffle_embed as raffle_embed
from cogs.raffle.embeds import result_embed as result_embed
from cogs.raffle.views import JoinView
from cogs.shared import approval_guard, logthrottle, ui
from cogs.shared.announce import announce_channel
from cogs.shared.bridges import BotBridges, IRaffleAdminBridge
from cogs.shared.messages import format_failure
from cogs.shared.tasks import run_for_allowed_guilds
from domain.ports import get_catalogs
from domain.ports.contracts import RaffleResult
from domain.ports.repos import IGuildRepo
from domain.raffle import BINGO, KIND_LABELS, LOTTERY, SCHEDULE_HOST
from services.raffle import RaffleService

_log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from cogs.shared.bot import CasinoBot

_RAFFLE_CFG = get_catalogs().economy().raffle
MIN_FEE = _RAFFLE_CFG.min_fee  # 参加費の最小。上限はない
RANDOM_FEE_RANGE = _RAFFLE_CFG.random_fee_range  # 参加費を省略したときの、ランダムの範囲
DEFAULT_MINUTES = _RAFFLE_CFG.default_minutes
SCHEDULE_OPEN_HOUR = _RAFFLE_CFG.schedule_open_hour
SCHEDULE_CLOSE_HOUR = _RAFFLE_CFG.schedule_close_hour
FRAME_SECONDS = _RAFFLE_CFG.bingo_frame_seconds
RNG = random.SystemRandom()  # 参加費を省略したときの乱数。テストは rng を注入して決定性を担保する
T = TypeVar("T")


@dataclass
class _CardPost:
    """実況中に出した1人分のカードの投稿と、最後に出した見た目（変わったときだけ書き換える）。"""

    message: Any
    look: tuple[str | None, str | None]


def _look(embed: discord.Embed) -> tuple[str | None, str | None]:
    return embed.title, embed.description


class RaffleCog(commands.Cog, IRaffleAdminBridge):
    def __init__(
        self,
        bot: commands.Bot,
        config: dict[str, Any],
        raffle_svc: RaffleService,
        guild_repo: IGuildRepo,
    ) -> None:
        self.bot = bot
        self._config = config
        self._raffle = raffle_svc
        self._guild_repo = guild_repo
        self._live: set[asyncio.Task[None]] = set()  # 実況中のビンゴ（参照を持っておかないと途中で回収される）
        self.sleep = asyncio.sleep  # テストで差し替える

    async def cog_load(self) -> None:
        self.bot.add_view(JoinView(self, bingo=True))  # 両方のボタンの custom_id を受ける
        self.tick.start()

    async def cog_unload(self) -> None:
        self.tick.cancel()
        bridges = getattr(self.bot, "bridges", None)
        if isinstance(bridges, BotBridges):
            bridges.unregister(IRaffleAdminBridge, self)

    # ------------------------------ 運営の操作（`/運営 抽選 …` から呼ぶ。サーバーは持ち主が指定する） ------------------------------ #
    async def host(
        self,
        guild: discord.Guild,
        host_id: int,
        fee: int | None = None,
        minutes: int = DEFAULT_MINUTES,
        channel: discord.abc.Messageable | None = None,
        rng: random.Random | None = None,
        kind: str = LOTTERY,
        closes: float | None = None,
    ) -> tuple[bool, str]:
        """そのサーバーの告知チャンネル（channel を渡せば、そのチャンネル）に、抽選の募集を出す。(成功か, 説明) を返す。

        closes を渡せば締切はその時刻（自動開催）。渡さなければ minutes 分後。
        """
        target = channel or announce_channel(guild, self._guild_repo)
        if target is None:
            return (
                False,
                "投稿できるチャンネルがありません（ランキング掲示のチャンネル、またはシステムチャンネルに、投稿の権限が必要です）。",
            )
        r = rng if rng is not None else RNG
        fee = fee or r.randint(RANDOM_FEE_RANGE[0] // 100, RANDOM_FEE_RANGE[1] // 100) * 100
        target_id = getattr(target, "id", 0) or 0
        ok, reason = self._raffle.open(guild.id, host_id, fee, minutes, target_id, kind=kind, closes=closes)
        if not ok:
            return False, format_failure(reason)
        raffle = self._raffle.current(guild.id)
        assert raffle is not None
        try:
            post_kw = {
                "embed": raffle_embed(raffle),
                "view": JoinView(self, bingo=kind == BINGO),
                "allowed_mentions": discord.AllowedMentions.none(),
            }
            message = await ui.send_channel(target, **post_kw)
            if message is not None:
                await ui.pre_edit_message(message, **post_kw)
        except discord.HTTPException as exc:
            self._raffle.cancel(guild.id)  # 投稿できなかったので、募集はなかったことにする
            return False, f"投稿できませんでした: {exc}"
        if message is not None:
            self._raffle.set_message(guild.id, raffle["id"], message.id)
            await ui.pin_message(message, log_key=("raffle-pin", guild.id), label=f"抽選 #{raffle['id']}")
        mention = getattr(target, "mention", str(target))
        return True, (
            f"{guild.name} の {mention} に{KIND_LABELS[kind]}を投稿しました"
            f"（参加費 {ui.pelica(fee)}・締切 <t:{int(raffle['closes'])}:f>）。"
        )

    async def repost(self, guild: discord.Guild, channel: discord.abc.Messageable | None = None) -> tuple[bool, str]:
        """募集中の抽選の投稿を、告知チャンネル（channel を渡せば、そのチャンネル）に出し直す（古い投稿は消す）。"""
        raffle = self._raffle.current(guild.id)
        if raffle is None:
            return False, "募集中の抽選がありません。"
        target = channel or announce_channel(guild, self._guild_repo)
        if target is None:
            return False, "投稿できるチャンネルがありません。"
        old_channel, old_id = guild.get_channel(raffle["channel_id"]), raffle["message_id"]
        try:
            post_kw = {
                "embed": raffle_embed(raffle),
                "view": JoinView(self, bingo=raffle["kind"] == BINGO),
                "allowed_mentions": discord.AllowedMentions.none(),
            }
            message = await ui.send_channel(target, **post_kw)
            if message is not None:
                await ui.pre_edit_message(message, **post_kw)
        except discord.HTTPException as exc:
            return False, f"投稿できませんでした: {exc}"
        target_id = getattr(target, "id", 0) or 0
        if message is not None:
            self._raffle.set_message(
                guild.id, raffle["id"], message.id, target_id
            )  # 古い投稿のボタンは、これで無効になる
            await ui.pin_message(message, log_key=("raffle-pin", guild.id), label=f"抽選 #{raffle['id']}")
        if old_channel is not None and old_id:
            try:
                old_msg = ui.partial_message(old_channel, old_id)
                if old_msg is not None:
                    await old_msg.delete()
            except discord.HTTPException:
                pass  # すでに消えている・消せない場合は、そのままにする
        mention = getattr(target, "mention", str(target))
        return True, f"{guild.name} の {mention} に出し直しました。"

    async def cancel(self, guild: discord.Guild) -> tuple[bool, str]:
        """募集中の抽選をやめて、参加費を全員に返す。"""
        raffle = self._raffle.cancel(guild.id)
        if raffle is None:
            return False, "募集中の抽選がありません。"
        await self._finish_message(
            guild,
            raffle,
            cancelled_embed(raffle),
        )
        return True, f"{guild.name} の抽選を中止し、{len(raffle['entries'])}人に返金しました。"

    # ------------------------------ 参加ボタン ------------------------------ #
    async def on_join(self, interaction: discord.Interaction) -> None:
        if not await approval_guard.allow_component(interaction, self._guild_repo, self._config, feature="raffle"):
            return
        gid = ui.guild_id_of(interaction)
        raffle = self._raffle.current(gid)

        if raffle is None or interaction.message is None or raffle["message_id"] != interaction.message.id:
            await ui.reply_error(interaction, "", title="募集は終わりました")
            return
        ok, reason = self._raffle.join(gid, interaction.user.id)
        if not ok:
            await ui.reply_error(interaction, format_failure(reason), title="参加できません")
            return
        raffle = self._raffle.current(gid)
        assert raffle is not None
        await interaction.response.edit_message(embed=raffle_embed(raffle))
        joined = ui.ok_embed(
            "参加しました",
            f"参加費 {ui.pelica(raffle['fee'])} を預かりました。結果は締切にこのメッセージの下へ出ます。",
        )
        card = raffle["cards"].get(interaction.user.id)
        if card:
            await interaction.followup.send(embeds=[joined, card_embed(card)], ephemeral=True)
        else:
            await interaction.followup.send(embed=joined, ephemeral=True)

    async def on_card(self, interaction: discord.Interaction) -> None:
        """ビンゴの自分のカードを、本人だけに見せる。"""
        raffle = self._raffle.current(ui.guild_id_of(interaction))
        if raffle is None or interaction.message is None or raffle["message_id"] != interaction.message.id:
            await ui.reply_error(interaction, "", title="募集は終わりました")
            return
        card = raffle["cards"].get(interaction.user.id)
        if card is None:
            await ui.reply_error(
                interaction,
                "まだカードを買っていません。「カードを買う」から参加できます。",
                title="カードがありません",
            )
            return
        await interaction.response.send_message(embed=card_embed(card), ephemeral=True)

    # ------------------------------ 締切 ------------------------------ #
    @tasks.loop(seconds=20)
    async def tick(self) -> None:
        try:
            await self.run_once()
        except Exception as exc:
            _log.warning(f"抽選の確認に失敗: {exc!r}")

    @tick.before_loop
    async def _before(self) -> None:
        await self.bot.wait_until_ready()

    async def run_once(self) -> None:
        async def _handle(guild: discord.Guild) -> None:
            done = self._raffle.close_if_due(guild.id)
            if done is not None:
                if done["steps"]:
                    task = asyncio.create_task(self._play_bingo(guild, done))
                    self._live.add(task)
                    task.add_done_callback(self._live.discard)
                else:
                    await self._finish_message(guild, done, result_embed(done))
            await self._open_scheduled(guild)

        await run_for_allowed_guilds(
            self.bot,
            self._guild_repo,
            self._config,
            _handle,
            error_label="抽選を締められません",
        )

    async def _open_scheduled(self, guild: discord.Guild) -> None:
        """毎日の自動開催。募集時間の中で、まだ出していなければ出す（機能を止めているサーバーには出さない）。"""
        if approval_guard.feature_off(self._guild_repo, guild.id, "raffle"):
            return
        due = self._raffle.scheduled_due(guild.id, SCHEDULE_OPEN_HOUR, SCHEDULE_CLOSE_HOUR)
        if due is None:
            return
        closes, kind = due
        ok, text = await self.host(guild, SCHEDULE_HOST, kind=kind, closes=closes)
        if not ok:
            logthrottle.warn(("raffle-schedule", guild.id), f"抽選を自動で出せません: guild={guild.id}: {text}")

    async def _play_bingo(self, guild: discord.Guild, raffle: RaffleResult) -> None:
        """精算済みのビンゴを実況し、最後に結果を出す。

        開始の知らせ（全員へ通知）→ 全員のカードを1人1通 → 実況の投稿を1つ出し、球を1つずつ FRAME_SECONDS ごとに引く。
        球のたびに実況を書き換え、見た目が変わるカードの投稿だけを書き換える。通知が飛ぶのは開始と結果の2回だけ。
        投稿・編集に失敗してもログだけ残して続ける（支払いは締切の時点で済んでいる）。
        """
        channel = guild.get_channel(raffle["channel_id"])
        steps, cards = raffle["steps"], raffle["cards"]
        await self._quietly(guild, self._close_post(guild, raffle))
        if channel is not None:
            await self._announce_bingo_start(guild, channel, raffle)
            posts = await self._post_cards(guild, channel, raffle)
            live = await self._quietly(
                guild,
                ui.send_channel(
                    channel,
                    embed=bingo_frame_embed(steps, 0, cards),
                    allowed_mentions=discord.AllowedMentions.none(),
                ),
            )
            if live is not None or posts:  # 何も出せなければ、待たずに結果へ進む
                await self._draw_balls(guild, live, posts, raffle)
        await self._finish_message(guild, raffle, result_embed(raffle), close_post=False)

    async def _draw_balls(
        self, guild: discord.Guild, live: Any, posts: dict[int, _CardPost], raffle: RaffleResult
    ) -> None:
        """球を1つずつ FRAME_SECONDS ごとに引き、実況とカードを書き換える（最後の球のあとにも1拍おく）。"""
        steps, cards = raffle["steps"], raffle["cards"]
        for shown in range(1, len(steps) + 1):
            await self.sleep(FRAME_SECONDS)
            if live is not None:
                await self._quietly(guild, live.edit(embed=bingo_frame_embed(steps, shown, cards)))
            await self._update_cards(guild, posts, raffle, shown)
        await self.sleep(FRAME_SECONDS)

    async def _quietly(self, guild: discord.Guild, aw: Awaitable[T]) -> T | None:
        """実況の投稿・編集を1つ行う。失敗はログに残して None を返す（抽選は止めない）。"""
        try:
            return await aw
        except discord.HTTPException as exc:
            logthrottle.warn(("raffle-live", guild.id), f"ビンゴの実況を出せません: guild={guild.id}: {exc!r}")
            return None

    async def _announce_bingo_start(
        self, guild: discord.Guild, channel: discord.abc.GuildChannel, raffle: RaffleResult
    ) -> None:
        """参加者全員をメンションして開始を知らせる（通知する）。1通に入りきらなければ分けて出す。"""
        for i, users in enumerate(mention_chunks(raffle["entries"])):
            kwargs: dict[str, Any] = {
                "content": ("🎱 ビンゴ開始！ " if i == 0 else "") + " ".join(f"<@{u}>" for u in users),
                "allowed_mentions": discord.AllowedMentions(
                    users=[discord.Object(id=u) for u in users], roles=False, everyone=False
                ),
            }
            if i == 0:
                kwargs["embed"] = bingo_start_embed(raffle, FRAME_SECONDS)
            await self._quietly(guild, ui.send_channel(channel, **kwargs))

    async def _post_cards(
        self, guild: discord.Guild, channel: discord.abc.GuildChannel, raffle: RaffleResult
    ) -> dict[int, _CardPost]:
        """全員のカードを1人1通で出す（本文で持ち主をメンションするが、通知はしない）。出せた投稿を返す。"""
        posts: dict[int, _CardPost] = {}
        for uid in raffle["entries"]:
            card = raffle["cards"].get(uid)
            if not card:
                continue
            embed = bingo_card_post_embed(uid, card, set(), None)
            message = await self._quietly(
                guild,
                ui.send_channel(
                    channel, content=f"<@{uid}>", embed=embed, allowed_mentions=discord.AllowedMentions.none()
                ),
            )
            if message is not None:
                posts[uid] = _CardPost(message, _look(embed))
        return posts

    async def _update_cards(
        self, guild: discord.Guild, posts: dict[int, _CardPost], raffle: RaffleResult, shown: int
    ) -> None:
        """steps[:shown] まで引いた時点で、見た目が変わったカードの投稿だけを書き換える。

        変わるのは、いま出た数字を持つカードと、リーチ・ビンゴになったカードだけ。参加者が多いと編集が
        Discord のレート制限にかかるが、discord.py が待って送り直すので、実況が遅れるだけで止まらない。
        """
        steps = raffle["steps"]
        drawn = {s.ball for s in steps[:shown]}
        for uid, post in posts.items():
            embed = bingo_card_post_embed(uid, raffle["cards"][uid], drawn, steps[shown - 1])
            look = _look(embed)
            if look != post.look:
                post.look = look  # 失敗しても次に変わったときに最新の様子で書き換わる
                await self._quietly(guild, post.message.edit(embed=embed))

    async def _close_post(self, guild: discord.Guild, raffle: RaffleResult) -> None:
        """募集の投稿からボタンとピン留めを外す。"""
        channel = guild.get_channel(raffle["channel_id"]) if guild else None
        if channel is None or not raffle["message_id"]:
            return
        closed = raffle_embed(raffle)
        closed.title = f"{'🎱 ビンゴ' if raffle['kind'] == BINGO else '🎟️ 抽選'}（募集終了）"
        msg = ui.partial_message(channel, raffle["message_id"])
        if msg is not None:
            await msg.edit(embed=closed, view=None)
            await ui.unpin_message(msg, log_key=("raffle-unpin", guild.id), label=f"抽選 #{raffle['id']}")

    async def _finish_message(
        self, guild: discord.Guild, raffle: RaffleResult, embed: discord.Embed, close_post: bool = True
    ) -> None:
        """募集の投稿からボタンとピン留めを外し、結果を同じチャンネルへ出す（当選者にはメンションする）。"""
        channel = guild.get_channel(raffle["channel_id"]) if guild else None
        if channel is None:
            return
        winners = raffle.get("winners") or []
        mentions = discord.AllowedMentions(users=[discord.Object(id=u) for u in winners], roles=False, everyone=False)
        try:
            if close_post:
                await self._close_post(guild, raffle)
            await ui.send_channel(
                channel,
                content=("🎉 " + " ".join(f"<@{u}>" for u in winners)) if winners else None,
                embed=embed,
                allowed_mentions=mentions,
            )
        except discord.HTTPException as exc:
            logthrottle.warn(("raffle", guild.id), f"抽選の結果を投稿できません: guild={guild.id}: {exc!r}")


async def setup(bot: "CasinoBot") -> None:
    cog = RaffleCog(bot, bot.config, bot.services.raffle, bot.repos.guild)
    bot.bridges.register(IRaffleAdminBridge, cog)
    await bot.add_cog(cog)
