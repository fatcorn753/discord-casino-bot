"""帝愛ファイナンス・銀行・個人間貸付のリポジトリポート契約。"""

import random

from domain.errors import Outcome
from domain.ports.bridges import (
    IBankCashFlow,
    IBankCdsBridge,
    IDebtLifecycleHook,
    IDebtOps,
    IHouseAccount,
    IOverdueLoanCollector,
    IStatusReader,
)
from domain.ports.contracts import (
    BankruptResult,
    BankStatus,
    CdsHoldings,
    CdsQuote,
    CdxBuyResult,
    CdxStatus,
    EscapeResult,
    HouseAccount,
    KyosaiAuctionEventRow,
    KyosaiAuctionRow,
    KyosaiBuyableOffer,
    KyosaiDaily,
    KyosaiDepthQuote,
    KyosaiMotionProposeRow,
    KyosaiMotionViewRow,
    KyosaiOfferAuctionResult,
    KyosaiOfferBidResult,
    KyosaiOfferBoardStatus,
    KyosaiOfferFill,
    KyosaiOfferPurchaseResult,
    KyosaiSellableOffer,
    KyosaiStandbyBidRow,
    KyosaiStatus,
    LoanBook,
    LoanCollectRow,
    LoanCredit,
    LoanRow,
    OfferFrame,
    OfferSide,
    OfferTarget,
    TrustAccountStatus,
    TrustWithdrawPreview,
)
from domain.ports.repos.base import IGuildScopedRepo


class ILoanRepo(IGuildScopedRepo, IOverdueLoanCollector):
    def loan_credit(self, user_id: int, now: float) -> LoanCredit:
        raise NotImplementedError

    def loan_request(
        self, borrower_id: int, principal: int, rate_tenths: int, term_days: int, channel_id: int, now: float
    ) -> Outcome[int]:
        raise NotImplementedError

    def loan_lend(self, loan_id: int, lender_id: int, now: float) -> Outcome[str]:
        raise NotImplementedError

    def loan_offer(
        self,
        lender_id: int,
        borrower_id: int,
        principal: int,
        rate_tenths: int,
        term_days: int,
        channel_id: int,
        now: float,
    ) -> Outcome[int]:
        raise NotImplementedError

    def loan_set_message(self, loan_id: int, message_id: int) -> None:
        raise NotImplementedError

    def loan_get(self, loan_id: int) -> LoanRow | None:
        raise NotImplementedError

    def loan_accept(self, loan_id: int, user_id: int, now: float) -> Outcome[str]:
        raise NotImplementedError

    def loan_decline(self, loan_id: int, user_id: int) -> Outcome[str]:
        raise NotImplementedError

    def loan_cancel(self, loan_id: int, user_id: int) -> Outcome[str]:
        raise NotImplementedError

    def loan_repay(self, loan_id: int, user_id: int, amount: int | None, now: float) -> Outcome[int]:
        raise NotImplementedError

    def loan_collect_due(self, now: float) -> list[LoanCollectRow]:
        raise NotImplementedError

    def loan_due_soon(self, now: float) -> list[LoanRow]:
        raise NotImplementedError

    def loan_expire_offers(self, now: float) -> list[LoanRow]:
        raise NotImplementedError

    def loan_list(self, user_id: int) -> LoanBook[LoanRow]:
        raise NotImplementedError


