"""ゲーム・競馬・地下作業・ミッション・イベントカタログの Pydantic スキーマ。"""

from collections.abc import Mapping, Sequence
from functools import lru_cache
from typing import Self

from pydantic import Field, model_validator
from pydantic.dataclasses import dataclass as pydantic_dataclass

from domain.ports.catalog_types.games import (
    BlackjackSectionContract,
    ChinchiroRoleContract,
    ChinchiroSectionContract,
    CritOreContract,
    EventsCatalogContract,
    FormContract,
    GamesCatalogContract,
    GamesCommonContract,
    GoingContract,
    HorseCatalogContract,
    HorseStatContract,
    JackpotContract,
    KurofudaCardContract,
    KurofudaSectionContract,
    LaborCatalogContract,
    ManhuntSectionContract,
    MissionContract,
    MissionsCatalogContract,
    OreContract,
    PachinkoRoundContract,
    PachinkoSectionContract,
    PokerSectionContract,
    ProbBonusContract,
    RelicDropContract,
    RouletteBetContract,
    RouletteSectionContract,
    RtplevelSectionContract,
    SlotSectionContract,
    SlotSymbolContract,
    StyleContract,
    ToolContract,
    WorkerContract,
)
from infra.catalogs.loader import STRICT_CONFIG, load_yaml_model


# ------------------------------------------------------------------ #
# missions.yaml
# ------------------------------------------------------------------ #
@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class MissionConfig(MissionContract):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    kind: str = Field(min_length=1)
    target: int = Field(gt=0)
    reward: int = Field(gt=0)
    game: str | None = None
    tag: str | None = None


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class MissionsCatalog(MissionsCatalogContract):
    blackjack_game: str = Field(min_length=1)
    games: tuple[str, ...] = Field(min_length=1)
    min_bet: int = Field(ge=0)
    complete_bonus: int = Field(ge=0)
    per_day: int = Field(gt=0)
    universal: tuple[MissionConfig, ...] = Field(min_length=1)
    other_game_play_target: int = Field(gt=0)
    other_game_play_reward: int = Field(gt=0)
    other_game_win_target: int = Field(gt=0)
    other_game_win_reward: int = Field(gt=0)
    blackjack_missions: tuple[MissionConfig, ...] = Field(min_length=1)
    big_win: MissionConfig
    jackpot_multiplier: int = Field(gt=0)


# ------------------------------------------------------------------ #
# events.yaml
# ------------------------------------------------------------------ #
@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class EventsCatalog(EventsCatalogContract):
    duration_min: int = Field(gt=0)
    earliest_hour: int = Field(ge=0, lt=24)
    rtp_boost_pos: float = Field(gt=0)
    rtp_boost_neg: float = Field(ge=0)
    bet_cap: int = Field(gt=0)
    tail_cap_mult: float = Field(gt=0)
    games: tuple[str, ...] = Field(min_length=1)


