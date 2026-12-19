"""帝愛共済の競りの配分計算（オファー枠競り #194・#255、逆競り #239 Phase A、両建て band 競り盤のネッティング #239 Phase B）。

数字と考え方の全体像は domain/kyosai.py。ここは、入札を締切で約定へ落とす純粋関数だけ。
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from domain import p2p
from domain.kyosai import AuctionBidInput, BidAllocation


def min_required_bid_price(
    entry_min_price: int,
    entry_chain_ids: tuple[int, ...],
    node_caps: Mapping[int, int],
    active_bids: Sequence[AuctionBidInput],
) -> int:
    """枠の設定上限から直ちに落選しないために必要な最低入札単価を算出する。"""
    rem = dict(node_caps)
    exhaust_price: dict[int, int] = {}
    for bid in sorted(active_bids, key=lambda b: (-b.unit_price, b.bid_id)):
        avail = min((rem.get(nid, 0) for nid in bid.chain_ids), default=0)
        won = min(bid.units, max(0, avail))
        if won <= 0:
            continue
        for nid in bid.chain_ids:
            rem[nid] = rem.get(nid, 0) - won
            if rem[nid] <= 0 and nid not in exhaust_price:
                exhaust_price[nid] = bid.unit_price
    bottlenecks = [exhaust_price[nid] for nid in entry_chain_ids if rem.get(nid, 0) <= 0 and nid in exhaust_price]
    if not bottlenecks:
        return entry_min_price
    return max(entry_min_price, max(bottlenecks) + 1)


def find_outbid_ids(
    node_caps: Mapping[int, int],
    active_bids: Sequence[AuctionBidInput],
) -> list[int]:
    """高単価（同単価先着）の上位入札だけで枠の設定上限に達し、押し出される下位入札 ID（#255 では standby へ降格）を返す。"""
    rem = dict(node_caps)
    outbid: list[int] = []
    for bid in sorted(active_bids, key=lambda b: (-b.unit_price, b.bid_id)):
        avail = min((rem.get(nid, 0) for nid in bid.chain_ids), default=0)
        won = min(bid.units, max(0, avail))
        if won <= 0:
            outbid.append(bid.bid_id)
            continue
        for nid in bid.chain_ids:
            rem[nid] = rem.get(nid, 0) - won
    return outbid


