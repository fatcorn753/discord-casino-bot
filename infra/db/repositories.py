"""リポジトリ束と Composition Root（SQLite DB の初期化と依存関係の組み立て）。

28-Mixin の継承束を廃止し、単一責務（SRP）のリポジトリ群を
Bridge パターン / Constructor DI / OCP 戦略ステップで組み立てる。
"""

from dataclasses import dataclass

from domain import cdx as cdx_mod
from domain import market as market_mod
from domain import teiai as teiai_mod
from domain.ports.bridges import (
    compose_asset_collectors,
    compose_asset_seizure_steps,
    compose_bankrupt_prep_hooks,
    compose_grace_enter_hooks,
    compose_liquidation_steps,
    compose_seizure_value_steps,
    compose_valuation_sources,
)
from domain.ports.clock import IClock
from domain.ports.contracts import CdxDebtorSnapshot
from domain.ports.repos import IRepositoryBundle
from domain.types import asset_groups
from infra.clock import ConfigClock
from infra.db import schema
from infra.db.account import AccountCore
from infra.db.assets import (
    AssetRepo,
    cash_and_debt_collector,
    horse_asset_collector,
    inventory_asset_collector,
    labor_asset_collector,
    loan_asset_collector,
    p2p_asset_collector,
    valuation_source_collector,
)
from infra.db.auction import AuctionRepo
from infra.db.bank import BankRepo
from infra.db.base import EcoDb
from infra.db.bonds import BondRepo
from infra.db.company import (
    CompanyRepo,
    company_bond_asset_collector,
    company_bond_seizure_value_step,
    company_liquidation_step,
    company_seizure_step,
)
from infra.db.consult import ConsultRepo
from infra.db.crypto import CryptoRepo
from infra.db.debt import (
    DebtRepo,
    bond_liquidation_step,
    bond_seizure_step,
    crypto_liquidation_step,
    crypto_seizure_step,
    deposit_liquidation_step,
    deposit_seizure_step,
    kyosai_liquidation_step,
    kyosai_offer_seizure_step,
    margin_liquidation_step,
    margin_seizure_step,
    option_liquidation_step,
    option_seizure_step,
    shop_and_horse_seizure_value_step,
)
from infra.db.earnings import EarningsRepo
from infra.db.escrow import EscrowRepo
from infra.db.event_book import EventBookRepo
from infra.db.events import EventRepo
from infra.db.fund import FundRepo, fund_asset_collector
from infra.db.guild import GuildRepo
from infra.db.horse import HorseRepo
from infra.db.inventory import InventoryCore
from infra.db.karakuri import KarakuriRepo
from infra.db.kyosai import KyosaiRepo
from infra.db.labor import LaborRepo
from infra.db.lazy_bridges import (
    LazyDebtLifecycleHook,
    LazyMarginCollateralGuard,
    LazyOverdueLoanCollector,
    LazyStatusReader,
    lazy_adjusted_wealth_reader,
    lazy_asset_seizure_step,
    lazy_bankrupt_executor,
    lazy_bankrupt_prep_hook,
    lazy_excess_loss_sink,
    lazy_grace_enter_hook,
    lazy_liquidation_step,
    lazy_margin_ratio_reader,
    lazy_net_assets_reader,
    lazy_seizure_value_step,
    lazy_tax_shortfall_hook,
    lazy_wealthy_reader,
    lazy_working_capital_reader,
)
from infra.db.loans import LoanRepo
from infra.db.margin import MarginRepo
from infra.db.market import MarketDataRepo
from infra.db.market_events import MarketEventRepo
from infra.db.notices import NoticeRepo
from infra.db.options import OptionRepo
from infra.db.p2p import P2PRepo
from infra.db.pachinko import PachinkoRepo
from infra.db.poll import PollRepo
from infra.db.profile import ProfileCore
from infra.db.quiz import QuizRepo
from infra.db.race import RaceRepo
from infra.db.raffle import RaffleRepo
from infra.db.records import RecordRepo
from infra.db.relics import RelicRepo
from infra.db.rtp import RtpRepo
from infra.db.shop import ShopRepo
from infra.db.stream import StreamRepo
from infra.db.wallet import WalletRepo


