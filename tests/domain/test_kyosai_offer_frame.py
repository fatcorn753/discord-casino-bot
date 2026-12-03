"""帝愛共済（#193）オファー枠 Composite モデル・継承・自動算出・フォールバックの純粋ドメインテスト。"""

import pytest

from domain import kyosai
from domain.errors import Failure
from domain.ports.contracts import KyosaiDepthQuote, KyosaiOfferFrameRow, OfferFrame, OfferSide

NOW = 1_700_000_000.0
HOUR = 3600.0
A, B, C = 1, 2, 3


def _frame(
    fid: int,
    *,
    seller: int = A,
    units: int = 10,
    unit_price: int = 1_000,
    target: kyosai.OfferTarget = kyosai.PUBLIC_TARGET,
    expiration: float = NOW + 24 * HOUR,
    parent_id: int | None = None,
    children: tuple[OfferFrame, ...] = (),
    auction: bool = False,
) -> OfferFrame:
    return OfferFrame(
        id=fid,
        seller=seller,
        units=units,
        unit_price=unit_price,
        target=target,
        expiration=expiration,
        parent_id=parent_id,
        children=children,
        auction=auction,
    )


def test_leaf_only_visibility_and_zero_child_fallback():
    # 公開親枠 + 12h限定の子枠（B宛て）
    child_b = _frame(2, units=5, unit_price=800, target=kyosai.user_target(B), expiration=NOW + 12 * HOUR, parent_id=1)
    public_parent = _frame(1, units=10, unit_price=1_000, target=kyosai.PUBLIC_TARGET, children=(child_b,))

    # 子枠が生きている間は親枠は一切表示されず、子枠は B だけに表示される
    assert public_parent.collect_buyable_leaves(B, 10, NOW) == [(child_b, 5)]
    assert public_parent.collect_buyable_leaves(C, 10, NOW) == []

    # 12h 経過して子枠が期限切れになると、公開親枠が末端として自動フォールバック復活する
    later = NOW + 12 * HOUR + 1
    assert public_parent.collect_buyable_leaves(C, 10, later) == [(public_parent, 10)]
    assert public_parent.collect_buyable_leaves(B, 10, later) == [(public_parent, 10)]

    # 非公開親枠は子枠0件になっても非表示を維持する
    priv_child = _frame(
        4, units=3, unit_price=900, target=kyosai.user_target(B), expiration=NOW + 6 * HOUR, parent_id=3
    )
    priv_parent = _frame(3, units=10, unit_price=1_000, target=kyosai.PRIVATE_TARGET, children=(priv_child,))
    assert priv_parent.collect_buyable_leaves(B, 10, NOW) == [(priv_child, 3)]
    assert priv_parent.collect_buyable_leaves(B, 10, NOW + 6 * HOUR + 1) == []
    assert priv_parent.collect_buyable_leaves(C, 10, NOW + 6 * HOUR + 1) == []


def test_nested_effective_units_and_dynamic_seller_holdings_cap():
    grandchild = _frame(3, units=8, unit_price=700, target=kyosai.user_target(B), parent_id=2)
    child = _frame(2, units=6, unit_price=800, target=kyosai.PRIVATE_TARGET, parent_id=1, children=(grandchild,))
    root = _frame(1, units=10, unit_price=1_000, target=kyosai.PRIVATE_TARGET, children=(child,))

    # min(grandchild=8, child=6, root=10, seller=9) == 6
    assert root.collect_buyable_leaves(B, 9, NOW) == [(grandchild, 6)]
    # 他取引で保有口数が 4 に減った場合は実効上限も動的に 4 へ縮む
    assert root.collect_buyable_leaves(B, 4, NOW) == [(grandchild, 4)]
    assert root.collect_buyable_leaves(B, 0, NOW) == []
    # 出品者本人には提示されない
    assert root.collect_buyable_leaves(A, 10, NOW) == []


def test_auto_unit_price_rounds_up_and_guards_invalid_units():
    assert kyosai.auto_unit_price(10, 1_000, 5) == 2_000
    assert kyosai.auto_unit_price(10, 100, 3) == 334  # ceil(1000 / 3)
    assert kyosai.auto_unit_price(4, 1_000, 2) == 2_000
    assert kyosai.auto_unit_price(10, 0, 3) == 0
    with pytest.raises(ValueError):
        kyosai.auto_unit_price(10, 100, 0)


