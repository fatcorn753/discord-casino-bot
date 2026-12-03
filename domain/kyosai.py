"""帝愛共済（#34）の数字と計算。調整は catalogs/teiai.yaml の kyosai。

帝愛銀行の多層資本の最下層（最後に損をかぶる持分）。
- 口: サーバーごとに総口数 TOTAL_UNITS で固定（新しく発行も消却もしない。#93）。新しい人は、譲渡か帝愛の競りで手に入れる。
  破産・休眠で帝愛が回収し、帝愛の持ち口として入札の競りに出す（値段は入札で決まる）
- 配当: 銀行の準備率が目標を超えた分（余剰）の一部を、毎日、口数に応じて配る
- 超過損失 Δ: 帝愛信託でも払えず、熱浴も肩代わりしない分を、口数に応じて請求する（手元が足りなければ借金）
- 売買: 口は、ほかの人へ値段をつけて譲れる。準備率が低いとき・破産猶予中の人がいるときは止める（流動性ゲート）
- 動議: 口を一定以上持つ人が、帝愛信託の上乗せ金利を変える動議を出せる（いくつも並行できる。#94）。
  賛成・反対を口数で数え、賛成が反対より多く、かつ賛成が流通口数の一定割合以上なら可決。締めた順に後勝ちで決まる
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from domain import yield_curve
from domain.errors import Failure, Outcome, fail
from domain.ports import get_catalogs
from domain.ports.contracts import (
    KyosaiDepthQuote,
    KyosaiOfferFrameRow,
    OfferFrame,
    OfferSide,
    OfferTarget,
    OfferTargetKind,
)

_CFG = get_catalogs().teiai().kyosai

HOUSE = 0  # 帝愛の持ち口（user_id=0 として記録する）
TARGET_RATIO = _CFG.target_ratio
DIVIDEND_SHARE = _CFG.dividend_share
DIVIDEND_CAP = _CFG.dividend_cap
GATE_RATIO = _CFG.gate_ratio
DORMANT_DAYS = _CFG.dormant_days
TOTAL_UNITS = _CFG.total_units
AUCTION_LOT = _CFG.auction_lot
AUCTION_HOURS = _CFG.auction_hours
AUCTION_MIN_BID = _CFG.auction_min_bid
OFFER_HOURS = _CFG.offer_hours
MOTION_HOURS = _CFG.motion_hours
PREMIUM_LIMIT = _CFG.premium_limit
MOTION_MIN_YES_SHARE = _CFG.motion_min_yes_share
MOTION_MIN_UNITS = _CFG.motion_min_units
MOTION_MAX_OPEN_PER_USER = _CFG.motion_max_open_per_user
MOTION_COOLDOWN_HOURS = _CFG.motion_cooldown_hours

TARGET_PUBLIC: OfferTargetKind = "public"
TARGET_PRIVATE: OfferTargetKind = "private"
TARGET_USER: OfferTargetKind = "user"
TARGET_KINDS = frozenset({TARGET_PUBLIC, TARGET_PRIVATE, TARGET_USER})
PUBLIC_TARGET = OfferTarget(TARGET_PUBLIC, None)
PRIVATE_TARGET = OfferTarget(TARGET_PRIVATE, None)
OFFER_MAX_FRAMES_PER_USER = 24  # ルート選択肢 + 最大24枠で Discord Select の25件上限に収める（売り・買い合算）
SIDE_SELL: OfferSide = "sell"
SIDE_BUY: OfferSide = "buy"
OFFER_SIDES = frozenset({SIDE_SELL, SIDE_BUY})
OFFER_MAX_DAYS = 30
DEPTH_LEVELS = 5  # 気配板に出す本数（売り・買いそれぞれ。#252）


def user_target(user_id: int) -> OfferTarget:
    """特定ユーザー宛てのオファー対象を組み立てる。"""
    return OfferTarget(TARGET_USER, user_id)


@dataclass(frozen=True)
class ResolvedOfferSpec:
    """継承・自動算出・検証を経たオファー枠の確定仕様。"""

    units: int
    unit_price: int
    target: OfferTarget
    expiration: float
    auction: bool = False
    side: OfferSide = "sell"


@dataclass(frozen=True)
class AuctionBidInput:
    """オファー競りの純粋配分・足切り判定に使う入札入力。"""

    bid_id: int
    bidder: int
    unit_price: int
    units: int
    chain_ids: tuple[int, ...]


@dataclass(frozen=True)
class BidAllocation:
    """締切配分後の各入札の約定結果。"""

    bid_id: int
    bidder: int
    unit_price: int
    requested_units: int
    won_units: int
    refund_amount: int
    status: str  # won / partial / lost


def split(amount: int, holdings: list[tuple[int, int]]) -> dict[int, int]:
    """amount を口数に応じて分ける（最大剰余法。合計はちょうど amount）。holdings は (user_id, 口数)。"""
    total = sum(u for _, u in holdings if u > 0)
    if amount <= 0 or total <= 0:
        return {}
    exact = [(uid, amount * u / total) for uid, u in holdings if u > 0]
    out = {uid: int(x) for uid, x in exact}
    left = amount - sum(out.values())
    for uid, _ in sorted(exact, key=lambda p: (-(p[1] - int(p[1])), p[0]))[:left]:
        out[uid] += 1
    return out


def dividend_pool(available: float, liabilities: int) -> int:
    """その日に配る額: (利用可能現金 − 目標準備率 × 負債) の DIVIDEND_SHARE。上限 DIVIDEND_CAP。"""
    surplus = available - TARGET_RATIO * liabilities
    if surplus <= 0:
        return 0
    return min(DIVIDEND_CAP, int(surplus * DIVIDEND_SHARE))


def solvency_dividend_pool(
    available: float,
    core_liabilities: float,
    net_worth: float,
    *,
    unseasoned_deposits: float = 0.0,
) -> int:
    """純資産 $NW$ とコア流動性余剰の両方で上限管理した共済の日次配当原資（#142）。"""
    return int(
        yield_curve.solvency_capped_dividend_pool(
            available,
            core_liabilities,
            net_worth,
            target_ratio=TARGET_RATIO,
            dividend_share=DIVIDEND_SHARE,
            dividend_cap=float(DIVIDEND_CAP),
            unseasoned_deposits=unseasoned_deposits,
        )
    )