# ------------------------------------------------------------------ #
# labor.yaml
# ------------------------------------------------------------------ #
@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class ToolConfig(ToolContract):
    key: str = Field(min_length=1)
    name: str = Field(min_length=1)
    mark: str = Field(min_length=1)
    effect: str = Field(min_length=1)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class CritOreConfig(CritOreContract):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    mark: str = Field(min_length=1)
    weight: int = Field(gt=0)
    value: int = Field(gt=0)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class WorkerConfig(WorkerContract):
    key: str = Field(min_length=1)
    name: str = Field(min_length=1)
    mark: str = Field(min_length=1)
    rate: float = Field(ge=0)
    contract_fee: int = Field(gt=0)
    ore_power: float = Field(ge=0)
    relic_power: float = Field(ge=0)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class OreConfig(OreContract):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    mark: str = Field(min_length=1)
    prob: float | None = Field(default=None, gt=0, le=1)
    value: int = Field(gt=0)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class RelicDropConfig(RelicDropContract):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    mark: str = Field(min_length=1)
    prob: float = Field(gt=0, le=1)
    value: int = Field(gt=0)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class LaborCatalog(LaborCatalogContract):
    tools: tuple[ToolConfig, ...] = Field(min_length=1)
    max_level: int = Field(gt=0)
    upgrade_cost: tuple[int, ...] = Field(min_length=1)
    base_pay: int = Field(gt=0)
    pay_per_level: int = Field(ge=0)
    fatigue_max: float = Field(gt=0)
    fatigue_gain: float = Field(ge=0)
    gain_cut_per_level: float = Field(ge=0)
    late_gain_cut_per_level: float = Field(ge=0)
    early_levels: int = Field(ge=0)
    recover_per_sec: float = Field(gt=0)
    load_double_clicks: float = Field(gt=0)
    drink_recover: float = Field(gt=0)
    click_interval: float = Field(ge=0)
    crit_base: float = Field(ge=0)
    crit_per_level: float = Field(ge=0)
    crit_worker_bonus: float = Field(ge=0)
    crit_max: float = Field(gt=0, le=1)
    crit_mult: int = Field(gt=0)
    crit_ore_chance: float = Field(ge=0, le=1)
    crit_ores: tuple[CritOreConfig, ...] = Field(min_length=1)
    combo_size: int = Field(gt=0)
    combo_bonus: float = Field(ge=0)
    terrain_kinds: tuple[str, ...] = Field(min_length=1)
    terrain_hit_bonus: float = Field(ge=0)
    terrain_fatigue_cut: float = Field(ge=0, lt=1)
    terrain_silver_mult: int = Field(gt=0)
    workers: tuple[WorkerConfig, ...] = Field(min_length=1)
    contract_days: int = Field(gt=0)
    cook_recovery: float = Field(ge=0)
    cook_recovery_cap: float = Field(ge=0)
    luck_cap: float = Field(ge=0)
    coal_p: float = Field(gt=0, le=1)
    ores: tuple[OreConfig, ...] = Field(min_length=1)
    flat_ores: tuple[str, ...]
    ore_big: tuple[str, ...]
    relics: tuple[RelicDropConfig, ...] = Field(min_length=1)
    relic_big: tuple[str, ...]
    slots_base: int = Field(gt=0)
    dorm_cost: tuple[int, ...] = Field(min_length=1)
    dorm_max: int = Field(gt=0)
    stock_hours: float = Field(gt=0)
    click_gap_max: float = Field(gt=0)
    mech_cv_max: float = Field(gt=0)
    mech_min_clicks: int = Field(gt=0)
    suspect_hours: int = Field(gt=0)

    @model_validator(mode="after")
    def _validate_lengths(self) -> Self:
        if len(self.upgrade_cost) != self.max_level:
            raise ValueError("labor.yaml: upgrade_cost length must match max_level")
        if len(self.dorm_cost) != self.dorm_max:
            raise ValueError("labor.yaml: dorm_cost length must match dorm_max")
        return self


