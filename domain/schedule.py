"""今日・明日の予定表。くじ・ビンゴ、競馬、突発イベントの時刻を、日付とサーバーIDだけから並べる（保存はしない）。"""

import datetime
from dataclasses import dataclass

from domain import events, horse, raffle


@dataclass(frozen=True)
class Item:
    start_min: int  # その日の0時からの分
    end_min: int  # 終わる分（一瞬の出来事は start_min と同じ）
    icon: str
    title: str
    detail: str


def _clock(minutes: int) -> str:
    return f"{minutes // 60}:{minutes % 60:02d}"


def day_items(
    day: datetime.date,
    guild_id: int,
    offset_hours: float,
    *,
    raffle_open_hour: int,
    raffle_close_hour: int,
    horse_on: bool = True,
) -> list[Item]:
    """その日の予定を、早い順に並べる。競馬を止めているサーバーでは、競馬を載せない。"""
    tz = datetime.timezone(datetime.timedelta(hours=offset_hours))
    out: list[Item] = []

    closes = datetime.datetime.combine(day, datetime.time(raffle_close_hour), tzinfo=tz).timestamp()
    kind = raffle.KIND_LABELS[raffle.scheduled_kind(closes, offset_hours)]
    out.append(
        Item(
            raffle_open_hour * 60,
            raffle_close_hour * 60,
            "🎟️",
            kind,
            f"{raffle_open_hour}:00 から募集、{raffle_close_hour}:00 に締切・結果発表",
        )
    )

    if horse_on:
        for hour, minute in horse.schedule_for(day):
            start = hour * 60 + minute
            entry = start - horse.ENTRY_OPEN_MIN
            major = hour == horse.MAJOR_HOUR
            out.append(
                Item(
                    entry,
                    start,
                    "🏇",
                    "競馬（重賞）" if major else "競馬",
                    f"{_clock(entry)} 申し込み開始、{_clock(start - horse.ENTRY_LEAD_MIN)} 締切、{_clock(start)} 発走",
                )
            )

    ev = events.schedule(guild_id, day)
    alpha, beta = events.rates_for(ev.game)
    out.append(
        Item(
            ev.start_min,
            ev.end_min,
            "🔥",
            f"突発イベント（{ev.game}）",
            f"{_clock(ev.start_min)}〜{_clock(ev.end_min)}、勝ち分+{alpha:.1%}・負け{beta:.1%}軽減（対象上限{events.BET_CAP:,}P）",
        )
    )
    return sorted(out, key=lambda i: (i.start_min, i.end_min))
