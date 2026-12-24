"""サンタの箱（2026-12-24 の一晩だけのイベント）。中身と期間の定義。Discord と DB に依存しない。"""

import random
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

_JST = timezone(timedelta(hours=9))
# この時刻より前に口座があった人だけが引ける（配布目当ての新規アカウントを防ぐ）
STARTS_AT = datetime(2026, 12, 24, 22, 0, tzinfo=_JST).timestamp()
ENDS_AT = datetime(2026, 12, 25, 3, 0, tzinfo=_JST).timestamp()
BOXES = 3
TITLE_ID = "title_santa"
LEDGER_KIND = "santa_gift"


@dataclass(frozen=True)
class Prize:
    weight: int
    label: str
    pelica: int = 0
    item_id: str = ""
    qty: int = 0


PRIZES: tuple[Prize, ...] = (
    Prize(40, "2,000 ペリカ", pelica=2000),
    Prize(20, "5,000 ペリカ", pelica=5000),
    Prize(15, "🎟️ デイリー2倍券 ×10", item_id="daily_double", qty=10),
    Prize(15, "🛡️ 保険券 ×10", item_id="insurance", qty=10),
    Prize(7, "🕴️ 裏情報メモ（決算） ×3", item_id="insider_memo", qty=3),
    Prize(3, "🎅 限定称号「聖夜の当選者」", item_id=TITLE_ID, qty=1),
)


def draw(rng: random.Random) -> Prize:
    """中身はどの箱を選んでも同じ確率で決まる。"""
    return rng.choices(PRIZES, weights=[p.weight for p in PRIZES])[0]
