"""平時の「非公開材料（噂）」イベントと、情報漏洩度（PIN）の確率過程（#155）。Discord と DB に依存しない純粋なロジック。

- 平時にもランダムな間隔（1日1〜2回）で、ある銘柄に「噂フェーズ」が発生する。発動時刻は非公開のランダム待ち時間
  （指数分布・平均 mean_leak_hours、leak_hours_min〜leak_hours_max にクリップ）なので、確定時刻のスナイプは原理的にできない。
- 開始時に裏で本物（real_prob）か空騒ぎ（変動ゼロで終息）かを抽選する。「逆日歩が立った＝上か下のジャンプ確定」という
  メタ読みを防ぐため、空騒ぎも混ぜる。
- 本物のジャンプは、対数で ±s（s は size_range の一様）の2値ジャンプに exp(±s)/cosh(s) の補正をかけた倍率で、
  算術期待値が厳密に E[Z] = (e^s + e^-s) / (2 cosh s) = 1 となる（マルチンゲール保存。空騒ぎは倍率 1 なので全体でも E[Z] = 1）。
- 情報漏洩度 π = x/(1+x)。x は基底の CIR 風ノイズ（base_x）＋噂リーク中の追加（leak_x）＋告知後の決算対象への追加（earnings_x）。
  平時は π0 ≈ 0.01、噂リーク中・決算告知中は π がじわじわ上がる（上か下か・本物かガセかは不明のまま）。
- π は信用金利（貸株料・借入金利）・現物/信用の動的売買スプレッド・オプションの分散とスプレッドに、
  すべて同じ形（π × ハザード率 λ × 情報優位幅 I）で織り込む。全項非負なので、無裁定の並び
  r_short_rebate < r_t ≤ r_eff ≤ r_long は全域で保たれる。
"""

import math
import random
from collections.abc import Sequence
from typing import Any

from domain.ports import get_catalogs

_CFG = get_catalogs().market().rumor
_ECO = get_catalogs().market().earnings

PROB_PER_MIN = 1.0 / _CFG.announce_interval_minutes  # 1分ごとに新しい噂が始まる確率（1日1〜2回）
COOLDOWN_MIN = _CFG.cooldown_min
MEAN_LEAK_HOURS = _CFG.mean_leak_hours
LEAK_HOURS_MIN, LEAK_HOURS_MAX = _CFG.leak_hours_min, _CFG.leak_hours_max
REAL_PROB = _CFG.real_prob
SIZE_RANGE = _CFG.size_range
KEEP_DAYS = _CFG.keep_days

BASE_X_MEAN = _CFG.base_x_mean
BASE_X_KAPPA = _CFG.base_x_kappa_per_day  # 1日あたりの平均回帰
BASE_X_SIGMA = _CFG.base_x_sigma_per_day
LEAK_X = _CFG.leak_x
EARNINGS_X = _CFG.earnings_x

HAZARD_PER_DAY = _CFG.hazard_per_day  # 材料到着のハザード率 λ（1日あたり）
INFO_DELTA = _CFG.info_delta
SPREAD_ETA = _CFG.spread_eta
OPTION_PIN_SPREAD_K = _CFG.option_pin_spread_k

MEMO_PROB = _CFG.memo_prob
MEMO_TRUTH = _CFG.memo_truth
SHOP_STOCK = _CFG.shop_stock
SHOP_BASE_PCT = _CFG.shop_base_pct
SHOP_STEP_PCT = _CFG.shop_step_pct

# インサイダーの期待情報優位幅 I = (2q − 1)·Δ。q は週1決算メモの確度（60〜65%帯）
INFO_EDGE = (2 * _ECO.memo_truth - 1) * INFO_DELTA


def plan_rumor(now: float, rng: random.Random, symbols: Sequence[str]) -> dict[str, Any]:
    """新しい噂を計画する。{symbol, leak_ts, jump_at, direction, size, real, hint}。

    jump_at（発動時刻）は非公開。hint は「流出している噂の向き」で、この噂について1回だけ決める共通シグナル
    （買った人が複数いても全員同じ内容になり、突き合わせての確度水増しはできない）。
    """
    wait_hours = min(LEAK_HOURS_MAX, max(LEAK_HOURS_MIN, rng.expovariate(1.0 / MEAN_LEAK_HOURS)))
    real = rng.random() < REAL_PROB
    direction = 1 if rng.random() < 0.5 else -1
    size = round(rng.uniform(*SIZE_RANGE), 4)
    hint = direction if rng.random() < MEMO_TRUTH else -direction  # 空騒ぎのときは当てにならない（動かないので）
    return {
        "symbol": rng.choice(list(symbols)),
        "leak_ts": now,
        "jump_at": now + wait_hours * 3600,
        "direction": direction,
        "size": size,
        "real": int(real),
        "hint": hint,
    }