def gate_locked(theta: float | None, grace_debtors: int) -> bool:
    """口の売買を止めるか（流動性ゲート）。準備率が GATE_RATIO 未満か、破産猶予中の人がいるとき。"""
    return grace_debtors > 0 or (theta is not None and theta < GATE_RATIO)


def motion_passes(yes_units: int, no_units: int, circulating: int) -> bool:
    """可決か。賛成が反対より多く（同数は否決）、かつ賛成が流通口数 circulating の MOTION_MIN_YES_SHARE 以上。

    最低「投票率」ではなく最低「賛成率」にするのは、反対票を入れると定足数を満たして可決を助けてしまう
    （棄権したほうが否決できる）逆転を起こさないため。流通口数は帝愛の持ち口を除く（帝愛は投票しないため）。
    """
    return yes_units > no_units and yes_units >= MOTION_MIN_YES_SHARE * circulating


def premium_ok(premium: float) -> bool:
    """動議で出せる上乗せ金利か（0 より大きい。上限は計算の桁あふれを防ぐためだけ）。

    0 以下を認めないのは、元本保証のない信託が、元本保証の通常債（r_f）と同じ利率にならないようにするため。
    """
    return 0 < premium <= PREMIUM_LIMIT


def auto_unit_price(parent_effective_units: int, parent_unit_price: int, units: int) -> int:
    """(親の残口数 × 親の単価) ÷ 指定口数 を切り上げ整数で算出する。"""
    if units <= 0:
        raise ValueError("units must be positive")
    total_value = max(0, parent_effective_units) * max(0, parent_unit_price)
    if total_value <= 0:
        return 0
    return (total_value + units - 1) // units