def _bid_won_units(
    bid: AuctionBidInput,
    seller_rem: int,
    rem: Mapping[int, int],
    room: Mapping[int, int] | None,
    eligible_bidders: frozenset[int] | None,
) -> int:
    if eligible_bidders is not None and bid.bidder not in eligible_bidders:
        return 0
    cap = min(bid.units, seller_rem, *(rem.get(nid, 0) for nid in bid.chain_ids))
    if cap <= 0:
        return 0
    if room is not None and bid.unit_price > 0:
        cap = min(cap, max(0, room.get(bid.bidder, 0)) // bid.unit_price)
    return max(0, cap)


def allocate_auction_bids(
    seller_units: int,
    node_caps: Mapping[int, int],
    active_bids: Sequence[AuctionBidInput],
    *,
    bidder_pelica_room: Mapping[int, int] | None = None,
    eligible_bidders: frozenset[int] | None = None,
    standby_bids: Sequence[AuctionBidInput] = (),
    standby_bidder_room: Mapping[int, int] | None = None,
    bidder_cash: Mapping[int, int] | None = None,
) -> tuple[list[BidAllocation], dict[int, int]]:
    """締切時の実有効口数の範囲で高単価順（同単価先着）配分と返金額を算出する（#255: active 優先 → standby 遅延評価）。

    まず active（エスクロー済み）だけを配分し、枠に余剰が残った場合のみ standby（返金済み補欠）を
    高単価順（同単価先着）に遅延評価する。standby はその時点の残高（bidder_cash）・カタギ資格・
    ペア日次上限（standby_bidder_room）の範囲で買える分だけ約定し、預かり金ゼロなので約定分は
    wallet_charge として精算時に wallet から引き落とす（refund_amount は 0）。
    """
    seller_rem = max(0, seller_units)
    rem = dict(node_caps)
    room = dict(bidder_pelica_room) if bidder_pelica_room is not None else None
    standby_room = dict(standby_bidder_room) if standby_bidder_room is not None else room
    cash = dict(bidder_cash) if bidder_cash is not None else None
    consumed: dict[int, int] = {}
    allocations: list[BidAllocation] = []
    for bid in sorted(active_bids, key=lambda b: (-b.unit_price, b.bid_id)):
        won = _bid_won_units(bid, seller_rem, rem, room, eligible_bidders)
        seller_rem -= won
        for nid in bid.chain_ids:
            rem[nid] = rem.get(nid, 0) - won
            consumed[nid] = consumed.get(nid, 0) + won
        if room is not None and won > 0 and bid.unit_price > 0:
            room[bid.bidder] = room.get(bid.bidder, 0) - won * bid.unit_price
        if standby_room is not None and standby_room is not room and won > 0 and bid.unit_price > 0:
            standby_room[bid.bidder] = max(0, standby_room.get(bid.bidder, 0) - won * bid.unit_price)
        refund = (bid.units - won) * bid.unit_price
        status = "won" if won == bid.units else ("partial" if won > 0 else "lost")
        allocations.append(
            BidAllocation(
                bid_id=bid.bid_id,
                bidder=bid.bidder,
                unit_price=bid.unit_price,
                requested_units=bid.units,
                won_units=won,
                refund_amount=refund,
                status=status,
            )
        )
    for bid in sorted(standby_bids, key=lambda b: (-b.unit_price, b.bid_id)):
        won = _bid_won_units(bid, seller_rem, rem, standby_room, eligible_bidders)
        if cash is not None and bid.unit_price > 0:
            won = min(won, max(0, cash.get(bid.bidder, 0)) // bid.unit_price)
        seller_rem -= won
        for nid in bid.chain_ids:
            rem[nid] = rem.get(nid, 0) - won
            consumed[nid] = consumed.get(nid, 0) + won
        if standby_room is not None and won > 0 and bid.unit_price > 0:
            standby_room[bid.bidder] = standby_room.get(bid.bidder, 0) - won * bid.unit_price
        if cash is not None and won > 0 and bid.unit_price > 0:
            cash[bid.bidder] = cash.get(bid.bidder, 0) - won * bid.unit_price
        status = "won" if won == bid.units else ("partial" if won > 0 else "lost")
        allocations.append(
            BidAllocation(
                bid_id=bid.bid_id,
                bidder=bid.bidder,
                unit_price=bid.unit_price,
                requested_units=bid.units,
                won_units=won,
                refund_amount=0,  # standby は返金済みのため精算時の返金はない
                status=status,
                wallet_charge=won * bid.unit_price,
            )
        )
    return allocations, consumed


# ----------------------------- 逆競り（buy 枠の競り。#239 Phase A） ----------------------------- #


def max_required_ask_price(
    ceiling_price: int,
    entry_chain_ids: tuple[int, ...],
    node_caps: Mapping[int, int],
    active_sell_bids: Sequence[AuctionBidInput],
) -> int | None:
    """逆競りで枠の上限から直ちに押し出されないために必要な最高希望売却単価を算出する（売り競りの min_required_bid_price と対称）。

    安い売り入札順（同単価先着）に枠上限へ配分したとき、入札対象チェーンのノードが埋まったボトルネック単価を p として
    p - 1 を返す（まだ空きがあるときは買い手の提示上限単価 ceiling_price）。p が 0 で既に満杯なら入札不可の None。
    """
    rem = dict(node_caps)
    exhaust_price: dict[int, int] = {}
    for bid in sorted(active_sell_bids, key=lambda b: (b.unit_price, b.bid_id)):
        avail = min((rem.get(nid, 0) for nid in bid.chain_ids), default=0)
        won = min(bid.units, max(0, avail))
        if won <= 0:
            continue
        for nid in bid.chain_ids:
            rem[nid] = rem.get(nid, 0) - won
            if rem[nid] <= 0 and nid not in exhaust_price:
                exhaust_price[nid] = bid.unit_price
    bottlenecks = [exhaust_price[nid] for nid in entry_chain_ids if rem.get(nid, 0) <= 0 and nid in exhaust_price]
    if not bottlenecks:
        return ceiling_price
    p = min(bottlenecks)
    if p <= 0:
        return None
    return min(p - 1, ceiling_price)


def find_outbid_ask_ids(
    node_caps: Mapping[int, int],
    active_sell_bids: Sequence[AuctionBidInput],
) -> list[int]:
    """安い売り入札（同単価先着）だけで枠上限に達し、押し出される高単価側の入札 ID（#239 では standby へ降格）を返す。"""
    rem = dict(node_caps)
    outbid: list[int] = []
    for bid in sorted(active_sell_bids, key=lambda b: (b.unit_price, b.bid_id)):
        avail = min((rem.get(nid, 0) for nid in bid.chain_ids), default=0)
        won = min(bid.units, max(0, avail))
        if won <= 0:
            outbid.append(bid.bid_id)
            continue
        for nid in bid.chain_ids:
            rem[nid] = rem.get(nid, 0) - won
    return outbid


def allocate_reverse_auction_bids(
    buyer_units_cap: int,
    buyer_cash: int,
    node_caps: Mapping[int, int],
    active_bids: Sequence[AuctionBidInput],
    *,
    seller_transferable: Mapping[int, int] | None = None,
    eligible_sellers: frozenset[int] | None = None,
    seller_pair_room: Mapping[int, int] | None = None,
    standby_bids: Sequence[AuctionBidInput] = (),
) -> tuple[list[BidAllocation], dict[int, int]]:
    """逆競りの締切配分（#239 Phase A）。安い売り入札順（同単価先着）に、買い枠の実買い上限・買い手の残高と持ち口上限・
    売り手の譲渡可能口数・カタギ資格・ペア日次上限の範囲で約定口数を決める。まず active を配分し、余剰が残った場合のみ
    standby を同じ優先順で遅延評価する（その時点の譲渡可能口数・カタギ資格・ペア日次上限で）。

    売り入札は現金エスクローがない（譲渡ロックのみ）ので refund_amount は常に 0。代金は買い手（枠作成者）から
    売り手へ精算時に移るため、ここでは buyer_cash の消費だけを管理する。
    """
    buyer_rem = max(0, buyer_units_cap)
    cash_rem = max(0, buyer_cash)
    rem = dict(node_caps)
    transferable = dict(seller_transferable) if seller_transferable is not None else None
    room = dict(seller_pair_room) if seller_pair_room is not None else None
    consumed: dict[int, int] = {}
    allocations: list[BidAllocation] = []

    def _won_of(bid: AuctionBidInput) -> int:
        nonlocal buyer_rem, cash_rem
        if eligible_sellers is not None and bid.bidder not in eligible_sellers:
            return 0
        cap = min(bid.units, buyer_rem, *(rem.get(nid, 0) for nid in bid.chain_ids))
        if transferable is not None:
            cap = min(cap, transferable.get(bid.bidder, 0))
        if bid.unit_price > 0:
            cap = min(cap, cash_rem // bid.unit_price)
            if room is not None:
                cap = min(cap, max(0, room.get(bid.bidder, 0)) // bid.unit_price)
        return max(0, cap)

    for phase in (active_bids, standby_bids):
        for bid in sorted(phase, key=lambda b: (b.unit_price, b.bid_id)):
            won = _won_of(bid)
            buyer_rem -= won
            if transferable is not None and won > 0:
                transferable[bid.bidder] = max(0, transferable.get(bid.bidder, 0) - won)
            if bid.unit_price > 0:
                cash_rem -= won * bid.unit_price
            if room is not None and won > 0 and bid.unit_price > 0:
                room[bid.bidder] = max(0, room.get(bid.bidder, 0) - won * bid.unit_price)
            for nid in bid.chain_ids:
                rem[nid] = rem.get(nid, 0) - won
                consumed[nid] = consumed.get(nid, 0) + won
            status = "won" if won == bid.units else ("partial" if won > 0 else "lost")
            allocations.append(
                BidAllocation(
                    bid_id=bid.bid_id,
                    bidder=bid.bidder,
                    unit_price=bid.unit_price,
                    requested_units=bid.units,
                    won_units=won,
                    refund_amount=0,  # 売り入札はエスクローなし（譲渡ロックのみ）
                    status=status,
                )
            )
    return allocations, {nid: n for nid, n in consumed.items() if n > 0}


# ----------------------------- 両建て band 競り盤の同時ネッティング精算（#239 Phase B） ----------------------------- #


@dataclass(frozen=True)
class BandBidAllocation(BidAllocation):
    """両建て band 競り盤の各入札のネッティング約定結果。side でどちらの脚（買い入札/売り入札）かを表す。"""

    side: str = "buy"  # buy = 買い入札（売り子経由・現金エスクロー）／ sell = 売り入札（買い子経由・譲渡ロック）


@dataclass(frozen=True)
class BandNettingResult:
    """両建て band 競り盤の同時ネッティング精算の結果（#239 Phase B）。"""

    allocations: tuple[BandBidAllocation, ...]  # 全入札（買い入札・売り入札の両サイド）
    won_sell_units: int  # オーナーが売り約定した口数（買い入札側。band の net_delta はこの分だけ減る）
    won_buy_units: int  # オーナーが買い約定した口数（売り入札側。band の net_delta はこの分だけ増える）
    consumed_sell: dict[int, int]  # ノードごとの売り側消費量（買い入札の entry チェーン。net_delta をこの分だけ減らす）
    consumed_buy: dict[int, int]  # ノードごとの買い側消費量（売り入札の entry チェーン。net_delta をこの分だけ増やす）


@dataclass
class _BandWorkBid:
    """ネッティング精算の途中状態（残り希望口数）。"""

    bid: AuctionBidInput
    rem: int
    standby: bool


def _owner_cash_limited_pair_units(cash: int, buy_price: int, sell_price: int, cap: int) -> int:
    """オーナーのネットキャッシュが負にならない最大のペア口数。

    ペア1口あたりのオーナーのネット現金変化は u*buy_price - fee_of(u*buy_price) - u*sell_price で、
    u に関して単調（0.95*buy_price - sell_price の符号で決まる）なので二分探索できる。
    """
    lo, hi = 0, cap
    while lo < hi:
        mid = (lo + hi + 1) // 2
        net = mid * buy_price - p2p.fee_of(mid * buy_price) - mid * sell_price
        if cash + net >= 0:
            lo = mid
        else:
            hi = mid - 1
    return lo


def _band_buy_bid_cap(
    w: _BandWorkBid,
    sell_room_of: Callable[[int], int],
    chain_ids: tuple[int, ...],
    buy_room: Mapping[int, int] | None,
    cash_map: Mapping[int, int] | None,
) -> int:
    cap = w.rem
    if chain_ids:
        cap = min(cap, min((sell_room_of(nid) for nid in chain_ids), default=0))
    if w.bid.unit_price > 0 and buy_room is not None:
        cap = min(cap, max(0, buy_room.get(w.bid.bidder, 0)) // w.bid.unit_price)
    if cash_map is not None and w.standby and w.bid.unit_price > 0:
        cap = min(cap, max(0, cash_map.get(w.bid.bidder, 0)) // w.bid.unit_price)
    return max(0, cap)


def _band_sell_bid_cap(
    w: _BandWorkBid,
    buy_room_of: Callable[[int], int],
    chain_ids: tuple[int, ...],
    transferable: Mapping[int, int] | None,
    sell_room: Mapping[int, int] | None,
) -> int:
    cap = w.rem
    if chain_ids:
        cap = min(cap, min((buy_room_of(nid) for nid in chain_ids), default=0))
    if transferable is not None:
        cap = min(cap, transferable.get(w.bid.bidder, 0))
    if w.bid.unit_price > 0 and sell_room is not None:
        cap = min(cap, max(0, sell_room.get(w.bid.bidder, 0)) // w.bid.unit_price)
    return max(0, cap)


def _shift_band_caps(
    caps_dec: dict[int, int],
    caps_inc: dict[int, int],
    node_ids: Sequence[int],
    units: int,
    max_cap: int,
) -> None:
    """片側の枠を消費した分、反対側の枠余白（net_delta 変化の反対方向）を同量だけ戻す。

    caps の値は符号付きの残り余白（範囲外のノードは負）として扱い、クランプせずに加減算する。
    band_abs ノード（保有口数 H を直接参照するノード）は呼ぶ側で node_ids から除いておくこと
    （#462: ペア相殺は H を変えないのに caps をシフトすると残枠が水増しされ、H が区間を逸脱しうる）。"""
    for nid in node_ids:
        caps_dec[nid] = caps_dec.get(nid, 0) - units
        if nid in caps_inc:
            caps_inc[nid] = min(max_cap, caps_inc[nid] + units)


def allocate_band_auction_netting(
    *,
    node_sell_caps: Mapping[int, int],
    node_buy_caps: Mapping[int, int],
    owner_holdings: int,
    owner_cash: int,
    total_units: int,
    active_buy_bids: Sequence[AuctionBidInput],
    active_sell_bids: Sequence[AuctionBidInput],
    standby_buy_bids: Sequence[AuctionBidInput] = (),
    standby_sell_bids: Sequence[AuctionBidInput] = (),
    eligible_bidders: frozenset[int] | None = None,
    bidder_cash: Mapping[int, int] | None = None,
    seller_transferable: Mapping[int, int] | None = None,
    buyer_pair_room: Mapping[int, int] | None = None,
    seller_pair_room: Mapping[int, int] | None = None,
    abs_bands: Mapping[int, tuple[int | None, int | None]] | None = None,
) -> BandNettingResult:
    """両建て band 競り盤の締切同時ネッティング精算（#239 Phase B。順序不変・可換）。

    band の net_delta は [L, U] に収まるよう node_sell_caps / node_buy_caps（バンド自身と全祖先を含む各ノードの
    残り枠。範囲外のノードは負の符号付き余白のまま渡すこと）で表現されている前提。処理順:
    1. active の買い入札（高単価・先着順）と active の売り入札（安単価・先着順）をペアで同時相殺する。
       ペアは net_delta も保有口数 H も不変なので、子枠の個別上限・ペア日次上限・カタギ・売り手の譲渡可能口数・
       オーナーのネットキャッシュ（cash + bid_total - fee_owner - ask_total >= 0）が満たされる限り H=0 でも約定する
       （手数料は両脚それぞれにかかり、買い脚（オーナーが売る側）はオーナー負担・売り脚は売り手負担）
    2. ペア相殺後に余った片側の active 入札を、band の売り/買い余枠・保有 H・総口数-H・オーナー残高・子枠上限の
       範囲で価格・先着順に約定する
    3. standby（返金/ロック解除済み）もその時点の残高・譲渡可能口数・カタギ・ペア上限で遅延評価し、
       まず残存ペア相殺分を、続いてバンド余白分を約定する

    abs_bands（#462）: band_abs ノード ID → (H_min, H_max) のマップ。これらのノードの残り枠は net_delta ではなく
    実行中の保有口数 H から都度導出する（売り残 max(0, H − H_min)・買い残 max(0, H_max − H)）。
    ペア相殺は H を変えないのに caps をシフトすると残枠が水増し・目減りし、その後の片側精算で H が
    [H_min, H_max] を逸脱しうるため、band_abs ノードは caps の加減算から除外して H から導出する。"""
    sell_caps = dict(node_sell_caps)
    buy_caps = dict(node_buy_caps)
    abs_bands = dict(abs_bands) if abs_bands else {}
    # band_abs ノードは caps から外し、残枠を実行中の H から導出する（#462）
    for nid in abs_bands:
        sell_caps.pop(nid, None)
        buy_caps.pop(nid, None)
    cash = max(0, owner_cash)
    holdings = max(0, owner_holdings)
    cash_map = dict(bidder_cash) if bidder_cash is not None else None
    transferable = dict(seller_transferable) if seller_transferable is not None else None
    buy_room = dict(buyer_pair_room) if buyer_pair_room is not None else None
    sell_room = dict(seller_pair_room) if seller_pair_room is not None else None
    consumed_sell: dict[int, int] = {}
    consumed_buy: dict[int, int] = {}

    def eligible(bidder: int) -> bool:
        return eligible_bidders is None or bidder in eligible_bidders

    def sell_room_of(nid: int) -> int:
        """ノードの売り側残り枠。band_abs は実行中の保有口数 H から導出する（#462）。"""
        if nid in abs_bands:
            h_min = abs_bands[nid][0]
            return max(0, holdings - h_min) if h_min is not None else total_units
        return sell_caps.get(nid, 0)

    def buy_room_of(nid: int) -> int:
        """ノードの買い側残り枠。band_abs は実行中の保有口数 H から導出する（#462）。"""
        if nid in abs_bands:
            h_max = abs_bands[nid][1]
            return max(0, h_max - holdings) if h_max is not None else total_units
        return buy_caps.get(nid, 0)

    def rel_ids(node_ids: Sequence[int]) -> tuple[int, ...]:
        """caps を加減算する対象（band_abs ノードを除く。#462）。"""
        return tuple(nid for nid in node_ids if nid not in abs_bands)

    def sell_chain_cap(chain_ids: tuple[int, ...]) -> int:
        return min((sell_room_of(nid) for nid in chain_ids), default=0)

    def buy_chain_cap(chain_ids: tuple[int, ...]) -> int:
        return min((buy_room_of(nid) for nid in chain_ids), default=0)

    def consume(
        caps: dict[int, int],
        other_caps: dict[int, int],
        consumed: dict[int, int],
        chain_ids: tuple[int, ...],
        units: int,
    ) -> None:
        _shift_band_caps(caps, other_caps, rel_ids(chain_ids), units, total_units)
        for nid in chain_ids:
            consumed[nid] = consumed.get(nid, 0) + units

    def spend(room: dict[int, int] | None, uid: int, amount: int) -> None:
        if room is not None and amount > 0:
            room[uid] = max(0, room.get(uid, 0) - amount)

    def pair_pass(buys: list[_BandWorkBid], sells: list[_BandWorkBid]) -> None:
        nonlocal cash
        ordered_buys = sorted(buys, key=lambda w: (-w.bid.unit_price, w.bid.bid_id))  # 高単価・先着順
        ordered_sells = sorted(sells, key=lambda w: (w.bid.unit_price, w.bid.bid_id))  # 安単価・先着順
        i = j = 0
        while i < len(ordered_buys) and j < len(ordered_sells):
            b, s = ordered_buys[i], ordered_sells[j]
            if b.rem <= 0 or not eligible(b.bid.bidder):
                i += 1
                continue
            if s.rem <= 0 or not eligible(s.bid.bidder):
                j += 1
                continue
            # 共有ノード（band 親と祖先）は +1 と -1 が相殺されて net_delta が変わらないため、ペア上限から外す
            shared = set(b.bid.chain_ids) & set(s.bid.chain_ids)
            b_only = tuple(nid for nid in b.bid.chain_ids if nid not in shared)
            s_only = tuple(nid for nid in s.bid.chain_ids if nid not in shared)
            buy_cap = _band_buy_bid_cap(b, sell_room_of, b_only, buy_room, cash_map)
            if buy_cap <= 0:
                i += 1
                continue
            sell_cap = _band_sell_bid_cap(s, buy_room_of, s_only, transferable, sell_room)
            if sell_cap <= 0:
                j += 1
                continue
            won = _owner_cash_limited_pair_units(cash, b.bid.unit_price, s.bid.unit_price, min(buy_cap, sell_cap))
            if won <= 0:
                break  # buy_cap > 0 かつ sell_cap > 0 なので確実にオーナーのネットキャッシュ制約（以降のペアはさらに不利）
            b.rem -= won
            s.rem -= won
            # ペアは net_delta も保有口数 H も変えない。band_abs ノードは caps をシフトせず H から導出する（#462）
            _shift_band_caps(sell_caps, buy_caps, rel_ids(b_only), won, total_units)
            _shift_band_caps(buy_caps, sell_caps, rel_ids(s_only), won, total_units)
            for nid in b.bid.chain_ids:
                consumed_sell[nid] = consumed_sell.get(nid, 0) + won
            for nid in s.bid.chain_ids:
                consumed_buy[nid] = consumed_buy.get(nid, 0) + won
            total_b = won * b.bid.unit_price
            cash += total_b - p2p.fee_of(total_b) - won * s.bid.unit_price
            if transferable is not None:
                transferable[s.bid.bidder] = max(0, transferable.get(s.bid.bidder, 0) - won)
            spend(buy_room, b.bid.bidder, total_b)
            spend(sell_room, s.bid.bidder, won * s.bid.unit_price)
            if b.standby:
                spend(cash_map, b.bid.bidder, total_b)
            if b.rem <= 0:
                i += 1
            if s.rem <= 0:
                j += 1

    def sell_leg_pass(buys: list[_BandWorkBid]) -> None:
        """買い入札の片側精算（オーナーが売る）。売り余枠・保有 H・ペア上限の範囲で高単価・先着順に約定する。"""
        nonlocal cash, holdings
        for w in sorted(buys, key=lambda x: (-x.bid.unit_price, x.bid.bid_id)):
            if w.rem <= 0 or not eligible(w.bid.bidder):
                continue
            cap = min(w.rem, sell_chain_cap(w.bid.chain_ids), holdings)
            if w.bid.unit_price > 0 and buy_room is not None:
                cap = min(cap, max(0, buy_room.get(w.bid.bidder, 0)) // w.bid.unit_price)
            if cash_map is not None and w.standby and w.bid.unit_price > 0:
                cap = min(cap, max(0, cash_map.get(w.bid.bidder, 0)) // w.bid.unit_price)
            won = max(0, cap)
            if won <= 0:
                continue
            w.rem -= won
            holdings -= won
            consume(sell_caps, buy_caps, consumed_sell, w.bid.chain_ids, won)
            total = won * w.bid.unit_price
            cash += total - p2p.fee_of(total)
            spend(buy_room, w.bid.bidder, total)
            if w.standby:
                spend(cash_map, w.bid.bidder, total)

    def buy_leg_pass(sells: list[_BandWorkBid]) -> None:
        """売り入札の片側精算（オーナーが買う）。買い余枠・総口数-H・オーナー残高・譲渡可能口数の範囲で安単価・先着順に約定する。"""
        nonlocal cash, holdings
        for w in sorted(sells, key=lambda x: (x.bid.unit_price, x.bid.bid_id)):
            if w.rem <= 0 or not eligible(w.bid.bidder):
                continue
            cap = min(w.rem, buy_chain_cap(w.bid.chain_ids), total_units - holdings)
            if transferable is not None:
                cap = min(cap, transferable.get(w.bid.bidder, 0))
            if w.bid.unit_price > 0:
                cap = min(cap, cash // w.bid.unit_price)
                if sell_room is not None:
                    cap = min(cap, max(0, sell_room.get(w.bid.bidder, 0)) // w.bid.unit_price)
            won = max(0, cap)
            if won <= 0:
                continue
            w.rem -= won
            holdings += won
            cash -= won * w.bid.unit_price
            if transferable is not None:
                transferable[w.bid.bidder] = max(0, transferable.get(w.bid.bidder, 0) - won)
            spend(sell_room, w.bid.bidder, won * w.bid.unit_price)
            consume(buy_caps, sell_caps, consumed_buy, w.bid.chain_ids, won)

    active_buys = [_BandWorkBid(b, b.units, False) for b in active_buy_bids]
    active_sells = [_BandWorkBid(s, s.units, False) for s in active_sell_bids]
    standby_buys = [_BandWorkBid(b, b.units, True) for b in standby_buy_bids]
    standby_sells = [_BandWorkBid(s, s.units, True) for s in standby_sell_bids]
    all_buys = active_buys + standby_buys
    all_sells = active_sells + standby_sells
    pair_pass(active_buys, active_sells)  # 1. active 同士の同時ペア相殺
    sell_leg_pass(active_buys)  # 2a. 余った active 買い入札の片側精算（オーナーが売る）
    buy_leg_pass(active_sells)  # 2b. 余った active 売り入札の片側精算（オーナーが買う）
    pair_pass(all_buys, all_sells)  # 3. 残存（active・standby）どうしのペア相殺
    sell_leg_pass(all_buys)  # 4a. standby のバンド売り余白分
    buy_leg_pass(all_sells)  # 4b. standby のバンド買い余白分

    allocations: list[BandBidAllocation] = []
    won_sell_units = won_buy_units = 0
    for w in all_buys:
        won = w.bid.units - w.rem
        status = "won" if won == w.bid.units else ("partial" if won > 0 else "lost")
        allocations.append(
            BandBidAllocation(
                bid_id=w.bid.bid_id,
                bidder=w.bid.bidder,
                unit_price=w.bid.unit_price,
                requested_units=w.bid.units,
                won_units=won,
                refund_amount=0 if w.standby else (w.bid.units - won) * w.bid.unit_price,
                status=status,
                wallet_charge=won * w.bid.unit_price if w.standby else 0,
                side="buy",
            )
        )
        won_sell_units += won
    for w in all_sells:
        won = w.bid.units - w.rem
        status = "won" if won == w.bid.units else ("partial" if won > 0 else "lost")
        allocations.append(
            BandBidAllocation(
                bid_id=w.bid.bid_id,
                bidder=w.bid.bidder,
                unit_price=w.bid.unit_price,
                requested_units=w.bid.units,
                won_units=won,
                refund_amount=0,  # 売り入札はエスクローなし（譲渡ロックのみ）
                status=status,
                wallet_charge=0,
                side="sell",
            )
        )
        won_buy_units += won
    return BandNettingResult(
        allocations=tuple(allocations),
        won_sell_units=won_sell_units,
        won_buy_units=won_buy_units,
        consumed_sell={nid: n for nid, n in consumed_sell.items() if n > 0},
        consumed_buy={nid: n for nid, n in consumed_buy.items() if n > 0},
    )