def is_leaking(rumor: dict[str, Any], now: float) -> bool:
    """噂がいま漏れている（発動前）なら True。発動時刻を過ぎたら False。"""
    return not rumor.get("resolved") and now < rumor["jump_at"]


def jump_factor(direction: int, size: float) -> float:
    """本物の噂のジャンプ倍率。exp(±s)/cosh(s)（s = ln(1+size)）。上下50/50で E[Z] = 1 厳密（マルチンゲール）。"""
    s = math.log1p(size)
    return math.exp(direction * s) / math.cosh(s)


def jump_log_second_moment() -> float:
    """噂ジャンプの E[(ln Z)²]。本物のときだけ ±s、空騒ぎは ln 1 = 0 なので real_prob × E[s²]（s は一様分布）。"""
    lo, hi = SIZE_RANGE
    mean_sq = (hi**3 - lo**3) / (3 * (hi - lo))
    return REAL_PROB * mean_sq


def pin_of(x: float) -> float:
    """漏洩強度 x から情報漏洩度 π = x/(1+x) へ（π ∈ (0,1)）。"""
    return x / (1.0 + x) if x > 0 else 0.0


def base_x_step(x: float, dt_days: float, z: float) -> float:
    """基底の漏洩強度 x を dt_days 日だけ進める（CIR 風）。平均回帰は厳密、揺れは σ√(x·dt)·z。0 未満にはならない。"""
    if dt_days <= 0:
        return max(0.0, x)
    drift = BASE_X_MEAN + (x - BASE_X_MEAN) * math.exp(-BASE_X_KAPPA * dt_days)
    noise = BASE_X_SIGMA * math.sqrt(max(x, 0.0) * min(dt_days, 1.0 / 24)) * z
    return max(0.0, drift + noise)


def info_edge(truth: float, delta: float = INFO_DELTA) -> float:
    """インサイダーの期待情報優位幅 I = (2q − 1)·Δ。"""
    return (2 * truth - 1) * delta


def trade_spread_rate(pin: float, edge: float = INFO_EDGE) -> float:
    """現物・信用売買の動的スプレッド（取引額にかかる割合）。fee = η·π·I。平時（π0≈0.01）はほぼ 0、高 PIN で広がる。"""
    return SPREAD_ETA * pin * edge


def borrow_pin_rate_per_day(pin: float, hazard: float = HAZARD_PER_DAY, edge: float = INFO_EDGE) -> float:
    """貸株料・借入金利への PIN 逆選択の上乗せ（1日あたり）。π·λ·I。全項非負なので無裁定の並びは保たれる。"""
    return pin * hazard * edge


def pin_variance_per_tick(n_symbols: int) -> float:
    """1分あたりの、ある1銘柄への噂ジャンプの対数分散 λ·E[(ln Z)²]（オプションの値付けに π 倍して足す）。"""
    return PROB_PER_MIN / max(1, n_symbols) * jump_log_second_moment()


def option_pin_spread(pin: float, edge: float = INFO_EDGE) -> float:
    """オプションの買値/売値スプレッドへの逆選択の上乗せ。逆日歩が高いときほど IV も高くなる挙動の再現。"""
    return OPTION_PIN_SPREAD_K * pin * edge


def rumor_memo_price(base_amount: float, left: int, total: int = SHOP_STOCK) -> int:
    """平時の噂メモの値段。基準額（サーモスタット規模に比例）× 残り在庫に応じた逓増（残りが少ないほど高い）。"""
    sold = max(0, total - max(0, left))
    return max(1, round(base_amount * (1 + SHOP_STEP_PCT) ** sold))


def earnings_memo_price(base_price: int, sold: int, step_pct: float, cap: int) -> int:
    """週1決算メモのオークション価格。サーバーで k 枚売れるごとに (1+step) 倍へ競り上がり、cap で頭打ち。"""
    return max(1, min(cap, round(base_price * (1 + step_pct) ** max(0, sold))))