def test_resolve_offer_frame_spec_omission_inheritance_and_rejections():
    # ルート: 相手省略は非公開、口数省略は保有口数、期限省略は OFFER_HOURS、単価省略は拒否
    ok, root_err = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=10,
        now=NOW,
        parent=None,
        parent_effective_units=None,
        units=None,
        unit_price=None,
        target=None,
        expiration=None,
    )
    assert not ok and isinstance(root_err, Failure) and root_err.code == "kyosai_frame_price_required"

    ok, root_spec = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=10,
        now=NOW,
        parent=None,
        parent_effective_units=None,
        units=None,
        unit_price=1_000,
        target=None,
        expiration=None,
    )
    assert ok and not isinstance(root_spec, Failure)
    assert root_spec.units == 10
    assert root_spec.unit_price == 1_000
    assert root_spec.target == kyosai.PRIVATE_TARGET
    assert root_spec.expiration == pytest.approx(NOW + kyosai.OFFER_HOURS * HOUR)

    parent = _frame(1, units=10, unit_price=1_000, target=kyosai.user_target(B), expiration=NOW + 12 * HOUR)

    # 子枠で口数・単価・相手・期限すべて省略 -> すべて親から継承
    ok, c1 = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=6,
        now=NOW,
        parent=parent,
        parent_effective_units=6,
        units=None,
        unit_price=None,
        target=None,
        expiration=None,
    )
    assert ok and not isinstance(c1, Failure)
    assert (c1.units, c1.unit_price, c1.target, c1.expiration) == (6, 1_000, kyosai.user_target(B), parent.expiration)

    # 子枠で口数指定・単価省略 -> (親実効残口数 × 親単価) ÷ 指定口数 を自動算出
    ok, c2 = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=6,
        now=NOW,
        parent=parent,
        parent_effective_units=6,
        units=4,
        unit_price=None,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 6 * HOUR,
    )
    assert ok and not isinstance(c2, Failure)
    assert c2.units == 4 and c2.unit_price == 1_500 and c2.target == kyosai.PUBLIC_TARGET

    # 親枠残口数超えは拒否
    ok, over_u = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=10,
        now=NOW,
        parent=parent,
        parent_effective_units=6,
        units=7,
        unit_price=1_000,
        target=None,
        expiration=None,
    )
    assert not ok and isinstance(over_u, Failure) and over_u.code == "kyosai_frame_units_exceeded"

    # 親枠の有効期限超えは拒否
    ok, over_e = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=10,
        now=NOW,
        parent=parent,
        parent_effective_units=6,
        units=2,
        unit_price=1_000,
        target=None,
        expiration=parent.expiration + 1,
    )
    assert not ok and isinstance(over_e, Failure) and over_e.code == "kyosai_frame_expiration_exceeds_parent"

    # 自分自身・帝愛宛ては拒否
    for bad_uid in (A, kyosai.HOUSE):
        ok, bad_t = kyosai.resolve_offer_frame_spec(
            seller=A,
            seller_units=10,
            now=NOW,
            parent=None,
            parent_effective_units=None,
            units=2,
            unit_price=1_000,
            target=kyosai.user_target(bad_uid),
            expiration=None,
        )
        assert not ok and isinstance(bad_t, Failure) and bad_t.code == "kyosai_bad_buyer"


def test_build_offer_forest_excludes_expired_parents_and_their_children():
    rows: list[KyosaiOfferFrameRow] = [
        {
            "id": 1,
            "guild_id": 10,
            "seller": A,
            "parent_id": None,
            "units": 10,
            "unit_price": 100,
            "target_kind": "private",
            "target_user_id": None,
            "expiration": NOW - 1,  # 親が失効
            "status": "active",
            "created_at": NOW - 100,
            "auction": 0,
            "side": "sell",
        },
        {
            "id": 2,
            "guild_id": 10,
            "seller": A,
            "parent_id": 1,
            "units": 5,
            "unit_price": 100,
            "target_kind": "public",
            "target_user_id": None,
            "expiration": NOW + 100,
            "status": "active",
            "created_at": NOW - 50,
            "auction": 0,
            "side": "sell",
        },
        {
            "id": 3,
            "guild_id": 10,
            "seller": A,
            "parent_id": None,
            "units": 4,
            "unit_price": 200,
            "target_kind": "public",
            "target_user_id": None,
            "expiration": NOW + 500,
            "status": "active",
            "created_at": NOW - 10,
            "auction": 1,
            "side": "sell",
        },
    ]
    forest = kyosai.build_offer_forest(rows, NOW)
    assert [f.id for f in forest] == [3]
    assert forest[0].auction is True
    assert kyosai.find_frame_chain(forest, 2, NOW) is None


