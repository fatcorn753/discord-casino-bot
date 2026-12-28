"""突発イベントの告知。1日1回、1つのゲームで30分だけ勝ち分が増える（中身は domain/events.py）。

開始と終了を、ランキング掲示のチャンネル（無ければシステムチャンネル）に投稿する。メンションは付けない。
Bot が止まっていて開始を逃しても、告知はやり直さない（終了後に起動したときは、何も投稿しない）。
"""

import datetime
import logging
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from cogs.event.texts import event_copy
from cogs.karakuri.promo_embeds import event_when
from cogs.shared import approval_guard, logthrottle, ui
from cogs.shared.announce import announce_channel
from cogs.shared.bridges import BotBridges, IEventAdminBridge
from cogs.shared.tasks import run_for_allowed_guilds
from domain import events, schedule
from domain.ports import get_catalogs
from domain.ports.clock import IClock
from domain.ports.contracts import ManualEventRow
from domain.ports.repos import IGuildRepo
from services.event import EventService
from services.promo import PromoService

_log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from cogs.shared.bot import CasinoBot


def _event_channel(guild: discord.Guild, m: ManualEventRow) -> discord.abc.GuildChannel | None:
    """特別イベントの開始を告知したチャンネル（消えていれば None → 告知チャンネルに出す）。"""
    return guild.get_channel(m["channel_id"]) if m.get("channel_id") else None


def _tz_label(utc_offset: float) -> str:
    return "日本時間" if utc_offset == 9 else f"UTC{utc_offset:+g}"


