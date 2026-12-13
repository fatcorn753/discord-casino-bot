"""帝愛ファイナンス（借金）と身分の数字。調整は catalogs/teiai.yaml を書き換える。

借金（users.debt）は、帝愛からの借金（シニア債権）。プレイヤー間の貸付（/貸付）は、そのあとに回収されるジュニア債権。

- 借金に落ちたとき、現金 → 空売り → CSトークン → 通常債の順に強制執行（差し押さえ）してから、残りを借金にする
- 借金がある人の手元が空なら、帝愛が種銭 SEED を貸し付ける（借金に加算）。デイリーでも、手元が SEED 未満なら補充する
- 入ってきた収入（ゲームの純利益・デイリー・ミッション報酬など）の REPAY_RATE を、借金の返済へ天引きする。残りは手元に残る
- デイリーは、先に SKIM_RATE を帝愛が没収する（借金の元本は減らない）
- 身分: カタギ（借金・延滞なし）／地下労働者（借金か延滞がある）／破産者（自己破産のあと、完済して BLACKLIST_DAYS 日たつまで）
- 自己破産: 全財産とショップの全品を差し押さえ、換金して債権者へ配当する。貸付の残りは免責、帝愛の借金は BANKRUPT_FLOOR まで圧縮
"""

import math

from domain.ports import get_catalogs

_CFG = get_catalogs().teiai()

SEED = _CFG.seed  # 帝愛が貸し付ける種銭の枠（手元がこの額になるまで補充する）
LABOR_SKIM_RATE = _CFG.labor_skim_rate  # 地下作業の稼ぎを受け取るときに、ピンハネされる割合
HORSE_PRIZE_SKIM_RATE = _CFG.horse_prize_skim_rate  # 競馬の賞金が出たときに、ピンハネされる割合
SKIM_RATE = _CFG.skim_rate  # 借金中のデイリーから、帝愛が没収する割合
REPAY_RATE = _CFG.repay_rate  # 収入から、借金の返済へ天引きする割合
BANKRUPT_FLOOR = _CFG.bankrupt_floor  # 自己破産のあとに残る、帝愛の借金の上限
BLACKLIST_DAYS = _CFG.blacklist_days  # 破産者の身分が続く、完済後の日数
ESCAPE_CHANCE = _CFG.escape_chance  # 海外逃亡の成功率
ESCAPE_MIN_DEBT = _CFG.escape_min_debt  # 逃亡を試せる、帝愛の借金の下限
ESCAPE_FINE_RATE = _CFG.escape_fine_rate  # 失敗したときの罰金（借金に対する割合）
ESCAPE_FINE_MIN = _CFG.escape_fine_min  # 罰金の最低額
ESCAPE_MAX_TRIES = _CFG.escape_max_tries  # 海外逃亡を試せる回数（旧互換定数）
ESCAPE_COOLDOWN_HOURS = _CFG.escape_cooldown_hours  # 失敗のあと、もう一度試せるまでの最低時間
ESCAPE_RECOVERY_BASE_DAYS = _CFG.escape_recovery_base_days  # 回復基準時間 T_base（カタギ時間・日。#422）
ESCAPE_RECOVERY_BACKOFF = _CFG.escape_recovery_backoff  # 残存タイマーのバックオフ倍率 k（#422）
ESCAPE_RECOVERY_UNLOCK_RATIO = _CFG.escape_recovery_unlock_ratio  # 次回解禁しきい値比率（#422）
ESCAPE_TRANSFER_COOLDOWN_DAYS = _CFG.escape_transfer_cooldown_days  # 送金後の逃亡禁止日数（#422）
AUCTION_START = _CFG.auction_start  # 差し押さえた品を競売に出すときの、最初の値段（定価に対して）
AUCTION_STEP = _CFG.auction_step  # 1日ごとの値下がり（定価に対して）
AUCTION_FLOOR = _CFG.auction_floor  # 値下がりの下限
# ---- 帝愛の出品（#72。くわしくは domain/teiai_market.py）----
MARKET_SLOTS_PER_DAY = _CFG.market_slots_per_day
MARKET_AUCTION_PROB = _CFG.market_auction_prob
MARKET_AUCTION_RATE = _CFG.market_auction_rate
MARKET_AUCTION_HOURS = _CFG.market_auction_hours
MARKET_AUCTION_END = _CFG.market_auction_end
MARKET_FIXED_RATE = _CFG.market_fixed_rate
MARKET_FIXED_HOURS = _CFG.market_fixed_hours
MARKET_FIXED_QTY = _CFG.market_fixed_qty
MARKET_BLACK_PROB = _CFG.market_black_prob
MARKET_BLACK_WORSE = _CFG.market_black_worse
MARKET_BLACK_BETTER = _CFG.market_black_better
RELIC_AUCTION_PER_DAY = _CFG.relic_auction_per_day  # 帝愛の発掘品の競り（domain/teiai_market.py）
RELIC_AUCTION_HOURS = _CFG.relic_auction_hours
SEIZE_RATE = _CFG.seize_rate  # ショップの品と、解約できない債券を差し押さえるときの換金率

