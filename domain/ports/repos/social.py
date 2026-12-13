"""ショップ・競売・P2P・クイズ・抽選・地下作業・エスクローのリポジトリポート契約。"""

import random
from typing import TYPE_CHECKING, Literal, overload

from domain.errors import Outcome
from domain.ports.contracts import (
    AuctionListing,
    CompanyBankrupt,
    CompanyBondBuyResult,
    CompanyBondOfferView,
    CompanyBondView,
    CompanyFlash,
    CompanyIrDraft,
    CompanyListRow,
    CompanyShipResult,
    CompanyValuation,
    CompanyView,
    ConsultRow,
    LaborClick,
    LaborClickHourRow,
    LaborCollectDetail,
    LaborFindSummary,
    LaborState,
    LaborTop,
    ListingRow,
    P2PMine,
    PollRigResult,
    PollView,
    ProfileView,
    QuizAdminView,
    QuizAnswerResult,
    QuizImportItem,
    QuizSettleRow,
    QuizView,
    RaffleResult,
    RaffleView,
    ShopStockInfo,
    StakeHolding,
    StakeInvestResult,
    StreamSettleResult,
    StreamView,
    TeiaiMarketListing,
)
from domain.ports.repos.base import IGuildScopedRepo

if TYPE_CHECKING:
    from domain.types import MarketPurchase, PurchaseResult


class IRaffleRepo(IGuildScopedRepo):
    def raffle_open(
        self, host_id: int, fee: int, closes: float, channel_id: int, kind: str = "lottery"
    ) -> Outcome[str]:
        raise NotImplementedError

    def raffle_scheduled_exists(self, closes: float) -> bool:
        """この締切の自動開催を、すでに出したか（中止・終了したものも含む）。"""
        raise NotImplementedError

    def raffle_get(self) -> RaffleView | None:
        raise NotImplementedError

    def raffle_set_message(self, raffle_id: int, message_id: int, channel_id: int | None = None) -> None:
        raise NotImplementedError

    def raffle_join(self, user_id: int, now: float, rng: random.Random | None = None) -> Outcome[str]:
        raise NotImplementedError

    def raffle_close(self, rng: random.Random | None = None, cancel: bool = False) -> RaffleResult | None:
        raise NotImplementedError


class IPollRepo(IGuildScopedRepo):
    def poll_create(self, creator: int, title: str, closes: float, channel_id: int, now: float) -> Outcome[int]:
        raise NotImplementedError

    def poll_set_message(self, poll_id: int, channel_id: int, message_id: int) -> None:
        raise NotImplementedError

    def poll_get(self, poll_id: int) -> PollView | None:
        raise NotImplementedError

    def poll_vote(self, user_id: int, poll_id: int, yes: bool, now: float) -> Outcome[PollView]:
        raise NotImplementedError

    def poll_rig(self, user_id: int, poll_id: int, yes: int, no: int, now: float) -> Outcome[PollRigResult]:
        raise NotImplementedError

    def poll_close_due(self, now: float) -> list[PollView]:
        raise NotImplementedError


class IConsultRepo(IGuildScopedRepo):
    """相談（/相談）の受付記録。だれが出したかは、この表にだけ残す。"""

    def consult_create(
        self,
        user_id: int,
        kind: str,
        title: str,
        body: str,
        now: float,
        *,
        status: str,
        daily_max: int,
        window: float,
    ) -> Outcome[int]:
        """受け付ける。window 秒のうちに daily_max 件出していたら断る。"""
        raise NotImplementedError

    def consult_set_issue(self, ticket_id: int, number: int, url: str) -> None:
        raise NotImplementedError

    def consult_find(self, ticket_id: int) -> ConsultRow | None:
        """番号で引く（サーバーをまたいで探す。持ち主の照会用）。"""
        raise NotImplementedError

    def consult_recent(self, limit: int, status: str | None = None) -> list[ConsultRow]:
        """新しい順（サーバーをまたぐ。持ち主の一覧用）。status を渡すとその状態だけ。"""
        raise NotImplementedError

    def consult_open_issues(self) -> list[ConsultRow]:
        """このサーバーの、issue があって受付中のもの。"""
        raise NotImplementedError

    def consult_transition(self, ticket_id: int, before: str, after: str, now: float) -> bool:
        """状態が before のときだけ after へ変える（同時に押されても 1 回だけ通る）。変えたら True。"""
        raise NotImplementedError


