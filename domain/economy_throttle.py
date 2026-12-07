"""景気連動の入口: お金の総量に応じて、新しく生まれるお金（入口）の倍率を絞る純粋ロジック。

倍率 g は、お金の総量 M が目標 T 以下なら 1。超えた分だけ `1 - (M - T) / T` に下がり、[floor, 1] に収める。
"""

import math

_EPS = 1e-9  # 浮動小数の誤差（0.29 * 100 = 28.999… など）で切り捨てが 1 ずれないようにする


def money_target(per_capita_target: int, active_users: int) -> int:
    """目標 T = 1 人あたりの目標 × 最近の active な人数（最低 1 人）。"""
    return per_capita_target * max(1, active_users)


def multiplier(total: int, target: int, floor: float) -> float:
    """倍率 g。M ≤ T なら 1、超えたら 1 − (M − T) / T を [floor, 1] に収める。"""
    if total <= target:
        return 1.0
    return min(1.0, max(floor, 1.0 - (total - target) / target))


def throttled(amount: int, g: float) -> int:
    """入口の額に g をかける。切り捨て、もとが 1 以上なら最低 1。0 以下はそのまま。"""
    if amount <= 0 or g >= 1.0:
        return amount
    return max(1, math.floor(amount * g + _EPS))
