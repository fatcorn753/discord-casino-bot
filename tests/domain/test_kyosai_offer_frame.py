"""帝愛共済（#193）オファー枠 Composite モデル・継承・自動算出・フォールバックの純粋ドメインテスト。"""

import pytest

from domain import kyosai
from domain.errors import Failure
from domain.ports.contracts import KyosaiOfferFrameRow, OfferFrame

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
        },
    ]
    forest = kyosai.build_offer_forest(rows, NOW)
    assert [f.id for f in forest] == [3]
    assert kyosai.find_frame_chain(forest, 2, NOW) is None
