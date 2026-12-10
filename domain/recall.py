"""資産の回収（インフレの巻き戻し）の計算。一回きりの移行で使う（docs/denomination-plan.md の 1・3）。

物価は据え置き、お金だけを asinh 段階圧縮で累進的に縮める。
f(N) = τN + (1−τ)K·asinh(N/K) は、K より十分小さい額をほぼそのまま残し、大きい額ほど強く縮める。
人ごとの圧縮率 rᵤ = min(f(|N|)/|N|, f(G)/G)（N は純資産、G は総資産）。
"""

import math

from domain import shop

K = 6_000  # 圧縮の折れ目（計画書 4.1 の実測で決定）
TAU = 0.01  # 大きい額に残す傾き


def compress(x: float, k: float = K, tau: float = TAU) -> float:
    """f(x) = τx + (1−τ)K·asinh(x/K)。x ≥ 0 で単調増加し、f(x) ≤ x。"""
    return tau * x + (1 - tau) * k * math.asinh(x / k)


def _shrink(x: float, k: float, tau: float) -> float:
    return 1.0 if x <= 0 else compress(x, k, tau) / x


def ratio(net: int, gross: int, k: float = K, tau: float = TAU) -> float:
    """人ごとの圧縮率 rᵤ = min(f(|N|)/|N|, f(G)/G)。0 除算になる側は 1.0 とみなす。0 < rᵤ ≤ 1。"""
    return min(_shrink(abs(net), k, tau), _shrink(gross, k, tau))


def scale(amount: int, r: float) -> int:
    """金額を r 倍して切り捨てる。換算前に 1 以上だった額は、最低 1 を残す。0 以下はそのまま。"""
    if amount <= 0:
        return amount
    return max(1, math.floor(amount * r))


# 稼ぎにつながらず、お金にも換わらない買い物（称号・コレクション・スキン・色ロール・カード装飾）。
# 回収の圧縮率をこれ込みの総資産で決めたため、これらにお金を使った人ほど現金が強く縮んだ（#377）。補填の計算で外す
VANITY_KINDS = frozenset(
    {
        shop.TITLE,
        shop.COLLECTION,
        shop.CARD_COLOR,
        shop.CARD_ICON,
        shop.COLOR_ROLE,
        shop.SKIN_DICE,
        shop.SKIN_PACHINKO,
        shop.SKIN_SLOT,
    }
)
