"""資産比例の生活費を計算する純粋ロジック。"""


def calculate(
    liquid_assets: int,
    liabilities: int,
    teiai_debt: int,
    active: bool,
    exemption: int,
    rate: float,
) -> int:
    """活動中で帝愛への借金がない人の、免除額を超えた純流動資産に対する生活費。"""
    if not active or teiai_debt > 0:
        return 0
    taxable = max(0, liquid_assets - liabilities - exemption)
    return int(taxable * rate)
