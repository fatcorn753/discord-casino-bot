"""抽選の形式と、自動開催の時刻の計算。"""

import datetime

LOTTERY = "lottery"  # くじ: 参加者から1人を選ぶ
BINGO = "bingo"  # ビンゴ: 参加者ごとにカードを配り、最初に揃った人が勝つ
KINDS = (LOTTERY, BINGO)
KIND_LABELS = {LOTTERY: "くじ", BINGO: "ビンゴ"}
SCHEDULE_HOST = 0  # 自動開催の主催者（Bot 自身）


def scheduled_slot(now: float, offset_hours: float, open_hour: int, close_hour: int) -> tuple[float, float] | None:
    """いまが今日の募集時間（open_hour 時〜close_hour 時、現地時刻）の中なら (開始, 締切) の epoch 秒を返す。"""
    tz = datetime.timezone(datetime.timedelta(hours=offset_hours))
    day = datetime.datetime.fromtimestamp(now, tz).replace(hour=0, minute=0, second=0, microsecond=0)
    start = (day + datetime.timedelta(hours=open_hour)).timestamp()
    end = (day + datetime.timedelta(hours=close_hour)).timestamp()
    return (start, end) if start <= now < end else None


def scheduled_kind(closes: float, offset_hours: float) -> str:
    """自動開催の形式。日ごとに、くじとビンゴを交互にする（締切の日付で決めるので、再起動しても変わらない）。"""
    tz = datetime.timezone(datetime.timedelta(hours=offset_hours))
    return KINDS[datetime.datetime.fromtimestamp(closes, tz).date().toordinal() % len(KINDS)]
