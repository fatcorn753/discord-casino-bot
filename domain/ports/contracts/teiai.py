"""帝愛ファイナンス・共済・貸付・CDS の行モデル。

対応する表の定義は infra/db/schema/tables.py。キーは `SELECT *` の列と同じ。
"""

from dataclasses import dataclass
from typing import Literal, TypedDict

OfferTargetKind = Literal["public", "private", "user"]
OfferSide = Literal["sell", "buy"]  # 売りオファー（口を売る）/ 買いオファー（口を買う。#234）


@dataclass(frozen=True)
class OfferTarget:
    """オファー枠の公開範囲・対象（単数: 1名 / 全員公開 / 非公開）。"""

    kind: OfferTargetKind
    user_id: int | None = None


@dataclass(frozen=True)
class OfferFrame:
    """Composite パターンによるネスト可能なオファー枠ノード（#193・#194）。"""

    id: int
    seller: int
    units: int
    unit_price: int
    target: OfferTarget
    expiration: float
    parent_id: int | None = None
    children: tuple["OfferFrame", ...] = ()
    auction: bool = False
    side: OfferSide = "sell"  # 列名 seller は枠の作成者（買いオファーでは買い手）を表す

    def is_active(self, now: float) -> bool:
        """現在時刻 now において有効期限内か。"""
        return self.expiration > now

    def active_children(self, now: float) -> tuple["OfferFrame", ...]:
        """有効期限内の直接の子枠を返す。"""
        return tuple(c for c in self.children if c.is_active(now))

    def is_leaf(self, now: float) -> bool:
        """有効な子枠を持たない末端ノードか（子枠がすべて期限切れ/削除なら末端に戻る）。"""
        return len(self.active_children(now)) == 0

    def visible_to(self, buyer_id: int) -> bool:
        """買い手 buyer_id に提示・購入・入札可能か（非公開枠・出品者本人は不可）。"""
        if self.target.kind == "private" or buyer_id == self.seller:
            return False
        if self.target.kind == "public":
            return True
        return self.target.user_id == buyer_id

    def collect_available_offers(
        self,
        buyer_id: int,
        seller_units: int,
        now: float,
        *,
        ceiling: int | None = None,
        board: "OfferFrame | None" = None,
        board_cap: int | None = None,
        buyout_of: "OfferFrame | None" = None,
    ) -> list["AvailableOffer"]:
        """買い手に見えるオファー（定価・即決バイアウト・競り参加枠）を収集する。

        - auction=False（定価）: 有効な子枠を持つ間は中間ノードとして隠れ、末端枠のみ提示する（子0件なら復活）。
        - auction=True（競り）: 自身が非公開でなければ公開競り/直接入札枠として有効にしつつ、
          配下の子枠が auction=True なら親競り盤（board）へ統合し、auction=False なら即決バイアウト定価枠として並立させる。
        """
        if not self.is_active(now):
            return []
        cap = min(self.units, seller_units) if ceiling is None else min(ceiling, self.units, seller_units)
        children = self.active_children(now)
        if self.auction:
            return self._collect_auction_offers(
                buyer_id,
                seller_units,
                now,
                cap=cap,
                children=children,
                board=board,
                board_cap=board_cap,
            )
        if children:
            found: list[AvailableOffer] = []
            for child in children:
                next_buyout = None if child.auction else buyout_of
                found.extend(
                    child.collect_available_offers(
                        buyer_id,
                        seller_units,
                        now,
                        ceiling=cap,
                        board=None,
                        board_cap=None,
                        buyout_of=next_buyout,
                    )
                )
            return found
        if cap <= 0 or not self.visible_to(buyer_id):
            return []
        return [AvailableOffer(self, None, cap, cap, buyout_of)]

    def _collect_auction_offers(
        self,
        buyer_id: int,
        seller_units: int,
        now: float,
        *,
        cap: int,
        children: tuple["OfferFrame", ...],
        board: "OfferFrame | None",
        board_cap: int | None,
    ) -> list["AvailableOffer"]:
        cur_board = self if board is None else board
        cur_board_cap = cap if board is None else (board_cap if board_cap is not None else cap)
        found: list[AvailableOffer] = []
        if cap > 0 and self.visible_to(buyer_id):
            found.append(AvailableOffer(self, cur_board, cap, cur_board_cap, None))
        for child in children:
            next_board = cur_board if child.auction else None
            next_board_cap = cur_board_cap if child.auction else None
            next_buyout = None if child.auction else cur_board
            found.extend(
                child.collect_available_offers(
                    buyer_id,
                    seller_units,
                    now,
                    ceiling=cap,
                    board=next_board,
                    board_cap=next_board_cap,
                    buyout_of=next_buyout,
                )
            )
        return found

    def collect_buyable_leaves(
        self,
        buyer_id: int,
        seller_units: int,
        now: float,
        *,
        ceiling: int | None = None,
    ) -> list[tuple["OfferFrame", int]]:
        """買い手に見える定価末端枠（即決バイアウト含む）と実効購入可能上限を収集する。"""
        return [
            (offer.frame, offer.effective_units)
            for offer in self.collect_available_offers(buyer_id, seller_units, now, ceiling=ceiling)
            if offer.board is None
        ]

    def flatten(
        self,
        seller_units: int,
        now: float,
        *,
        depth: int = 0,
        ceiling: int | None = None,
    ) -> list[tuple["OfferFrame", int, int, bool]]:
        """ツリーを DFS 順で (枠, 深さ, 実効残口数, 末端か) の列へ展開する。"""
        if not self.is_active(now):
            return []
        cap = max(0, min(self.units, seller_units) if ceiling is None else min(ceiling, self.units, seller_units))
        children = self.active_children(now)
        rows: list[tuple[OfferFrame, int, int, bool]] = [(self, depth, cap, len(children) == 0)]
        for child in children:
            rows.extend(child.flatten(seller_units, now, depth=depth + 1, ceiling=cap))
        return rows


