"""経済共通・帝愛・債券カタログの Pydantic スキーマ。"""

from collections.abc import Mapping
from functools import lru_cache
from typing import Annotated, Self

from pydantic import Field, model_validator
from pydantic.dataclasses import dataclass as pydantic_dataclass

from domain.ports.catalog_types.economy import (
    AssetWeightsSectionContract,
    BondKindContract,
    BondsCatalogContract,
    CdxSectionContract,
    DailyLotteryTierContract,
    EconomyCatalogContract,
    GovernorLevelContract,
    GovernorSectionContract,
    KarakuriSectionContract,
    KyosaiSectionContract,
    LivingCostSectionContract,
    LoansSectionContract,
    P2pSectionContract,
    PollSectionContract,
    PromoSectionContract,
    QuizpaySectionContract,
    RaffleSectionContract,
    StreamSectionContract,
    TeiaiCatalogContract,
    TeiaiStatusContract,
    ThermostatSectionContract,
    TransferSectionContract,
    WalletSectionContract,
    WeeklySectionContract,
)
from infra.catalogs.loader import STRICT_CONFIG, load_yaml_model


# ------------------------------------------------------------------ #
# bonds.yaml
# ------------------------------------------------------------------ #
@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class BondKindConfig(BondKindContract):
    key: str = Field(min_length=1)
    name: str = Field(min_length=1)
    emoji: str = Field(min_length=1)
    hours: int = Field(gt=0)
    rate: float = Field(ge=0)
    default_pct: int = Field(ge=0, lt=100)
    sellable: bool
    side: str = Field(default="bond", pattern="^(bond|protection)$")


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class BondsCatalog(BondsCatalogContract):
    min_amount: int = Field(gt=0)
    sale_fee_rate: float = Field(ge=0, lt=1)
    crunch_spread_per_day: float = Field(ge=0)
    loan_lgd: float = Field(gt=0, le=1)
    credit_kappa_base: float = Field(ge=1.0)
    protection_fee_rate: float = Field(ge=0, lt=1)
    kinds: tuple[BondKindConfig, ...] = Field(min_length=1)


