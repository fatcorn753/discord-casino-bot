"""会社（自分だけの会社・事業所）の数字。調整は catalogs/company.yaml。Discord と DB に依存しない純粋なロジック。

- 会社は1人1社。事業所は1社に1つで、Lv1〜5。建設費の累計（invested）が、生産と維持費の元になる。
- 事業所は時間で製品を作り、倉庫（STORAGE_DAYS 日分）に貯める。あふれた分は捨てる。
- 製品は、出荷した日の相場で帝愛が買い取る。相場と、その日の生産量は、日替わりの状態（condition）で決まる。
  状態は、種類・サーバー・日付から決まる（同じ日なら、誰が見ても同じ）。
- 在庫（stock）は「買取価格 1.0 倍のときの額」で持つ。出荷額 = 在庫 × その日の価格。
"""

import datetime
import random
from dataclasses import dataclass

from domain.errors import Outcome, fail
from domain.ports import get_catalogs
from domain.ports.catalog_types.company import CompanyConditionContract, CompanyKindContract

_CFG = get_catalogs().company()

FOUND_FEE = _CFG.found_fee
INITIAL_CAPITAL = _CFG.initial_capital
NAME_MAX = _CFG.name_max
BUILD_COSTS = tuple(_CFG.build_costs)
MAX_LEVEL = len(BUILD_COSTS)
UPKEEP_RATE = _CFG.upkeep_rate
VARIABLE_COST_RATE = _CFG.variable_cost_rate
PINHANE_RATE = _CFG.pinhane_rate
STORAGE_DAYS = _CFG.storage_days
BANKRUPT_DAYS = _CFG.bankrupt_days
DAILY_GRANT = _CFG.daily_grant  # 帝愛物産の買取プールが足りないとき、帝愛が新しく出す買取代金の、1日の上限
STAKE_MIN = _CFG.stake_min  # 1回の出資の最低額
STAKE_CAP_RATIO = _CFG.stake_cap_ratio  # 1社への出資の合計の上限（建設費の累計に対して）
DIVIDEND_MAX = _CFG.dividend_max  # 配当率の上限
BOND_MIN_AMOUNT = _CFG.bond_min_amount
BOND_MIN_TERM_DAYS = _CFG.bond_min_term_days
BOND_MAX_TERM_DAYS = _CFG.bond_max_term_days
BOND_LIQUID_TERM_MAX_DAYS = _CFG.bond_liquid_term_max_days
BOND_CAP_RATIO = _CFG.bond_cap_ratio
BOND_BASE_RATE_MAX = _CFG.bond_base_rate_max
BOND_BONUS_RATE_MAX = _CFG.bond_bonus_rate_max
BOND_BONUS_CAP_RATIO = _CFG.bond_bonus_cap_ratio
BOND_LENDER_MIN_GAMES = _CFG.bond_lender_min_games
BOND_MAX_OPEN_OFFERS = _CFG.bond_max_open_offers
BOND_OFFER_HOURS = _CFG.bond_offer_hours
CROWD_STEP = _CFG.crowd_step
CROWD_FLOOR = _CFG.crowd_floor
DIVERSITY_STEP = _CFG.diversity_step
DIVERSITY_CAP = _CFG.diversity_cap
IR_FEE = _CFG.ir_fee  # お知らせ（IR）1回の広報費
IR_BODY_MAX = _CFG.ir_body_max  # お知らせの本文の長さ
KINDS: dict[str, CompanyKindContract] = {k.key: k for k in _CFG.kinds}
KIND_NAMES = {k.key: k.name for k in _CFG.kinds}

BANNED_NAME_CHARS = "@<>`*_~|#:/\\\n\r"
DAY_SECONDS = 86400


@dataclass(frozen=True)
class DayState:
    """ある日の、ある種類の事業所の状態。"""

    condition: CompanyConditionContract
    price: float  # その日の買取価格（倍率）

    @property
    def yield_mult(self) -> float:
        return self.condition.yield_mult


def check_name(name: str) -> Outcome[str]:
    """社名が使えるか。(使えるか, 整えた社名か Failure)。メンション・リンク・装飾に使う文字は禁止。"""
    name = name.strip()
    if not name:
        return False, fail("company_name_empty")
    if len(name) > NAME_MAX:
        return False, fail("company_name_too_long", max=NAME_MAX)
    if any(c in BANNED_NAME_CHARS for c in name) or "http" in name.lower():
        return False, fail("company_name_invalid_chars")
    return True, name


def check_ir_body(body: str) -> Outcome[str]:
    """お知らせ（IR）の本文が使えるか。(使えるか, 前後の空白を除いた本文か Failure)。"""
    body = body.strip()
    if not body:
        return False, fail("company_ir_body_empty")
    if len(body) > IR_BODY_MAX:
        return False, fail("company_ir_body_too_long", max=IR_BODY_MAX)
    return True, body


