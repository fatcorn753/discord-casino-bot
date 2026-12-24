"""サンタの箱（2026-12-24 からクリスマス当日までのイベント）。中身と期間の定義。Discord と DB に依存しない。"""

import random
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

_JST = timezone(timedelta(hours=9))
# この時刻より前に口座があった人だけが引ける（配布目当ての新規アカウントを防ぐ）
STARTS_AT = datetime(2026, 12, 24, 22, 0, tzinfo=_JST).timestamp()
ENDS_AT = datetime(2026, 12, 26, 0, 0, tzinfo=_JST).timestamp()
BOXES = 3
TITLE_ID = "title_santa"
REINDEER_ID = "title_reindeer"
TITLE_IDS = (TITLE_ID, REINDEER_ID)
LEDGER_KIND = "santa_gift"
FEE_KIND = "santa_fee"
BOX_PRICE = 5000  # 追加の箱の値段。中身の平均（定価換算で約 3,500）より高くして、稼ぐ手段にしない
MAX_PAID = 2  # 追加で買える箱の数（無料の 1 箱と合わせて 3 箱）


@dataclass(frozen=True)
class Prize:
    weight: int
    label: str
    pelica: int = 0
    item_id: str = ""
    qty: int = 0


PRIZES: tuple[Prize, ...] = (
    Prize(25, "2,000 ペリカ", pelica=2000),
    Prize(20, "5,000 ペリカ", pelica=5000),
    Prize(15, "🎟️ デイリー2倍券 ×10", item_id="daily_double", qty=10),
    Prize(15, "🛡️ 保険券 ×10", item_id="insurance", qty=10),
    Prize(15, "🦌 限定称号「トナカイ」", item_id=REINDEER_ID, qty=1),
    Prize(10, "🎅 限定称号「サンタクロース」", item_id=TITLE_ID, qty=1),
)


def draw(rng: random.Random) -> Prize:
    """中身はどの箱を選んでも同じ確率で決まる。"""
    return rng.choices(PRIZES, weights=[p.weight for p in PRIZES])[0]