# ------------------------------------------------------------------ #
# teiai.yaml
# ------------------------------------------------------------------ #
@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class TeiaiStatusConfig(TeiaiStatusContract):
    label: str = Field(min_length=1)
    mark: str | None = None
    name: str | None = None


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class ThermostatSection(ThermostatSectionContract):
    enforce: bool
    cool_days: float = Field(gt=0)
    memory_ratio: float = Field(ge=1)
    capacity_min: int = Field(gt=0)
    coupling: float = Field(gt=0)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class KyosaiSection(KyosaiSectionContract):
    target_ratio: float = Field(gt=0)
    dividend_share: float = Field(ge=0, le=1)
    dividend_cap: int = Field(ge=0)
    gate_ratio: float = Field(ge=0)
    dormant_days: int = Field(gt=0)
    total_units: int = Field(gt=0)
    auction_lot: int = Field(gt=0)
    auction_hours: int = Field(gt=0)
    auction_min_bid: int = Field(gt=0)
    offer_hours: int = Field(gt=0)
    motion_hours: int = Field(gt=0)
    premium_limit: float = Field(gt=0, le=10)
    motion_min_yes_share: float = Field(ge=0, le=1)
    motion_min_units: int = Field(ge=1)
    motion_max_open_per_user: int = Field(ge=1)
    motion_cooldown_hours: float = Field(ge=0)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class CdxSection(CdxSectionContract):
    epoch_days: int = Field(gt=0)
    attach_ratio: float = Field(ge=0)
    detach_ratio: float = Field(gt=0)
    min_amount: int = Field(gt=0)
    buy_fee_rate: float = Field(ge=0, lt=1)
    sell_fee_rate: float = Field(ge=0, lt=1)
    base_sigma_per_day: float = Field(gt=0)
    copula_rho: float = Field(ge=0, lt=1)
    grid_step: int = Field(gt=0)
    min_payoff_prob: float = Field(gt=0, lt=1)
    bypass_thermostat: bool


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class TeiaiCatalog(TeiaiCatalogContract):
    seed: int = Field(ge=0)
    labor_skim_rate: float = Field(ge=0, le=1)
    horse_prize_skim_rate: float = Field(ge=0, le=1)
    skim_rate: float = Field(ge=0, le=1)
    repay_rate: float = Field(ge=0, le=1)
    bankrupt_floor: int = Field(ge=0)
    blacklist_days: int = Field(gt=0)
    blacklist_bribe_per_day: int = Field(gt=0)
    blacklist_bribe_min: int = Field(ge=0)
    escape_chance: float = Field(gt=0, le=1)
    escape_min_debt: int = Field(gt=0)
    escape_fine_rate: float = Field(ge=0)
    escape_fine_min: int = Field(ge=0)
    escape_cooldown_hours: int = Field(gt=0)
    escape_recovery_base_days: float = Field(gt=0)
    escape_recovery_backoff: float = Field(ge=1.0)
    escape_recovery_unlock_ratio: float = Field(ge=0.0, lt=1.0)
    escape_transfer_cooldown_days: int = Field(ge=0)
    auction_start: float = Field(gt=0)
    auction_step: float = Field(ge=0)
    auction_floor: float = Field(gt=0)
    market_slots_per_day: int = Field(ge=0)
    market_auction_prob: float = Field(ge=0, le=1)
    market_auction_rate: tuple[float, float]
    market_auction_hours: tuple[float, float]
    market_auction_end: float = Field(gt=0, le=1)
    market_fixed_rate: tuple[float, float]
    market_fixed_hours: float = Field(gt=0)
    market_fixed_qty: tuple[int, int]
    market_black_prob: float = Field(ge=0, le=1)
    market_black_worse: float = Field(ge=0, le=1)
    market_black_better: float = Field(ge=0, le=1)
    relic_auction_per_day: int = Field(ge=0)
    relic_auction_hours: int = Field(ge=1)
    seize_rate: float = Field(gt=0, le=1)
    debt_rate_per_day: float = Field(ge=0)
    debt_interest_cap_mult: float = Field(ge=1)
    grace_debt: int = Field(gt=0)
    seed_max_debt: int = Field(gt=0)
    seed_collateral_rate: float = Field(ge=0, le=1)
    grace_hours: int = Field(gt=0)
    grace_penalty_half_life_days: float = Field(gt=0)
    grace_min_hours: float = Field(gt=0)
    grace_max_hours: float = Field(gt=0)
    grace_collateral_unit: int = Field(gt=0)
    grace_collateral_hours_per_unit: float = Field(ge=0)
    grace_collateral_max_bonus_hours: float = Field(ge=0)
    bank_min_deposit: int = Field(gt=0)
    reserve_ratio: float = Field(gt=0, le=1)
    loan_recovery_per_hour: float = Field(ge=0)
    lock_debt_rate: float = Field(ge=0)
    loss_share: float = Field(ge=0, le=1)
    trust_premium_per_day: float = Field(ge=0, le=0.1)
    cir_kappa_per_day: float = Field(gt=0)
    cir_mu_per_day: float = Field(gt=0)
    cir_sigma: float = Field(gt=0)
    cir_lambda: float
    liq_distress_cost: float = Field(gt=0)
    trust_seasoning_rate_per_day: float = Field(gt=0)
    trust_deploy_rate_per_day: float = Field(ge=0)
    trust_deploy_buffer: float = Field(ge=0)
    loan_tranche_days: float = Field(gt=0)
    loan_tranche_min_amount: float = Field(gt=0)
    run_warn_ratio: float = Field(ge=0)
    run_danger_ratio: float = Field(ge=0)
    cds_payout_cap_rate: float = Field(gt=0)
    wealthy_assets: int = Field(gt=0)
    statuses: Mapping[str, TeiaiStatusConfig]
    thermostat: ThermostatSection
    kyosai: KyosaiSection
    cdx: CdxSection


