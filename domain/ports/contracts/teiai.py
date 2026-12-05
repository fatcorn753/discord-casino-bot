"""帝愛ファイナンス・共済・貸付・CDS の行モデル。

対応する表の定義は infra/db/schema/tables.py。キーは `SELECT *` の列と同じ。
"""

from dataclasses import dataclass
from typing import Literal, TypedDict

OfferTargetKind = Literal["public", "user"]
OfferSide = Literal[
    "sell", "buy", "band", "band_abs"
]  # 売り（口を売る）/ 買い（口を買う。#234）/ バンド（符号付き相対区間の親コンテナ。#255 v15）/ 絶対バンド（保有口数の絶対区間の親コンテナ。#238 v16）


@dataclass(frozen=True)
class OfferTarget:
    """オファー枠の公開範囲・対象（単数: 1名 / 全員公開）。"""

    kind: OfferTargetKind
    user_id: int | None = None


@dataclass(frozen=True)
class OfferFrame:
    """Composite パターンによるネスト可能なオファー枠ノード（#193・#194・#255 v15・#238 v16）。

    口数変化の符号は「買い = +、売り = -」で、枠は設定上限の区間 [min_delta, max_delta] と
    累積純変化量 net_delta を持つ（従来の units は廃止）。
    - band: [L, U]（unit_price = None 固定の親コンテナ。直接約定しない）
    - band_abs: [H_min, H_max]（0 <= H_min <= H_max <= 総口数。unit_price = None 固定の親コンテナ。#238）。
      min_delta / max_delta は net_delta の範囲ではなく現在保有口数 H の絶対区間で、net_delta は 0 のまま維持する。
      実効への寄与は売り上限 max(0, H - H_min)・買い上限 max(0, H_max - H)（H を直接参照）。
    - sell: min_delta = -S（子枠で省略時は親委譲 None）、max_delta = 0
    - buy:  min_delta = 0、max_delta = +B（子枠で省略時は親委譲 None）
    """

    id: int
    seller: int
    min_delta: int | None
    max_delta: int | None
    net_delta: int
    unit_price: int | None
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

    def is_container(self) -> bool:
        """単価を持たない親コンテナ（⇄ バンド / 📍 絶対バンド）か。直接約定せず、子枠 0 件でも半板へ露出しない。"""
        return self.side in ("band", "band_abs")

    def visible_to(self, buyer_id: int) -> bool:
        """相手 buyer_id に提示・購入・入札可能か（出品者本人は不可）。"""
        if buyer_id == self.seller:
            return False
        if self.target.kind == "public":
            return True
        return self.target.user_id == buyer_id

    def _narrow_caps(
        self, sell_cap: int | None, buy_cap: int | None, owner_holdings: int
    ) -> tuple[int | None, int | None]:
        """この枠の区間で (売り側上限, 買い側上限) を絞り込む（None は親委譲で制約なし）。

        band_abs は net_delta ではなく現在保有口数 H = owner_holdings を直接参照し、
        売り上限 max(0, H - H_min)・買い上限 max(0, H_max - H) で絞る（#238）。
        """
        if self.side == "band_abs":
            if self.min_delta is not None:
                room = max(0, owner_holdings - self.min_delta)
                sell_cap = room if sell_cap is None else min(sell_cap, room)
            if self.max_delta is not None:
                room = max(0, self.max_delta - owner_holdings)
                buy_cap = room if buy_cap is None else min(buy_cap, room)
            return sell_cap, buy_cap
        if self.min_delta is not None:
            room = self.net_delta - self.min_delta
            sell_cap = room if sell_cap is None else min(sell_cap, room)
        if self.max_delta is not None:
            room = self.max_delta - self.net_delta
            buy_cap = room if buy_cap is None else min(buy_cap, room)
        return sell_cap, buy_cap

    def _sell_eff(
        self,
        owner_holdings: int,
        total_units: int,
        physical: bool,
        sell_cap: int | None,
        sell_holdings: int | None = None,
    ) -> int:
        """この枠までのチェーンの売り側実効口数。physical なら保有口数（sell_holdings があれば譲渡可能口数）でも絞る。"""
        base = total_units if sell_cap is None else sell_cap
        if not physical:
            return max(0, base)
        eff_holdings = owner_holdings if sell_holdings is None else sell_holdings
        return max(0, min(max(0, eff_holdings), base))

    def _buy_eff(
        self,
        owner_holdings: int,
        total_units: int,
        owner_cash: int | None,
        physical: bool,
        buy_cap: int | None,
    ) -> int:
        """この枠までのチェーンの買い側実効口数。physical なら総口数-保有と残高でも絞る。"""
        base = total_units if buy_cap is None else buy_cap
        if not physical:
            return max(0, base)
        price = self.unit_price or 0
        cash_cap = total_units if owner_cash is None or price <= 0 else max(0, owner_cash) // price
        return max(0, min(total_units - max(0, owner_holdings), cash_cap, base))

    def collect_available_offers(
        self,
        buyer_id: int,
        owner_holdings: int,
        now: float,
        *,
        total_units: int,
        owner_cash: int | None = None,
        physical: bool = True,
        sell_cap: int | None = None,
        buy_cap: int | None = None,
        board: "OfferFrame | None" = None,
        board_cap: int | None = None,
        buyout_of: "OfferFrame | None" = None,
        sell_holdings: int | None = None,
    ) -> list["AvailableOffer"]:
        """相手に見えるオファー（定価・即決バイアウト・競り参加枠）を収集する。

        ツリーを降りながら (sell_cap, buy_cap) を同時に絞り込み、末端枠の実効口数をその枠の向きで決める。
        - auction=False（定価）: 有効な子枠を持つ間は中間ノードとして隠れ、末端枠のみ提示する（子0件なら復活）。
          band / band_abs は子枠が 0 件でも半板へ露出しない。
        - auction=True（競り）: 公開の枠として有効にしつつ、配下の子枠が auction=True なら親競り盤（board）へ統合し、
          auction=False なら即決バイアウト定価枠として並立させる。band の競り盤（#239 Phase B）自身は直接入札対象に
          ならず、配下の売り競り子は買う板へ・買い競り子は売る板へ、どちらも board=band で収集する。
        physical=False は交差検索など「枠があるか」だけを調べるとき用（保有口数・残高では絞らない）。
        sell_holdings は売り側の実効口数を絞る保有口数の上書き（#239: 譲渡ロックを引いた譲渡可能口数を渡す。
        省略時は owner_holdings が使われる）
        """
        if not self.is_active(now):
            return []
        sell_cap, buy_cap = self._narrow_caps(sell_cap, buy_cap, owner_holdings)
        children = self.active_children(now)
        if self.auction:
            return self._collect_auction_offers(
                buyer_id,
                owner_holdings,
                now,
                total_units=total_units,
                owner_cash=owner_cash,
                physical=physical,
                sell_cap=sell_cap,
                buy_cap=buy_cap,
                children=children,
                board=board,
                board_cap=board_cap,
                sell_holdings=sell_holdings,
            )
        if children:
            found: list[AvailableOffer] = []
            for child in children:
                next_buyout = None if child.auction else buyout_of
                found.extend(
                    child.collect_available_offers(
                        buyer_id,
                        owner_holdings,
                        now,
                        total_units=total_units,
                        owner_cash=owner_cash,
                        physical=physical,
                        sell_cap=sell_cap,
                        buy_cap=buy_cap,
                        board=None,
                        board_cap=None,
                        buyout_of=next_buyout,
                        sell_holdings=sell_holdings,
                    )
                )
            return found
        if self.is_container():
            return []
        if self.side == "buy":
            eff = self._buy_eff(owner_holdings, total_units, owner_cash, physical, buy_cap)
        else:
            eff = self._sell_eff(owner_holdings, total_units, physical, sell_cap, sell_holdings)
        if eff <= 0 or not self.visible_to(buyer_id):
            return []
        return [AvailableOffer(self, None, eff, eff, buyout_of)]

    def _collect_auction_offers(
        self,
        buyer_id: int,
        owner_holdings: int,
        now: float,
        *,
        total_units: int,
        owner_cash: int | None,
        physical: bool,
        sell_cap: int | None,
        buy_cap: int | None,
        children: tuple["OfferFrame", ...],
        board: "OfferFrame | None",
        board_cap: int | None,
        sell_holdings: int | None = None,
    ) -> list["AvailableOffer"]:
        cur_board = self if board is None else board
        # 両建て band / band_abs 競り盤（#239 Phase B・#302）の子枠は、保有口数・残高では絞らない（ペア相殺なら H=0・残高0 でも成立しうる）
        eff_physical = physical and cur_board.side not in ("band", "band_abs")
        if self.side == "buy":
            # 逆競り盤（buy 枠の競り。#239）: 盤の実効は買い側の区間と残高で決まる
            cap = self._buy_eff(owner_holdings, total_units, owner_cash, eff_physical, buy_cap)
        else:
            cap = self._sell_eff(owner_holdings, total_units, eff_physical, sell_cap, sell_holdings)
        cur_board_cap = cap if board is None else (board_cap if board_cap is not None else cap)
        found: list[AvailableOffer] = []
        if not self.is_container() and cap > 0 and self.visible_to(buyer_id):
            found.append(AvailableOffer(self, cur_board, cap, cur_board_cap, None))
        for child in children:
            next_board = cur_board if child.auction else None
            next_board_cap = cur_board_cap if child.auction else None
            next_buyout = None if child.auction else cur_board
            found.extend(
                child.collect_available_offers(
                    buyer_id,
                    owner_holdings,
                    now,
                    total_units=total_units,
                    owner_cash=owner_cash,
                    physical=physical,
                    sell_cap=sell_cap,
                    buy_cap=buy_cap,
                    board=next_board,
                    board_cap=next_board_cap,
                    buyout_of=next_buyout,
                    sell_holdings=sell_holdings,
                )
            )
        return found

    def collect_buyable_leaves(
        self,
        buyer_id: int,
        owner_holdings: int,
        now: float,
        *,
        total_units: int,
        owner_cash: int | None = None,
    ) -> list[tuple["OfferFrame", int]]:
        """相手に見える定価末端枠（即決バイアウト含む）と実効口数を収集する。"""
        return [
            (offer.frame, offer.effective_units)
            for offer in self.collect_available_offers(
                buyer_id, owner_holdings, now, total_units=total_units, owner_cash=owner_cash
            )
            if offer.board is None
        ]

    def flatten(
        self,
        owner_holdings: int,
        now: float,
        *,
        total_units: int,
        owner_cash: int = 0,
        depth: int = 0,
        sell_cap: int | None = None,
        buy_cap: int | None = None,
        sell_holdings: int | None = None,
    ) -> list[tuple["OfferFrame", int, int, int, bool]]:
        """ツリーを DFS 順で (枠, 深さ, 実効売り口数, 実効買い口数, 末端か) の列へ展開する。

        sell_holdings は売り側実効口数を絞る保有口数の上書き（#239: 譲渡可能口数）。
        """
        if not self.is_active(now):
            return []
        sell_cap, buy_cap = self._narrow_caps(sell_cap, buy_cap, owner_holdings)
        children = self.active_children(now)
        rows: list[tuple[OfferFrame, int, int, int, bool]] = [
            (
                self,
                depth,
                self._sell_eff(owner_holdings, total_units, True, sell_cap, sell_holdings),
                self._buy_eff(owner_holdings, total_units, owner_cash, True, buy_cap),
                len(children) == 0,
            )
        ]
        for child in children:
            rows.extend(
                child.flatten(
                    owner_holdings,
                    now,
                    total_units=total_units,
                    owner_cash=owner_cash,
                    depth=depth + 1,
                    sell_cap=sell_cap,
                    buy_cap=buy_cap,
                    sell_holdings=sell_holdings,
                )
            )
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
    """オファー枠（kyosai_offer_frames 表の行。v15: 符号付き相対バンド #255、v16: 絶対バンド band_abs #238）。"""

    id: int
    guild_id: int
    seller: int
    parent_id: int | None
    min_delta: int | None
    max_delta: int | None
    net_delta: int
    unit_price: int | None
    target_kind: OfferTargetKind
    target_user_id: int | None
    expiration: float
    status: str  # active / deleted / expired
    created_at: float
    auction: int
    side: OfferSide