class IBankRepo(IGuildScopedRepo, IBankCashFlow, IHouseAccount, IBankCdsBridge):
    def charge_gains_tax_for(self, guild_id: int, user_id: int, profit: int, taxable: bool, what: str) -> int:
        raise NotImplementedError

    def settle_weekly_gains_tax(self, week: str, now: float) -> dict[str, int] | None:
        raise NotImplementedError

    def collect_values(self, guild_id: int, totals: dict[int, int]) -> None:
        raise NotImplementedError

    def deposit_of(self, user_id: int) -> int:
        raise NotImplementedError

    def bank_values(self) -> dict[int, int]:
        raise NotImplementedError

    def bank_status(self, now: float) -> BankStatus:
        raise NotImplementedError

    def house_account(self) -> HouseAccount:
        raise NotImplementedError

    def bank_deposit(self, user_id: int, amount: int, now: float) -> Outcome[int]:
        raise NotImplementedError

    def bank_withdraw(self, user_id: int, amount: int | None = None, now: float | None = None) -> Outcome[int]:
        raise NotImplementedError

    def trust_account_status(self, user_id: int, now: float) -> TrustAccountStatus:
        raise NotImplementedError

    def trust_withdraw_quote(self, user_id: int, amount: int | None, now: float) -> TrustWithdrawPreview:
        raise NotImplementedError

    def kyosai_reserve_snapshot_for(self, guild_id: int, now: float) -> tuple[float, float, float, float, float | None]:
        raise NotImplementedError

    def grace_until(self, user_id: int) -> float | None:
        raise NotImplementedError

    def clear_grace(self, user_id: int) -> bool:
        raise NotImplementedError

    def grace_list(self) -> list[tuple[int, int, float]]:
        raise NotImplementedError

    def grace_expire(self, now: float) -> list[tuple[int, BankruptResult]]:
        raise NotImplementedError

    def bank_trust_accrue(self, now: float) -> int:
        raise NotImplementedError

    def bank_rf_tick(self, now: float, rng: random.Random | None = None) -> float:
        raise NotImplementedError

    def global_risk_free_per_day(self) -> float:
        raise NotImplementedError

    def bank_loan_credit_tick(self, now: float, dt_days: float, rng: random.Random | None = None) -> float:
        raise NotImplementedError

    def cds_quote(self, target_id: int, now: float) -> CdsQuote:
        raise NotImplementedError

    def cds_buy(self, buyer_id: int, target_id: int, stake: int, now: float) -> Outcome[float]:
        raise NotImplementedError

    def cds_list(self, user_id: int) -> CdsHoldings:
        raise NotImplementedError

    def cds_total_claims(self) -> int:
        raise NotImplementedError

    def cdx_status(self, user_id: int, now: float) -> CdxStatus:
        raise NotImplementedError

    def cdx_buy(self, buyer_id: int, amount: int, now: float) -> Outcome[CdxBuyResult]:
        raise NotImplementedError

    def cdx_sell(self, buyer_id: int, now: float) -> Outcome[int]:
        raise NotImplementedError

    def cdx_settle_due(self, now: float) -> int:
        raise NotImplementedError


class IDebtRepo(
    IGuildScopedRepo,
    IDebtLifecycleHook,
    IStatusReader,
    IDebtOps,
):
    def bankrupt_for(
        self, guild_id: int, user_id: int, forced: bool = False, escape: bool = False
    ) -> Outcome[BankruptResult]:
        raise NotImplementedError

    def repay_all_of_for(self, guild_id: int, user_id: int, amount: int, label: str) -> int:
        raise NotImplementedError

    def status(self, user_id: int, now: float | None = None) -> str:
        raise NotImplementedError

    def loan_blacklisted(self, user_id: int, now: float | None = None) -> bool:
        raise NotImplementedError

    def clear_blacklist(self, user_id: int) -> bool:
        raise NotImplementedError

    def debt(self, user_id: int) -> int:
        raise NotImplementedError

    def borrow_seed(self, user_id: int) -> Outcome[int]:
        raise NotImplementedError

    def can_borrow_for_bet(self, user_id: int, need: int) -> Outcome[str]:
        raise NotImplementedError

    def repay_debt(self, user_id: int, amount: int | None = None) -> Outcome[int]:
        raise NotImplementedError

    def escape_recovery_status(self, user_id: int, now: float | None = None) -> tuple[float, float]:
        raise NotImplementedError

    def escape_left(self, user_id: int) -> int:
        raise NotImplementedError

    def clear_escape_cooldown(self, user_id: int) -> bool:
        raise NotImplementedError

    def escape_attempt(self, user_id: int, now: float, rng: random.Random | None = None) -> Outcome[EscapeResult]:
        raise NotImplementedError

    def bankrupt(self, user_id: int, forced: bool = False, escape: bool = False) -> Outcome[BankruptResult]:
        raise NotImplementedError

    def accrue_all_debt_interest(self, now: float) -> int:
        raise NotImplementedError