class IStreamRepo(IGuildScopedRepo):
    """配信（/配信）のパネル・スパチャの合計・勝敗の賭け。"""

    def stream_start(self, streamer: int, title: str, url: str, channel_id: int, now: float) -> Outcome[int]:
        raise NotImplementedError

    def stream_set_message(self, stream_id: int, channel_id: int, message_id: int) -> None:
        raise NotImplementedError

    def stream_set_voice(self, stream_id: int, voice_channel_id: int, created: bool) -> None:
        raise NotImplementedError

    def stream_get(self, stream_id: int) -> StreamView | None:
        raise NotImplementedError

    def stream_add_tip(self, stream_id: int, amount: int) -> None:
        raise NotImplementedError

    def stream_round_open(self, streamer: int, stream_id: int, label: str, now: float) -> Outcome[StreamView]:
        raise NotImplementedError

    def stream_round_lock(self, streamer: int, stream_id: int) -> Outcome[StreamView]:
        raise NotImplementedError

    def stream_bet(self, user_id: int, stream_id: int, side: str, amount: int, now: float) -> Outcome[StreamView]:
        raise NotImplementedError

    def stream_round_settle(
        self, streamer: int, stream_id: int, winner: str | None, now: float
    ) -> Outcome[StreamSettleResult]:
        raise NotImplementedError

    def stream_end(self, streamer: int, stream_id: int, now: float) -> Outcome[StreamSettleResult | None]:
        raise NotImplementedError

    def stream_close_due(self, now: float) -> list[tuple[StreamView, StreamSettleResult | None]]:
        raise NotImplementedError


class IShopRepo(IGuildScopedRepo):
    SLOTS: tuple[str, ...]

    def shop_stock(self, user_id: int, item_id: str, now: float) -> ShopStockInfo | None:
        raise NotImplementedError

    def purchase(
        self,
        user_id: int,
        item_id: str,
        label: str,
        price: int,
        unique: bool,
        qty: int = 1,
        now: float | None = None,
    ) -> "PurchaseResult":
        raise NotImplementedError

    def inventory(self, user_id: int) -> dict[str, int]:
        raise NotImplementedError

    def get_profile(self, user_id: int, raw: bool = False) -> ProfileView:
        raise NotImplementedError

    def equip(self, user_id: int, slot: str, item_id: str | None) -> bool:
        raise NotImplementedError

    def arm(self, user_id: int, item_id: str) -> bool:
        raise NotImplementedError

    # 名前を変えられる限定称号（回収の記念称号。domain.shop.NAMED_TITLE）
    def title_name(self, user_id: int) -> str | None:
        raise NotImplementedError

    def title_renames(self, user_id: int) -> int:
        raise NotImplementedError

    def named_title_holders(self) -> set[int]:
        raise NotImplementedError

    def grant_named_title(self, user_id: int) -> bool:
        raise NotImplementedError

    def rename_title(self, user_id: int, name: str, price: int) -> Outcome[int]:
        raise NotImplementedError

    def reset_title_name(self, user_id: int) -> bool:
        raise NotImplementedError


class IAuctionRepo(IGuildScopedRepo):
    def auction_price(self, item_id: str, listed_at: float, now: float) -> int:
        raise NotImplementedError

    def auction_list(self, now: float) -> list[AuctionListing]:
        raise NotImplementedError

    def auction_buy(self, user_id: int, item_id: str, qty: int = 1, now: float | None = None) -> "PurchaseResult":
        raise NotImplementedError

    def market_list(self, now: float, rng: random.Random | None = None) -> list[TeiaiMarketListing]:
        raise NotImplementedError

    def market_buy(
        self,
        user_id: int,
        listing_id: int,
        qty: int = 1,
        now: float | None = None,
        rng: random.Random | None = None,
    ) -> "MarketPurchase":
        raise NotImplementedError


class IEscrowRepo(IGuildScopedRepo):
    def place_bet(self, user_id: int, amount: int, game: str) -> int | None:
        raise NotImplementedError

    def add_to_escrow(self, escrow_id: int, extra: int, credit: bool = False) -> bool:
        raise NotImplementedError

    def escrow_amount(self, escrow_id: int) -> int:
        raise NotImplementedError

    def settle(self, escrow_id: int, payout: int, game: str) -> int | None:
        raise NotImplementedError

    def settle_with_penalty(self, escrow_id: int, payout: int, game: str, penalty: int) -> tuple[int, int, int] | None:
        raise NotImplementedError

    def refund(self, escrow_id: int) -> bool:
        raise NotImplementedError

    def jackpot_pool(self) -> int:
        raise NotImplementedError

    def jackpot_claim(self, user_id: int) -> int:
        raise NotImplementedError

    def refund_all_escrows(self) -> int:
        raise NotImplementedError