class KyosaiOfferBidRow(TypedDict):
    """オファー枠競りの入札行（kyosai_offer_bids 表の行。#239 v17: side / locked_units 追加）。"""

    id: int
    guild_id: int
    board_frame_id: int
    entry_frame_id: int
    bidder: int
    unit_price: int
    units: int
    escrow: int
    won_units: int
    status: str  # active / standby / won / partial / lost / outbid / cancelled
    created_at: float
    settled_at: float | None
    side: str  # buy = 売り競りへの買い入札（現金エスクロー）／ sell = 逆競りへの売り入札（譲渡ロック。#239）
    locked_units: int  # 売り入札がロック中の口数（side='sell' かつ active のときだけ >0。#239）


class KyosaiStandbyBidRow(TypedDict):
    """自分の待機中（返金済み補欠）入札の表示用行（#255。#239: side='sell' はロック解除済みの売り入札）。"""

    id: int
    board_frame_id: int
    entry_frame_id: int
    seller: int
    unit_price: int
    units: int
    board_expiration: float
    board_target_kind: OfferTargetKind
    side: str  # buy / sell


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
    min_delta: int | None
    max_delta: int | None
    net_delta: int
    effective_units: int
    unit_price: int
    target_kind: OfferTargetKind
    target_user_id: int | None
    expiration: float
    auction: bool
    board_id: int | None
    board_min_delta: int | None
    board_max_delta: int | None
    board_net_delta: int
    board_effective_units: int
    board_expiration: float
    buyout_of_id: int | None
    min_bid_unit_price: int
    bid_count: int
    top_bids: list[KyosaiOfferBidSummary]


