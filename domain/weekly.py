"""週間ランキング: 週の数え方・発表の文面。Discord と DB に依存しない純粋なロジック。

週は月曜0時（設定の時差）から日曜の終わりまで。先週の「ゲームの稼ぎ（損益の合計）」1位に、限定称号が贈られる。
"""

import datetime

from domain.ports import get_catalogs

_ECON = get_catalogs().economy()
MIN_PLAYS = _ECON.weekly.min_plays  # 王者になるのに必要な、その週のゲーム数（1回だけの運で決まらないように）
ANNOUNCE_TOP = _ECON.weekly.announce_top  # 発表に載せる人数
COMP_BASE = _ECON.weekly.comp_base
COMP_RATE = _ECON.weekly.comp_rate
COMP_CAP = _ECON.weekly.comp_cap


def comp(plays: int, wagered: int) -> int:
    """遊んだお礼の額。勝ち負けは見ない（負けた額で決めると、わざと大きく負ける動機になる）。"""
    if plays < MIN_PLAYS:
        return 0
    return min(COMP_CAP, COMP_BASE + int(max(0, wagered) * COMP_RATE))


def week_range(week: str, utc_offset_hours: float) -> tuple[float, float]:
    """その週の [始まり, 終わり) の時刻（UNIX 秒）。"""
    tz = datetime.timezone(datetime.timedelta(hours=utc_offset_hours))
    start = datetime.datetime.combine(datetime.date.fromisoformat(week), datetime.time(), tz)
    return start.timestamp(), (start + datetime.timedelta(days=7)).timestamp()


def week_start(day: datetime.date) -> datetime.date:
    """その日を含む週の月曜日。"""
    return day - datetime.timedelta(days=day.weekday())


def week_id(day: datetime.date) -> str:
    return week_start(day).isoformat()


def previous_week_id(day: datetime.date) -> str:
    return (week_start(day) - datetime.timedelta(days=7)).isoformat()


def weeks_between(last: str, until: str) -> list[str]:
    """last の次の週から until まで（両端は週の ID）を、古い順に。"""
    day, end = datetime.date.fromisoformat(last), datetime.date.fromisoformat(until)
    weeks = []
    while (day := day + datetime.timedelta(days=7)) <= end:
        weeks.append(day.isoformat())
    return weeks


def week_label(week: str) -> str:
    """\"2026-10-26\" -> \"10/26〜11/1\"。"""
    start = datetime.date.fromisoformat(week)
    end = start + datetime.timedelta(days=6)
    return f"{start.month}/{start.day}〜{end.month}/{end.day}"