# ------------------------------------------------------------------ #
# economy.yaml
# ------------------------------------------------------------------ #
@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class DailyLotteryTier(DailyLotteryTierContract):
    mult: float = Field(ge=0)
    weight: int = Field(gt=0)
    label: str = Field(min_length=1)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class WalletSection(WalletSectionContract):
    initial_balance: int = Field(ge=0)
    daily_base: int = Field(gt=0)
    daily_streak_bonus: int = Field(ge=0)
    daily_streak_cap: int = Field(ge=0)
    daily_slot_hours: int = Field(gt=0)
    max_notices: int = Field(gt=0)
    daily_lottery: tuple[DailyLotteryTier, ...]
    consumable_effects: Mapping[str, str]


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class TransferSection(TransferSectionContract):
    fee_rate: float = Field(ge=0, lt=1)
    daily_limit: int = Field(gt=0)
    confirm_from: int = Field(ge=0)
    min_games: int = Field(ge=0)
    board_interval_minutes: int = Field(gt=0)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class AssetWeightsSection(AssetWeightsSectionContract):
    productive_fixed: float = Field(ge=0, le=1)
    items: float = Field(ge=0, le=1)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class LivingCostSection(LivingCostSectionContract):
    scale_k: int = Field(gt=0)
    max_rate: float = Field(ge=0, le=1)
    cash_floor: int = Field(ge=0)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class LoansSection(LoansSectionContract):
    user_min_principal: int = Field(gt=0)
    min_term_days: int = Field(gt=0)
    max_term_days: int = Field(gt=0)
    liquid_term_max_days: int = Field(gt=0)
    offer_hours: int = Field(gt=0)
    max_borrower_open: int = Field(ge=0)
    max_lender_open: int = Field(gt=0)
    max_lender_active: int = Field(gt=0)
    remind_hours: int = Field(gt=0)
    late_min_rate_tenths: int = Field(ge=0)
    late_cap: int = Field(gt=0)
    lender_min_games: int = Field(ge=0)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class QuizpaySection(QuizpaySectionContract):
    user_min_minutes: int = Field(gt=0)
    user_max_minutes: int = Field(gt=0)
    user_default_minutes: int = Field(gt=0)
    min_participants: int = Field(gt=0)
    min_games_for_reward: int = Field(ge=0)
    open_limit: int = Field(gt=0)
    daily_limit: int = Field(gt=0)
    base_reward: int = Field(gt=0)
    max_bonus: int = Field(ge=0)
    target_rate: float = Field(gt=0, lt=1)
    reward_scale_base: int = Field(gt=0)
    participation_rate: float = Field(ge=0)
    max_questions: int = Field(gt=0)
    max_question_len: int = Field(gt=0)
    max_choice_len: int = Field(gt=0)
    max_explanation_len: int = Field(gt=0)
    max_verdict_len: int = Field(gt=0)
    max_minutes: int = Field(gt=0)
    default_reward: int = Field(gt=0)
    letters: str = Field(min_length=4)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class RaffleSection(RaffleSectionContract):
    min_fee: int = Field(gt=0)
    random_fee_range: tuple[int, int]
    default_minutes: int = Field(gt=0)
    shown_entrants: int = Field(gt=0)
    schedule_open_hour: int = Field(ge=0, le=23)
    schedule_close_hour: int = Field(ge=1, le=24)
    bingo_frame_seconds: float = Field(gt=0)

    def __post_init__(self) -> None:
        if self.schedule_open_hour >= self.schedule_close_hour:
            raise ValueError("raffle.schedule_open_hour は schedule_close_hour より前にしてください")


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class WeeklySection(WeeklySectionContract):
    min_plays: int = Field(gt=0)
    announce_top: int = Field(gt=0)
    check_minutes: int = Field(gt=0)
    comp_base: int = Field(ge=0)
    comp_rate: float = Field(ge=0, lt=1)
    comp_cap: int = Field(ge=0)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class GovernorLevel(GovernorLevelContract):
    interest: float = Field(gt=0, le=2)
    living: float = Field(gt=0, le=2)
    rtp: int = Field(ge=-1, le=0)  # 上げる側には動かさない（標準より上げると、期待値が 100% を超えるゲームが出る）


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class GovernorSection(GovernorSectionContract):
    weeks: int = Field(gt=1)
    trial_weeks: int = Field(ge=0)
    min_notice_days: int = Field(ge=1, le=7)
    cooldown_weeks: int = Field(ge=0)
    shrink_ratio: float = Field(gt=0, lt=1)
    max_growth: float = Field(gt=0)
    levels: dict[int, GovernorLevel]

    @model_validator(mode="after")
    def _check_levels(self) -> Self:
        steps = sorted(self.levels)
        if steps != list(range(steps[0], steps[-1] + 1)) or not steps[0] <= 0 <= steps[-1]:
            raise ValueError("levels の段は、0 を含む連番にしてください")
        base = self.levels[0]
        if (base.interest, base.living, base.rtp) != (1.0, 1.0, 0):
            raise ValueError("段 0 は、ふだんの設定（倍率 1・増減 0）にしてください")
        return self


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class PromoSection(PromoSectionContract):
    event_weekday: int = Field(ge=0, le=6)
    event_hours: tuple[Annotated[int, Field(ge=12, le=22)], ...] = Field(min_length=1)
    event_minutes: int = Field(gt=0, le=60)  # 候補の最後の 22 時に始めても、日をまたがない
    event_min_minutes: int = Field(gt=0)
    event_boost: int = Field(gt=0, le=100)  # 定例のイベントより強くしない
    hour_days: int = Field(gt=0)
    mission_max_weight: int = Field(ge=100)
    sale_items: int = Field(gt=0)
    # 破産の換金は定価の半分（teiai.yaml の seize_rate）。それより安く売ると、買って破産するだけで得になる
    sale_steps: dict[Annotated[int, Field(gt=0)], Annotated[int, Field(gt=0, le=40)]] = Field(min_length=1)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class KarakuriSection(KarakuriSectionContract):
    check_minutes: int = Field(gt=0)
    target_growth: float = Field(ge=0, lt=1)
    tolerance: float = Field(gt=0, lt=1)
    public_min_plays: int = Field(gt=0)
    played_rtp: dict[str, float]
    watch_min_supply: int = Field(gt=0)
    surge_share: float = Field(gt=0)
    holder_share: float = Field(gt=0, lt=1)
    gain_share: float = Field(gt=0)
    spike_ratio: float = Field(gt=1)
    spike_min_share: float = Field(gt=0)
    spike_weeks: int = Field(gt=0)
    governor: GovernorSection
    promo: PromoSection


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class P2pSection(P2pSectionContract):
    fee_rate: float = Field(ge=0, lt=1)
    max_active: int = Field(gt=0)
    fixed_days: int = Field(gt=0)
    auction_hours: tuple[int, ...] = Field(min_length=1)
    min_increment_rate: float = Field(ge=0)
    min_increment: int = Field(gt=0)
    snipe_seconds: int = Field(ge=0)
    pair_daily_limit_floor: int = Field(gt=0)
    pair_daily_limit_rate: float = Field(gt=0, le=1)
    min_price: int = Field(gt=0)
    item_price_range: tuple[float, float]
    horse_price_range: tuple[int, int]
    escrow_owner: int
    confirm_from: int = Field(ge=0)
    tradable_kinds: tuple[str, ...] = Field(min_length=1)
    slot_of_kind: Mapping[str, str]


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class PollSection(PollSectionContract):
    rig_cost: int = Field(gt=0)
    default_minutes: int = Field(gt=0)
    max_minutes: int = Field(gt=0)
    max_open_per_user: int = Field(gt=0)
    title_max: int = Field(gt=0)
    max_count: int = Field(gt=0)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class StreamSection(StreamSectionContract):
    title_max: int = Field(gt=0)
    max_hours: int = Field(gt=0)
    tip_min: int = Field(gt=0)
    tip_message_max: int = Field(gt=0)
    bet_min: int = Field(gt=0)
    bet_max: int = Field(gt=0)
    rake: float = Field(ge=0, lt=1)
    round_label_max: int = Field(gt=0)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class EconomyCatalog(EconomyCatalogContract):
    wallet: WalletSection
    asset_weights: AssetWeightsSection
    living_cost: LivingCostSection
    transfer: TransferSection
    loans: LoansSection
    quizpay: QuizpaySection
    raffle: RaffleSection
    weekly: WeeklySection
    karakuri: KarakuriSection
    p2p: P2pSection
    poll: PollSection
    stream: StreamSection


@lru_cache(maxsize=1)
def bonds() -> BondsCatalog:
    return load_yaml_model("bonds.yaml", BondsCatalog)


@lru_cache(maxsize=1)
def teiai() -> TeiaiCatalog:
    return load_yaml_model("teiai.yaml", TeiaiCatalog)


@lru_cache(maxsize=1)
def economy() -> EconomyCatalog:
    return load_yaml_model("economy.yaml", EconomyCatalog)