class KyosaiSellableOffer(TypedDict):
    """口を持つ人に見える買いオファー（売り手向けの半板。#234・#239: 逆競り枠も載る）。"""

    id: int
    buyer: int
    min_delta: int | None
    max_delta: int | None
    net_delta: int
    effective_units: int  # チェーン全祖先の区間と総口数-保有・買い手の残高 // 単価 のうち最小
    unit_price: int
    target_kind: OfferTargetKind
    target_user_id: int | None
    expiration: float
    auction: bool  # True なら逆競り枠（buy 枠の競り。#239）で、売り入札モーダルが開く
    board_id: int | None  # 逆競り枠が属する盤（自身が盤なら自分の id）
    buyout_of_id: int | None  # 即決バイアウト子枠なら親の競り盤 id（#239 では逆競り親の買い定価子）
    max_ask_unit_price: (
        int | None
    )  # 逆競りでこれより高い希望売却単価は押し出される（None は枠が 0 で満杯・入札不可。#239）
    bid_count: int  # 盤上の active 入札件数（逆競りでは売り入札件数）
    top_bids: list[KyosaiOfferBidSummary]  # 逆競りでは最良（最安）売り入札の上位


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
    """オファー枠競りへの入札結果（kyosai_offer_bid / kyosai_offer_ask の成功ペイロード）。"""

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
    side: str  # buy = 買い入札（現金エスクロー）／ sell = 売り入札（譲渡ロック。escrow=0。#239）
    locked_units: int  # 売り入札でロックした口数（#239）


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
    side: str  # 盤の向き。sell = 売り競り（既存）／ buy = 逆競り（#239）／ band = 両建て band 競り盤（#239 Phase B）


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
    locked_units: int  # 売り入札（逆競り）で譲渡ロック中の口数（#239）
    transferable: int  # 譲渡可能口数 = max(0, units - locked_units)（#239）
