"""帝愛共済（#34）の数字と計算。調整は catalogs/teiai.yaml の kyosai。

帝愛銀行の多層資本の最下層（最後に損をかぶる持分）。
- 口: サーバーごとに総口数 TOTAL_UNITS で固定（新しく発行も消却もしない。#93）。新しい人は、譲渡か帝愛の競りで手に入れる。
  破産・休眠で帝愛が回収し、帝愛の持ち口として入札の競りに出す（値段は入札で決まる）
- 配当: 銀行の準備率が目標を超えた分（余剰）の一部を、毎日、口数に応じて配る
- 超過損失 Δ: 帝愛信託でも払えず、熱浴も肩代わりしない分を、口数に応じて請求する（手元が足りなければ借金）
- 売買: 口は、ほかの人へ値段をつけて譲れる。準備率が低いとき・破産猶予中の人がいるときは止める（流動性ゲート）
- オファー枠: 売り・買い・バンド（符号付き相対区間 [L, U] の親コンテナ。#255 v15）・絶対バンド
  （保有口数の絶対区間 [H_min, H_max] の親コンテナ。#238 v18）の4種を任意にネストでき、
  口数変化は「買い = +、売り = -」の net_delta で累積する（#234・#255。band_abs は net_delta を持たず H を直接参照）。
  売り枠だけでなく買い枠も競り（逆競り）にでき、逆競りへの売り入札は現金ではなく「譲渡ロック」（locked_units。所有権は本人のまま）で担保する（#239 Phase A）。
  混合バンド自身も競り盤にでき（#239 Phase B）、その配下では売り競り子・逆競り子・バイアウト子を両建てで並べられる。
  締切では買い入札と売り入札を同時ネッティングで相殺約定し（ペアは net_delta・保有口数ともに不変）、
  余った片側はバンド区間 [-S, +B] の余白の範囲で精算する
- 交差の自動約定: 作成・編集時の即時交差はメイカー値（#236）、外部イベントで事後的に交差した場合は
  テイカー不在のため幾何平均（等対数リターン）を約定価格にする（#251）
- 動議: 口を一定以上持つ人が、帝愛信託の上乗せ金利を変える動議を出せる（いくつも並行できる。#94）。
  賛成・反対を口数で数え、賛成が反対より多く、かつ賛成が流通口数の一定割合以上なら可決。締めた順に後勝ちで決まる
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from domain import p2p, yield_curve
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
TARGET_USER: OfferTargetKind = "user"
TARGET_KINDS = frozenset({TARGET_PUBLIC, TARGET_USER})
PUBLIC_TARGET = OfferTarget(TARGET_PUBLIC, None)
OFFER_MAX_FRAMES_PER_USER = (
    24  # ルート選択肢 + 最大24枠で Discord Select の25件上限に収める（売り・買い・バンド・絶対バンド合算）
)
SIDE_SELL: OfferSide = "sell"
SIDE_BUY: OfferSide = "buy"
SIDE_BAND: OfferSide = "band"
SIDE_BAND_ABS: OfferSide = "band_abs"
OFFER_SIDES = frozenset({SIDE_SELL, SIDE_BUY, SIDE_BAND, SIDE_BAND_ABS})
OFFER_MAX_DAYS = 30
DEPTH_LEVELS = 5  # 気配板に出す本数（売り・買いそれぞれ。#252）
POST_CROSS_MAX_FILLS = 64  # 1回の事後交差スキャンあたりの最大約定回数（無限往復防止の安全弁。#251）


def user_target(user_id: int) -> OfferTarget:
    """特定ユーザー宛てのオファー対象を組み立てる。"""
    return OfferTarget(TARGET_USER, user_id)


@dataclass(frozen=True)
class ResolvedOfferSpec:
    """継承・自動算出・検証を経たオファー枠の確定仕様（v15: 符号付き相対バンド、v16: 絶対バンド #238）。"""

    min_delta: int | None
    max_delta: int | None
    net_delta: int
    unit_price: int | None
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
    wallet_charge: int = 0  # #255: standby（預かり金ゼロ）を繰り上げ約定した分。精算時に wallet から引き落とす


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
        min_delta=row["min_delta"],
        max_delta=row["max_delta"],
        net_delta=row["net_delta"],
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


