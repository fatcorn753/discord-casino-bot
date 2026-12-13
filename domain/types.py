"""Economy とその部品（eco_*.py）が共有する定数と、結果を返す入れ物。"""

import random
from dataclasses import dataclass

from domain.errors import Failure
from domain.ports import get_catalogs

_WALLET = get_catalogs().economy().wallet
INITIAL_BALANCE = _WALLET.initial_balance
INSURANCE_CAP = get_catalogs().shop().insurance_cap  # 保険券で戻る額の上限（catalogs/shop.yaml と同じ値）
DAILY_BASE = _WALLET.daily_base
DAILY_STREAK_BONUS = _WALLET.daily_streak_bonus  # 連続1日ごとの加算
DAILY_STREAK_CAP = _WALLET.daily_streak_cap  # 加算は20日分まで（最大 +100。基準額は最大 200）
DAILY_LOTTERY = tuple((t.mult, t.weight, t.label) for t in _WALLET.daily_lottery)
DAILY_LOTTERY_MAX_MULT = max((t[0] for t in DAILY_LOTTERY), default=1.0)


def draw_daily_lottery(rng: random.Random | None = None) -> tuple[float, str]:
    """デイリーくじ（倍率, ラベル）を 1 回引く（#359）。"""
    r = rng or random.SystemRandom()
    total = sum(w for _, w, _ in DAILY_LOTTERY)
    x = r.random() * total
    for mult, weight, label in DAILY_LOTTERY:
        x -= weight
        if x < 0:
            return mult, label
    mult, _, label = DAILY_LOTTERY[-1]
    return mult, label


LIQUID_KEYS = (
    "cash",
    "deposit",
    "crypto",
    "bonds",
    "options",
    "pot",
    "escrow",
    "loans_lent_short",
    "company_bonds_short",
)  # 流動資産（短期貸付金・短期会社債を含む）
FIXED_KEYS = (
    "items",
    "relics",
    "horses",
    "company",
    "tools",
    "loans_lent_long",
    "company_bonds_long",
)  # 固定資産（長期貸付金・長期会社債・延滞債権を含む）
CURRENT_LIABILITY_KEYS = (
    "debt",
    "loans_owed_short",
    "margin_owed",
)  # 流動負債（短期借入金・帝愛借金・信用担保不足。parts の値はマイナスで持つ）
FIXED_LIABILITY_KEYS = ("loans_owed_long",)  # 固定負債（長期借入金・延滞債務。parts の値はマイナスで持つ）
LIABILITY_KEYS: tuple[str, ...] = CURRENT_LIABILITY_KEYS + FIXED_LIABILITY_KEYS
PART_KEYS: tuple[str, ...] = LIQUID_KEYS + FIXED_KEYS + LIABILITY_KEYS


def asset_groups(parts: dict) -> dict[str, int]:
    """内訳を、貸借対照表の区分に小計する。

    {liquid, fixed, gross（liquid+fixed）, current_liabilities, fixed_liabilities,
    liabilities（正の額）, liquid_net（運転資本 = liquid − current_liabilities）, net（=parts の合計）}。
    """
    liquid = sum(parts.get(k, 0) for k in LIQUID_KEYS)
    fixed = sum(parts.get(k, 0) for k in FIXED_KEYS)
    current_liabilities = -sum(parts.get(k, 0) for k in CURRENT_LIABILITY_KEYS)
    fixed_liabilities = -sum(parts.get(k, 0) for k in FIXED_LIABILITY_KEYS)
    liabilities = current_liabilities + fixed_liabilities
    return {
        "liquid": liquid,
        "fixed": fixed,
        "gross": liquid + fixed,
        "current_liabilities": current_liabilities,
        "fixed_liabilities": fixed_liabilities,
        "liabilities": liabilities,
        "liquid_net": liquid - current_liabilities,
        "net": liquid + fixed - liabilities,
    }


# 消耗品 → 効果の列。呼び出し側の指定ではなく、ここで対応を固定する
CONSUMABLE_EFFECTS = dict(_WALLET.consumable_effects)


@dataclass(frozen=True)
class DailyResult:
    ok: bool
    amount: int = 0
    streak: int = 0
    balance: int = 0
    boosted: bool = False  # デイリー2倍券を使った
    repaid: int = 0  # 受け取った額から、借金の返済として天引きされた額
    skimmed: int = 0  # 帝愛が没収した額（借金中のデイリーのピンハネ。借金は減らない）
    seed: int = 0  # 帝愛が貸し付けた種銭（手元が枠に満たなかったとき）
    guarded: int = 0  # 連続守り券で埋めた、受け取れなかった日数
    base_amount: int = 0  # くじを引く前の基準額
    multiplier: float = 1.0  # デイリーくじで引いた倍率
    lottery_label: str = ""  # デイリーくじの等級ラベル（ハズレ・小吉・中吉・大吉・大当たり）
    max_multiplier: float = 1.0  # デイリーくじの最大倍率（表示用）


@dataclass(frozen=True)
class PurchaseResult:
    ok: bool
    reason: str | Failure = ""
    balance: int = 0


@dataclass(frozen=True)
class MarketPurchase:
    """帝愛の出品を買った結果。闇市品は、shown（表示の品）と got（本当の中身）が違うことがある。"""

    ok: bool
    reason: str | Failure = ""
    balance: int = 0
    shown: str = ""
    got: str = ""
    outcome: str = ""  # same / worse / better（闇市品でないときは same）
    qty: int = 0
    total: int = 0


@dataclass(frozen=True)
class CryptoResult:
    ok: bool
    reason: str | Failure = ""
    units: int = 0  # 売買した口数
    money: int = 0  # 買い: 支払った総額 / 売り: 受け取った額（どちらも手数料込み）
    fee: int = 0
    balance: int = 0
    profit: int = 0  # 売り: 買った額に対する損益（税の前）
    tax: int = 0  # 売り・決済で利益が出たときに、帝愛が源泉徴収した税（money からは、引いてある）


@dataclass(frozen=True)
class TransferResult:
    ok: bool
    reason: str | Failure = ""
    received: int = 0
    fee: int = 0
    sender_balance: int = 0
