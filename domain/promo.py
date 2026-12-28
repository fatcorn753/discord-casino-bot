"""からくりの呼び込み・お題・店番。遊ばれていないゲームと、売れていない品に目を向けてもらうための、週ごとの計画。純粋なロジック。

どれも全員に同じで、個人の成績や残高は見ない。決めた計画は表（karakuri_promos）に残し、週の途中では変えない。
"""

import datetime
import random
from collections.abc import Collection, Mapping
from dataclasses import dataclass

from domain import events, missions, shop
from domain.ports import get_catalogs

_CFG = get_catalogs().economy().karakuri.promo
EVENT_WEEKDAY = _CFG.event_weekday
EVENT_HOURS = _CFG.event_hours
EVENT_MINUTES = _CFG.event_minutes
EVENT_MIN_MINUTES = _CFG.event_min_minutes
EVENT_BOOST = _CFG.event_boost
HOUR_DAYS = _CFG.hour_days
MISSION_MAX_WEIGHT = _CFG.mission_max_weight
SALE_ITEMS = _CFG.sale_items
SALE_STEPS: Mapping[int, int] = _CFG.sale_steps

# 計画の種類（karakuri_promos.kind）
WEEK = "week"  # その週の計画を決めた印（何も無い週にも残す）
EVENT = "event"  # target はゲーム、value は定例の何%の強さか
MISSION = "mission"  # target はゲーム、value は出やすさ（100 がふつう）
SALE = "sale"  # target は品の ID、value は値引き（%）

EVEN = 100
# 飾りだけを値引きする。消耗品・競馬の品・帝愛市の品は、安くすると遊びの損得が変わるため
SALE_KINDS = (shop.TITLE, shop.CARD_COLOR, shop.CARD_ICON, shop.COLOR_ROLE, *shop.SKIN_KINDS, shop.COLLECTION)


@dataclass(frozen=True)
class Promo:
    """計画の 1 行。[starts, ends) のあいだ効く。"""

    kind: str
    target: str
    value: int
    starts: float
    ends: float


def event_hour(plays: Mapping[int, int], day: datetime.date, guild_id: int) -> int | None:
    """イベントを始める時。候補のうち、人がいちばん多い時間。同じ日の定例の突発イベントと重なる時間は選ばない。"""
    daily = events.schedule(guild_id, day)
    free = [h for h in EVENT_HOURS if h * 60 + EVENT_MINUTES <= daily.start_min or daily.end_min <= h * 60]
    return max(free, key=lambda h: (plays.get(h, 0), h), default=None)


def event_game(plays: Mapping[str, int], stopped: Collection[str], previous: str | None, seed: str) -> str | None:
    """先週いちばん遊ばれていないゲーム。前の回と同じゲームは、ほかにあれば選ばない。"""
    games = [g for g in sorted(events.GAMES) if g not in stopped]
    games = [g for g in games if g != previous] or games
    random.Random(f"promo-event:{seed}").shuffle(games)  # 回数が同じなら、週ごとに変える
    return min(games, key=lambda g: plays.get(g, 0), default=None)


def mission_weights(plays: Mapping[str, int], stopped: Collection[str]) -> dict[str, int]:
    """ミッションでの出やすさ。遊ばれていないゲームほど大きい。どのゲームも遊ばれていなければ空（ふつうに選ぶ）。

    相手が必要なゲームは、人が少ないと達成できないので、出やすくしない。
    """
    solo = [g for g in missions.GAMES if g not in missions.HUMAN_ONLY and g not in stopped]
    most = max((plays.get(g, 0) for g in solo), default=0)
    if most == 0:
        return {}
    spread = MISSION_MAX_WEIGHT - EVEN
    return {g: EVEN + round(spread * (1 - plays.get(g, 0) / most)) for g in solo}


def discount(idle_weeks: float) -> int:
    """売れていない週の数に応じた値引き（%）。短ければ 0（最近買った人が損をしたと感じないように）。"""
    return max((off for weeks, off in SALE_STEPS.items() if idle_weeks >= weeks), default=0)


def pick_sales(idle_weeks: Mapping[str, float], seed: str) -> dict[str, int]:
    """今週の特価 {品の ID: 値引き（%）}。値引きの大きい品から、種類が重ならないように選ぶ。"""
    ids = sorted(idle_weeks)
    random.Random(f"promo-sale:{seed}").shuffle(ids)
    ids.sort(key=lambda i: -discount(idle_weeks[i]))
    picked: dict[str, int] = {}
    kinds: set[str] = set()
    for item_id in ids:
        kind, off = shop.BY_ID[item_id].kind, discount(idle_weeks[item_id])
        if off == 0 or len(picked) == SALE_ITEMS:
            break
        if kind not in kinds:
            kinds.add(kind)
            picked[item_id] = off
    return picked


def sale_price(price: int, off: int) -> int:
    return max(1, price * (100 - off) // 100)