def _build_node(
    row: KyosaiOfferFrameRow,
    by_parent: dict[int | None, list[KyosaiOfferFrameRow]],
) -> OfferFrame:
    children = tuple(_build_node(c, by_parent) for c in by_parent.get(row["id"], []))
    return OfferFrame(
        id=row["id"],
        seller=row["seller"],
        units=row["units"],
        unit_price=row["unit_price"],
        target=OfferTarget(row["target_kind"], row["target_user_id"]),
        expiration=row["expiration"],
        parent_id=row["parent_id"],
        children=children,
        auction=bool(row["auction"]),
        side=row.get("side", SIDE_SELL),
    )


def build_offer_forest(rows: Sequence[KyosaiOfferFrameRow], now: float) -> list[OfferFrame]:
    """DB 行の並びから有効な OfferFrame ツリーの森を構築する（親が失効した子枠は除外）。"""
    by_parent: dict[int | None, list[KyosaiOfferFrameRow]] = {}
    for r in sorted(rows, key=lambda x: x["id"]):
        if r["status"] != "active" or r["expiration"] <= now:
            continue
        by_parent.setdefault(r["parent_id"], []).append(r)
    return [_build_node(root, by_parent) for root in by_parent.get(None, [])]


def build_offer_forest_all(rows: Sequence[KyosaiOfferFrameRow]) -> list[OfferFrame]:
    """DB 行の並びから status='active' の OfferFrame ツリーの森を構築する（期限切れ判定なし）。"""
    by_parent: dict[int | None, list[KyosaiOfferFrameRow]] = {}
    for r in sorted(rows, key=lambda x: x["id"]):
        if r["status"] != "active":
            continue
        by_parent.setdefault(r["parent_id"], []).append(r)
    return [_build_node(root, by_parent) for root in by_parent.get(None, [])]


def _find_in_tree(frame: OfferFrame, frame_id: int, now: float) -> list[OfferFrame] | None:
    if not frame.is_active(now):
        return None
    if frame.id == frame_id:
        return [frame]
    for child in frame.children:
        sub = _find_in_tree(child, frame_id, now)
        if sub is not None:
            return [frame, *sub]
    return None


def _find_in_tree_any(frame: OfferFrame, frame_id: int) -> list[OfferFrame] | None:
    if frame.id == frame_id:
        return [frame]
    for child in frame.children:
        sub = _find_in_tree_any(child, frame_id)
        if sub is not None:
            return [frame, *sub]
    return None


def find_frame_chain(forest: Sequence[OfferFrame], frame_id: int, now: float) -> list[OfferFrame] | None:
    """森の中から指定 ID の有効な枠を探し、ルートからその枠までの祖先チェーンを返す。"""
    for root in forest:
        chain = _find_in_tree(root, frame_id, now)
        if chain is not None:
            return chain
    return None


def find_frame_chain_any(forest: Sequence[OfferFrame], frame_id: int) -> list[OfferFrame] | None:
    """森の中から指定 ID の枠を探し、期限を問わずルートからその枠までの祖先チェーンを返す。"""
    for root in forest:
        chain = _find_in_tree_any(root, frame_id)
        if chain is not None:
            return chain
    return None


def find_auction_board_chain(chain: Sequence[OfferFrame]) -> list[OfferFrame] | None:
    """競り枠の祖先チェーンから、入札盤を統合する最上位の連続 auction 親枠チェーンを返す。"""
    if not chain or not chain[-1].auction:
        return None
    idx = len(chain) - 1
    while idx > 0 and chain[idx - 1].auction:
        idx -= 1
    return list(chain[: idx + 1])


def effective_units_of_chain(chain: Sequence[OfferFrame], seller_units: int) -> int:
    """祖先チェーンと出品者の現在保有口数から実効購入可能上限を算出する。"""
    if not chain:
        return 0
    return max(0, min(seller_units, *(node.units for node in chain)))


