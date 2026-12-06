"""突発イベント。1日に1回、1つのゲームで30分だけ、勝ったときの勝ち分が増える。

いつ・どのゲームかは、日付とサーバーIDから決める（保存しなくても、再起動後に同じ結果になる）。
開始は日本時間の12時〜23:30の間で、5分刻み。お金が増えすぎないよう、1回のボーナスと、1人が1つのイベントで受け取る合計に上限がある。
"""

import datetime
import random
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from domain.ports import get_catalogs

_CFG = get_catalogs().events()
DURATION_MIN = _CFG.duration_min
EARLIEST_MIN = _CFG.earliest_hour * 60  # 開始の最も早い時刻（12:00）
LATEST_MIN = 24 * 60 - DURATION_MIN  # 開始の最も遅い時刻（23:30。0時をまたがない）
BOOST = _CFG.boost  # 勝ち分（払い戻し - 賭け金）に上乗せする割合
BONUS_CAP = _CFG.bonus_cap  # 1回で上乗せできる上限
USER_CAP = _CFG.user_cap  # 1人が、1つのイベントで受け取れる上乗せの合計の上限
KEEP_DAYS = 7  # 上乗せの使用済みの記録を残す日数（これより古いイベントの行は、記録のときに掃除する）

GAMES = tuple(_CFG.games)


@dataclass(frozen=True)
class Event:
    game: str
    start_min: int  # その日の0時からの分
    day: datetime.date

    @property
    def end_min(self) -> int:
        return self.start_min + DURATION_MIN

    def clock(self, minutes: int) -> str:
        return f"{minutes // 60}:{minutes % 60:02d}"


def schedule(guild_id: int, day: datetime.date) -> Event:
    """そのサーバーの、その日の突発イベント。"""
    rng = random.Random(f"event:{guild_id}:{day.isoformat()}")
    game = rng.choice(sorted(GAMES))
    start = rng.randrange(EARLIEST_MIN, LATEST_MIN + 1, 5)
    return Event(game, start, day)


def active(guild_id: int, now: datetime.datetime) -> Event | None:
    """いま開催中のイベント（なければ None）。now は日本時間などの現地時刻。"""
    ev = schedule(guild_id, now.date())
    minutes = now.hour * 60 + now.minute
    return ev if ev.start_min <= minutes < ev.end_min else None


def bonus(bet: int, payout: int, boost: float = BOOST) -> int:
    """勝ったときの上乗せ額。負けや引き分けは 0。boost は勝ち分に上乗せする割合（持ち主が開く特別イベントでは変えられる）。"""
    return min(int((payout - bet) * boost), BONUS_CAP) if payout > bet else 0


def clamp_bonus(bonus: int, used: int, user_cap: int = USER_CAP) -> int:
    """1人あたりの合計上限に収まるよう、上乗せ額を切り詰める。used は、このイベントで受け取り済みの合計。"""
    return max(0, min(bonus, user_cap - used))


def scheduled_key(ev: Event) -> str:
    """定例の突発イベントを数えるキー（サーバーは表の別の列にあるので、日付だけ）。"""
    return f"d:{ev.day.isoformat()}"


def manual_key(manual: Mapping[str, Any]) -> str:
    """持ち主が開いた特別イベントを数えるキー。開き直すと開始時刻が変わるので、別のイベントになる。"""
    return f"m:{int(manual['starts'])}"


def best_event(game: str, scheduled: Event | None, manual: Mapping[str, Any] | None) -> tuple[float, str]:
    """そのゲームに今かかる (上乗せの割合, 数えるキー)。かからなければ (0.0, "")。
    定例の突発イベントと、持ち主が開いた特別イベントは重ねず、大きいほうだけ使う（同じなら定例）。"""
    best, key = 0.0, ""
    if scheduled is not None and scheduled.game == game:
        best, key = BOOST, scheduled_key(scheduled)
    if manual is not None and manual["game"] == game and manual["boost"] / 100 > best:
        best, key = manual["boost"] / 100, manual_key(manual)
    return best, key


def best_boost(game: str, scheduled: Event | None, manual: Mapping[str, Any] | None) -> float:
    """そのゲームに今かかる上乗せの割合（best_event の割合だけ）。"""
    return best_event(game, scheduled, manual)[0]