def test_auction_flag_inheritance_override_and_auto_start_price():
    # ルート省略時は auction=False
    ok, root = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=10,
        now=NOW,
        parent=None,
        parent_effective_units=None,
        units=10,
        unit_price=100,
        target=None,
        expiration=None,
    )
    assert ok and not isinstance(root, Failure) and root.auction is False

    # 親が auction=True なら子で省略しても auction=True を継承
    auc_parent = _frame(1, units=10, unit_price=100, target=kyosai.PRIVATE_TARGET, auction=True)
    ok_c1, c1 = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=10,
        now=NOW,
        parent=auc_parent,
        parent_effective_units=10,
        units=None,
        unit_price=None,
        target=kyosai.user_target(B),
        expiration=None,
    )
    assert ok_c1 and not isinstance(c1, Failure) and c1.auction is True and c1.unit_price == 100

    # 親=競り / 子=定価（即決バイアウト）の明示上書きと単価自動算出 (10*100)/4 = 250
    ok_c2, c2 = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=10,
        now=NOW,
        parent=auc_parent,
        parent_effective_units=10,
        units=4,
        unit_price=None,
        target=kyosai.user_target(B),
        expiration=None,
        auction=False,
    )
    assert ok_c2 and not isinstance(c2, Failure) and c2.auction is False and c2.unit_price == 250

    # 親=定価 / 子=競り で単価省略時は (親残口数 × 親単価) ÷ 指定口数 を開始単価にする
    fixed_parent = _frame(2, units=8, unit_price=150, target=kyosai.PUBLIC_TARGET, auction=False)
    ok_c3, c3 = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=8,
        now=NOW,
        parent=fixed_parent,
        parent_effective_units=8,
        units=3,
        unit_price=None,
        target=kyosai.PUBLIC_TARGET,
        expiration=None,
        auction=True,
    )
    assert ok_c3 and not isinstance(c3, Failure) and c3.auction is True and c3.unit_price == 400


def test_auction_parent_child_topologies_integrated_buyout_and_fixed_parent():
    # 1) 公開競り + 子枠（バイアウト定価 + 限定競り子枠）の並立
    buyout_b = _frame(
        2, units=4, unit_price=500, target=kyosai.user_target(B), expiration=NOW + 12 * HOUR, parent_id=1, auction=False
    )
    vip_auc_c = _frame(
        3, units=6, unit_price=150, target=kyosai.user_target(C), expiration=NOW + 12 * HOUR, parent_id=1, auction=True
    )
    pub_auc_root = _frame(
        1,
        units=10,
        unit_price=200,
        target=kyosai.PUBLIC_TARGET,
        children=(buyout_b, vip_auc_c),
        auction=True,
    )

    # B には公開親競り(#1)と即決バイアウト(#2)の両方が提示される
    offers_b = pub_auc_root.collect_available_offers(B, 10, NOW)
    assert [
        (o.frame.id, o.board.id if o.board else None, o.buyout_of.id if o.buyout_of else None) for o in offers_b
    ] == [
        (1, 1, None),
        (2, None, 1),
    ]
    # C には公開親競り(#1)と親競り#1に統合された子枠(#3)の両方が提示される
    offers_c = pub_auc_root.collect_available_offers(C, 10, NOW)
    assert [(o.frame.id, o.board.id if o.board else None, o.effective_units) for o in offers_c] == [
        (1, 1, 10),
        (3, 1, 6),
    ]

    # 2) 非公開親競り + 子競り0個なら非表示、子競り追加で親盤に統合
    priv_auc_empty = _frame(10, units=10, unit_price=100, target=kyosai.PRIVATE_TARGET, auction=True)
    assert priv_auc_empty.collect_available_offers(B, 10, NOW) == []

    # 3) 親=定価 / 子=競り は親が非表示になり、子競り失効後に親定価がフォールバック復活
    child_auc = _frame(
        21, units=5, unit_price=200, target=kyosai.PUBLIC_TARGET, expiration=NOW + 6 * HOUR, parent_id=20, auction=True
    )
    fixed_root = _frame(20, units=10, unit_price=300, target=kyosai.PUBLIC_TARGET, children=(child_auc,), auction=False)
    during = fixed_root.collect_available_offers(B, 10, NOW)
    assert len(during) == 1 and during[0].frame.id == 21 and during[0].board is child_auc
    after = fixed_root.collect_available_offers(B, 10, NOW + 6 * HOUR + 1)
    assert len(after) == 1 and after[0].frame.id == 20 and after[0].board is None


