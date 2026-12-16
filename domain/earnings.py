"""定期決算イベント（毎週火曜 13:30）と、デイリーでもらえる「インサイダー裏情報メモ」。Discord と DB に依存しない純粋なロジック。

- 決算の対象は、TEIO と NUMA のどちらか。月曜 9:00 に、対象と発表の時刻を、みんなに知らせる。
- 発表（火曜 13:30）で、裏の理論価格が、好決算なら上へ・悪決算なら下へ、一気に動く。ときどき、値幅制限を突き抜ける大サプライズ（#15 の張り付き・2連ストップへつながる）。
- ジャンプ倍率は exp(±s)/cosh(s)（s = ln(1+size)）で、上下50/50の算術期待値が厳密に E[Z] = 1（マルチンゲール）。
- 裏情報メモ: デイリーを受け取ると、一定の確率で、決算の方向（または平時の噂の向き）についてのメモが、本人にだけ届く。
  メモの向きはイベントごとに1回だけ決まる共通シグナル（#155: 複数人で突き合わせても確度は水増しされない）。
  噂が当たる確率は MEMO_TRUTH（60〜65%帯。外れはガセネタ）。
"""

import datetime
import math
import random
from dataclasses import dataclass
from typing import Any

from domain.ports import get_catalogs

_CFG = get_catalogs().market().earnings

SYMBOLS = _CFG.symbols  # 決算の対象になる銘柄
RELEASE_WEEKDAY, RELEASE_TIME = _CFG.release_weekday, _CFG.release_time  # 火曜 13:30
ANNOUNCE_WEEKDAY, ANNOUNCE_TIME = _CFG.announce_weekday, _CFG.announce_time  # 月曜 9:00（予告）
SIZE_RANGE = _CFG.size_range  # ふつうの決算の、理論価格の動き（±）
SURPRISE_PROB = _CFG.surprise_prob  # 大サプライズの確率
SURPRISE_RANGE = _CFG.surprise_range  # 大サプライズの動き（値幅制限 ±30% を突き抜ける）
MEMO_PROB = _CFG.memo_prob  # デイリー1回あたりの、裏情報メモの確率
# デイリーのメモは、発表までこの時間を切った決算だけ。1週間先の噂は、届いても忘れてしまう(#70)
MEMO_LEAD_HOURS = _CFG.memo_lead_hours
MEMO_TRUTH = _CFG.memo_truth  # 噂が、決算の方向と合っている確率（デイリーでもらうもの。60〜65%帯・#155）
SHOP_TRUTH = _CFG.shop_truth  # 帝愛市で買う週1決算メモの確度（60〜65%帯・#155）
SHOP_STOCK = _CFG.shop_stock  # 1つの決算に、1つのサーバーで売るメモの数
SHOP_STEP_PCT = _CFG.shop_step_pct  # 週1決算メモのオークション価格の逓増率（k枚売れるごとに (1+step) 倍・#155）
SHOP_PRICE_CAP = _CFG.shop_price_cap  # その上限


def _local(ts: float, tz_hours: float) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(ts, datetime.timezone(datetime.timedelta(hours=tz_hours)))


def _at(day: datetime.date, hm: tuple[int, int], tz_hours: float) -> float:
    tz = datetime.timezone(datetime.timedelta(hours=tz_hours))
    return datetime.datetime.combine(day, datetime.time(*hm), tzinfo=tz).timestamp()


def next_release(now: float, tz_hours: float) -> float:
    """now より後の、いちばん近い決算発表（火曜 13:30）の時刻。"""
    today = _local(now, tz_hours).date()
    for d in range(8):
        day = today + datetime.timedelta(days=d)
        if day.weekday() == RELEASE_WEEKDAY:
            t = _at(day, RELEASE_TIME, tz_hours)
            if t > now:
                return t
    raise AssertionError("unreachable")


def announce_time(release_at: float, tz_hours: float) -> float:
    """その発表の、予告の時刻（直前の月曜 9:00）。"""
    day = _local(release_at, tz_hours).date() - datetime.timedelta(days=(RELEASE_WEEKDAY - ANNOUNCE_WEEKDAY) % 7)
    return _at(day, ANNOUNCE_TIME, tz_hours)