# ------------------------------------------------------------------ #
# horse.yaml
# ------------------------------------------------------------------ #
@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class HorseStatConfig(HorseStatContract):
    key: str = Field(min_length=1)
    name: str = Field(min_length=1)
    default: int = Field(gt=0)
    style: str = Field(min_length=1)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class GoingConfig(GoingContract):
    name: str = Field(min_length=1)
    penalty: float = Field(ge=0)
    weight: int = Field(gt=0)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class FormConfig(FormContract):
    value: int
    mark: str = Field(min_length=1)
    mult: float = Field(gt=0)
    odds_mult: float = Field(gt=0)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class StyleConfig(StyleContract):
    key: str = Field(min_length=1)
    name: str = Field(min_length=1)
    mark: str = Field(min_length=1)
    early: float
    late: float


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class HorseCatalog(HorseCatalogContract):
    stats: tuple[HorseStatConfig, ...] = Field(min_length=1)
    stat_total: int = Field(gt=0)
    stat_min: int = Field(gt=0)
    stat_max: int = Field(gt=0)
    carrot_points: int = Field(gt=0)
    gold_carrot_points: int = Field(gt=0)
    gold_carrot_max: int = Field(gt=0)
    field_size: int = Field(ge=3)
    name_max: int = Field(gt=0)
    max_horses: int = Field(gt=0)
    coats: list[str] = Field(min_length=1)
    silks: list[str] = Field(min_length=1)
    distances: tuple[int, ...] = Field(min_length=1)
    goings: tuple[GoingConfig, ...] = Field(min_length=1)
    forms: tuple[FormConfig, ...] = Field(min_length=1)
    styles: tuple[StyleConfig, ...] = Field(min_length=1)
    pace_factor: float = Field(ge=0)
    takeout: float = Field(ge=0, lt=1)
    odds_sims: int = Field(gt=0)
    odds_safety_z: float = Field(ge=0)
    max_odds: float = Field(gt=1)
    min_stake: int = Field(gt=0)
    max_stake: int = Field(gt=0)
    max_race_stake: int = Field(gt=0)
    entry_fee: int = Field(ge=0)
    prizes: tuple[int, int, int]
    major_hour: int = Field(ge=0, lt=24)
    major_prizes: tuple[int, int, int]
    major_house_topup: int = Field(ge=0)
    ticks: int = Field(gt=0)
    max_ticks: int = Field(gt=0)
    fatigue_max: float = Field(gt=0, le=1)
    noise: float = Field(ge=0)
    luck: float = Field(ge=0)
    weekday_hours: tuple[int, ...] = Field(min_length=1)
    weekend_hours: tuple[int, ...] = Field(min_length=1)
    entry_open_min: int = Field(gt=0)
    entry_lead_min: int = Field(gt=0)
    bet_lead_sec: int = Field(gt=0)
    bet_kinds: Mapping[str, str]
    multi_kinds: tuple[str, ...]
    combo_size: Mapping[str, int]
    combo_takeout: float = Field(ge=0, lt=1)
    max_combo_odds: float = Field(gt=1)
    record_prior_runs: int = Field(ge=0)
    first_run_factor: float = Field(gt=0, le=1)
    place_cap: float = Field(gt=0, le=1)
    ability_prior_weight: float = Field(ge=0, le=1)
    max_races: int = Field(gt=0)
    retire_win: int = Field(ge=0)
    retire_place: int = Field(ge=0)
    retire_loss: int = Field(ge=0)
    retire_max: int = Field(ge=0)
    retire_fee_max: int = Field(ge=0)
    npc_names: list[str] = Field(min_length=8)
    banned_name_chars: str