@dataclass(frozen=True)
class OfferFrameSaved:
    """枠の作成・編集の結果（交差して自動で約定した分を含む。#234）。"""

    frame: OfferFrame
    fills: tuple["KyosaiOfferFill", ...] = ()


@dataclass(frozen=True)
class AvailableOffer:
    """買い手に提示可能なオファー（定価・即決バイアウト・競り参加枠の統一表現。#194）。"""

    frame: OfferFrame
    board: OfferFrame | None
    effective_units: int
    board_effective_units: int
    buyout_of: OfferFrame | None = None


class KyosaiAuctionRow(TypedDict):
    """帝愛の持ち口の競り（kyosai_auctions 表の行）。"""

    id: int
    guild_id: int
    units: int
    top_bid: int
    top_bidder: int | None
    ends: float
    status: str  # open / sold / unsold


class KyosaiOfferFrameRow(TypedDict):
    """オファー枠（kyosai_offer_frames 表の行）。"""

    id: int
    guild_id: int
    seller: int
    parent_id: int | None
    units: int
    unit_price: int
    target_kind: OfferTargetKind
    target_user_id: int | None
    expiration: float
    status: str  # active / deleted / expired
    created_at: float
    auction: int
    side: OfferSide


class KyosaiOfferBidRow(TypedDict):
    """オファー枠競りの入札行（kyosai_offer_bids 表の行）。"""

    id: int
    guild_id: int
    board_frame_id: int
    entry_frame_id: int
    bidder: int
    unit_price: int
    units: int
    escrow: int
    won_units: int
    status: str  # active / won / partial / lost / outbid / cancelled
    created_at: float
    settled_at: float | None


class KyosaiOfferBidSummary(TypedDict):
    """表示用の上位入札サマリ。"""

    id: int
    bidder: int
    unit_price: int
    units: int


class KyosaiBuyableOffer(TypedDict):
    """買い手に見えるオファー（定価・バイアウト・競り参加枠。購入・入札 UI 表示用）。"""

    id: int
    seller: int
    units: int
    effective_units: int
    unit_price: int
    target_kind: OfferTargetKind
    target_user_id: int | None
    expiration: float
    auction: bool
    board_id: int | None
    board_units: int
    board_effective_units: int
    board_expiration: float
    buyout_of_id: int | None
    min_bid_unit_price: int
    bid_count: int
    top_bids: list[KyosaiOfferBidSummary]


class KyosaiSellableOffer(TypedDict):
    """口を持つ人に見える買いオファー（売り手向けの半板。#234）。"""

    id: int
    buyer: int
    units: int
    effective_units: int  # 枠と祖先枠の残口数、買い手の残高 // 単価 のうち最小
    unit_price: int
    target_kind: OfferTargetKind
    target_user_id: int | None
    expiration: float


class KyosaiDepthQuote(TypedDict):
    """気配板に載せる1枠（全員公開・定価・末端の枠と、その実効口数。#252）。"""

    frame_id: int
    owner: int  # 枠を出した人（売りなら売り手、買いなら買い手）
    side: OfferSide
    unit_price: int
    units: int  # 実効口数（売りは保有口数、買いは残高 // 単価 でも縮めた値。0 の枠は入れない）


class KyosaiOfferFill(TypedDict):
    """公開の定価オファーどうしが交差して自動で約定した1件（#234）。"""

    maker_frame_id: int  # 先に出ていた枠（約定単価はこの枠の単価）
    taker_frame_id: int  # 作成・編集で交差させた枠
    seller: int
    buyer: int
    units: int
    unit_price: int
    total: int
    fee: int


class KyosaiOfferPurchaseResult(TypedDict):
    """オファー枠からの購入結果（kyosai_offer_buy の成功ペイロード）。"""

    frame_id: int
    seller: int
    buyer: int
    units: int
    unit_price: int
    total: int
    fee: int
    remaining_effective_units: int