def buy_root_unit_limit(own_units: int) -> int:
    """買いオファーのルート枠に指定できる口数の上限（総口数 − 自分の保有口数）。"""
    return max(0, TOTAL_UNITS - max(0, own_units))


def units_cap_of_chain(chain: Sequence[OfferFrame]) -> int:
    """祖先チェーンの残口数の最小（保有口数・残高を考えない枠だけの上限）。"""
    if not chain:
        return 0
    return max(0, min(node.units for node in chain))


def buy_effective_units(units_cap: int, budget: int, unit_price: int) -> int:
    """買いオファーの実効買付可能口数: min(枠と祖先枠の残口数, 買い手の残高 // 単価)。単価 0 なら残高で縮めない。

    残高はロック（事前に預かること）をしないので、ほかの取引で残高が減れば、実効口数も同時に縮む。
    """
    cap = max(0, units_cap)
    if unit_price <= 0:
        return cap
    return max(0, min(cap, max(0, budget) // unit_price))


def offers_cross(buy_unit_price: int, sell_unit_price: int) -> bool:
    """買い単価が売り単価以上なら交差（自動で約定させる対象）。"""
    return buy_unit_price >= sell_unit_price


def fill_units(
    *,
    taker_units: int,
    maker_units: int,
    seller_units: int,
    buyer_budget: int,
    pair_room: int,
    unit_price: int,
) -> int:
    """交差した2枠で約定させる口数。両枠の残り・売り手の保有口数・買い手の残高・ペア上限の残りのうち最小。"""
    cap = min(taker_units, maker_units, seller_units)
    if unit_price > 0:
        cap = min(cap, max(0, buyer_budget) // unit_price, max(0, pair_room) // unit_price)
    return max(0, cap)


@dataclass(frozen=True)
class DepthLevel:
    """気配板の1本（ある単価に並ぶ実効口数の合計。#252）。"""

    unit_price: int
    units: int
    mine: bool = False  # 見ている人の枠が、この単価に含まれるか


@dataclass(frozen=True)
class DepthBoard:
    """全員公開・定価の枠を単価ごとに合算した、上下 N 本の気配板（#252）。"""

    asks: tuple[DepthLevel, ...] = ()  # 売り気配。安い順（先頭が最良売り）
    bids: tuple[DepthLevel, ...] = ()  # 買い気配。高い順（先頭が最良買い）

    def spread(self) -> int | None:
        """最良売り − 最良買い（片側でも空なら None）。0 以下なら交差している。"""
        if not self.asks or not self.bids:
            return None
        return self.asks[0].unit_price - self.bids[0].unit_price


def _depth_levels(quotes: Sequence[KyosaiDepthQuote], viewer: int) -> dict[int, DepthLevel]:
    levels: dict[int, DepthLevel] = {}
    for q in quotes:
        if q["units"] <= 0:
            continue
        cur = levels.get(q["unit_price"], DepthLevel(q["unit_price"], 0))
        levels[q["unit_price"]] = DepthLevel(q["unit_price"], cur.units + q["units"], cur.mine or q["owner"] == viewer)
    return levels


def depth_board(quotes: Sequence[KyosaiDepthQuote], viewer: int, levels: int = DEPTH_LEVELS) -> DepthBoard:
    """全員公開・定価の末端枠を単価ごとに合算し、売りは安い順・買いは高い順に上位 levels 本ずつ返す。

    どの枠を載せるか（公開・定価・末端・実効口数）は呼ぶ側で絞ってある前提。ここでは向きと単価で束ねるだけ。
    同じ人の複数の枠は、保有口数や残高を分け合っていても、それぞれの実効口数をそのまま足す（半板の表示と同じ）。
    """
    n = max(0, levels)
    asks = _depth_levels([q for q in quotes if q["side"] == SIDE_SELL], viewer)
    bids = _depth_levels([q for q in quotes if q["side"] == SIDE_BUY], viewer)
    return DepthBoard(
        asks=tuple(asks[p] for p in sorted(asks)[:n]),
        bids=tuple(bids[p] for p in sorted(bids, reverse=True)[:n]),
    )


def _validate_target(seller: int, target: OfferTarget) -> Outcome[OfferTarget]:
    if target.kind not in TARGET_KINDS:
        return False, fail("invalid_spec")
    if target.kind != TARGET_USER:
        return True, OfferTarget(target.kind, None)
    uid = target.user_id
    if uid is None or uid <= 0 or uid == seller or uid == HOUSE:
        return False, fail("kyosai_bad_buyer")
    return True, OfferTarget(TARGET_USER, uid)


def _validate_expiration(now: float, expiration: float, parent_exp: float | None) -> Outcome[float]:
    if expiration <= now:
        return False, fail("kyosai_frame_bad_expiration")
    if expiration > now + OFFER_MAX_DAYS * 86400:
        return False, fail("kyosai_frame_expiration_too_long", max_days=OFFER_MAX_DAYS)
    if parent_exp is not None and expiration > parent_exp:
        return False, fail("kyosai_frame_expiration_exceeds_parent", parent_exp=parent_exp)
    return True, expiration


def _units_exceeded(max_units: int, *, is_child: bool, side: OfferSide) -> Failure:
    if is_child:
        code = "kyosai_frame_units_exceeded"
    else:
        code = "kyosai_buy_units_too_many" if side == SIDE_BUY else "kyosai_units_short"
    return fail(code, have=max_units, limit=max_units)


def resolve_offer_side(parent: OfferFrame | None, side: OfferSide | None, auction: bool | None) -> Outcome[OfferSide]:
    """枠の向きを決める。子枠は親の向きを継ぐ（同じツリーに売りと買いを混ぜない）。買いは定価だけ。"""
    if side is not None and side not in OFFER_SIDES:
        return False, fail("invalid_spec")
    if parent is not None and side is not None and side != parent.side:
        return False, fail("kyosai_frame_side_mismatch")
    resolved = parent.side if parent is not None else (side or SIDE_SELL)
    if resolved == SIDE_BUY and auction:
        return False, fail("kyosai_buy_no_auction")
    return True, resolved


def _resolve_units_and_price(
    *,
    max_units: int,
    parent: OfferFrame | None,
    units: int | None,
    unit_price: int | None,
    max_unit_price: int | None,
    side: OfferSide = SIDE_SELL,
) -> Outcome[tuple[int, int]]:
    if units is None:
        resolved_units = max_units
    else:
        if units <= 0:
            return False, fail("kyosai_bad_units")
        if units > max_units:
            return False, _units_exceeded(max_units, is_child=parent is not None, side=side)
        resolved_units = units
    if unit_price is None:
        if parent is None:
            return False, fail("kyosai_frame_price_required")
        resolved_price = (
            parent.unit_price if units is None else auto_unit_price(max_units, parent.unit_price, resolved_units)
        )
    else:
        if unit_price < 0:
            return False, fail("kyosai_bad_price")
        resolved_price = unit_price
    if max_unit_price is not None and resolved_price > max_unit_price:
        return False, fail("p2p_pair_limit", limit=max_unit_price, used=0, amount=resolved_price)
    return True, (resolved_units, resolved_price)


def resolve_offer_frame_spec(
    *,
    seller: int,
    seller_units: int,
    now: float,
    parent: OfferFrame | None,
    parent_effective_units: int | None,
    units: int | None,
    unit_price: int | None,
    target: OfferTarget | None,
    expiration: float | None,
    auction: bool | None = None,
    max_unit_price: int | None = None,
    side: OfferSide | None = None,
) -> Outcome[ResolvedOfferSpec]:
    """オファー枠（ルート/子）の作成仕様を、省略時の継承・自動算出ルールに従って解決する。

    買いオファーのルート枠では seller_units に「買える口数の上限」（buy_root_unit_limit）を渡す。
    """
    ok_s, resolved_side = resolve_offer_side(parent, side, auction)
    if not ok_s or isinstance(resolved_side, Failure):
        assert isinstance(resolved_side, Failure)
        return False, resolved_side
    max_units = seller_units if parent is None else (parent_effective_units or 0)
    if max_units <= 0:
        if parent is None and resolved_side == SIDE_BUY:
            return False, fail("kyosai_buy_units_too_many", have=0, limit=0)
        return False, fail("kyosai_units_short", have=0)
    ok_up, up = _resolve_units_and_price(
        max_units=max_units,
        parent=parent,
        units=units,
        unit_price=unit_price,
        max_unit_price=max_unit_price,
        side=resolved_side,
    )
    if not ok_up or isinstance(up, Failure):
        assert isinstance(up, Failure)
        return False, up
    resolved_units, resolved_price = up

    raw_target = (parent.target if parent is not None else PRIVATE_TARGET) if target is None else target
    ok_t, resolved_target = _validate_target(seller, raw_target)
    if not ok_t or isinstance(resolved_target, Failure):
        assert isinstance(resolved_target, Failure)
        return False, resolved_target

    default_exp = parent.expiration if parent is not None else now + OFFER_HOURS * 3600
    raw_exp = default_exp if expiration is None else expiration
    parent_exp = parent.expiration if parent is not None else None
    ok_e, resolved_exp = _validate_expiration(now, raw_exp, parent_exp)
    if not ok_e or isinstance(resolved_exp, Failure):
        assert isinstance(resolved_exp, Failure)
        return False, resolved_exp

    resolved_auction = (parent.auction if parent is not None else False) if auction is None else auction
    return True, ResolvedOfferSpec(
        resolved_units, resolved_price, resolved_target, resolved_exp, resolved_auction, resolved_side
    )


def resolve_offer_frame_edit(
    *,
    frame: OfferFrame,
    seller: int,
    max_units: int,
    now: float,
    parent_exp: float | None,
    units: int | None,
    unit_price: int | None,
    target: OfferTarget | None,
    expiration: float | None,
    auction: bool | None = None,
    max_unit_price: int | None = None,
) -> Outcome[ResolvedOfferSpec]:
    """既存オファー枠の編集仕様を検証・解決する（None の項目は現在値を維持）。"""
    if frame.side == SIDE_BUY and auction:
        return False, fail("kyosai_buy_no_auction")
    resolved_units = frame.units if units is None else units
    if units is not None:
        if units <= 0:
            return False, fail("kyosai_bad_units")
        if units > max_units:
            return False, _units_exceeded(max_units, is_child=frame.parent_id is not None, side=frame.side)
    resolved_price = frame.unit_price if unit_price is None else unit_price
    if resolved_price < 0:
        return False, fail("kyosai_bad_price")
    if max_unit_price is not None and resolved_price > max_unit_price:
        return False, fail("p2p_pair_limit", limit=max_unit_price, used=0, amount=resolved_price)

    ok_t, resolved_target = _validate_target(seller, frame.target if target is None else target)
    if not ok_t or isinstance(resolved_target, Failure):
        assert isinstance(resolved_target, Failure)
        return False, resolved_target

    ok_e, resolved_exp = _validate_expiration(now, frame.expiration if expiration is None else expiration, parent_exp)
    if not ok_e or isinstance(resolved_exp, Failure):
        assert isinstance(resolved_exp, Failure)
        return False, resolved_exp

    resolved_auction = frame.auction if auction is None else auction
    return True, ResolvedOfferSpec(
        resolved_units, resolved_price, resolved_target, resolved_exp, resolved_auction, frame.side
    )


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
    """高単価（同単価先着）の上位入札だけで枠の設定上限に達し、落選が確定した下位入札 ID を返す。"""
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
) -> tuple[list[BidAllocation], dict[int, int]]:
    """締切時の実有効口数の範囲で高単価順（同単価先着）配分と返金額を算出する。"""
    seller_rem = max(0, seller_units)
    rem = dict(node_caps)
    room = dict(bidder_pelica_room) if bidder_pelica_room is not None else None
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
    return allocations, consumed