# ------------------------------------------------------------------ #
# games.yaml
# ------------------------------------------------------------------ #
@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class GamesCommonSection(GamesCommonContract):
    min_bet: int = Field(gt=0)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class JackpotSection(JackpotContract):
    share: float = Field(gt=0, lt=0.5)
    scale: int = Field(gt=0)
    max_chance: float = Field(gt=0, le=1)
    min_pool: int = Field(ge=0)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class SlotSymbolConfig(SlotSymbolContract):
    symbol: str = Field(min_length=1)
    weight: int = Field(gt=0)
    line_mult: float = Field(gt=0)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class SlotSection(SlotSectionContract):
    symbols: tuple[SlotSymbolConfig, ...] = Field(min_length=1)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class RouletteBetConfig(RouletteBetContract):
    label: str = Field(min_length=1)
    mult: int = Field(gt=0)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class RouletteSection(RouletteSectionContract):
    red: tuple[int, ...] = Field(min_length=1)
    bets: Mapping[str, RouletteBetConfig]


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class BlackjackSection(BlackjackSectionContract):
    suits: list[str] = Field(min_length=1)
    ranks: list[str] = Field(min_length=1)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class ChinchiroRoleConfig(ChinchiroRoleContract):
    name: str = Field(min_length=1)
    mult: int = Field(gt=0)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class ChinchiroSection(ChinchiroSectionContract):
    max_rolls: int = Field(gt=0)
    roles: Mapping[str, ChinchiroRoleConfig]
    hifumi_factor: int = Field(gt=0)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class PachinkoRoundConfig(PachinkoRoundContract):
    name: str = Field(min_length=1)
    mult: int = Field(gt=0)
    prob: float = Field(gt=0, le=1)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class ProbBonusConfig(ProbBonusContract):
    prob: float = Field(ge=0, le=1)
    bonus: float = Field(ge=0)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class PachinkoSection(PachinkoSectionContract):
    reel_symbols: list[str] = Field(min_length=1)
    small: list[str] = Field(min_length=1)
    balls_per_set: int = Field(gt=0)
    p_start: float = Field(gt=0, le=1)
    max_sets: int = Field(gt=0)
    analysis_max: int = Field(gt=0)
    rounds: tuple[PachinkoRoundConfig, ...] = Field(min_length=1)
    continue_prob: float = Field(ge=0, lt=1)
    omen_table: Mapping[str, ProbBonusConfig]
    tier_table: Mapping[str, ProbBonusConfig]
    hit_target: float = Field(gt=0, lt=1)
    revive_chance: Mapping[str, float]
    pseudo_counts: Mapping[str, Sequence[int]]

    @model_validator(mode="after")
    def _validate_probabilities(self) -> Self:
        if abs(sum(r.prob for r in self.rounds) - 1.0) > 1e-6:
            raise ValueError("games.yaml: pachinko.rounds probabilities must sum to 1.0")
        if abs(sum(v.prob for v in self.omen_table.values()) - 1.0) > 1e-6:
            raise ValueError("games.yaml: pachinko.omen_table probabilities must sum to 1.0")
        if abs(sum(v.prob for v in self.tier_table.values()) - 1.0) > 1e-6:
            raise ValueError("games.yaml: pachinko.tier_table probabilities must sum to 1.0")
        return self


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class RtplevelSection(RtplevelSectionContract):
    games: tuple[str, ...] = Field(min_length=1)
    levels: tuple[int, ...] = Field(min_length=1)
    default_level: int = Field(gt=0)
    step: float = Field(gt=0)
    roulette_default_kind: str = Field(min_length=1)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class ManhuntSection(ManhuntSectionContract):
    max_turns: int = Field(gt=0)
    room_count: int = Field(ge=3)
    unit_count: int = Field(gt=0)
    reward_min: int = Field(gt=0)
    reward_max: int = Field(gt=0)
    capacity_min: int = Field(gt=0)
    capacity_max: int = Field(gt=0)
    capacity_mod_min: int = Field(gt=0)
    capacity_mod_max: int = Field(gt=0)
    hider_burst_quota: int = Field(gt=0)
    bullets: int = Field(gt=0)
    max_shots_per_turn: int = Field(gt=0)
    guard_clock_seconds: int = Field(gt=0)
    move_seconds: int = Field(gt=0)
    raise_response_seconds: int = Field(gt=0)
    hider_ready_seconds: int = Field(gt=0)
    join_seconds: int = Field(gt=0)
    join_choices: tuple[int, ...] = Field(min_length=1)
    max_bet_rate: int = Field(ge=1)
    rake: float = Field(ge=0, lt=1)
    loot_rate_per_point: float = Field(ge=0)
    loot_max_rate: float = Field(ge=0, lt=1)
    npc_eq_iters: int = Field(ge=1)
    npc_temperature: float = Field(gt=0)
    npc_burst_sharpness: float = Field(gt=0)
    npc_burst_penalty: float = Field(ge=0)

    @model_validator(mode="after")
    def _validate_bounds(self) -> Self:
        if self.reward_min > self.reward_max:
            raise ValueError("games.yaml: manhunt.reward_min must be <= reward_max")
        if self.capacity_min > self.capacity_max:
            raise ValueError("games.yaml: manhunt.capacity_min must be <= capacity_max")
        if self.capacity_mod_min > self.capacity_min:
            raise ValueError("games.yaml: manhunt.capacity_mod_min must be <= capacity_min")
        if self.capacity_max > self.capacity_mod_max:
            raise ValueError("games.yaml: manhunt.capacity_max must be <= capacity_mod_max")
        if self.unit_count < self.room_count:
            raise ValueError("games.yaml: manhunt.unit_count must be >= room_count")
        if self.hider_burst_quota > self.max_turns:
            raise ValueError("games.yaml: manhunt.hider_burst_quota must be <= max_turns")
        if self.max_shots_per_turn > self.bullets:
            raise ValueError("games.yaml: manhunt.max_shots_per_turn must be <= bullets")
        if self.loot_max_rate > 1 - self.rake:
            raise ValueError("games.yaml: manhunt.loot_max_rate must be <= 1 - rake")
        return self


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class PokerSection(PokerSectionContract):
    min_seats: int = Field(ge=2)
    max_seats: int = Field(ge=2)
    dealer_max_buyin: int = Field(gt=0)
    table_rake: float = Field(ge=0, lt=1)
    join_seconds: int = Field(gt=0)
    join_choices: tuple[int, ...] = Field(min_length=1)
    hand_choices: tuple[int, ...] = Field(min_length=1)
    default_hands: int = Field(ge=1)
    turn_seconds: int = Field(gt=0)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class KurofudaCardConfig(KurofudaCardContract):
    rank: int = Field(ge=1, le=10)
    name: str = Field(min_length=1)
    emoji: str = Field(min_length=1)
    count: int = Field(gt=0)
    short_effect: str = Field(min_length=1)


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class KurofudaSection(KurofudaSectionContract):
    rake: float = Field(ge=0, lt=1)
    min_players: int = Field(ge=2, le=4)
    max_players: int = Field(ge=2, le=4)
    default_players: int = Field(ge=2, le=4)
    player_choices: tuple[int, ...] = Field(min_length=1)
    join_seconds: int = Field(gt=0)
    join_choices: tuple[int, ...] = Field(min_length=1)
    turn_seconds: int = Field(gt=0)
    cards: tuple[KurofudaCardConfig, ...] = Field(min_length=10, max_length=10)

    @model_validator(mode="after")
    def _validate_deck(self) -> Self:
        if not (self.min_players <= self.default_players <= self.max_players):
            raise ValueError("games.yaml: kurofuda min/default/max_players must be ordered")
        if any(not (self.min_players <= n <= self.max_players) for n in self.player_choices):
            raise ValueError("games.yaml: kurofuda.player_choices must stay within min/max_players")
        ranks = tuple(sorted(c.rank for c in self.cards))
        if ranks != tuple(range(1, 11)):
            raise ValueError("games.yaml: kurofuda.cards must define unique ranks 1..10")
        if sum(c.count for c in self.cards) != 18:
            raise ValueError("games.yaml: kurofuda.cards total count must be 18")
        return self


@pydantic_dataclass(frozen=True, config=STRICT_CONFIG, kw_only=True)
class GamesCatalog(GamesCatalogContract):
    common: GamesCommonSection
    jackpot: JackpotSection
    slot: SlotSection
    roulette: RouletteSection
    blackjack: BlackjackSection
    chinchiro: ChinchiroSection
    pachinko: PachinkoSection
    rtplevel: RtplevelSection
    manhunt: ManhuntSection
    poker: PokerSection
    kurofuda: KurofudaSection


@lru_cache(maxsize=1)
def missions() -> MissionsCatalog:
    return load_yaml_model("missions.yaml", MissionsCatalog)


@lru_cache(maxsize=1)
def events() -> EventsCatalog:
    return load_yaml_model("events.yaml", EventsCatalog)


@lru_cache(maxsize=1)
def labor() -> LaborCatalog:
    return load_yaml_model("labor.yaml", LaborCatalog)


@lru_cache(maxsize=1)
def horse() -> HorseCatalog:
    return load_yaml_model("horse.yaml", HorseCatalog)


@lru_cache(maxsize=1)
def games() -> GamesCatalog:
    return load_yaml_model("games.yaml", GamesCatalog)