def chain_sell_cap(chain: Sequence[OfferFrame]) -> int:
    """祖先チェーンの売り側の枠だけの上限（保有口数は含まない）。min_delta を持つ祖先の (net_delta − min_delta) の最小。"""
    rooms = [v.net_delta - v.min_delta for v in chain if v.min_delta is not None and v.side != SIDE_BAND_ABS]
    if not rooms:
        return TOTAL_UNITS
    return max(0, min(rooms))


def chain_buy_cap(chain: Sequence[OfferFrame]) -> int:
    """祖先チェーンの買い側の枠だけの上限（残高は含まない）。max_delta を持つ祖先の (max_delta − net_delta) の最小。"""
    rooms = [v.max_delta - v.net_delta for v in chain if v.max_delta is not None and v.side != SIDE_BAND_ABS]
    if not rooms:
        return TOTAL_UNITS
    return max(0, min(rooms))


def chain_abs_sell_cap(chain: Sequence[OfferFrame], holdings: int) -> int:
    """絶対バンド祖先による売り上限の最小（#238）。各 band_abs の max(0, H − H_min)。なければ総口数。"""
    rooms = [max(0, holdings - v.min_delta) for v in chain if v.side == SIDE_BAND_ABS and v.min_delta is not None]
    if not rooms:
        return TOTAL_UNITS
    return min(rooms)


def chain_abs_buy_cap(chain: Sequence[OfferFrame], holdings: int) -> int:
    """絶対バンド祖先による買い上限の最小（#238）。各 band_abs の max(0, H_max − H)。なければ総口数。"""
    rooms = [max(0, v.max_delta - holdings) for v in chain if v.side == SIDE_BAND_ABS and v.max_delta is not None]
    if not rooms:
        return TOTAL_UNITS
    return min(rooms)


def effective_sell_units(chain: Sequence[OfferFrame], holdings: int) -> int:
    """実効売り口数 = max(0, min(保有口数 H, チェーン全祖先の売り側区間の積集合, 絶対バンドの max(0, H − H_min)...)）。

    H > H_max のバンド外では買い上限が 0 になり、売りは H − H_min（超過分含む）だけ開く（自動復元。#238）。
    リポジトリ層では H に譲渡可能口数（保有口数 − 売り入札の譲渡ロック口数。#239）を渡すため、
    ロック中の口の二重売りはここで確実に 0 になる。
    """
    return max(0, min(max(0, holdings), chain_sell_cap(chain), chain_abs_sell_cap(chain, holdings)))


def effective_buy_units(chain: Sequence[OfferFrame], holdings: int, cash: int, unit_price: int | None) -> int:
    """実効買い口数 = max(0, min(総口数 − 保有口数 H, cash_cap, チェーン全祖先の買い側区間の積集合, 絶対バンドの max(0, H_max − H)...))。

    cash_cap = 残高 // 単価（単価 0 なら総口数で縮めない）。残高はロックしないので、ほかの取引で減れば実効口数も同時に縮む。
    H < H_min のバンド外では売り上限が 0 になり、買いは H_max − H（不足分含む）だけ開く（自動復元。#238）。
    """
    price = unit_price or 0
    cash_cap = TOTAL_UNITS if price <= 0 else max(0, cash) // price
    return max(
        0, min(TOTAL_UNITS - max(0, holdings), cash_cap, chain_buy_cap(chain), chain_abs_buy_cap(chain, holdings))
    )


def offers_cross(buy_unit_price: int, sell_unit_price: int) -> bool:
    """買い単価が売り単価以上なら交差（自動で約定させる対象）。"""
    return buy_unit_price >= sell_unit_price


def geometric_cross_price(sell_price: int, buy_price: int) -> int:
    """事後交差（テイカー不在）の約定単価: 幾何平均 round(sqrt(P_b * P_s))（等対数リターン。#251）。

    外部イベントで既存の公開定価枠どうしが事後的に交差したときは、後からぶつけたテイカーがいないため、
    売り手・買い手の対数リターンの絶対値が一致する幾何平均が最も公平（通貨単位反転不変・対数正規モデル整合）。
    P_s = 0 なら 0。整数化の誤差も含めて lo <= P <= hi（交差時は P_s <= P <= P_b）を厳密に保証する。
    """
    if sell_price <= 0 or buy_price <= 0:
        return 0
    lo, hi = min(sell_price, buy_price), max(sell_price, buy_price)
    return min(max(round(math.sqrt(sell_price * buy_price)), lo), hi)


