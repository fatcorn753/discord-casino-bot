"""からくりの調速機。お金の増え方（地力）を見て、利息・生活費・還元率を週に 1 段階だけ動かす。純粋なロジック。

動かすのは全員・全ゲーム同じ幅で、個人や特定のゲームだけを変えることはしない。段（step）は 0 が「ふだん」、
プラスが引き締め、マイナスがゆるめ。中身は `catalogs/economy.yaml` の `karakuri.governor`。
還元率はいちばん端の段だけで動く。遊ぶ気に直接ひびくうえ、利息と生活費のほうが効き目が大きいため。
"""

import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from domain.games import rtplevel
from domain.karakuri import PUBLIC_MIN_PLAYS, TARGET_GROWTH, TOLERANCE, WeekRecord
from domain.ports import get_catalogs
from domain.ports.catalog_types.economy import GovernorLevelContract

_KARAKURI = get_catalogs().economy().karakuri
_CFG = _KARAKURI.governor
WEEKS = _CFG.weeks
TRIAL_WEEKS = _CFG.trial_weeks
MIN_NOTICE_DAYS = _CFG.min_notice_days
COOLDOWN_WEEKS = _CFG.cooldown_weeks
LEVELS: Mapping[int, GovernorLevelContract] = _CFG.levels
LOOSEST, TIGHTEST = min(LEVELS), max(LEVELS)

# 判断の理由。記録（karakuri_steps.reason）に残し、クールダウンの判定にも使う
FEW_WEEKS = "few_weeks"
ABNORMAL = "abnormal"
SHRINK_BACK = "shrink_back"
SHRINK_HOLD = "shrink_hold"
COOLDOWN = "cooldown"
SETTLING = "settling"
ON_TARGET = "on_target"
AT_LIMIT = "at_limit"
TIGHTEN = "tighten"
LOOSEN = "loosen"
NO_NOTICE = "no_notice"
RESET = "reset"

REASON_TEXT: Mapping[str, str] = {
    FEW_WEEKS: "判断に使える週が足りないので、動かしません。",
    ABNORMAL: "増え方がふつうでない大きさなので、動かしません。",
    SHRINK_BACK: "遊ぶ人か回数が減ったので、引き締めを 1 段階戻す番です。",
    SHRINK_HOLD: "お金は増えすぎですが、遊ぶ人か回数が減っているので、引き締めません。",
    COOLDOWN: "お金は増えすぎですが、人が減って戻したばかりなので、引き締めません。",
    SETTLING: "前に変えた効き目がまだ出ていないので、待ちます。",
    ON_TARGET: "目標の範囲なので、動かしません。",
    AT_LIMIT: "目標から外れていますが、動かせる幅の端まで来ています。",
    TIGHTEN: "増えすぎなので、1 段階引き締める番です。",
    LOOSEN: "増え方が足りないので、1 段階ゆるめる番です。",
    NO_NOTICE: "予告を告知チャンネルに出せなかったので、動かしません。",
    RESET: "持ち主が止めたので、ふだんの設定に戻しました。",
}


@dataclass(frozen=True)
class Decision:
    """1 回の判断（karakuri_steps の 1 行）。starts_at から step が効く。"""

    starts_at: float
    step: int  # 実際に効く段
    proposed: int  # 計算が出した段（お試し中は step と違うことがある）
    live: bool
    reason: str
    growth: float | None  # 判断に使った、地力の増加率の中央値


def fell(records: Sequence[WeekRecord]) -> bool:
    """最新の週に遊んだ人か回数が、その前の週の中央値から大きく減ったか。records は新しい順。"""
    if len(records) < 2:
        return False
    last, past = records[0], records[1 : WEEKS + 1]
    return (
        last.players < statistics.median(r.players for r in past) * _CFG.shrink_ratio
        or last.plays < statistics.median(r.plays for r in past) * _CFG.shrink_ratio
    )


def median_growth(records: Sequence[WeekRecord]) -> float | None:
    """直近 WEEKS 週の増加率の中央値。高い買い物が 1 件あるだけで 1 週の値は大きくぶれるので、1 週では見ない。"""
    rates = [r.growth for r in records[:WEEKS]]
    known = [g for g in rates if g is not None]
    return statistics.median(known) if len(known) == WEEKS else None


def decide(records: Sequence[WeekRecord], current: int, settled: bool, cooling: bool) -> tuple[int, str, float | None]:
    """次の週の段を決める。(段, 理由, 判断に使った増加率)。

    records は新しい順の、途切れていない週。settled は前に変えた効き目が最新の週に出ているか、
    cooling は人が減って戻してから間もないか。
    """
    # 人が離れたときに戻すのは、増え方の判断より先（遊ぶ人がいなくなれば、調整する意味がない）
    shrinking = fell(records)
    if shrinking and current > 0:
        return current - 1, SHRINK_BACK, median_growth(records)
    growth = median_growth(records)
    used = records[:WEEKS]
    if (
        growth is None
        or any(r.plays < PUBLIC_MIN_PLAYS for r in used)
        or used[0].supply_start < _KARAKURI.watch_min_supply
    ):
        return current, FEW_WEEKS, growth
    if abs(growth) > _CFG.max_growth:
        return current, ABNORMAL, growth
    if abs(growth - TARGET_GROWTH) <= TOLERANCE:
        return current, ON_TARGET, growth
    if not settled:
        return current, SETTLING, growth
    if growth < TARGET_GROWTH:
        return (current - 1, LOOSEN, growth) if current > LOOSEST else (current, AT_LIMIT, growth)
    if shrinking:
        return current, SHRINK_HOLD, growth
    if cooling:
        return current, COOLDOWN, growth
    return (current + 1, TIGHTEN, growth) if current < TIGHTEST else (current, AT_LIMIT, growth)


def shifted(levels: Mapping[str, int], step: int) -> dict[str, int]:
    """持ち主が決めた還元率レベルに、段の分を足したもの。全ゲームを同じ幅で動かす。"""
    shift = LEVELS[step].rtp
    low, high = min(rtplevel.LEVELS), max(rtplevel.LEVELS)
    return {game: min(high, max(low, level + shift)) for game, level in levels.items()}
