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
    stake_min: int
    stake_cap_ratio: float
    dividend_max: float
    kinds: tuple[CompanyKindContract, ...]