def invested(level: int) -> int:
    """事業所を level にするまでに払った建設費の累計。"""
    return sum(BUILD_COSTS[:level])


def upgrade_cost(level: int) -> int | None:
    """いまの level から、次のレベルにする建設費。最大なら None。"""
    return BUILD_COSTS[level] if level < MAX_LEVEL else None


def daily_output(kind: str, level: int) -> float:
    """ふつうの日（生産 1.0 倍）の、1日の生産（買取価格 1.0 倍のときの額）。"""
    return invested(level) * KINDS[kind].yield_rate


def storage_cap(kind: str, level: int) -> float:
    return daily_output(kind, level) * STORAGE_DAYS


def daily_upkeep(level: int) -> int:
    return int(invested(level) * UPKEEP_RATE)


def found_total_cost() -> int:
    """設立時に社長が払う総額（登記費＋資本金＋Lv1建設費）。"""
    return FOUND_FEE + INITIAL_CAPITAL + BUILD_COSTS[0]


def daily_variable_cost(kind: str, level: int, guild_id: int, day: str) -> int:
    """その日の生産量に比例する変動費（帝愛物産の買取プールへ戻る）。"""
    return int(daily_output(kind, level) * day_state(kind, guild_id, day).yield_mult * VARIABLE_COST_RATE)


def expected_daily_net_rate(kind: str) -> float:
    """その業種の期待純益率（建設費累計に対する 1 日あたりの純益率）。"""
    k = KINDS[kind]
    total_w = sum(c.weight for c in k.conditions)
    exp_rev = sum(c.weight * c.yield_mult * ((c.price_lo + c.price_hi) / 2) for c in k.conditions) / total_w
    exp_ym = sum(c.weight * c.yield_mult for c in k.conditions) / total_w
    return k.yield_rate * (exp_rev * (1 - PINHANE_RATE) - exp_ym * VARIABLE_COST_RATE) - UPKEEP_RATE


def day_of(ts: float, tz_hours: float) -> str:
    """ts の、現地時間（UTC から tz_hours 時間ずれた時刻）での日付。tz_hours は IClock.offset_hours() の値を渡す。"""
    tz = datetime.timezone(datetime.timedelta(hours=tz_hours))
    return datetime.datetime.fromtimestamp(ts, tz).date().isoformat()


def day_start(day: str, tz_hours: float) -> float:
    tz = datetime.timezone(datetime.timedelta(hours=tz_hours))
    return datetime.datetime.combine(datetime.date.fromisoformat(day), datetime.time(), tzinfo=tz).timestamp()


def next_day(day: str) -> str:
    return (datetime.date.fromisoformat(day) + datetime.timedelta(days=1)).isoformat()


def day_state(kind: str, guild_id: int, day: str) -> DayState:
    """その日の状態と買取価格。種類・サーバー・日付で決まる。"""
    rng = random.Random(f"company:{kind}:{guild_id}:{day}")
    conditions = KINDS[kind].conditions
    cond = rng.choices(conditions, weights=[c.weight for c in conditions], k=1)[0]
    return DayState(cond, round(rng.uniform(cond.price_lo, cond.price_hi), 2))


def crowd_mult(same_kind_active: int) -> float:
    """業種混雑補正（#282）: 稼働中の同業種が増えるほど買取相場が緩やかに薄まる（1社なら 1.0）。"""
    extra = max(0, same_kind_active - 1)
    return max(CROWD_FLOOR, 1.0 - CROWD_STEP * extra)


def diversity_mult(active_kinds: int) -> float:
    """稼働業種の多様性シナジー（#282）: サーバー内で複数業種が稼働しているほど生産効率が少し上がる。"""
    extra = max(0, active_kinds - 1)
    return 1.0 + min(DIVERSITY_CAP, DIVERSITY_STEP * extra)


def produce(
    kind: str,
    level: int,
    guild_id: int,
    stock: float,
    since: float,
    now: float,
    tz_hours: float,
    *,
    diversity: float = 1.0,
) -> float:
    """since から now までの生産を足した在庫。日をまたぐと、日ごとの生産量で積む。倉庫からあふれた分は捨てる。"""
    cap = storage_cap(kind, level)
    if now <= since:
        return min(stock, cap)
    per_second = daily_output(kind, level) * max(0.0, diversity) / DAY_SECONDS
    cursor, day = since, day_of(since, tz_hours)
    while cursor < now and stock < cap:
        end = min(now, day_start(next_day(day), tz_hours))
        stock += (end - cursor) * per_second * day_state(kind, guild_id, day).yield_mult
        cursor, day = end, next_day(day)
    return min(stock, cap)