class IQuizAdminRepo(IGuildScopedRepo):
    """クイズ問題の登録・一覧・削除（管理用）。"""

    def quiz_add(
        self,
        question: str,
        choices: list[str],
        explanation: str,
        reward: int,
        expires: float | None,
        now: float,
        creator_name: str = "",
        msg_right: str = "",
        msg_wrong: str = "",
    ) -> int:
        raise NotImplementedError

    def quiz_add_many(self, items: list[QuizImportItem], now: float, creator_name: str = "") -> list[int]:
        raise NotImplementedError

    def quiz_existing_questions(self) -> set[str]:
        raise NotImplementedError

    def quiz_get(self, quiz_id: int) -> QuizView | None:
        raise NotImplementedError

    def quiz_list(self) -> list[QuizAdminView]:
        raise NotImplementedError

    def quiz_delete(self, quiz_id: int) -> bool:
        raise NotImplementedError


class IQuizPlayRepo(IGuildScopedRepo):
    """クイズの出題・回答・投稿・締め切り（プレイ用）。"""

    def quiz_next(self, user_id: int, now: float) -> tuple[QuizView | None, int]:
        raise NotImplementedError

    def quiz_answer(self, user_id: int, quiz_id: int, chosen: str, now: float) -> Outcome[QuizAnswerResult]:
        raise NotImplementedError

    def quiz_post(
        self,
        author_id: int,
        question: str,
        choices: list[str],
        explanation: str,
        reward: int,
        minutes: int,
        channel_id: int,
        now: float,
        creator_name: str = "",
        msg_right: str = "",
        msg_wrong: str = "",
    ) -> Outcome[int]:
        raise NotImplementedError

    def quiz_own_open(self, user_id: int, now: float) -> list[QuizView]:
        raise NotImplementedError

    def quiz_set_message(self, quiz_id: int, message_id: int) -> None:
        raise NotImplementedError

    def quiz_settle(self, now: float) -> list[QuizSettleRow]:
        raise NotImplementedError

    def quiz_withdraw(self, user_id: int, quiz_id: int, now: float) -> QuizSettleRow | None:
        raise NotImplementedError


class IQuizRepo(IQuizAdminRepo, IQuizPlayRepo):
    """クイズの全契約。利用側は必要な部分契約だけに依存する。"""


class ILaborRepo(IGuildScopedRepo):
    def labor_donated_total(self) -> int:
        raise NotImplementedError

    def labor_finds(self, user_id: int, limit: int = 6) -> list[LaborFindSummary]:
        raise NotImplementedError

    def labor_state(self, user_id: int, now: float, day: str = "") -> LaborState:
        raise NotImplementedError

    def labor_top(self, limit: int = 10, day: str | None = None, user_id: int | None = None) -> LaborTop:
        raise NotImplementedError

    def labor_click(self, user_id: int, now: float, day: str = "", rng: random.Random | None = None) -> LaborClick:
        raise NotImplementedError

    def labor_click_hours(self, user_id: int, since: float) -> list[LaborClickHourRow]:
        raise NotImplementedError

    @overload
    def labor_collect(self, user_id: int, now: float, day: str = "", detail: Literal[False] = False) -> int: ...
    @overload
    def labor_collect(self, user_id: int, now: float, day: str, detail: Literal[True]) -> LaborCollectDetail: ...
    def labor_collect(self, user_id: int, now: float, day: str = "", detail: bool = False) -> int | LaborCollectDetail:
        raise NotImplementedError

    def labor_drink(self, user_id: int, now: float, day: str = "") -> Outcome[str]:
        raise NotImplementedError

    def labor_upgrade(self, user_id: int, tool: str, now: float, day: str = "") -> Outcome[str]:
        raise NotImplementedError

    def labor_hire(self, user_id: int, kind: str, now: float, day: str = "") -> Outcome[str]:
        raise NotImplementedError

    def labor_dismiss(self, user_id: int, kind: str, now: float, day: str = "") -> Outcome[str]:
        raise NotImplementedError

    def labor_dorm(self, user_id: int, now: float, day: str = "") -> Outcome[str]:
        raise NotImplementedError

    def labor_set_renew(self, user_id: int, on: bool, now: float, day: str = "") -> Outcome[str]:
        raise NotImplementedError


