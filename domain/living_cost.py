"""調整済み純資産に対する滑らかな（C∞）累進生活費の純粋ロジック（#369）。"""

from collections.abc import Mapping

from domain.types import LIABILITY_KEYS, LIQUID_KEYS

PRODUCTIVE_FIXED_KEYS = (
    "company",
    "tools",
    "relics",
    "horses",
    "loans_lent_long",
    "company_bonds_long",
)


def adjusted_wealth(
    parts: Mapping[str, int],
    *,
    productive_fixed_weight: float = 0.50,
    items_weight: float = 0.20,
) -> float:
    """B/S の内訳から生活費課税ベースの調整済み純資産 W を算出する。

    - 流動資産は 100%、負債（帝愛借金・個人借入・信用不足）は 100% 控除（種銭 1P 借入による免除崖を廃止）。
    - 収益力を持つ固定資産（会社・工具・発掘品・馬・長期債権）は productive_fixed_weight で算入。
    - 非換金の装飾・コレクション等（items）は破産ガード価値として items_weight で軽く算入。
    """
    liquid = sum(parts.get(k, 0) for k in LIQUID_KEYS)
    liabilities = -sum(parts.get(k, 0) for k in LIABILITY_KEYS)
    productive_fixed = sum(parts.get(k, 0) for k in PRODUCTIVE_FIXED_KEYS)
    items = parts.get("items", 0)
    return float(liquid - liabilities) + productive_fixed * productive_fixed_weight + items * items_weight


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