@dataclass(frozen=True)
class RepositoryBundle(IRepositoryBundle):
    """1 つの SQLite DB に対する単一責務リポジトリ群の束。"""

    notices: NoticeRepo
    rtp: RtpRepo
    events: EventRepo
    pachinko: PachinkoRepo
    relics: RelicRepo
    market: MarketDataRepo
    market_events: MarketEventRepo
    event_book: EventBookRepo
    records: RecordRepo
    raffle: RaffleRepo
    polls: PollRepo
    consults: ConsultRepo
    streams: StreamRepo
    guild: GuildRepo
    bank: BankRepo
    debt: DebtRepo
    loans: LoanRepo
    shop: ShopRepo
    auction: AuctionRepo
    escrow: EscrowRepo
    quiz: QuizRepo
    horses: HorseRepo
    races: RaceRepo
    labor: LaborRepo
    company: CompanyRepo
    fund: FundRepo
    earnings: EarningsRepo
    crypto: CryptoRepo
    margin: MarginRepo
    bonds: BondRepo
    options: OptionRepo
    p2p: P2PRepo
    kyosai: KyosaiRepo
    wallet: WalletRepo
    assets: AssetRepo
    karakuri: KarakuriRepo
    db: EcoDb
    account: AccountCore
    inventory: InventoryCore
    profile: ProfileCore

    def for_guild(self, guild_id: int) -> "RepositoryBundle":
        """指定サーバー（guild_id）にスコープされた各リポジトリのビュー束を返す（接続は共有）。"""
        return RepositoryBundle(
            db=self.db,
            account=self.account,
            inventory=self.inventory,
            profile=self.profile,
            notices=self.notices.for_guild(guild_id),
            rtp=self.rtp.for_guild(guild_id),
            events=self.events.for_guild(guild_id),
            pachinko=self.pachinko.for_guild(guild_id),
            relics=self.relics.for_guild(guild_id),
            market=self.market.for_guild(guild_id),
            market_events=self.market_events.for_guild(guild_id),
            event_book=self.event_book.for_guild(guild_id),
            records=self.records.for_guild(guild_id),
            raffle=self.raffle.for_guild(guild_id),
            polls=self.polls.for_guild(guild_id),
            consults=self.consults.for_guild(guild_id),
            streams=self.streams.for_guild(guild_id),
            guild=self.guild.for_guild(guild_id),
            bank=self.bank.for_guild(guild_id),
            debt=self.debt.for_guild(guild_id),
            loans=self.loans.for_guild(guild_id),
            shop=self.shop.for_guild(guild_id),
            auction=self.auction.for_guild(guild_id),
            escrow=self.escrow.for_guild(guild_id),
            quiz=self.quiz.for_guild(guild_id),
            horses=self.horses.for_guild(guild_id),
            races=self.races.for_guild(guild_id),
            labor=self.labor.for_guild(guild_id),
            company=self.company.for_guild(guild_id),
            fund=self.fund.for_guild(guild_id),
            earnings=self.earnings.for_guild(guild_id),
            crypto=self.crypto.for_guild(guild_id),
            margin=self.margin.for_guild(guild_id),
            bonds=self.bonds.for_guild(guild_id),
            options=self.options.for_guild(guild_id),
            p2p=self.p2p.for_guild(guild_id),
            kyosai=self.kyosai.for_guild(guild_id),
            wallet=self.wallet.for_guild(guild_id),
            assets=self.assets.for_guild(guild_id),
            karakuri=self.karakuri.for_guild(guild_id),
        )

    def close(self) -> None:
        self.db.close()