class KyosaiOfferBidResult(TypedDict):
    """オファー枠競りへの入札結果（kyosai_offer_bid の成功ペイロード）。"""

    bid_id: int
    frame_id: int
    board_id: int
    seller: int
    bidder: int
    unit_price: int
    units: int
    escrow: int
    board_expiration: float
    pruned_count: int


class KyosaiOfferAuctionWinner(TypedDict):
    """オファー枠競りの落札者1名分の約定詳細。"""

    buyer: int
    units: int
    unit_price: int
    total: int
    fee: int


class KyosaiOfferAuctionResult(TypedDict):
    """オファー枠競りの締切精算・自動取消結果（kyosai_settle_offer_auctions の要素）。"""

    frame_id: int
    seller: int
    target_kind: OfferTargetKind
    status: str  # settled / unsold / cancelled
    available_units: int
    sold_units: int
    total: int
    fee: int
    refunded_bids: int
    winners: list[KyosaiOfferAuctionWinner]


class KyosaiOfferBoardStatus(TypedDict):
    """出品者パネル向けのオファー枠入札状態サマリ。"""

    bid_count: int
    top_unit_price: int | None
    locked: bool


class KyosaiMotionRow(TypedDict):
    """動議（kyosai_motions 表の行）。"""

    id: int
    guild_id: int
    proposer: int
    premium: float
    created: float
    closes: float
    status: str  # open / passed / rejected
    yes: int
    no: int
    channel_id: int
    message_id: int


class LoanRow(TypedDict):
    """貸し借り（loans 表の行）。"""

    id: int
    guild_id: int
    lender_id: int
    borrower_id: int
    principal: int
    rate_tenths: int
    term_days: int
    status: str  # offer / active / overdue / repaid / declined / cancelled / expired
    created: float
    offer_expires: float
    accepted_at: float | None
    due: float | None
    paid: int
    reminded: int
    channel_id: int
    message_id: int


class CdsRow(TypedDict):
    """CDS（破綻保証。cds 表の行）。"""

    id: int
    guild_id: int
    buyer_id: int
    target_id: int
    stake: int
    odds: float
    ts: float
    expires: float
    status: str  # active / paid / expired / void
    paid: int


class KyosaiAuctionEventRow(KyosaiAuctionRow):
    """競りで起きたこと（kyosai_auction_tick の返り値の要素）。"""

    event: str  # sold / unsold / listed


class KyosaiMotionProposeRow(TypedDict):
    """動議を出した結果（kyosai_propose の成功ペイロード）。"""

    id: int
    proposer: int
    premium: float
    closes: float


class KyosaiMotionViewRow(KyosaiMotionRow):
    """動議1件と流通口数（締め結果・ボタン書き換え用。kyosai_close_motions / kyosai_motion の返り値）。"""

    circulating: int


class LoanCollectRow(LoanRow):
    """期日の自動回収の結果（loan_collect_due の返り値の要素）。"""

    collected: int
    left: int


class BankruptResult(TypedDict):
    """自己破産の結果（bankrupt / bankrupt_for の成功ペイロード）。"""

    forced: bool  # 強制破産か
    cds_paid: int  # CDS の配当
    seized: int  # 差し押さえて換金した総額
    shop_value: int  # ショップの品の換金額
    senior_paid: int  # 帝愛（シニア債権）への返済
    junior_paid: int  # 貸付（ジュニア債権）への配当
    forgiven: int  # 免除された貸付の額
    compressed: int  # 圧縮された借金の額
    debt: int  # 破産後の借金
    seed: int  # 種銭として貸し付けた額


class EscapeResult(TypedDict):
    """海外逃亡の結果（escape_attempt の成功ペイロード）。"""

    escaped: bool
    fine: int  # 失敗時の罰金（借金に加わった額）
    debt: int  # 逃亡後の借金
    bankrupt: BankruptResult | None  # 成功したときの自己破産の結果


class KyosaiDaily(TypedDict):
    """共済の1日の処理の結果（kyosai_daily の返り値）。"""

    pool: int  # その日の配当の原資
    paid: int  # 配った合計
    recovered: int  # 休眠口座から回収した口数


class KyosaiStatus(TypedDict):
    """共済の状態の表示用まとめ（kyosai_status の返り値）。"""

    units: int  # 自分の持ち口
    total: int  # 流通する口数の合計
    holders: int  # 持ち主の数（帝愛を除く）
    house: int  # 帝愛の持ち口
    auction: KyosaiAuctionRow | None  # 開いている競り
    paid: float  # これまでに配った配当の累計
    charged: float  # これまでに請求した超過損失の累計
    next_dividend: float | None  # 次の配当の時刻
    pool: int  # いま配れる額
    theta: float | None  # 銀行の準備率
    locked: bool  # 共済の口の移動が封鎖中か
    premium: float  # 信託のプレミアム
    circulating: int  # 流通している口数
    motions: list[KyosaiMotionRow]  # 開いている動議（集計ずみ）
    balance: int  # 自分の手元の残高（買いオファーの実効口数を出すため。#234）
