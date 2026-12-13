"""調整済み純資産に対する滑らかな（C∞）累進生活費の純粋ロジック（#369）。"""

from domain.types import (
    PRODUCTIVE_FIXED_KEYS as PRODUCTIVE_FIXED_KEYS,
)
from domain.types import (
    adjusted_wealth as adjusted_wealth,
)


def calculate(
    wealth: float,
    active: bool,
    scale_k: int,
    max_rate: float,
) -> int:
    """活動中の人の調整済み純資産 W に対する C∞ 累進生活費: r_max * W^2 / (W + K)（W <= 0 なら 0）。"""
    if not active or wealth <= 0.0 or scale_k <= 0 or max_rate <= 0.0:
        return 0
    return int(max_rate * (wealth * wealth) / (wealth + scale_k))