def open_repositories(
    db_path: str, legacy_guild_id: int | None = None, strict: bool = False, clock: IClock | None = None
) -> RepositoryBundle:
    """DB を開き、マイグレーションとテーブル作成のうえ全リポジトリを組み立てて返す。

    clock は日付の切り替わりに使う時差（utc_offset_hours）の出どころ。省略時は設定の既定値（ConfigClock({})）。
    """
    clock = clock if clock is not None else ConfigClock({})
    db = EcoDb(db_path, clock)
    try:
        with db.lock:
            schema.initialize_db(db.conn, db.db_path, legacy_guild_id)
    except Exception:
        db.close()
        raise

    account = AccountCore(db, debt_hook=LazyDebtLifecycleHook(lambda: debt))
    inventory = InventoryCore(db)
    profile = ProfileCore(db)
    notices = NoticeRepo(db, strict=strict)
    rtp = RtpRepo(db, strict=strict)
    events = EventRepo(db, strict=strict)
    pachinko = PachinkoRepo(db, strict=strict)
    relics = RelicRepo(db, account, strict=strict, inventory=inventory)
    market = MarketDataRepo(
        db,
        corporate_action_hooks=(
            lambda sym, kind, ratio, price: crypto.apply_corporate_action(sym, kind, ratio, price),
            lambda sym, kind, ratio, price: margin.apply_corporate_action(sym, kind, ratio, price),
            lambda sym, kind, ratio, price: options.apply_corporate_action(sym, kind, ratio, price),
        ),
        strict=strict,
    )
    market_events = MarketEventRepo(db, strict=strict)
    records = RecordRepo(db, account, strict=strict, inventory=inventory, profile=profile)
    raffle = RaffleRepo(db, account, strict=strict)
    guild = GuildRepo(
        db, wealthy_reader=lazy_wealthy_reader(lambda: wallet.wealthy_ids_for), strict=strict, profile=profile
    )

    def _read_debtor_risks(guild_id: int, now: float) -> list[CdxDebtorSnapshot]:
        prices = market.latest_prices()
        parts_by_user = assets.for_guild(guild_id).asset_parts(now)
        out: list[CdxDebtorSnapshot] = []
        for uid, parts in parts_by_user.items():
            d_amt = -parts.get("debt", 0)
            if d_amt <= 0:
                continue
            exposures: dict[str, float] = {}
            for sym, units, _cost in crypto.holdings_for(guild_id, uid):
                if sym in prices:
                    exposures[sym] = exposures.get(sym, 0.0) + units * prices[sym] / market_mod.UNIT
            for side, sym, units, _entry, _m in margin.margin_positions_for(guild_id, uid):
                if sym in prices:
                    sign = 1.0 if side == "long" else -1.0
                    exposures[sym] = exposures.get(sym, 0.0) + sign * units * prices[sym] / market_mod.UNIT
            out.append(
                {
                    "user_id": uid,
                    "liquid_net": float(asset_groups(parts)["liquid_net"]),
                    "debt": float(d_amt),
                    "loss_given_default": float(max(0, d_amt - teiai_mod.BANKRUPT_FLOOR)),
                    "sigma_per_day": cdx_mod.portfolio_daily_sigma(exposures),
                }
            )
        return out

    # P2P・共済のペア上限は運転資本（liquid_net）、帝愛の種銭担保余力・破産猶予ボーナスは固定資産掛目込みの調整済み純資産（#417）から算定する。assets は後で組み立てるので遅延解決
    working_capital_reader = lazy_working_capital_reader(lambda: assets.working_capital_for)
    adjusted_wealth_reader = lazy_adjusted_wealth_reader(lambda: assets.adjusted_wealth_for)
    bank = BankRepo(
        db,
        account,
        notices,
        excess_sink=lazy_excess_loss_sink(lambda: kyosai.charge_excess_for),
        status_reader=LazyStatusReader(lambda: debt),
        margin_ratio_reader=lazy_margin_ratio_reader(lambda: margin.margin_ratio_for),
        grace_enter_hook=compose_grace_enter_hooks(
            (lazy_grace_enter_hook(lambda: p2p.on_grace_enter), lazy_grace_enter_hook(lambda: kyosai.on_grace_enter))
        ),
        bankrupt_executor=lazy_bankrupt_executor(lambda: debt.bankrupt_for),
        tax_shortfall_hook=lazy_tax_shortfall_hook(
            lambda: lambda g, u, amt, reason: debt.owe_for(g, u, amt, reason, bank_claim=amt)
        ),
        debtor_risk_reader=_read_debtor_risks,
        adjusted_wealth_reader=adjusted_wealth_reader,
        strict=strict,
    )
    debt = DebtRepo(
        db,
        account,
        notices,
        bank,
        loans=LazyOverdueLoanCollector(lambda: loans),
        debt_recovery=bank.bank_income_for,
        seizure_step=lazy_asset_seizure_step(lambda: seizure_step),
        liquidation_step=lazy_liquidation_step(lambda: liquidation_step),
        seizure_value_step=lazy_seizure_value_step(lambda: seizure_value_step),
        bankrupt_prep_hook=lazy_bankrupt_prep_hook(lambda: bankrupt_prep_hook),
        adjusted_wealth_reader=adjusted_wealth_reader,
        strict=strict,
    )
    polls = PollRepo(db, account, bank, strict=strict)
    consults = ConsultRepo(db, strict=strict)
    karakuri = KarakuriRepo(db, strict=strict)
    streams = StreamRepo(db, account, bank, strict=strict)

    # 純資産は assets（B/S）が後で組み立てられるので遅延解決
    loans = LoanRepo(
        db,
        account,
        debt,
        bank.grace_until_for,
        net_assets_reader=lazy_net_assets_reader(lambda: assets.net_assets_for),
        strict=strict,
    )
    shop = ShopRepo(db, account, debt, strict=strict, inventory=inventory, profile=profile)
    auction = AuctionRepo(db, account, debt, bank, strict=strict, inventory=inventory)
    escrow = EscrowRepo(db, account, bank, debt, strict=strict, profile=profile)
    quiz = QuizRepo(db, account, debt, strict=strict)
    horses = HorseRepo(db, account, debt, bank, strict=strict, inventory=inventory)
    races = RaceRepo(db, account, horses, relics, bank, strict=strict)
    labor = LaborRepo(db, account, relics, bank, strict=strict, inventory=inventory, tax=bank.charge_gains_tax_for)
    fund = FundRepo(db, account, debt, bank, tz_hours=clock.offset_hours(), strict=strict)
    company = CompanyRepo(
        db,
        account,
        debt,
        bank,
        notices,
        clock.offset_hours(),
        deposit_taker=bank.deposit_take_for,
        fund_init=fund.init_fund_in_tx,
        fund_has_external=fund.has_external_investors_in_tx,
        fund_close=fund.close_fund_in_tx,
        fund_dissolve=fund.dissolve_on_bankrupt_in_tx,
        strict=strict,
    )
    earnings = EarningsRepo(db, account, bank, strict=strict)
    event_book = EventBookRepo(db, strict=strict)

    crypto = CryptoRepo(
        db,
        account,
        market,
        tax=bank.charge_gains_tax_for,
        collateral_guard=LazyMarginCollateralGuard(lambda: margin),
        market_events=market_events,
        event_book=event_book,
        strict=strict,
    )
    margin = MarginRepo(
        db,
        account,
        market,
        bank,
        bank.charge_gains_tax_for,
        notices,
        crypto,
        debt,
        market_events=market_events,
        earnings=earnings,
        event_book=event_book,
        strict=strict,
    )

    bonds = BondRepo(
        db,
        account,
        bank,
        debt_repay=debt.repay_all_of_for,
        collateral_guard=margin,
        strict=strict,
        tax=bank.charge_gains_tax_for,
    )
    options = OptionRepo(
        db,
        account,
        market,
        market_events,
        earnings,
        bank,
        debt,
        strict=strict,
        tax=bank.charge_gains_tax_for,
        event_book=event_book,
    )
    p2p = P2PRepo(
        db,
        account,
        horses,
        debt,
        bank,
        bank.grace_until_for,
        notices,
        strict=strict,
        inventory=inventory,
        profile=profile,
        working_capital_reader=working_capital_reader,
    )
    kyosai = KyosaiRepo(
        db,
        account,
        bank,
        notices,
        strict=strict,
        status_reader=debt,
        working_capital_reader=working_capital_reader,
        tax=bank.charge_gains_tax_for,
    )

    seizure_step = compose_asset_seizure_steps(
        (
            kyosai_offer_seizure_step(kyosai),
            deposit_seizure_step(account, bank, notices),
            company_seizure_step(account, company, notices),
            margin_seizure_step(account, market.latest_prices, margin, notices),
            crypto_seizure_step(account, market.latest_prices, crypto, notices),
            option_seizure_step(account, options, notices),
            bond_seizure_step(account, bonds, notices),
        )
    )
    liquidation_step = compose_liquidation_steps(
        (
            margin_liquidation_step(market.latest_prices, margin),
            crypto_liquidation_step(market.latest_prices, crypto),
            bond_liquidation_step(account, bonds),
            option_liquidation_step(options),
            deposit_liquidation_step(account, bank),
            company_liquidation_step(account, company),
            kyosai_liquidation_step(kyosai),
        )
    )
    seizure_value_step = compose_seizure_value_steps(
        (
            shop_and_horse_seizure_value_step(shop.seize_belongings_for, auction, horses),
            company_bond_seizure_value_step(company),
        )
    )
    bankrupt_prep_hook = compose_bankrupt_prep_hooks((p2p.prepare, kyosai.prepare))

    # 純資産は B/S に一本化する。富豪の判定（wallet）は、現金と借金を除いた B/S の各項目を評価額として使う。
    balance_sheet_collectors = (
        valuation_source_collector("deposit", compose_valuation_sources((bank.collect_values,))),
        valuation_source_collector("crypto", compose_valuation_sources((crypto.collect_values, margin.collect_values))),
        valuation_source_collector("margin_owed", margin.collect_shortfalls),
        valuation_source_collector("bonds", bonds.collect_values),
        valuation_source_collector("options", options.collect_values),
        valuation_source_collector("company", company.collect_values),
        company_bond_asset_collector(company),
        fund_asset_collector(fund),
        inventory_asset_collector(db),
        labor_asset_collector(db),
        horse_asset_collector(db, horses.horse_worth),
        p2p_asset_collector(db, horses.horse_worth),
        valuation_source_collector("escrow", kyosai.collect_bid_escrow),
        loan_asset_collector(db, loans),
    )
    asset_collector = compose_asset_collectors((cash_and_debt_collector(db), *balance_sheet_collectors))
    non_cash_collector = compose_asset_collectors(balance_sheet_collectors)

    def valuation_source(guild_id: int, totals: dict[int, int]) -> None:
        def add(uid: int, _key: str, value: int) -> None:
            totals[uid] = totals.get(uid, 0) + value

        non_cash_collector(guild_id, add, clock.now_ts())

    wallet = WalletRepo(
        db,
        account,
        bank,
        debt,
        debt,
        relics,
        valuation_source,
        strict=strict,
        inventory=inventory,
        profile=profile,
    )

    assets = AssetRepo(db, asset_collector, horse_worth_fn=horses.horse_worth, strict=strict)

    with db.tx():
        auction.purge_unlistable_auctions()

    return RepositoryBundle(
        db=db,
        account=account,
        inventory=inventory,
        profile=profile,
        notices=notices,
        rtp=rtp,
        events=events,
        pachinko=pachinko,
        relics=relics,
        market=market,
        market_events=market_events,
        event_book=event_book,
        records=records,
        raffle=raffle,
        polls=polls,
        consults=consults,
        streams=streams,
        guild=guild,
        bank=bank,
        debt=debt,
        loans=loans,
        shop=shop,
        auction=auction,
        escrow=escrow,
        quiz=quiz,
        horses=horses,
        races=races,
        labor=labor,
        company=company,
        fund=fund,
        earnings=earnings,
        crypto=crypto,
        margin=margin,
        bonds=bonds,
        options=options,
        p2p=p2p,
        kyosai=kyosai,
        wallet=wallet,
        assets=assets,
        karakuri=karakuri,
    )
