"""帝愛共済（#34・#193）のアプリケーションサービス。"""

from domain import kyosai as kyosai_mod
from domain.errors import Outcome
from domain.ports.clock import IClock
from domain.ports.contracts import (
    KyosaiAuctionEventRow,
    KyosaiAuctionRow,
    KyosaiBuyableOffer,
    KyosaiDaily,
    KyosaiMotionProposeRow,
    KyosaiMotionViewRow,
    KyosaiOfferAuctionResult,
    KyosaiOfferBidResult,
    KyosaiOfferBoardStatus,
    KyosaiOfferPurchaseResult,
    KyosaiSellableOffer,
    KyosaiStandbyBidRow,
    KyosaiStatus,
    OfferFrame,
    OfferFrameSaved,
    OfferSide,
    OfferTarget,
)
from domain.ports.repos import IKyosaiRepo


class KyosaiService:
    """共済の口・配当・オファー枠・動議。"""

    def __init__(self, kyosai: IKyosaiRepo, clock: IClock) -> None:
        self._kyosai = kyosai
        self._clock = clock

    def _now(self) -> float:
        return self._clock.now_ts()

    def now_ts(self) -> float:
        return self._now()

    def status(self, guild_id: int, user_id: int) -> KyosaiStatus:
        return self._kyosai.for_guild(guild_id).kyosai_status(user_id, self._now())

    def offer_frames(self, guild_id: int, seller: int) -> list[OfferFrame]:
        return self._kyosai.for_guild(guild_id).kyosai_offer_frames_of(seller, self._now())

    def offer_board_statuses(self, guild_id: int, seller: int) -> dict[int, KyosaiOfferBoardStatus]:
        return self._kyosai.for_guild(guild_id).kyosai_offer_board_statuses(seller, self._now())

    def buyable_offers(self, guild_id: int, buyer: int) -> list[KyosaiBuyableOffer]:
        return self._kyosai.for_guild(guild_id).kyosai_buyable_offers(buyer, self._now())

    def sellable_offers(self, guild_id: int, seller: int) -> list[KyosaiSellableOffer]:
        """口を持つ人に見える買いオファー（売り手向けの半板）。"""
        return self._kyosai.for_guild(guild_id).kyosai_sellable_offers(seller, self._now())

    def depth_board(self, guild_id: int, viewer: int) -> kyosai_mod.DepthBoard:
        """全員公開・定価の枠を単価ごとに合算した上下 N 本の気配板（#252）。口が 0 の人も見られる。"""
        quotes = self._kyosai.for_guild(guild_id).kyosai_depth_quotes(self._now())
        return kyosai_mod.depth_board(quotes, viewer)

    def _saved_with_fills(self, guild_id: int, owner: int, frame: OfferFrame) -> OfferFrameSaved:
        """保存した枠が反対側の公開の定価枠と交差していれば自動で約定させ、約定後の枠と約定の一覧を返す（#234）。"""
        repo = self._kyosai.for_guild(guild_id)
        now = self._now()
        fills = repo.kyosai_offer_cross(owner, frame.id, now)
        if fills:
            stack = list(repo.kyosai_offer_frames_of(owner, now))
            while stack:
                f = stack.pop()
                if f.id == frame.id:
                    frame = f
                    break
                stack.extend(f.children)
        return OfferFrameSaved(frame, tuple(fills))

    def create_offer_frame(
        self,
        guild_id: int,
        seller: int,
        *,
        parent_id: int | None = None,
        min_delta: int | None = None,
        max_delta: int | None = None,
        unit_price: int | None = None,
        target: OfferTarget | None = None,
        expiration: float | None = None,
        auction: bool | None = None,
        side: OfferSide | None = None,
    ) -> Outcome[OfferFrameSaved]:
        """枠を作り、交差していればその場で自動約定させる（min_delta/max_delta は設定上限。#255）。"""
        ok, frame = self._kyosai.for_guild(guild_id).kyosai_offer_frame_create(
            seller,
            self._now(),
            parent_id=parent_id,
            min_delta=min_delta,
            max_delta=max_delta,
            unit_price=unit_price,
            target=target,
            expiration=expiration,
            auction=auction,
            side=side,
        )
        if not ok or not isinstance(frame, OfferFrame):
            assert not isinstance(frame, OfferFrame)
            return False, frame
        return True, self._saved_with_fills(guild_id, seller, frame)

    def edit_offer_frame(
        self,
        guild_id: int,
        seller: int,
        frame_id: int,
        *,
        min_delta: int | None = None,
        max_delta: int | None = None,
        unit_price: int | None = None,
        target: OfferTarget | None = None,
        expiration: float | None = None,
        auction: bool | None = None,
    ) -> Outcome[OfferFrameSaved]:
        """枠を直し、交差していればその場で自動約定させる（net_delta は維持。入力は設定上限）。"""
        ok, frame = self._kyosai.for_guild(guild_id).kyosai_offer_frame_edit(
            seller,
            frame_id,
            self._now(),
            min_delta=min_delta,
            max_delta=max_delta,
            unit_price=unit_price,
            target=target,
            expiration=expiration,
            auction=auction,
        )
        if not ok or not isinstance(frame, OfferFrame):
            assert not isinstance(frame, OfferFrame)
            return False, frame
        return True, self._saved_with_fills(guild_id, seller, frame)

    def delete_offer_frame(self, guild_id: int, seller: int, frame_id: int) -> Outcome[int]:
        return self._kyosai.for_guild(guild_id).kyosai_offer_frame_delete(seller, frame_id, self._now())

    def buy_offer(self, guild_id: int, buyer: int, frame_id: int, units: int) -> Outcome[KyosaiOfferPurchaseResult]:
        return self._kyosai.for_guild(guild_id).kyosai_offer_buy(buyer, frame_id, units, self._now())

    def sell_offer(self, guild_id: int, seller: int, frame_id: int, units: int) -> Outcome[KyosaiOfferPurchaseResult]:
        """買いオファーへ口を売る。"""
        return self._kyosai.for_guild(guild_id).kyosai_offer_sell(seller, frame_id, units, self._now())

    def bid_offer(
        self, guild_id: int, buyer: int, frame_id: int, unit_price: int, units: int
    ) -> Outcome[KyosaiOfferBidResult]:
        return self._kyosai.for_guild(guild_id).kyosai_offer_bid(buyer, frame_id, unit_price, units, self._now())

    def ask_offer(
        self, guild_id: int, seller: int, frame_id: int, ask_price: int, units: int
    ) -> Outcome[KyosaiOfferBidResult]:
        """買いオファーの逆競り枠へ、希望売却単価 × 希望口数で売り入札する（譲渡ロック。#239）。"""
        return self._kyosai.for_guild(guild_id).kyosai_offer_ask(seller, frame_id, ask_price, units, self._now())

    def locked_units(self, guild_id: int, user_id: int) -> int:
        """その人の進行中の売り入札（逆競り）の譲渡ロック口数の合計（#239）。"""
        return self._kyosai.for_guild(guild_id).locked_units_of_for(guild_id, user_id)

    def transferable_units(self, guild_id: int, user_id: int) -> int:
        """譲渡可能口数 = max(0, 保有口数 − ロック口数)（#239）。"""
        return self._kyosai.for_guild(guild_id).transferable_units_of_for(guild_id, user_id)

    def standby_bids(self, guild_id: int, user_id: int) -> list[KyosaiStandbyBidRow]:
        """自分の待機中（返金済み補欠）のオファー競り入札の一覧（#255）。"""
        return self._kyosai.for_guild(guild_id).kyosai_standby_bids_of(user_id, self._now())

    def cancel_standby_bid(self, guild_id: int, user_id: int, bid_id: int) -> Outcome[int]:
        """自分の standby 入札を手動キャンセルする（#255）。"""
        return self._kyosai.for_guild(guild_id).cancel_standby_bid(user_id, bid_id, self._now())

    def bid(self, guild_id: int, user_id: int, amount: int) -> Outcome[KyosaiAuctionRow]:
        return self._kyosai.for_guild(guild_id).kyosai_bid(user_id, amount, self._now())

    def propose(self, guild_id: int, user_id: int, premium: float) -> Outcome[KyosaiMotionProposeRow]:
        return self._kyosai.for_guild(guild_id).kyosai_propose(user_id, premium, self._now())

    def vote(self, guild_id: int, user_id: int, yes: bool, motion_id: int | None = None) -> Outcome[int]:
        return self._kyosai.for_guild(guild_id).kyosai_vote(user_id, yes, self._now(), motion_id)

    def set_motion_message(self, guild_id: int, motion_id: int, channel_id: int, message_id: int) -> None:
        self._kyosai.for_guild(guild_id).kyosai_set_motion_message(motion_id, channel_id, message_id)

    def motion(self, guild_id: int, motion_id: int) -> KyosaiMotionViewRow | None:
        return self._kyosai.for_guild(guild_id).kyosai_motion(motion_id, self._now())

    def tick(
        self, guild_id: int
    ) -> tuple[
        KyosaiDaily | None,
        list[KyosaiMotionViewRow],
        list[KyosaiAuctionEventRow],
        list[KyosaiOfferAuctionResult],
    ]:
        """毎分: 1日ごとの配当（と休眠の回収）、締切を過ぎたオファー競りの精算、オファー枠の失効、動議の締め、帝愛の持ち口の競り。

        最後に事後交差スキャンを回し、外部イベント（配当・回収・競り落札・他約定でのバンド回復など）で復活した
        公開定価の売り枠・買い枠の交差を幾何平均単価で自動約定させる（#251）。

        (配当の結果, 締めた動議の結果, 帝愛競りで起きたこと, 締めたオファー競りの結果)。
        """
        repo = self._kyosai.for_guild(guild_id)
        now = self._now()
        daily = repo.kyosai_daily(now)
        offer_auctions = repo.kyosai_settle_offer_auctions(now)
        repo.kyosai_expire_offer_frames(now)
        motions = repo.kyosai_close_motions(now)
        auctions = repo.kyosai_auction_tick(now)
        repo.kyosai_post_cross_scan(now)  # 残りの外部変動で復活した待機枠の事後交差を拾う（#251）
        return daily, motions, auctions, offer_auctions
