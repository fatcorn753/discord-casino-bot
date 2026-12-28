"""アプリケーションサービス群のコンテナと配線ヘルパー（Composition Root 用）。"""

from dataclasses import dataclass
from typing import Any

from domain.ports.clock import IClock
from domain.ports.issues import DisabledIssueTracker, IIssueTracker
from domain.ports.repos import IRepositoryBundle
from domain.ports.session import ISessionGuard
from infra.clock import ConfigClock
from infra.github_issues import GitHubIssueTracker
from services.admin import AdminService
from services.casino import CasinoService
from services.company import CompanyService
from services.consult import ConsultService
from services.economy import EconomyService
from services.event import EventService
from services.financials import FinancialsService
from services.fund import FundService
from services.governor import GovernorService
from services.horse import HorseService
from services.karakuri import KarakuriService
from services.kyosai import KyosaiService
from services.labor import LaborService
from services.loan import LoanService
from services.market import MarketService
from services.p2p import P2PService
from services.poll import PollService
from services.promo import PromoService
from services.quiz import QuizService
from services.raffle import RaffleService
from services.ranking import RankingService
from services.shop import ShopService
from services.stream import StreamService
from services.teiai import TeiaiService


@dataclass(frozen=True)
class ServiceRegistry:
    """全アプリケーションサービスを束ねるレジストリ。"""

    clock: IClock
    sessions: ISessionGuard
    casino: CasinoService
    market: MarketService
    horse: HorseService
    economy: EconomyService
    labor: LaborService
    company: CompanyService
    fund: FundService
    loan: LoanService
    shop: ShopService
    teiai: TeiaiService
    kyosai: KyosaiService
    ranking: RankingService
    quiz: QuizService
    p2p: P2PService
    raffle: RaffleService
    poll: PollService
    consult: ConsultService
    stream: StreamService
    event: EventService
    admin: AdminService
    financials: FinancialsService
    karakuri: KarakuriService
    governor: GovernorService
    promo: PromoService


def _issue_tracker(config: dict[str, Any]) -> IIssueTracker:
    """config.json の consult 項目（github_repo・github_token）がそろっていれば GitHub へ、無ければ公開しない。"""
    cfg = config.get("consult") or {}
    repo, token = str(cfg.get("github_repo") or ""), str(cfg.get("github_token") or "")
    return GitHubIssueTracker(repo, token) if repo and token else DisabledIssueTracker()


def build_services(
    config: dict[str, Any], repos: IRepositoryBundle, sessions: ISessionGuard, clock: IClock | None = None
) -> ServiceRegistry:
    """clock を省略すると config の utc_offset_hours から作る。リポジトリと同じ時計を渡すと、時刻の出どころが1つになる。"""
    clock = clock if clock is not None else ConfigClock(config)
    karakuri = KarakuriService(repo=repos.karakuri, rtp=repos.rtp, clock=clock)
    return ServiceRegistry(
        clock=clock,
        sessions=sessions,
        casino=CasinoService(
            wallet=repos.wallet,
            escrow=repos.escrow,
            shop=repos.shop,
            rtp=repos.rtp,
            events=repos.events,
            notices=repos.notices,
            records=repos.records,
            sessions=sessions,
            clock=clock,
            pachinko=repos.pachinko,
        ),
        market=MarketService(
            market_data=repos.market,
            market_events_repo=repos.market_events,
            earnings_repo=repos.earnings,
            crypto=repos.crypto,
            margin=repos.margin,
            bonds_repo=repos.bonds,
            options_repo=repos.options,
            clock=clock,
            bank=repos.bank,
            event_book=repos.event_book,
        ),
        horse=HorseService(races=repos.races, clock=clock, horses=repos.horses, shop=repos.shop),
        economy=EconomyService(
            wallet=repos.wallet,
            notices=repos.notices,
            earnings=repos.earnings,
            records=repos.records,
            clock=clock,
            shop=repos.shop,
            crypto=repos.crypto,
            bonds=repos.bonds,
            assets=repos.assets,
            company=repos.company,
            karakuri=repos.karakuri,
        ),
        labor=LaborService(labor=repos.labor, clock=clock, relics=repos.relics),
        company=CompanyService(company=repos.company, clock=clock),
        fund=FundService(funds=repos.fund, clock=clock),
        loan=LoanService(loans=repos.loans, clock=clock),
        shop=ShopService(
            shop_repo=repos.shop,
            auction=repos.auction,
            horses=repos.horses,
            earnings=repos.earnings,
            debt=repos.debt,
            p2p=repos.p2p,
            wallet=repos.wallet,
            guild=repos.guild,
            clock=clock,
            bank=repos.bank,
            karakuri=repos.karakuri,
        ),
        teiai=TeiaiService(
            bank=repos.bank,
            debt=repos.debt,
            wallet=repos.wallet,
            notices=repos.notices,
            loans=repos.loans,
            clock=clock,
        ),
        kyosai=KyosaiService(kyosai=repos.kyosai, clock=clock),
        quiz=QuizService(quiz=repos.quiz, clock=clock),
        p2p=P2PService(p2p=repos.p2p, horses=repos.horses, shop=repos.shop, wallet=repos.wallet, clock=clock),
        raffle=RaffleService(raffle=repos.raffle, clock=clock),
        poll=PollService(polls=repos.polls, clock=clock),
        consult=ConsultService(
            consults=repos.consults,
            tracker=_issue_tracker(config),
            clock=clock,
            secret=str((config.get("consult") or {}).get("pseudonym_secret") or ""),
        ),
        stream=StreamService(streams=repos.streams, wallet=repos.wallet, clock=clock),
        event=EventService(events=repos.events, clock=clock),
        admin=AdminService(
            wallet=repos.wallet,
            rtp=repos.rtp,
            pachinko=repos.pachinko,
            shop=repos.shop,
            debt=repos.debt,
            bank=repos.bank,
            assets=repos.assets,
        ),
        ranking=RankingService(wallet=repos.wallet, assets=repos.assets, company=repos.company, shop=repos.shop),
        financials=FinancialsService(wallet=repos.wallet, clock=clock),
        karakuri=karakuri,
        governor=GovernorService(
            repo=repos.karakuri, rtp=repos.rtp, guilds=repos.guild, karakuri_svc=karakuri, clock=clock
        ),
        promo=PromoService(repo=repos.karakuri, guilds=repos.guild, karakuri_svc=karakuri, clock=clock),
    )