# ---- 帝愛の利息（トイチ）----
DEBT_RATE_PER_DAY = _CFG.debt_rate_per_day  # 借金にかかる日利（10日で1割＝トイチ）
DEBT_INTEREST_CAP_MULT = _CFG.debt_interest_cap_mult  # 借金総額の上限（元本の倍率）
# ---- 破産猶予（取り立てのカウントダウン）----
SEED_MAX_DEBT = _CFG.seed_max_debt  # 種銭・信用借入の貸付後借金上限の基礎額（#402。GRACE_DEBT とは別）
SEED_COLLATERAL_RATE = _CFG.seed_collateral_rate  # 運転資本（liquid_net）に対する貸付上限の上乗せ率（#401）


def seed_max_debt(liquid_net: int = 0) -> int:
    """種銭・信用借入の貸付後借金上限（基礎上限 + 正の運転資本による担保余力。#401・#402）。"""
    return SEED_MAX_DEBT + max(0, int(liquid_net * SEED_COLLATERAL_RATE))


GRACE_DEBT = _CFG.grace_debt  # 帝愛への借金がこの額以上になると、破産猶予に入る
GRACE_HOURS = _CFG.grace_hours  # 猶予の長さ（基本時間）
GRACE_PENALTY_HALF_LIFE_DAYS = _CFG.grace_penalty_half_life_days  # 猶予ペナルティの指数減衰半減期（日）
GRACE_MIN_HOURS = _CFG.grace_min_hours  # ペナルティで短縮された猶予時間の下限
GRACE_MAX_HOURS = _CFG.grace_max_hours  # 担保余力ボーナス込みの猶予時間の上限（#403）
GRACE_COLLATERAL_UNIT = _CFG.grace_collateral_unit  # 猶予ボーナス算定の運転資本単位
GRACE_COLLATERAL_HOURS_PER_UNIT = _CFG.grace_collateral_hours_per_unit  # 1単位あたりの猶予延長時間
GRACE_COLLATERAL_MAX_BONUS_HOURS = _CFG.grace_collateral_max_bonus_hours  # 担保余力ボーナスの上限時間

# ---- 帝愛信託（部分準備・第一損失。#33）----
BANK_MIN_DEPOSIT = _CFG.bank_min_deposit
RESERVE_RATIO = _CFG.reserve_ratio
LOAN_RECOVERY_PER_HOUR = _CFG.loan_recovery_per_hour
LOCK_DEBT_RATE = _CFG.lock_debt_rate
LOSS_SHARE = _CFG.loss_share
TRUST_PREMIUM_PER_DAY = _CFG.trust_premium_per_day  # 帝愛信託の上乗せ金利（#33。r_f に足す）
# 無リスク金利 r_f の動き（#18。式は domain/rates.py）
RF_MIN_PCT = _CFG.rf_min_pct
RF_MAX_PCT = _CFG.rf_max_pct
RF_ALPHA = _CFG.rf_alpha
RF_KAPPA_PER_DAY = _CFG.rf_kappa_per_day
RF_SIGMA = _CFG.rf_sigma
CIR_KAPPA_PER_DAY = _CFG.cir_kappa_per_day
CIR_MU_PER_DAY = _CFG.cir_mu_per_day
CIR_SIGMA = _CFG.cir_sigma
CIR_LAMBDA = _CFG.cir_lambda
LIQ_DISTRESS_COST = _CFG.liq_distress_cost
LOAN_RECOVERY_PER_DAY = -24.0 * math.log(1.0 - LOAN_RECOVERY_PER_HOUR)
TRUST_SEASONING_RATE_PER_DAY = _CFG.trust_seasoning_rate_per_day
TRUST_DEPLOY_RATE_PER_DAY = _CFG.trust_deploy_rate_per_day
TRUST_DEPLOY_BUFFER = _CFG.trust_deploy_buffer
LOAN_TRANCHE_DAYS = _CFG.loan_tranche_days
LOAN_TRANCHE_MIN_AMOUNT = _CFG.loan_tranche_min_amount
RUN_WARN_RATIO = _CFG.run_warn_ratio
RUN_DANGER_RATIO = _CFG.run_danger_ratio

