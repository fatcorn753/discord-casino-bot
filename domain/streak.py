"""デイリー連続の停止期間。期間中に受け取らなかった日は、連続が切れる日に数えない。"""

import datetime

# 冬休みから春休みまで、遊ぶ人が減るので連続を止める（両端の日を含む）
FREEZE_FROM = datetime.date(2026, 12, 25)
FREEZE_UNTIL = datetime.date(2027, 4, 10)


def missed_days(last: datetime.date, today: datetime.date) -> int:
    """`last` と `today` の間で受け取らなかった日数（停止期間の日は除く）。"""
    day = datetime.timedelta(days=1)
    first, final = last + day, today - day
    missed = (final - first).days + 1
    frozen = (min(final, FREEZE_UNTIL) - max(first, FREEZE_FROM)).days + 1
    return max(0, missed - max(0, frozen))
