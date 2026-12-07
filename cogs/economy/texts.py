"""経済（/ペリカ）の画面に出す文言（プレゼンテーション静的テキスト層）。"""

ECONOMY_NORMAL = "📈 景気: 平常"


def economy_hot(g: float) -> str:
    """入口が絞られているとき（倍率 g < 1）。"""
    return f"🔥 景気: 過熱（入口 ×{g:.2f}）"