# ---- CDS（破綻保証）----
CDS_MIN_STAKE = _CFG.cds_min_stake
CDS_MIN_ODDS, CDS_MAX_ODDS = _CFG.cds_min_odds, _CFG.cds_max_odds
CDS_TERM_DAYS = _CFG.cds_term_days
CDS_SELF_CAP = _CFG.cds_self_cap
CDS_PAYOUT_CAP_RATE = _CFG.cds_payout_cap_rate

KATAGI, UNDERGROUND, BANKRUPT = "katagi", "underground", "bankrupt"
WEALTHY = "wealthy"
WEALTHY_ASSETS = _CFG.wealthy_assets
STATUS_LABEL = {k: v.label for k, v in _CFG.statuses.items()}
STATUS_MARK = {k: v.mark for k, v in _CFG.statuses.items() if v.mark is not None}
STATUS_NAME = {k: v.name for k, v in _CFG.statuses.items() if v.name is not None}


def withhold(income: int) -> int:
    """収入から天引きする額。"""
    return int(income * REPAY_RATE)


def skim(amount: int) -> int:
    """デイリーから没収する額。"""
    return int(amount * SKIM_RATE)


def labor_skim(amount: int) -> int:
    """地下作業の稼ぎから、帝愛がピンハネする額。"""
    return int(amount * LABOR_SKIM_RATE)


def cds_odds(status: str, debt: int, margin_ratio: float | None = None) -> float:
    """CDS のオッズ（倍率）。"""
    r = 0.04 if status == KATAGI else 0.25 + 0.5 * min(1.0, debt / GRACE_DEBT)
    if margin_ratio is not None and margin_ratio < 1.5:
        r += 0.1
    return round(min(CDS_MAX_ODDS, max(CDS_MIN_ODDS, 0.85 / r)), 1)


def debt_interest_cap(principal: int) -> int:
    """元本に対する借金総額の上限（元本の DEBT_INTEREST_CAP_MULT 倍）。"""
    return int(max(0, principal) * DEBT_INTEREST_CAP_MULT)


def compound_debt_interest(debt: int, principal: int, days: int) -> int:
    """日次複利（1日ごとに残債の DEBT_RATE_PER_DAY）で days 日分の加算利息を返す（総額は元本上限まで）。"""
    if debt <= 0 or days <= 0:
        return 0
    cap = debt_interest_cap(principal)
    cur = debt
    for _ in range(days):
        if cur >= cap:
            break
        step = min(int(cur * DEBT_RATE_PER_DAY), cap - cur)
        if step <= 0:
            break
        cur += step
    return cur - debt


def decay_grace_penalty(penalty: float, elapsed_days: float) -> float:
    """経過日数に応じて破産猶予ペナルティを指数減衰させた値を返す。"""
    return max(0.0, penalty) * (0.5 ** (max(0.0, elapsed_days) / GRACE_PENALTY_HALF_LIFE_DAYS))


def effective_grace_hours(penalty: float, adjusted_wealth: int = 0) -> float:
    """破産猶予ペナルティと借り手の調整済み純資産（固定資産掛目込み）に応じた猶予時間（時間）を返す（#403 / #417）。"""
    base = max(GRACE_MIN_HOURS, GRACE_HOURS * (0.5 ** max(0.0, penalty)))
    if adjusted_wealth <= 0:
        return base
    bonus = min(
        GRACE_COLLATERAL_MAX_BONUS_HOURS,
        (adjusted_wealth / GRACE_COLLATERAL_UNIT) * GRACE_COLLATERAL_HOURS_PER_UNIT,
    )
    return min(GRACE_MAX_HOURS, base + bonus)


def next_escape_recovery(recovery_left: float) -> tuple[float, float]:
    """海外逃亡実行後の (新残存回復秒 R, 次回解禁しきい値秒 U) を返す（#422）。"""
    new_r = ESCAPE_RECOVERY_BACKOFF * max(0.0, recovery_left) + ESCAPE_RECOVERY_BASE_DAYS * 86400.0
    new_u = new_r * ESCAPE_RECOVERY_UNLOCK_RATIO
    return new_r, new_u


def escape_wait_seconds(recovery_left: float, unlock_at: float) -> float:
    """次回海外逃亡の解禁までに必要な残りカタギ時間（秒）を返す（0 以下なら解禁済み）。"""
    return max(0.0, max(0.0, recovery_left) - max(0.0, unlock_at))


def auction_rate(listed_at: float, now: float) -> float:
    """競売に出してから時間がたった分だけ値下がりした、いまの値段（定価に対する割合）。下限は AUCTION_FLOOR。"""
    days = max(0, int((now - listed_at) // 86400))
    return max(AUCTION_FLOOR, AUCTION_START - AUCTION_STEP * days)