def plan(now: float, tz_hours: float, rng: random.Random) -> dict[str, Any]:
    """次の決算を決める。{symbol, announce_at, release_at, direction（1 好決算 / -1 悪決算）, size, leak_hint}。結果は、ここで決まっている。

    leak_hint は「流出している噂の向き」（共通シグナル）。SHOP_TRUTH の確率で本当の direction、それ以外は逆。
    1つの決算につき1回だけここで決まるので、メモを買った人が複数いても全員同じ内容になる（#155）。
    """
    release = next_release(now, tz_hours)
    surprise = rng.random() < SURPRISE_PROB
    direction = 1 if rng.random() < 0.5 else -1
    leak_hint = direction if rng.random() < SHOP_TRUTH else -direction
    return {
        "symbol": rng.choice(SYMBOLS),
        "announce_at": announce_time(release, tz_hours),
        "release_at": release,
        "direction": direction,
        "size": round(rng.uniform(*(SURPRISE_RANGE if surprise else SIZE_RANGE)), 3),
        "leak_hint": leak_hint,
    }


def factor(direction: int, size: float) -> float:
    """理論価格にかける倍率。exp(±s)/cosh(s)（s = ln(1+size)）。

    上下50/50でかけると算術期待値は (e^s + e^-s) / (2 cosh s) = 1 と厳密になり、期待値が偏らない（マルチンゲール）。
    （旧版の exp(±ln(1+s)) では E[Z] = (1+s + 1/(1+s))/2 > 1 となる Jensen バイアスがあった）
    """
    s = math.log1p(size)
    return math.exp(direction * s) / math.cosh(s)


def jump_variance() -> float:
    """決算の発表で、対数価格が動く大きさの2乗の期待値 E[ln(1+size)²]（ふつうの決算と大サプライズを、確率で混ぜたもの）。

    オプションの値段に、決算を含む期間の分として足す（足さないと、決算をまたぐオプションが、ただ同然になる）。
    """

    def mean_sq(lo: float, hi: float, n: int = 200) -> float:
        return sum(math.log1p(lo + (hi - lo) * (i + 0.5) / n) ** 2 for i in range(n)) / n

    return (1 - SURPRISE_PROB) * mean_sq(*SIZE_RANGE) + SURPRISE_PROB * mean_sq(*SURPRISE_RANGE)


def margin_jump_variance() -> float:
    """クロスマージンの分散共分散行列に織り込む、決算ジャンプ分散の1分あたり換算（jump_variance() ÷ 60分窓）。

    COVARIANCE は 1分あたり分散・RISK_K は 60分窓係数なので、1決算丸ごとの分散をそのまま足さず 60 で割る（#155）。
    これを告知後の対象銘柄の対角成分に足すと、必要証拠金率が 20·√(jump_var/60) ≈ 52% 相当へ引き上がり、
    発表直前のレバレッジ・スナイプ（ギャップ破産のツケ回し）が建てられなくなる。
    """
    return jump_variance() / 60.0


def memo_direction(direction: int, rng, truth: float = MEMO_TRUTH) -> int:
    """噂が言う方向。truth の確率で本当の方向、それ以外はガセ（逆）。"""
    return direction if rng.random() < truth else -direction


@dataclass(frozen=True)
class MemoInfo:
    """裏情報メモの構造化データ（Discord 記法による文面組み立ては cogs 側で行う）。

    kind は "earnings"（週1の決算メモ。release_at が発表時刻）か "rumor"（平時の噂メモ。発動時刻は非公開なので release_at は 0）。
    """

    symbol_name: str
    hint: int
    release_at: float
    truth: float
    kind: str = "earnings"


@dataclass(frozen=True)
class MemoHistoryEntry:
    """買ったメモ1件の記録（購入額・購入時刻つき）。info は買ったときと同じ形に復元したもの。"""

    info: MemoInfo
    price: int
    ts: float


def build_memo(
    symbol_name: str, hint: int, release_at: float, truth: float = MEMO_TRUTH, kind: str = "earnings"
) -> MemoInfo:
    return MemoInfo(symbol_name=symbol_name, hint=hint, release_at=release_at, truth=truth, kind=kind)
