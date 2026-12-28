"""経済共通・帝愛・債券カタログの公称データ契約。"""

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class BondKindContract:
    key: str
    name: str
    emoji: str
    hours: int
    rate: float
    default_pct: int
    sellable: bool
    side: str = "bond"


@dataclass(frozen=True)
class BondsCatalogContract:
    min_amount: int
    sale_fee_rate: float
    crunch_spread_per_day: float  # クレジット・クランチ時の信用スプレッド上限（1日あたり。#190）
    loan_lgd: float
    credit_kappa_base: float
    protection_fee_rate: float
    kinds: tuple[BondKindContract, ...]


@dataclass(frozen=True)
class TeiaiStatusContract:
    label: str
    mark: str | None
    name: str | None


@dataclass(frozen=True)
class KyosaiSectionContract:
    target_ratio: float
    dividend_share: float
    dividend_cap: int
    gate_ratio: float
    dormant_days: int
    total_units: int
    auction_lot: int
    auction_hours: int
    auction_min_bid: int
    offer_hours: int
    motion_hours: int
    premium_limit: float
    motion_min_yes_share: float
    motion_min_units: int
    motion_max_open_per_user: int
    motion_cooldown_hours: float


@dataclass(frozen=True)
class ThermostatSectionContract:
    enforce: bool
    cool_days: float
    memory_ratio: float
    capacity_min: int
    coupling: float


@dataclass(frozen=True)
class CdxSectionContract:
    epoch_days: int
    attach_ratio: float
    detach_ratio: float
    min_amount: int
    buy_fee_rate: float
    sell_fee_rate: float
    base_sigma_per_day: float
    copula_rho: float
    grid_step: int
    min_payoff_prob: float
    bypass_thermostat: bool


@dataclass(frozen=True)
class TeiaiCatalogContract:
    seed: int
    labor_skim_rate: float
    horse_prize_skim_rate: float
    skim_rate: float
    repay_rate: float
    bankrupt_floor: int
    blacklist_days: int
    blacklist_bribe_per_day: int
    blacklist_bribe_min: int
    escape_chance: float
    escape_min_debt: int
    escape_fine_rate: float
    escape_fine_min: int
    escape_cooldown_hours: int
    escape_recovery_base_days: float
    escape_recovery_backoff: float
    escape_recovery_unlock_ratio: float
    escape_transfer_cooldown_days: int
    auction_start: float
    auction_step: float
    auction_floor: float
    market_slots_per_day: int
    market_auction_prob: float
    market_auction_rate: tuple[float, float]
    market_auction_hours: tuple[float, float]
    market_auction_end: float
    market_fixed_rate: tuple[float, float]
    market_fixed_hours: float
    market_fixed_qty: tuple[int, int]
    market_black_prob: float
    market_black_worse: float
    market_black_better: float
    relic_auction_per_day: int
    relic_auction_hours: int
    seize_rate: float
    debt_rate_per_day: float
    debt_interest_cap_mult: float
    grace_debt: int
    seed_max_debt: int
    seed_collateral_rate: float
    grace_hours: int
    grace_penalty_half_life_days: float
    grace_min_hours: float
    grace_max_hours: float
    grace_collateral_unit: int
    grace_collateral_hours_per_unit: float
    grace_collateral_max_bonus_hours: float
    bank_min_deposit: int
    reserve_ratio: float
    loan_recovery_per_hour: float
    lock_debt_rate: float
    loss_share: float
    trust_premium_per_day: float
    cir_kappa_per_day: float
    cir_mu_per_day: float
    cir_sigma: float
    cir_lambda: float
    liq_distress_cost: float
    trust_seasoning_rate_per_day: float
    trust_deploy_rate_per_day: float
    trust_deploy_buffer: float
    loan_tranche_days: float
    loan_tranche_min_amount: float
    run_warn_ratio: float
    run_danger_ratio: float
    cds_payout_cap_rate: float
    wealthy_assets: int
    statuses: Mapping[str, TeiaiStatusContract]
    thermostat: ThermostatSectionContract
    kyosai: KyosaiSectionContract
    cdx: CdxSectionContract


@dataclass(frozen=True)
class DailyLotteryTierContract:
    mult: float
    weight: int
    label: str


@dataclass(frozen=True)
class WalletSectionContract:
    initial_balance: int
    daily_base: int
    daily_streak_bonus: int
    daily_streak_cap: int
    daily_slot_hours: int
    max_notices: int
    daily_lottery: tuple[DailyLotteryTierContract, ...]
    consumable_effects: Mapping[str, str]


