"""呼び込み・お題・店番の、みんな向けの知らせ。"""

import datetime

import discord

from cogs.shared import ui
from domain import promo, shop
from domain.promo import Promo
from services.promo import WeekPlan

_WEEKDAYS = "月火水木金土日"
MISSION_NAMES = 2  # 知らせに名前を出す、ミッションに出やすいゲームの数


def event_when(event: Promo, tz_hours: float) -> str:
    """\"1/2（土）21:00〜22:00\"。"""
    tz = datetime.timezone(datetime.timedelta(hours=tz_hours))
    start, end = (datetime.datetime.fromtimestamp(t, tz) for t in (event.starts, event.ends))
    return f"{start.month}/{start.day}（{_WEEKDAYS[start.weekday()]}）{start:%H:%M}〜{end:%H:%M}"


def sale_line(item: shop.Item, off: int) -> str:
    price = promo.sale_price(item.price, off)
    return f"{shop.label(item)}　~~{item.price:,}~~ → **{price:,}**（{off}%引き）"


def week_embed(plan: WeekPlan, tz_hours: float) -> discord.Embed:
    e = ui.embed("🎪 今週のおたのしみ", "", ui.GOLD)
    if plan.event is not None:
        text = f"**{plan.event.target}** — {event_when(plan.event, tz_hours)}"
        e.add_field(name="🔥 特別イベント", value=text, inline=False)
    if plan.sales:
        rows = [sale_line(shop.BY_ID[s.target], s.value) for s in plan.sales]
        e.add_field(name="🏷️ 今週の特価（日曜の終わりまで・/ショップ）", value="\n".join(rows), inline=False)
    favoured = sorted((m for m in plan.missions if m.value > promo.EVEN), key=lambda m: (-m.value, m.target))
    if favoured:
        names = "・".join(m.target for m in favoured[:MISSION_NAMES])
        e.add_field(name="🎯 ミッション", value=f"明日から、**{names}** のお題が出やすくなります", inline=False)
    return e
