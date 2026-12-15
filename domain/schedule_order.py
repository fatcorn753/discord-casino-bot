"""証券の時間指定（予約）注文の時刻パースと定数（#438）。Discord と DB に依存しない。

対応フォーマット（例）:
- オフセット: `+30m` / `30分` / `+2h` / `2時間` / `+1h30m` / `1時間30分` / `+1d` / `1日`
- 時刻のみ（現地時刻。過ぎていれば翌日）: `21:30` / `9:05`
- 日時指定: `12/16 09:00` / `12-16 09:00` / `2026/12/16 09:00` / `2026-12-16 09:00`
"""

import datetime
import re

from domain.errors import Outcome, fail

MIN_DELAY_SEC = 60  # 最低 1 分先から
MAX_DELAY_SEC = 7 * 86400  # 最大 7 日先まで
MAX_PENDING = 10  # 1人あたり未約定の予約注文上限

ACTION_LABELS: dict[str, str] = {
    "buy_spot": "現物買い",
    "sell_spot": "現物売り",
    "margin_long": "信用買い",
    "margin_short": "空売り",
    "margin_close_long": "信用買い決済",
    "margin_close_short": "空売り決済",
}

_OFFSET_RE = re.compile(
    r"^\+?\s*(?:(?P<d>\d+)\s*(?:d|日))?\s*(?:(?P<h>\d+)\s*(?:h|時間))?\s*(?:(?P<m>\d+)\s*(?:m|分))?\s*$",
    re.IGNORECASE,
)
_TIME_RE = re.compile(r"^(?P<H>\d{1,2}):(?P<M>\d{2})$")
_DATETIME_RE = re.compile(r"^(?:(?P<Y>\d{4})[/-])?(?P<mo>\d{1,2})[/-](?P<da>\d{1,2})\s+(?P<H>\d{1,2}):(?P<M>\d{2})$")


def parse_schedule(raw: str, now_ts: float, tz_hours: float = 9.0) -> Outcome[float]:
    """オフセットまたは日時分文字列を UNIX タイムスタンプへ変換する。"""
    text = raw.strip()
    if not text:
        return False, fail("schedule_invalid")
    tz = datetime.timezone(datetime.timedelta(hours=tz_hours))
    now_dt = datetime.datetime.fromtimestamp(now_ts, tz=tz)

    target_ts = _try_parse_offset(text, now_ts)
    if target_ts is None:
        target_ts = _try_parse_clock(text, now_dt, tz)
    if target_ts is None:
        target_ts = _try_parse_datetime(text, now_dt, tz)
    if target_ts is None:
        return False, fail("schedule_invalid")

    delta = target_ts - now_ts
    if delta < MIN_DELAY_SEC:
        return False, fail("schedule_too_soon")
    if delta > MAX_DELAY_SEC:
        return False, fail("schedule_too_far")
    return True, target_ts


def _try_parse_offset(text: str, now_ts: float) -> float | None:
    m = _OFFSET_RE.fullmatch(text)
    if not m or not any(m.group(k) for k in ("d", "h", "m")):
        return None
    days = int(m.group("d") or 0)
    hours = int(m.group("h") or 0)
    mins = int(m.group("m") or 0)
    total = days * 86400 + hours * 3600 + mins * 60
    return now_ts + total if total > 0 else None


def _try_parse_clock(text: str, now_dt: datetime.datetime, tz: datetime.timezone) -> float | None:
    m = _TIME_RE.fullmatch(text)
    if not m:
        return None
    hh, mm = int(m.group("H")), int(m.group("M"))
    if hh > 23 or mm > 59:
        return None
    cand = datetime.datetime(now_dt.year, now_dt.month, now_dt.day, hh, mm, tzinfo=tz)
    if cand <= now_dt:
        cand += datetime.timedelta(days=1)
    return cand.timestamp()


def _try_parse_datetime(text: str, now_dt: datetime.datetime, tz: datetime.timezone) -> float | None:
    m = _DATETIME_RE.fullmatch(text)
    if not m:
        return None
    year = int(m.group("Y")) if m.group("Y") else now_dt.year
    mo, da, hh, mm = int(m.group("mo")), int(m.group("da")), int(m.group("H")), int(m.group("M"))
    try:
        cand = datetime.datetime(year, mo, da, hh, mm, tzinfo=tz)
    except ValueError:
        return None
    if not m.group("Y") and cand < now_dt - datetime.timedelta(days=1):
        try:
            cand = datetime.datetime(year + 1, mo, da, hh, mm, tzinfo=tz)
        except ValueError:
            return None
    return cand.timestamp()