class IKyosaiRepo(IGuildScopedRepo):
    """帝愛共済（#34）: 口・配当・回収と帝愛の持ち口の競り・オファー枠・動議。"""

    def units_of_for(self, guild_id: int, user_id: int) -> int:
        raise NotImplementedError

    def locked_units_of_for(self, guild_id: int, user_id: int) -> int:
        """その人の進行中の売り入札（side='sell' かつ active）の譲渡ロック口数の合計（#239）。"""
        raise NotImplementedError

    def transferable_units_of_for(self, guild_id: int, user_id: int) -> int:
        """譲渡可能口数 = max(0, 保有口数 H − locked)。売却・売りオファーの実効・新規売り入札はすべてこの口数で行う（#239）。"""
        raise NotImplementedError

    def recover_units_for(self, guild_id: int, user_id: int, now: float) -> int:
        raise NotImplementedError

    def cancel_offer_frames_for(self, guild_id: int, user_id: int, now: float) -> int:
        raise NotImplementedError

    def kyosai_daily(self, now: float) -> KyosaiDaily | None:
        raise NotImplementedError

    def kyosai_auction_tick(self, now: float) -> list[KyosaiAuctionEventRow]:
        raise NotImplementedError

    def kyosai_bid(self, user_id: int, amount: int, now: float) -> Outcome[KyosaiAuctionRow]:
        raise NotImplementedError

    def kyosai_offer_frame_create(
        self,
        seller: int,
        now: float,
        *,
        parent_id: int | None = None,
        min_delta: int | None = None,
        max_delta: int | None = None,
        unit_price: int | None = None,
        target: OfferTarget | None = None,
        expiration: float | None = None,
        auction: bool | None = None,
        side: OfferSide | None = None,
    ) -> Outcome[OfferFrame]:
        raise NotImplementedError

    def kyosai_offer_frame_edit(
        self,
        seller: int,
        frame_id: int,
        now: float,
        *,
        min_delta: int | None = None,
        max_delta: int | None = None,
        unit_price: int | None = None,
        target: OfferTarget | None = None,
        expiration: float | None = None,
        auction: bool | None = None,
    ) -> Outcome[OfferFrame]:
        raise NotImplementedError

    def kyosai_offer_frame_delete(self, seller: int, frame_id: int, now: float) -> Outcome[int]:
        raise NotImplementedError

    def kyosai_offer_frames_of(self, seller: int, now: float) -> list[OfferFrame]:
        raise NotImplementedError

    def kyosai_offer_board_statuses(self, seller: int, now: float) -> dict[int, KyosaiOfferBoardStatus]:
        raise NotImplementedError

    def kyosai_buyable_offers(self, buyer: int, now: float) -> list[KyosaiBuyableOffer]:
        raise NotImplementedError

    def kyosai_offer_buy(self, buyer: int, frame_id: int, units: int, now: float) -> Outcome[KyosaiOfferPurchaseResult]:
        raise NotImplementedError

    def kyosai_sellable_offers(self, seller: int, now: float) -> list[KyosaiSellableOffer]:
        raise NotImplementedError

    def kyosai_depth_quotes(self, now: float) -> list[KyosaiDepthQuote]:
        raise NotImplementedError

    def kyosai_offer_sell(
        self, seller: int, frame_id: int, units: int, now: float
    ) -> Outcome[KyosaiOfferPurchaseResult]:
        raise NotImplementedError

    def kyosai_offer_cross(self, owner: int, frame_id: int, now: float) -> list[KyosaiOfferFill]:
        raise NotImplementedError

    def kyosai_post_cross_scan(self, now: float) -> list[KyosaiOfferFill]:
        """事後交差スキャン（#251）: 公開定価末端の売り枠と買い枠が P_b >= P_s なら幾何平均単価で自動約定した分を返す。"""
        raise NotImplementedError

    def kyosai_offer_bid(
        self, buyer: int, frame_id: int, unit_price: int, units: int, now: float
    ) -> Outcome[KyosaiOfferBidResult]:
        raise NotImplementedError

    def kyosai_offer_ask(
        self, seller: int, frame_id: int, ask_price: int, units: int, now: float
    ) -> Outcome[KyosaiOfferBidResult]:
        """買いオファーの逆競り枠へ、希望売却単価 × 希望口数で売り入札する（譲渡ロック。0 <= ask_price <= 枠の unit_price。#239）。"""
        raise NotImplementedError

    def kyosai_standby_bids_of(self, bidder: int, now: float) -> list[KyosaiStandbyBidRow]:
        """その人の待機中（返金済み補欠 standby）のオファー競り入札の一覧（#255）。"""
        raise NotImplementedError

    def cancel_standby_bid(self, bidder: int, bid_id: int, now: float) -> Outcome[int]:
        """その人自身の standby 入札を手動キャンセルする（#255）。成功時は取り消した入札の board_frame_id。"""
        raise NotImplementedError

    def kyosai_settle_offer_auctions(self, now: float) -> list[KyosaiOfferAuctionResult]:
        raise NotImplementedError

    def kyosai_expire_offer_frames(self, now: float) -> int:
        raise NotImplementedError

    def collect_bid_escrow(self, guild_id: int, totals: dict[int, int]) -> None:
        raise NotImplementedError

    def kyosai_propose(self, user_id: int, premium: float, now: float) -> Outcome[KyosaiMotionProposeRow]:
        raise NotImplementedError

    def kyosai_vote(self, user_id: int, yes: bool, now: float, motion_id: int | None = None) -> Outcome[int]:
        raise NotImplementedError

    def kyosai_close_motions(self, now: float) -> list[KyosaiMotionViewRow]:
        raise NotImplementedError

    def kyosai_set_motion_message(self, motion_id: int, channel_id: int, message_id: int) -> None:
        raise NotImplementedError

    def kyosai_motion(self, motion_id: int, now: float) -> KyosaiMotionViewRow | None:
        raise NotImplementedError

    def kyosai_status(self, user_id: int, now: float) -> KyosaiStatus:
        raise NotImplementedError