class IP2PRepo(IGuildScopedRepo):
    def p2p_list(
        self,
        user_id: int,
        kind: str,
        ref: str,
        qty: int,
        mode: str,
        price: int,
        hours: int | None = None,
        now: float | None = None,
    ) -> Outcome[int]:
        raise NotImplementedError

    def p2p_label(self, row: ListingRow) -> str:
        raise NotImplementedError

    def p2p_get(self, listing_id: int) -> ListingRow | None:
        raise NotImplementedError

    def p2p_set_post(self, listing_id: int, channel_id: int, message_id: int) -> None:
        raise NotImplementedError

    def p2p_buy(self, buyer_id: int, listing_id: int, now: float) -> Outcome[int]:
        raise NotImplementedError

    def p2p_bid(self, bidder_id: int, listing_id: int, amount: int, now: float) -> Outcome[float]:
        raise NotImplementedError

    def p2p_cancel(self, user_id: int, listing_id: int, now: float) -> Outcome[str]:
        raise NotImplementedError

    def p2p_pull_back(self, user_id: int, now: float | None = None) -> dict[str, int]:
        raise NotImplementedError

    def p2p_unsynced_posts(self) -> list[ListingRow]:
        raise NotImplementedError

    def p2p_mark_post_done(self, listing_id: int) -> None:
        raise NotImplementedError

    def p2p_settle(self, now: float) -> list[tuple[ListingRow, str]]:
        raise NotImplementedError

    def p2p_teiai_daily(self, now: float, rng: random.Random) -> list[int]:
        raise NotImplementedError

    def p2p_active(
        self,
        kind: str | None = None,
        now: float | None = None,
        limit: int = 25,
        mode: str | None = None,
        order: str = "end",
    ) -> list[ListingRow]:
        raise NotImplementedError

    def p2p_count(self, now: float) -> int:
        raise NotImplementedError

    def p2p_mine(self, user_id: int, now: float | None = None) -> P2PMine:
        raise NotImplementedError


class ICompanyRepo(IGuildScopedRepo):
    def company_get(self, user_id: int, now: float) -> CompanyView | None:
        raise NotImplementedError

    def company_found(self, user_id: int, name: str, kind: str, now: float) -> Outcome[CompanyView]:
        raise NotImplementedError

    def company_invest(self, user_id: int, amount: int, now: float) -> Outcome[int]:
        raise NotImplementedError

    def company_withdraw(self, user_id: int, amount: int | None = None, now: float | None = None) -> Outcome[int]:
        raise NotImplementedError

    def company_ship(self, user_id: int, now: float) -> Outcome[CompanyShipResult]:
        raise NotImplementedError

    def company_upgrade(self, user_id: int, now: float) -> Outcome[int]:
        raise NotImplementedError

    def company_change_kind(self, user_id: int, kind: str, now: float) -> Outcome[str]:
        raise NotImplementedError

    def company_set_paused(self, user_id: int, paused: bool, now: float) -> Outcome[bool]:
        raise NotImplementedError

    def stake_invest(self, investor_id: int, owner_id: int, amount: int, now: float) -> Outcome[StakeInvestResult]:
        raise NotImplementedError

    def stake_holdings(self, investor_id: int, now: float) -> list[StakeHolding]:
        raise NotImplementedError

    def company_valuation(self, user_id: int) -> CompanyValuation:
        raise NotImplementedError

    def company_set_dividend(self, user_id: int, rate: float, now: float) -> Outcome[float]:
        raise NotImplementedError

    def company_bond_offer(
        self, owner_id: int, target: int, term_days: int, base_rate: float, bonus_rate: float, now: float
    ) -> Outcome[CompanyBondOfferView]:
        raise NotImplementedError

    def company_bond_close_offer(self, owner_id: int, now: float) -> Outcome[int]:
        raise NotImplementedError

    def company_bond_buy(self, lender_id: int, owner_id: int, amount: int, now: float) -> Outcome[CompanyBondBuyResult]:
        raise NotImplementedError

    def company_bond_offers_open(self, now: float) -> list[CompanyBondOfferView]:
        raise NotImplementedError

    def company_list(self, now: float) -> list[CompanyListRow]:
        raise NotImplementedError

    def company_bond_holdings(self, lender_id: int, now: float) -> list[CompanyBondView]:
        raise NotImplementedError

    def company_bonds_issued(self, owner_id: int, now: float) -> list[CompanyBondView]:
        raise NotImplementedError

    def company_settle_all(self, now: float) -> list[CompanyBankrupt]:
        raise NotImplementedError

    def company_ir_prepare(self, user_id: int, body: str, now: float) -> Outcome[CompanyIrDraft]:
        """お知らせ（IR）を出せるか確かめ、下書きを返す（会社資金は動かさない）。"""
        raise NotImplementedError

    def company_ir_commit(self, user_id: int, now: float) -> Outcome[int]:
        """お知らせの広報費を会社資金から引き、今日出した印を付ける。(成功か, Failure か残りの会社資金)。"""
        raise NotImplementedError

    def company_set_flash(self, user_id: int, on: bool, now: float) -> Outcome[bool]:
        raise NotImplementedError

    def company_flash_take(self, now: float) -> list[CompanyFlash]:
        """速報オンの会社の、まだ投稿していない決算を返し、投稿済みの印を付ける（二重投稿しない）。"""
        raise NotImplementedError

    def company_collect_living_costs(
        self,
        day: str,
        amounts: dict[int, int],
        *,
        cash_floor: int = 0,
        now: float | None = None,
    ) -> dict[int, int]:
        """生活費を現金（安全床を残す）→ 帝愛信託の順で回収し、実際に回収した額を帝愛物産のプールへ入れる。"""
        raise NotImplementedError