def sale(stock: float, price: float, budget: int) -> tuple[int, int, float]:
    """在庫を price で出荷する。(会社に入る額, ピンハネ, 残る在庫)。

    帝愛物産の買取予算 budget（買取プールの残高と、今日の買取枠の残り）を超えては払わない。足りないときは、払える分だけを出荷して、残りは在庫に残す。
    """
    gross = int(stock * price)
    net = gross - int(gross * PINHANE_RATE)
    if net <= 0:
        return 0, 0, stock
    if net <= budget:
        return net, gross - net, 0.0
    fraction = budget / net
    sold_gross = int(gross * fraction)
    paid = min(budget, sold_gross - int(sold_gross * PINHANE_RATE))
    return paid, sold_gross - paid, stock * (1 - fraction)


# ---------------------------------------------------------------------- #
# ほかの人の会社への出資（#71）
# ---------------------------------------------------------------------- #
def stake_cap(level: int) -> int:
    """1社が受けられる出資の合計の上限。"""
    return int(invested(level) * STAKE_CAP_RATIO)


def dividend_split(paid: int, rate: float, stakes: dict[int, int]) -> dict[int, int]:
    """出荷の買取代金 paid のうち rate を、出資額の比で出資者に配る。端数は切り捨て（会社に残る）。"""
    total = sum(stakes.values())
    pool = int(paid * max(0.0, min(DIVIDEND_MAX, rate)))
    if pool <= 0 or total <= 0:
        return {}
    out = {uid: pool * amt // total for uid, amt in stakes.items()}
    return {uid: v for uid, v in out.items() if v > 0}


def stake_values(company_value: int, stakes: dict[int, int]) -> tuple[int, dict[int, int]]:
    """会社の価値（会社資金 + 建設費の累計）を、社長と出資者に分ける。

    出資者は出資額で数える。ただし会社の価値が出資の合計を下回ったら、出資額の比で目減りさせる。
    社長は残り（0 未満にはしない）。同じお金を二重に数えないため。
    """
    total = sum(stakes.values())
    if total <= 0:
        return max(0, company_value), {}
    scale = min(1.0, max(0, company_value) / total)
    investors = {uid: int(amt * scale) for uid, amt in stakes.items()}
    return max(0, company_value - total), investors


# ---------------------------------------------------------------------- #
# 業績連動型の会社債（#273）
# ---------------------------------------------------------------------- #
def bond_cap(level: int) -> int:
    """1社が発行できる未償還社債元本の上限。"""
    return int(invested(level) * BOND_CAP_RATIO)


def bond_base_interest(principal: int, base_rate: float) -> int:
    """社債の満期基礎利息。"""
    return int(principal * max(0.0, min(BOND_BASE_RATE_MAX, base_rate)))


def bond_bonus_cap(principal: int) -> int:
    """1口あたりの業績連動ボーナスの上限（元本比）。"""
    return int(principal * BOND_BONUS_CAP_RATIO)


def bond_bonus_delta(paid: int, bonus_rate: float, principal: int, total_active_principal: int) -> int:
    """出荷売上 paid に対する1口あたりの業績連動ボーナス加算額（端数切り捨て）。"""
    if paid <= 0 or bonus_rate <= 0 or principal <= 0 or total_active_principal <= 0:
        return 0
    clamped_rate = min(BOND_BONUS_RATE_MAX, bonus_rate)
    return int(paid * clamped_rate * principal / total_active_principal)


def bond_total_due(principal: int, base_interest: int, accrued_bonus: int) -> int:
    """社債の元利・業績ボーナスの合計額。"""
    return principal + base_interest + accrued_bonus


def bond_remaining(principal: int, base_interest: int, accrued_bonus: int, repaid: int) -> int:
    """社債の未返済残高。"""
    return max(0, bond_total_due(principal, base_interest, accrued_bonus) - repaid)


def is_short_term_company_bond(term_days: int, status: str) -> bool:
    """会社債を B/S 上で流動資産（短期会社債）に区分するか（個人貸付と同じ 3 日基準）。"""
    return status == "active" and term_days <= BOND_LIQUID_TERM_MAX_DAYS


def split_bond_payment(principal: int, repaid_before: int, pay: int) -> tuple[int, int]:
    """社債返済額 pay を (元本償還分, 利息・ボーナス分) に分解する（元本優先充当）。"""
    if pay <= 0:
        return 0, 0
    principal_left = max(0, principal - repaid_before)
    principal_part = min(pay, principal_left)
    return principal_part, pay - principal_part


def prorate_amounts(pool: int, owed_by_id: dict[int, int]) -> dict[int, int]:
    """原資 pool を各 ID の未払額比で按分する。全額払えるなら満額を返す。"""
    positive = {k: v for k, v in owed_by_id.items() if v > 0}
    total = sum(positive.values())
    if pool <= 0 or total <= 0:
        return {}
    if pool >= total:
        return positive
    out = {k: pool * v // total for k, v in positive.items()}
    return {k: v for k, v in out.items() if v > 0}