def test_pure_multi_unit_bid_allocation_outbid_and_fifo():
    node_caps = {1: 10, 2: 5, 3: 8}
    bids = [
        kyosai.AuctionBidInput(1, B, 200, 5, (1, 2)),
        kyosai.AuctionBidInput(2, C, 200, 6, (1, 3)),
        kyosai.AuctionBidInput(3, 4, 150, 4, (1,)),
    ]
    # 200@5 (FIFO先着で5口) + 200@6 (残5口に部分約定) で枠1(10口)が埋まり、150@4 は即時落選確定
    assert kyosai.min_required_bid_price(100, (1,), node_caps, bids) == 201
    assert kyosai.find_outbid_ids(node_caps, bids) == [3]

    allocs, consumed = kyosai.allocate_auction_bids(
        seller_units=8,
        node_caps=node_caps,
        active_bids=bids,
    )
    by_id = {a.bid_id: a for a in allocs}
    assert by_id[1].won_units == 5 and by_id[1].refund_amount == 0 and by_id[1].status == "won"
    assert by_id[2].won_units == 3 and by_id[2].refund_amount == 3 * 200 and by_id[2].status == "partial"
    assert by_id[3].won_units == 0 and by_id[3].refund_amount == 4 * 150 and by_id[3].status == "lost"
    assert consumed == {1: 8, 2: 5, 3: 3}


# ----------------------------- 気配板（#252） ----------------------------- #
def _quote(side: OfferSide, unit_price: int, units: int, owner: int = A, frame_id: int = 0) -> KyosaiDepthQuote:
    return {"frame_id": frame_id, "owner": owner, "side": side, "unit_price": unit_price, "units": units}


def test_depth_board_sums_units_per_price_and_orders_each_side_from_the_best():
    quotes = [
        _quote("sell", 1_100, 30),
        _quote("sell", 1_050, 15, owner=B),
        _quote("sell", 1_050, 5),
        _quote("buy", 900, 40, owner=B),
        _quote("buy", 950, 10, owner=C),
        _quote("buy", 950, 5, owner=B),
        _quote("buy", 800, 0, owner=C),  # 実効 0口 は数えない
    ]
    board = kyosai.depth_board(quotes, B)
    assert [(lv.unit_price, lv.units, lv.mine) for lv in board.asks] == [(1_050, 20, True), (1_100, 30, False)]
    assert [(lv.unit_price, lv.units, lv.mine) for lv in board.bids] == [(950, 15, True), (900, 40, True)]
    assert board.spread() == 100


def test_depth_board_keeps_only_top_levels_per_side():
    quotes = [_quote("sell", p, 1) for p in range(100, 200, 10)] + [_quote("buy", p, 1) for p in range(10, 100, 10)]
    board = kyosai.depth_board(quotes, C, levels=3)
    assert [lv.unit_price for lv in board.asks] == [100, 110, 120]
    assert [lv.unit_price for lv in board.bids] == [90, 80, 70]
    assert len(kyosai.depth_board(quotes, C).asks) == kyosai.DEPTH_LEVELS


def test_depth_board_with_one_or_both_sides_empty_has_no_spread():
    only_sell = kyosai.depth_board([_quote("sell", 500, 3)], C)
    assert only_sell.bids == () and only_sell.spread() is None
    empty = kyosai.depth_board([], C)
    assert empty.asks == () and empty.bids == () and empty.spread() is None