def fill_units(*, sell_cap: int, buy_cap: int, pair_room: int, unit_price: int) -> int:
    """交差した売り枠と買い枠で約定させる口数。売り側実効・買い側実効・ペア上限の残りのうち最小。"""
    cap = min(max(0, sell_cap), max(0, buy_cap))
    if unit_price > 0:
        cap = min(cap, max(0, pair_room) // unit_price)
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
        return True, OfferTarget(TARGET_PUBLIC, None)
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


def resolve_offer_side(parent: OfferFrame | None, side: OfferSide | None) -> Outcome[OfferSide]:
    """枠の向きを決める。子枠で省略時は親の向きを継ぐ（sell / buy / band / band_abs の任意の親子ネストを許す）。"""
    if side is not None and side not in OFFER_SIDES:
        return False, fail("invalid_spec")
    if side is not None:
        return True, side
    return True, parent.side if parent is not None else SIDE_SELL


def _check_auction(parent_chain: Sequence[OfferFrame] | None, side: OfferSide, auction: bool) -> Outcome[bool]:
    """競りフラグのガード（#239 Phase B: すべての band 自身の競りを解禁し、band 競り親の配下は両サイド自由に配置できる）。

    - band 自身の auction=True はすべてのバンド（混合 [-S, +B]・片側上限なし含む）で許可する
    - 競り親の直下のルール: band 競り親の配下には売り競り子・逆競り子・即決買い/売却バイアウト子を自由に置ける
      （両建て統合は band(auction=True) 親で行う）。売り競り親の直下に買いは不可、買い競り親の直下に売りは不可
      （買い競り親の直下には買い定価子＝逆バイアウト子枠だけ許す）
    - 絶対バンド自身の競り、および絶対バンドを祖先に持つ枠の競りは不可（#238 一時ガード）
    """
    if side == SIDE_BAND_ABS and auction:
        return False, fail("kyosai_band_abs_no_auction")
    if auction and any(anc.side == SIDE_BAND_ABS for anc in (parent_chain or ())):
        return False, fail("kyosai_band_abs_no_auction")
    parent = parent_chain[-1] if parent_chain else None
    if parent is None or not parent.auction:
        return True, bool(auction)
    if parent.side == SIDE_BAND:
        return True, bool(auction)
    if side == SIDE_BUY:
        if parent.side == SIDE_SELL or auction:
            return False, fail("kyosai_buy_no_auction")
        return True, False
    if side == SIDE_SELL and parent.side == SIDE_BUY:
        return False, fail("kyosai_sell_no_auction")
    return True, bool(auction)


def _resolve_create_caps(
    *,
    side: OfferSide,
    parent: OfferFrame | None,
    seller_units: int,
    min_delta: int | None,
    max_delta: int | None,
) -> Outcome[tuple[int | None, int | None]]:
    """作成時の区間 [min_delta, max_delta] を決める（入力は設定上限。作成時の保有口数チェックはしない）。

    - band: [L, U] 両方必須で -TOTAL_UNITS <= L <= U <= TOTAL_UNITS
    - band_abs: [H_min, H_max] 両方必須で 0 <= H_min <= H_max <= TOTAL_UNITS（点指定 H_min = H_max = T も許可。#238）
    - sell: max_delta = 0 固定。min_delta 省略時はルートなら -(保有口数 or 総口数)、子枠なら親委譲 None
    - buy:  min_delta = 0 固定。max_delta 省略時はルートなら総口数、子枠なら親委譲 None
    """
    if side == SIDE_BAND:
        if min_delta is None or max_delta is None:
            return False, fail("kyosai_frame_band_required")
        if not (-TOTAL_UNITS <= min_delta <= max_delta <= TOTAL_UNITS):
            return False, fail("kyosai_bad_band", total=TOTAL_UNITS)
        return True, (min_delta, max_delta)
    if side == SIDE_BAND_ABS:
        if min_delta is None or max_delta is None:
            return False, fail("kyosai_frame_abs_band_required")
        if not (0 <= min_delta <= max_delta <= TOTAL_UNITS):
            return False, fail("kyosai_bad_abs_band", total=TOTAL_UNITS)
        return True, (min_delta, max_delta)
    if side == SIDE_SELL:
        if min_delta is None:
            root_default = seller_units if seller_units > 0 else TOTAL_UNITS
            return True, (-root_default if parent is None else None, 0)
        if not (-TOTAL_UNITS <= min_delta <= -1):
            return False, fail("kyosai_bad_units")
        return True, (min_delta, 0)
    if max_delta is None:
        return True, (0, TOTAL_UNITS if parent is None else None)
    if not (1 <= max_delta <= TOTAL_UNITS):
        return False, fail("kyosai_bad_units")
    return True, (0, max_delta)


def _resolve_edit_caps(
    frame: OfferFrame, min_delta: int | None, max_delta: int | None
) -> Outcome[tuple[int | None, int | None]]:
    """編集時の区間を決める（None は現在値を維持。net_delta より狭い範囲への縮小も許す）。"""
    if frame.side == SIDE_BAND:
        new_min = frame.min_delta if min_delta is None else min_delta
        new_max = frame.max_delta if max_delta is None else max_delta
        if new_min is None or new_max is None or not (-TOTAL_UNITS <= new_min <= new_max <= TOTAL_UNITS):
            return False, fail("kyosai_bad_band", total=TOTAL_UNITS)
        return True, (new_min, new_max)
    if frame.side == SIDE_BAND_ABS:
        new_min = frame.min_delta if min_delta is None else min_delta
        new_max = frame.max_delta if max_delta is None else max_delta
        if new_min is None or new_max is None or not (0 <= new_min <= new_max <= TOTAL_UNITS):
            return False, fail("kyosai_bad_abs_band", total=TOTAL_UNITS)
        return True, (new_min, new_max)
    if frame.side == SIDE_SELL:
        new_min = frame.min_delta if min_delta is None else min_delta
        if new_min is not None and not (-TOTAL_UNITS <= new_min <= -1):
            return False, fail("kyosai_bad_units")
        return True, (new_min, 0)
    new_max = frame.max_delta if max_delta is None else max_delta
    if new_max is not None and not (1 <= new_max <= TOTAL_UNITS):
        return False, fail("kyosai_bad_units")
    return True, (0, new_max)


def _nearest_same_side_ancestor(parent_chain: Sequence[OfferFrame], side: OfferSide) -> OfferFrame | None:
    """バンド（相対・絶対とも）を透過した最近接の同じ向きの祖先（逆向きの祖先に遮られたら None）。"""
    for anc in reversed(parent_chain):
        if anc.side in (SIDE_BAND, SIDE_BAND_ABS):
            continue
        return anc if anc.side == side else None
    return None


def _parent_effective_units(parent_chain: Sequence[OfferFrame], seller_units: int, seller_cash: int) -> int:
    """単価の自動算出に使う、親枠の現在の実効残口数（親の向きの物理制約つき）。"""
    parent = parent_chain[-1]
    if parent.side == SIDE_BUY:
        return effective_buy_units(parent_chain, seller_units, seller_cash, parent.unit_price)
    return effective_sell_units(parent_chain, seller_units)


def _resolve_create_price(
    *,
    side: OfferSide,
    parent_chain: Sequence[OfferFrame] | None,
    parent_eff: int | None,
    units_specified: int | None,
    unit_price: int | None,
    max_unit_price: int | None,
) -> Outcome[int | None]:
    """作成時の単価を決める。band / band_abs は None 固定。

    - 直接の親が同じ向きなら、口数指定ありは auto_unit_price（総額保存の切り上げ）、省略は単純継承
    - 直接の親が band / band_abs なら、バンドを透過した最近接の同じ向きの祖先から単純継承（自動倍増はしない）
    - 同じ向きの祖先がいない・直接の親が逆向きなら単価の入力が必須
    """
    if side in (SIDE_BAND, SIDE_BAND_ABS):
        return True, None
    if unit_price is not None:
        if unit_price < 0:
            return False, fail("kyosai_bad_price")
        resolved = unit_price
    else:
        parent = parent_chain[-1] if parent_chain else None
        if parent is None:
            return False, fail("kyosai_frame_price_required")
        if parent.side == side:
            if parent.unit_price is None:
                return False, fail("kyosai_frame_price_required")
            if units_specified is not None:
                resolved = auto_unit_price(parent_eff or 0, parent.unit_price, units_specified)
            else:
                resolved = parent.unit_price
        else:
            anc = _nearest_same_side_ancestor(parent_chain or (), side)
            if anc is None or anc.unit_price is None:
                return False, fail("kyosai_frame_price_required")
            resolved = anc.unit_price
    if max_unit_price is not None and resolved > max_unit_price:
        return False, fail("p2p_pair_limit", limit=max_unit_price, used=0, amount=resolved)
    return True, resolved


def resolve_offer_frame_spec(
    *,
    seller: int,
    seller_units: int,
    seller_cash: int,
    now: float,
    parent_chain: Sequence[OfferFrame] | None,
    min_delta: int | None,
    max_delta: int | None,
    unit_price: int | None,
    target: OfferTarget | None,
    expiration: float | None,
    auction: bool | None = None,
    max_unit_price: int | None = None,
    side: OfferSide | None = None,
) -> Outcome[ResolvedOfferSpec]:
    """オファー枠（ルート/子）の作成仕様を、省略時の継承・自動算出ルールに従って解決する。net_delta は 0 で始まる。"""
    parent = parent_chain[-1] if parent_chain else None
    ok_s, resolved_side = resolve_offer_side(parent, side)
    if not ok_s or isinstance(resolved_side, Failure):
        assert isinstance(resolved_side, Failure)
        return False, resolved_side
    ok_c, caps = _resolve_create_caps(
        side=resolved_side, parent=parent, seller_units=seller_units, min_delta=min_delta, max_delta=max_delta
    )
    if not ok_c or isinstance(caps, Failure):
        assert isinstance(caps, Failure)
        return False, caps
    new_min, new_max = caps
    raw_auction = (parent.auction if parent is not None else False) if auction is None else auction
    ok_a, resolved_auction = _check_auction(parent_chain, resolved_side, raw_auction)
    if not ok_a or isinstance(resolved_auction, Failure):
        assert isinstance(resolved_auction, Failure)
        return False, resolved_auction

    if resolved_side == SIDE_SELL:
        units_specified = -new_min if new_min is not None else None
    elif resolved_side == SIDE_BUY:
        units_specified = new_max
    else:
        units_specified = None
    parent_eff = _parent_effective_units(parent_chain, seller_units, seller_cash) if parent_chain else None
    ok_p, resolved_price = _resolve_create_price(
        side=resolved_side,
        parent_chain=parent_chain,
        parent_eff=parent_eff,
        units_specified=units_specified,
        unit_price=unit_price,
        max_unit_price=max_unit_price,
    )
    if not ok_p or isinstance(resolved_price, Failure):
        assert isinstance(resolved_price, Failure)
        return False, resolved_price

    raw_target = (parent.target if parent is not None else PUBLIC_TARGET) if target is None else target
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

    return True, ResolvedOfferSpec(
        new_min, new_max, 0, resolved_price, resolved_target, resolved_exp, resolved_auction, resolved_side
    )


def resolve_offer_frame_edit(
    *,
    frame: OfferFrame,
    parent_chain: Sequence[OfferFrame] | None,
    seller: int,
    now: float,
    min_delta: int | None,
    max_delta: int | None,
    unit_price: int | None,
    target: OfferTarget | None,
    expiration: float | None,
    auction: bool | None = None,
    max_unit_price: int | None = None,
) -> Outcome[ResolvedOfferSpec]:
    """既存オファー枠の編集仕様を検証・解決する（None の項目は現在値を維持。net_delta はリセットせず維持する）。"""
    ok_c, caps = _resolve_edit_caps(frame, min_delta, max_delta)
    if not ok_c or isinstance(caps, Failure):
        assert isinstance(caps, Failure)
        return False, caps
    new_min, new_max = caps
    raw_auction = frame.auction if auction is None else auction
    ok_a, resolved_auction = _check_auction(parent_chain, frame.side, raw_auction)
    if not ok_a or isinstance(resolved_auction, Failure):
        assert isinstance(resolved_auction, Failure)
        return False, resolved_auction

    resolved_price = frame.unit_price if unit_price is None else unit_price
    if frame.side in (SIDE_BAND, SIDE_BAND_ABS):
        resolved_price = None
    elif resolved_price is not None and resolved_price < 0:
        return False, fail("kyosai_bad_price")
    if max_unit_price is not None and resolved_price is not None and resolved_price > max_unit_price:
        return False, fail("p2p_pair_limit", limit=max_unit_price, used=0, amount=resolved_price)

    ok_t, resolved_target = _validate_target(seller, frame.target if target is None else target)
    if not ok_t or isinstance(resolved_target, Failure):
        assert isinstance(resolved_target, Failure)
        return False, resolved_target

    parent_exp = parent_chain[-1].expiration if parent_chain else None
    ok_e, resolved_exp = _validate_expiration(now, frame.expiration if expiration is None else expiration, parent_exp)
    if not ok_e or isinstance(resolved_exp, Failure):
        assert isinstance(resolved_exp, Failure)
        return False, resolved_exp

    return True, ResolvedOfferSpec(
        new_min, new_max, frame.net_delta, resolved_price, resolved_target, resolved_exp, resolved_auction, frame.side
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
    sell_caps: Mapping[int, int],
    chain_ids: tuple[int, ...],
    buy_room: Mapping[int, int] | None,
    cash_map: Mapping[int, int] | None,
) -> int:
    cap = w.rem
    if chain_ids:
        cap = min(cap, min((sell_caps.get(nid, 0) for nid in chain_ids), default=0))
    if w.bid.unit_price > 0 and buy_room is not None:
        cap = min(cap, max(0, buy_room.get(w.bid.bidder, 0)) // w.bid.unit_price)
    if cash_map is not None and w.standby and w.bid.unit_price > 0:
        cap = min(cap, max(0, cash_map.get(w.bid.bidder, 0)) // w.bid.unit_price)
    return max(0, cap)


def _band_sell_bid_cap(
    w: _BandWorkBid,
    buy_caps: Mapping[int, int],
    chain_ids: tuple[int, ...],
    transferable: Mapping[int, int] | None,
    sell_room: Mapping[int, int] | None,
) -> int:
    cap = w.rem
    if chain_ids:
        cap = min(cap, min((buy_caps.get(nid, 0) for nid in chain_ids), default=0))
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
    """片側の枠を消費した分、反対側の枠余白（net_delta 変化の反対方向）を同量だけ戻す。"""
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
) -> BandNettingResult:
    """両建て band 競り盤の締切同時ネッティング精算（#239 Phase B。順序不変・可換）。

    band の net_delta は [L, U] に収まるよう node_sell_caps / node_buy_caps（バンド自身と全祖先を含む各ノードの
    残り枠）で表現されている前提。処理順:
    1. active の買い入札（高単価・先着順）と active の売り入札（安単価・先着順）をペアで同時相殺する。
       ペアは net_delta も保有口数 H も不変なので、子枠の個別上限・ペア日次上限・カタギ・売り手の譲渡可能口数・
       オーナーのネットキャッシュ（cash + bid_total - fee_owner - ask_total >= 0）が満たされる限り H=0 でも約定する
       （手数料は両脚それぞれにかかり、買い脚（オーナーが売る側）はオーナー負担・売り脚は売り手負担）
    2. ペア相殺後に余った片側の active 入札を、band の売り/買い余枠・保有 H・総口数-H・オーナー残高・子枠上限の
       範囲で価格・先着順に約定する
    3. standby（返金/ロック解除済み）もその時点の残高・譲渡可能口数・カタギ・ペア上限で遅延評価し、
       まず残存ペア相殺分を、続いてバンド余白分を約定する
    """
    sell_caps = dict(node_sell_caps)
    buy_caps = dict(node_buy_caps)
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

    def chain_cap(caps: Mapping[int, int], chain_ids: tuple[int, ...]) -> int:
        return min((caps.get(nid, 0) for nid in chain_ids), default=0)

    def consume(
        caps: dict[int, int],
        other_caps: dict[int, int],
        consumed: dict[int, int],
        chain_ids: tuple[int, ...],
        units: int,
    ) -> None:
        _shift_band_caps(caps, other_caps, chain_ids, units, total_units)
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
            buy_cap = _band_buy_bid_cap(b, sell_caps, b_only, buy_room, cash_map)
            if buy_cap <= 0:
                i += 1
                continue
            sell_cap = _band_sell_bid_cap(s, buy_caps, s_only, transferable, sell_room)
            if sell_cap <= 0:
                j += 1
                continue
            won = _owner_cash_limited_pair_units(cash, b.bid.unit_price, s.bid.unit_price, min(buy_cap, sell_cap))
            if won <= 0:
                break  # buy_cap > 0 かつ sell_cap > 0 なので確実にオーナーのネットキャッシュ制約（以降のペアはさらに不利）
            b.rem -= won
            s.rem -= won
            _shift_band_caps(sell_caps, buy_caps, b_only, won, total_units)
            _shift_band_caps(buy_caps, sell_caps, s_only, won, total_units)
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
            cap = min(w.rem, chain_cap(sell_caps, w.bid.chain_ids), holdings)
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
            cap = min(w.rem, chain_cap(buy_caps, w.bid.chain_ids), total_units - holdings)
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