@dataclass(frozen=True)
class AssetWeightsSectionContract:
    productive_fixed: float
    items: float


@dataclass(frozen=True)
class LivingCostSectionContract:
    scale_k: int
    max_rate: float
    cash_floor: int


@dataclass(frozen=True)
class TransferSectionContract:
    fee_rate: float
    daily_limit: int
    confirm_from: int
    min_games: int
    board_interval_minutes: int


@dataclass(frozen=True)
class LoansSectionContract:
    user_min_principal: int
    min_term_days: int
    max_term_days: int
    liquid_term_max_days: int
    offer_hours: int
    max_borrower_open: int
    max_lender_open: int
    max_lender_active: int
    remind_hours: int
    late_min_rate_tenths: int
    late_cap: int
    lender_min_games: int


@dataclass(frozen=True)
class QuizpaySectionContract:
    user_min_minutes: int
    user_max_minutes: int
    user_default_minutes: int
    min_participants: int
    min_games_for_reward: int
    open_limit: int
    daily_limit: int
    base_reward: int
    max_bonus: int
    target_rate: float
    reward_scale_base: int
    participation_rate: float
    max_questions: int
    max_question_len: int
    max_choice_len: int
    max_explanation_len: int
    max_verdict_len: int
    max_minutes: int
    default_reward: int
    letters: str


@dataclass(frozen=True)
class RaffleSectionContract:
    min_fee: int
    random_fee_range: tuple[int, int]
    default_minutes: int
    shown_entrants: int
    schedule_open_hour: int
    schedule_close_hour: int
    bingo_frame_seconds: float


@dataclass(frozen=True)
class WeeklySectionContract:
    min_plays: int
    announce_top: int
    check_minutes: int
    comp_base: int
    comp_rate: float
    comp_cap: int


@dataclass(frozen=True)
class GovernorLevelContract:
    interest: float
    living: float
    rtp: int


@dataclass(frozen=True)
class GovernorSectionContract:
    weeks: int
    trial_weeks: int
    min_notice_days: int
    cooldown_weeks: int
    shrink_ratio: float
    max_growth: float
    levels: Mapping[int, GovernorLevelContract]


@dataclass(frozen=True)
class PromoSectionContract:
    event_weekday: int
    event_hours: tuple[int, ...]
    event_minutes: int
    event_min_minutes: int
    event_boost: int
    hour_days: int
    mission_max_weight: int
    sale_items: int
    sale_steps: Mapping[int, int]


@dataclass(frozen=True)
class KarakuriSectionContract:
    check_minutes: int
    target_growth: float
    tolerance: float
    public_min_plays: int
    played_rtp: Mapping[str, float]
    watch_min_supply: int
    surge_share: float
    holder_share: float
    gain_share: float
    spike_ratio: float
    spike_min_share: float
    spike_weeks: int
    governor: GovernorSectionContract
    promo: PromoSectionContract


@dataclass(frozen=True)
class P2pSectionContract:
    fee_rate: float
    max_active: int
    fixed_days: int
    auction_hours: tuple[int, ...]
    min_increment_rate: float
    min_increment: int
    snipe_seconds: int
    pair_daily_limit_floor: int
    pair_daily_limit_rate: float
    min_price: int
    item_price_range: tuple[float, float]
    horse_price_range: tuple[int, int]
    escrow_owner: int
    confirm_from: int
    tradable_kinds: tuple[str, ...]
    slot_of_kind: Mapping[str, str]


@dataclass(frozen=True)
class PollSectionContract:
    rig_cost: int
    default_minutes: int
    max_minutes: int
    max_open_per_user: int
    title_max: int
    max_count: int


@dataclass(frozen=True)
class StreamSectionContract:
    title_max: int
    max_hours: int
    tip_min: int
    tip_message_max: int
    bet_min: int
    bet_max: int
    rake: float
    round_label_max: int


@dataclass(frozen=True)
class EconomyCatalogContract:
    wallet: WalletSectionContract
    asset_weights: AssetWeightsSectionContract
    living_cost: LivingCostSectionContract
    transfer: TransferSectionContract
    loans: LoansSectionContract
    quizpay: QuizpaySectionContract
    raffle: RaffleSectionContract
    weekly: WeeklySectionContract
    karakuri: KarakuriSectionContract
    p2p: P2pSectionContract
    poll: PollSectionContract
    stream: StreamSectionContract
