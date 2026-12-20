"""会社カタログの公称データ契約。"""

from dataclasses import dataclass


@dataclass(frozen=True)
class CompanyConditionContract:
    key: str
    weight: int
    yield_mult: float
    price_lo: float
    price_hi: float


@dataclass(frozen=True)
class CompanyKindContract:
    key: str
    name: str
    yield_rate: float
    daily_outputs: tuple[float, ...]
    conditions: tuple[CompanyConditionContract, ...]


@dataclass(frozen=True)
class CompanyCatalogContract:
    found_fee: int
    initial_capital: int
    name_max: int
    build_costs: tuple[int, ...]
    upkeep_rate: float
    variable_cost_rate: float
    pinhane_rate: float
    storage_days: int
    bankrupt_days: int
    daily_grant: int
    company_daily_guarantee_mult: float
    order_bonus_range: tuple[float, float]
    order_target_mult_range: tuple[float, float]
    stake_min: int
    stake_cap_ratio: float
    dividend_max: float
    bond_min_amount: int
    bond_min_term_days: int
    bond_max_term_days: int
    bond_liquid_term_max_days: int
    bond_cap_ratio: float
    bond_base_rate_max: float
    bond_bonus_rate_max: float
    bond_bonus_cap_ratio: float
    bond_lender_min_games: int
    bond_max_open_offers: int
    bond_offer_hours: int
    crowd_step: float
    crowd_floor: float
    diversity_step: float
    diversity_cap: float
    ir_fee: int
    ir_body_max: int
    kinds: tuple[CompanyKindContract, ...]