class EventCog(commands.Cog, IEventAdminBridge):
    def __init__(
        self,
        bot: commands.Bot,
        config: dict[str, Any],
        event_svc: EventService,
        guild_repo: IGuildRepo,
        clock: IClock,
        promo_svc: PromoService,
    ) -> None:
        self.bot = bot
        self._config = config
        self._events = event_svc
        self._guild_repo = guild_repo
        self._clock = clock
        self._promo = promo_svc

    async def cog_load(self) -> None:
        self.tick.start()

    async def cog_unload(self) -> None:
        self.tick.cancel()
        bridges = getattr(self.bot, "bridges", None)
        if isinstance(bridges, BotBridges):
            bridges.unregister(IEventAdminBridge, self)

    group = app_commands.Group(
        name="イベント", description="🔥 今日・明日の予定（くじ・ビンゴ、競馬、突発イベント）", guild_only=True
    )

    @group.command(name="予定", description="今日と明日の、くじ・ビンゴ、競馬、突発イベントの時刻を見る")
    async def schedule_table(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(embed=self.schedule_embed(ui.guild_id_of(interaction)), ephemeral=True)

    def schedule_embed(self, guild_id: int) -> discord.Embed:
        """今日と明日の予定表。今日の終わった予定は取り消し線にする。"""
        now = self._clock.now()
        offset = self._clock.offset_hours()
        raffle_cfg = get_catalogs().economy().raffle
        horse_on = not approval_guard.feature_off(self._guild_repo, guild_id, "horse")
        minutes = now.hour * 60 + now.minute
        parts: list[str] = []
        for add, label in ((0, "今日"), (1, "明日")):
            day = now.date() + datetime.timedelta(days=add)
            items = schedule.day_items(
                day,
                guild_id,
                offset,
                raffle_open_hour=raffle_cfg.schedule_open_hour,
                raffle_close_hour=raffle_cfg.schedule_close_hour,
                horse_on=horse_on,
            )
            lines = []
            for it in items:
                line = f"{it.icon} **{it.title}**　{it.detail}"
                lines.append(f"~~{line}~~" if add == 0 and it.end_min <= minutes else line)
            parts.append(f"**{label}（{day.month}/{day.day}）**\n" + "\n".join(lines))
        coming = self._promo.coming_event(guild_id)
        if coming is not None:
            title, _ = event_copy(coming.target)
            parts.insert(0, f"🎪 **今週の特別イベント**　{title}（{event_when(coming, offset)}）")
        manual = self._events.manual_active(guild_id)
        if manual is not None:
            title, _ = event_copy(manual["game"])
            parts.insert(
                0,
                f"🔥 **特別イベント開催中**　{title}（<t:{int(manual['ends'])}:t> まで、勝ち分 +{events.manual_alpha(manual['game'], manual):.1%}）",
            )
        return ui.embed(f"📅 イベントの予定（{_tz_label(offset)}）", "\n\n".join(parts), ui.INFO)

    @tasks.loop(minutes=1)
    async def tick(self) -> None:
        try:
            await self.run_once()
        except Exception as exc:
            _log.warning(f"突発イベントの確認に失敗: {exc!r}")

    @tick.before_loop
    async def _before(self) -> None:
        await self.bot.wait_until_ready()

    def build_embed(self, ev: events.Event, ended: bool) -> discord.Embed:
        title, blurb = event_copy(ev.game)
        if ended:
            return ui.embed(f"{title} は終了しました", "また次のイベントをお楽しみに！", ui.INFO)
        alpha, beta = events.rates_for(ev.game)
        c_pos, c_neg = events.caps_for(ev.game)
        rate_note = "（※賭け方により倍率が自動調整されます）" if ev.game == "ルーレット" else ""
        text = (
            f"{blurb}\n\n**{ev.clock(ev.start_min)} 〜 {ev.clock(ev.end_min)}**（{events.DURATION_MIN}分間）の間、"
            f"`/カジノ {ev.game}` で**勝ち分 +{alpha:.1%}**・**負け分 {beta:.1%}軽減**になります{rate_note}。\n"
            f"（1回あたりの対象賭け金上限: {ui.pelica(events.BET_CAP)}／最大目安: 勝ち +{ui.pelica(c_pos)}・負け軽減 +{ui.pelica(c_neg)}。期間中の合計上限はありません）"
        )
        return ui.embed(f"🔥 突発イベント発生！ {title}", text, ui.GOLD)

    def manual_embed(self, m: ManualEventRow, ended: bool) -> discord.Embed:
        title, blurb = event_copy(m["game"])  # 廃止したゲームのイベントが残っていても落ちない
        if ended:
            return ui.embed(f"{title} は終了しました", "また次のイベントをお楽しみに！", ui.INFO)
        _alpha, beta = events.rates_for(m["game"])
        alpha = events.manual_alpha(m["game"], m)
        c_pos, c_neg = events.caps_for(m["game"], boost=alpha)
        text = (
            f"{blurb}\n\n<t:{int(m['starts'])}:t> 〜 <t:{int(m['ends'])}:t>（<t:{int(m['ends'])}:R>に終了）の間、"
            f"`/カジノ {m['game']}` で**勝ち分 +{alpha:.1%}**・**負け分 {beta:.1%}軽減**になります。\n"
            f"（1回あたりの対象賭け金上限: {ui.pelica(events.BET_CAP)}／最大目安: 勝ち +{ui.pelica(c_pos)}・負け軽減 +{ui.pelica(c_neg)}。期間中の合計上限はありません）"
        )
        return ui.embed(f"🔥 特別イベント発生！ {title}", text, ui.GOLD)

    async def start_manual(
        self,
        guild: discord.Guild,
        game: str,
        boost_pct: int,
        minutes: int,
        channel: discord.abc.Messageable | None = None,
    ) -> tuple[bool, str]:
        """持ち主が開く特別イベント。いま開催中のものがあれば置き換える。channel を渡すと、そこに告知する（終了の告知も同じ所）。"""
        replaced, started = self._events.start_manual(
            guild.id, game, boost_pct, minutes, getattr(channel, "id", 0) or 0
        )
        if started is not None:
            await self._post(guild, self.manual_embed(started, False), channel)
        title, _ = event_copy(game)
        return True, f"{guild.name}: {title}を{minutes}分間、定例の{boost_pct}%の強さで開きました" + (
            "（前のイベントは置き換えました）" if replaced else ""
        )

    async def stop_manual(self, guild: discord.Guild) -> tuple[bool, str]:
        m = self._events.stop_manual(guild.id)
        if m is None:
            return False, f"{guild.name}: 開催中の特別イベントはありません"
        await self._post(guild, self.manual_embed(m, True), _event_channel(guild, m))
        title, _ = event_copy(m["game"])
        return True, f"{guild.name}: {title}を終わらせました"

    async def run_once(self) -> None:
        now = self._clock.now()
        await run_for_allowed_guilds(
            self.bot,
            self._guild_repo,
            self._config,
            lambda guild: self._run_guild(guild, now),
            error_label="イベントの進行に失敗",
        )

    async def _run_guild(self, guild: discord.Guild, now: datetime.datetime) -> None:
        minutes = now.hour * 60 + now.minute
        done = self._events.finish_due(guild.id, now.timestamp())  # 時間が来た特別イベントの終了を、1回だけ告知する
        if done is not None:
            await self._post(guild, self.manual_embed(done, True), _event_channel(guild, done))
        await self._open_promo(guild)
        ev = events.schedule(guild.id, now.date())
        phase = self._events.phase(guild.id, now.date())
        if phase == 0 and ev.start_min <= minutes < ev.end_min:
            self._events.set_phase(guild.id, now.date(), 1)
            await self._post(guild, self.build_embed(ev, False))
        elif phase < 2 and minutes >= ev.end_min:
            self._events.set_phase(guild.id, now.date(), 2)
            if phase == 1:  # 開始を告知した分だけ、終了も告知する
                await self._post(guild, self.build_embed(ev, True))

    async def _open_promo(self, guild: discord.Guild) -> None:
        """からくりの呼び込みで決めたイベントを、時間が来たら開く。持ち主のイベントの開催中は、終わるのを待つ。"""
        due = self._promo.due_event(guild.id)
        if due is None or self._events.manual_active(guild.id) is not None:
            return
        event, minutes = due
        self._promo.mark_opened(guild.id, event)
        await self.start_manual(guild, event.target, event.value, minutes)

    async def _post(
        self,
        guild: discord.Guild,
        embed: discord.Embed,
        channel: object = None,
    ) -> None:
        target = channel or announce_channel(guild, self._guild_repo)
        if target is None:
            return
        try:
            await ui.send_channel(target, embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as exc:
            logthrottle.warn(("event", guild.id), f"突発イベントを投稿できません: guild={guild.id}: {exc!r}")


async def setup(bot: "CasinoBot") -> None:
    cog = EventCog(bot, bot.config, bot.services.event, bot.repos.guild, bot.services.clock, bot.services.promo)
    bot.bridges.register(IEventAdminBridge, cog)
    await bot.add_cog(cog)
