"""帝愛共済（#193・#255 v15）オファー枠 Composite モデル・符号付き相対バンド・継承・自動算出・フォールバックの純粋ドメインテスト。"""

import pytest

from domain import kyosai
from domain.errors import Failure
from domain.ports.contracts import KyosaiDepthQuote, KyosaiOfferFrameRow, OfferFrame, OfferSide

NOW = 1_700_000_000.0
HOUR = 3600.0
A, B, C = 1, 2, 3
TOTAL = kyosai.TOTAL_UNITS


def _frame(
    fid: int,
    *,
    seller: int = A,
    side: OfferSide = "sell",
    min_delta: int | None = -10,
    max_delta: int | None = 0,
    net_delta: int = 0,
    unit_price: int | None = 1_000,
    target: kyosai.OfferTarget = kyosai.PUBLIC_TARGET,
    expiration: float = NOW + 24 * HOUR,
    parent_id: int | None = None,
    children: tuple[OfferFrame, ...] = (),
    auction: bool = False,
) -> OfferFrame:
    return OfferFrame(
        id=fid,
        seller=seller,
        min_delta=min_delta,
        max_delta=max_delta,
        net_delta=net_delta,
        unit_price=unit_price,
        target=target,
        expiration=expiration,
        parent_id=parent_id,
        children=children,
        auction=auction,
        side=side,
    )


def _row(
    fid: int,
    *,
    seller: int = A,
    parent_id: int | None = None,
    side: OfferSide = "sell",
    min_delta: int | None = -10,
    max_delta: int | None = 0,
    net_delta: int = 0,
    unit_price: int | None = 100,
    target_kind: str = "public",
    target_user_id: int | None = None,
    expiration: float = NOW + 100,
    status: str = "active",
    auction: int = 0,
) -> KyosaiOfferFrameRow:
    return {
        "id": fid,
        "guild_id": 10,
        "seller": seller,
        "parent_id": parent_id,
        "min_delta": min_delta,
        "max_delta": max_delta,
        "net_delta": net_delta,
        "unit_price": unit_price,
        "target_kind": target_kind,  # type: ignore[typeddict-item]
        "target_user_id": target_user_id,
        "expiration": expiration,
        "status": status,
        "created_at": NOW - 100,
        "auction": auction,
        "side": side,
    }


# ----------------------------- 実効口数（チェーンの区間積集合＋物理制約） ----------------------------- #
def test_chain_caps_and_effective_units_follow_signed_bands():
    root = _frame(1, min_delta=-50, max_delta=0, net_delta=-10)  # 10口売れた売りバンド
    band = _frame(2, side="band", min_delta=-20, max_delta=20, net_delta=-10, unit_price=None, parent_id=1)
    buy_child = _frame(3, side="buy", min_delta=0, max_delta=10, net_delta=0, unit_price=90, parent_id=2)
    chain_sb = [root, band]
    chain = [root, band, buy_child]
    # 売り側（buy子を含まない）: min(50-10, 20-10)=10。買い側: min(0-(-10)=10, 20-(-10)=30, 10-0)=10
    assert kyosai.chain_sell_cap(chain_sb) == 10
    assert kyosai.chain_buy_cap(chain) == 10
    # buy 子は min_delta=0 なので売り側には 0 しか流れない（買い枠を通しては売れない）
    assert kyosai.chain_sell_cap(chain) == 0
    assert kyosai.effective_sell_units(chain_sb, holdings=7) == 7
    assert kyosai.effective_sell_units(chain_sb, holdings=100) == 10
    # eff_buy = min(TOTAL-H, 残高//単価, 10)。H=0・残高無限なら 10
    assert kyosai.effective_buy_units(chain, holdings=0, cash=10**9, unit_price=90) == 10
    assert kyosai.effective_buy_units(chain, holdings=0, cash=180, unit_price=90) == 2
    assert kyosai.effective_buy_units(chain, holdings=TOTAL - 5, cash=10**9, unit_price=90) == 5
    assert kyosai.effective_buy_units(chain, holdings=0, cash=0, unit_price=0) == 10  # 単価0なら残高で縮めない


def test_chain_caps_without_band_bounds_delegate_to_total_units():
    delegated = _frame(1, min_delta=None, max_delta=None, net_delta=-3, unit_price=None, side="band")
    leaf = _frame(2, side="sell", min_delta=None, max_delta=0, net_delta=-3, parent_id=1)
    chain = [delegated, leaf]
    assert kyosai.chain_sell_cap(chain) == TOTAL  # min_delta がなければ総口数扱い
    assert kyosai.chain_buy_cap(chain) == 3  # max_delta=0 の売り枠は 0-(-3)=3 が買い戻し上限
    assert kyosai.effective_sell_units(chain, holdings=8) == 8


# ----------------------------- collect_available_offers ----------------------------- #
def test_leaf_only_visibility_band_never_exposed_and_zero_child_fallback():
    # 公開売り親（5口売れて net_delta=-5）+ 12h限定の買い子枠（B宛て）
    child_b = _frame(
        2,
        side="buy",
        min_delta=0,
        max_delta=5,
        unit_price=800,
        target=kyosai.user_target(B),
        expiration=NOW + 12 * HOUR,
        parent_id=1,
    )
    public_parent = _frame(1, min_delta=-10, max_delta=0, net_delta=-5, unit_price=1_000, children=(child_b,))

    # 子枠がある間は親枠は提示されず、買い子枠は B だけに提示される（親の売り分 5 口まで買い戻せる）
    offers = public_parent.collect_available_offers(B, 10, NOW, total_units=TOTAL, owner_cash=10**9)
    assert [(o.frame.id, o.effective_units) for o in offers] == [(2, 5)]
    assert public_parent.collect_available_offers(C, 10, NOW, total_units=TOTAL, owner_cash=10**9) == []

    # 12h 経過して子枠が期限切れになると、公開売り親枠が末端としてフォールバック復活する
    later = NOW + 12 * HOUR + 1
    got = public_parent.collect_available_offers(C, 10, later, total_units=TOTAL, owner_cash=10**9)
    assert [(o.frame.id, o.effective_units) for o in got] == [(1, 5)]

    # バンドは子枠が 0 件でも半板へ露出しない
    band = _frame(3, side="band", min_delta=-10, max_delta=10, unit_price=None)
    assert band.collect_available_offers(B, 10, NOW, total_units=TOTAL) == []


def test_collect_narrows_sell_and_buy_caps_simultaneously_through_band():
    # sell [-50, 0] が 10 口売れて net_delta=-10 の木に、band [-20,+20] とその下の buy 子枠
    buy_child = _frame(3, side="buy", min_delta=0, max_delta=10, net_delta=0, unit_price=90, parent_id=2)
    band = _frame(
        2, side="band", min_delta=-20, max_delta=20, net_delta=-10, unit_price=None, parent_id=1, children=(buy_child,)
    )
    root = _frame(1, min_delta=-50, max_delta=0, net_delta=-10, unit_price=100, children=(band,))
    offers = root.collect_available_offers(B, 100, NOW, total_units=TOTAL, owner_cash=10**9)
    # buy 子枠の実効 = min(TOTAL-100, 残高//90, root買い残 0-(-10)=10, band買い残 20-(-10)=30, 子 10-0=10) = 10
    assert [(o.frame.id, o.effective_units) for o in offers] == [(3, 10)]
    # 子の max_delta=0 なら買い戻し上限は子自身が 0 になる
    buy_zero = _frame(3, side="buy", min_delta=0, max_delta=0, net_delta=0, unit_price=90, parent_id=2)
    band2 = _frame(
        2, side="band", min_delta=-20, max_delta=20, net_delta=-10, unit_price=None, parent_id=1, children=(buy_zero,)
    )
    root2 = _frame(1, min_delta=-50, max_delta=0, net_delta=-10, unit_price=100, children=(band2,))
    assert root2.collect_available_offers(B, 100, NOW, total_units=TOTAL, owner_cash=10**9) == []


def test_nested_effective_units_and_dynamic_seller_holdings_cap():
    grandchild = _frame(3, min_delta=-8, max_delta=0, unit_price=700, target=kyosai.user_target(B), parent_id=2)
    child = _frame(2, min_delta=-6, max_delta=0, unit_price=800, parent_id=1, children=(grandchild,))
    root = _frame(1, min_delta=-10, max_delta=0, unit_price=1_000, children=(child,))

    # min(grandchild残 8, child残 6, root残 10, 保有 9) == 6
    assert root.collect_buyable_leaves(B, 9, NOW, total_units=TOTAL) == [(grandchild, 6)]
    # 他取引で保有口数が 4 に減った場合は実効上限も動的に 4 へ縮む
    assert root.collect_buyable_leaves(B, 4, NOW, total_units=TOTAL) == [(grandchild, 4)]
    assert root.collect_buyable_leaves(B, 0, NOW, total_units=TOTAL) == []
    # 出品者本人には提示されない
    assert root.collect_buyable_leaves(A, 10, NOW, total_units=TOTAL) == []


def test_auto_unit_price_rounds_up_and_guards_invalid_units():
    assert kyosai.auto_unit_price(10, 1_000, 5) == 2_000
    assert kyosai.auto_unit_price(10, 100, 3) == 334  # ceil(1000 / 3)
    assert kyosai.auto_unit_price(4, 1_000, 2) == 2_000
    assert kyosai.auto_unit_price(10, 0, 3) == 0
    with pytest.raises(ValueError):
        kyosai.auto_unit_price(10, 100, 0)


# ----------------------------- 作成仕様の解決 ----------------------------- #
def test_resolve_offer_frame_spec_root_defaults_and_band_validation():
    # ルート: target 省略は全員公開、期限省略は OFFER_HOURS、単価省略は拒否
    ok, root_err = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=10,
        seller_cash=0,
        now=NOW,
        parent_chain=None,
        min_delta=-5,
        max_delta=0,
        unit_price=None,
        target=None,
        expiration=None,
    )
    assert not ok and isinstance(root_err, Failure) and root_err.code == "kyosai_frame_price_required"

    ok, root_spec = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=10,
        seller_cash=0,
        now=NOW,
        parent_chain=None,
        min_delta=None,
        max_delta=None,
        unit_price=1_000,
        target=None,
        expiration=None,
    )
    assert ok and not isinstance(root_spec, Failure)
    # 売りルートの口数省略は保有口数（10）。保有 0 なら総口数
    assert root_spec.min_delta == -10 and root_spec.max_delta == 0 and root_spec.net_delta == 0
    assert root_spec.target == kyosai.PUBLIC_TARGET
    assert root_spec.expiration == pytest.approx(NOW + kyosai.OFFER_HOURS * HOUR)
    ok0, spec0 = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=0,
        seller_cash=0,
        now=NOW,
        parent_chain=None,
        min_delta=None,
        max_delta=None,
        unit_price=1_000,
        target=None,
        expiration=None,
    )
    assert ok0 and not isinstance(spec0, Failure) and spec0.min_delta == -TOTAL

    # buy ルートの口数省略は総口数。作成時の保有チェックはしない
    ok_b, buy_spec = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=10,
        seller_cash=0,
        now=NOW,
        parent_chain=None,
        min_delta=None,
        max_delta=None,
        unit_price=100,
        target=None,
        expiration=None,
        side=kyosai.SIDE_BUY,
    )
    assert ok_b and not isinstance(buy_spec, Failure) and buy_spec.min_delta == 0 and buy_spec.max_delta == TOTAL

    # band: L, U 両方必須、範囲は -TOTAL..TOTAL で L<=U
    ok_bb, bb = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=10,
        seller_cash=0,
        now=NOW,
        parent_chain=None,
        min_delta=-20,
        max_delta=20,
        unit_price=None,
        target=None,
        expiration=None,
        side=kyosai.SIDE_BAND,
    )
    assert ok_bb and not isinstance(bb, Failure)
    assert (
        bb.side == "band" and bb.min_delta == -20 and bb.max_delta == 20 and bb.unit_price is None and bb.net_delta == 0
    )
    for bad_min, bad_max in ((None, 10), (-20, None), (10, -10), (-TOTAL - 1, 0), (0, TOTAL + 1)):
        ok_x, why_x = kyosai.resolve_offer_frame_spec(
            seller=A,
            seller_units=10,
            seller_cash=0,
            now=NOW,
            parent_chain=None,
            min_delta=bad_min,
            max_delta=bad_max,
            unit_price=None,
            target=None,
            expiration=None,
            side=kyosai.SIDE_BAND,
        )
        assert not ok_x and isinstance(why_x, Failure)
        assert why_x.code in ("kyosai_frame_band_required", "kyosai_bad_band")

    # sell の口数は 1..TOTAL（作成時の保有チェックなし）。0 や TOTAL+1 は拒否
    for bad_min in (0, -TOTAL - 1):
        ok_s, why_s = kyosai.resolve_offer_frame_spec(
            seller=A,
            seller_units=0,
            seller_cash=0,
            now=NOW,
            parent_chain=None,
            min_delta=bad_min,
            max_delta=None,
            unit_price=100,
            target=None,
            expiration=None,
            side=kyosai.SIDE_SELL,
        )
        assert not ok_s and isinstance(why_s, Failure) and why_s.code == "kyosai_bad_units"


def test_resolve_offer_frame_spec_child_inheritance_price_rules_and_nesting():
    parent = _frame(
        1, min_delta=-10, max_delta=0, unit_price=1_000, target=kyosai.user_target(B), expiration=NOW + 12 * HOUR
    )

    # 子枠で区間・単価・相手・期限すべて省略 -> すべて親から継承（売り子は親委譲 min_delta=None）
    ok, c1 = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=6,
        seller_cash=0,
        now=NOW,
        parent_chain=[parent],
        min_delta=None,
        max_delta=None,
        unit_price=None,
        target=None,
        expiration=None,
        side=kyosai.SIDE_SELL,
    )
    assert ok and not isinstance(c1, Failure)
    assert c1.min_delta is None and c1.max_delta == 0 and c1.unit_price == 1_000
    assert c1.target == kyosai.user_target(B) and c1.expiration == parent.expiration

    # 子枠で口数指定・単価省略 -> (親実効残口数 × 親単価) ÷ 指定口数 を自動算出（親実効 = min(保有6, 10)=6）
    ok, c2 = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=6,
        seller_cash=0,
        now=NOW,
        parent_chain=[parent],
        min_delta=-4,
        max_delta=None,
        unit_price=None,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 6 * HOUR,
        side=kyosai.SIDE_SELL,
    )
    assert ok and not isinstance(c2, Failure)
    assert c2.min_delta == -4 and c2.unit_price == 1_500 and c2.target == kyosai.PUBLIC_TARGET

    # 任意ネスト: 売り親の下に買い子・バンド子を作れる
    ok_buy, c3 = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=6,
        seller_cash=0,
        now=NOW,
        parent_chain=[parent],
        min_delta=None,
        max_delta=4,
        unit_price=200,
        target=None,
        expiration=None,
        side=kyosai.SIDE_BUY,
    )
    assert ok_buy and not isinstance(c3, Failure) and c3.side == "buy" and c3.min_delta == 0 and c3.max_delta == 4
    # 直接の親が逆向きなので単価省略は拒否
    ok_np, why_np = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=6,
        seller_cash=0,
        now=NOW,
        parent_chain=[parent],
        min_delta=None,
        max_delta=4,
        unit_price=None,
        target=None,
        expiration=None,
        side=kyosai.SIDE_BUY,
    )
    assert not ok_np and isinstance(why_np, Failure) and why_np.code == "kyosai_frame_price_required"

    # バンド親の下の売り子は、バンドを透過して最近接の同じ向きの祖先（売りルート）から単価を単純継承
    band = _frame(2, side="band", min_delta=-8, max_delta=8, unit_price=None, parent_id=1)
    ok_bi, c4 = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=6,
        seller_cash=0,
        now=NOW,
        parent_chain=[parent, band],
        min_delta=-3,
        max_delta=None,
        unit_price=None,
        target=None,
        expiration=None,
        side=kyosai.SIDE_SELL,
    )
    assert ok_bi and not isinstance(c4, Failure) and c4.unit_price == 1_000  # 自動倍増はしない
    # バンドの下の買い子で同じ向きの祖先がいなければ単価必須
    ok_bn, why_bn = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=6,
        seller_cash=0,
        now=NOW,
        parent_chain=[parent, band],
        min_delta=None,
        max_delta=3,
        unit_price=None,
        target=None,
        expiration=None,
        side=kyosai.SIDE_BUY,
    )
    assert not ok_bn and isinstance(why_bn, Failure) and why_bn.code == "kyosai_frame_price_required"

    # 親の有効期限超えは拒否
    ok, over_e = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=10,
        seller_cash=0,
        now=NOW,
        parent_chain=[parent],
        min_delta=-2,
        max_delta=None,
        unit_price=1_000,
        target=None,
        expiration=parent.expiration + 1,
        side=kyosai.SIDE_SELL,
    )
    assert not ok and isinstance(over_e, Failure) and over_e.code == "kyosai_frame_expiration_exceeds_parent"

    # 自分自身・帝愛宛ては拒否
    for bad_uid in (A, kyosai.HOUSE):
        ok, bad_t = kyosai.resolve_offer_frame_spec(
            seller=A,
            seller_units=10,
            seller_cash=0,
            now=NOW,
            parent_chain=None,
            min_delta=-2,
            max_delta=None,
            unit_price=1_000,
            target=kyosai.user_target(bad_uid),
            expiration=None,
        )
        assert not ok and isinstance(bad_t, Failure) and bad_t.code == "kyosai_bad_buyer"


def test_resolve_offer_frame_spec_auction_guards():
    root = _frame(1, min_delta=-10, max_delta=0, unit_price=100)
    mixed_band = _frame(2, side="band", min_delta=-5, max_delta=10, unit_price=None, parent_id=1)
    sell_only_band = _frame(3, side="band", min_delta=-5, max_delta=0, unit_price=None, parent_id=1)

    # #239 Phase A: ルートの買い枠の競り（逆競り）は許可
    ok, why = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=10,
        seller_cash=0,
        now=NOW,
        parent_chain=None,
        min_delta=None,
        max_delta=5,
        unit_price=100,
        target=None,
        expiration=None,
        side=kyosai.SIDE_BUY,
        auction=True,
    )
    assert ok and not isinstance(why, Failure) and why.auction is True
    # auction=False のバンド親の直下の買い競り子も許可（#239 の対象）
    band_parent = _frame(5, side="band", min_delta=-5, max_delta=10, unit_price=None, auction=False)
    ok, why_band = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=10,
        seller_cash=0,
        now=NOW,
        parent_chain=[band_parent],
        min_delta=None,
        max_delta=5,
        unit_price=100,
        target=None,
        expiration=None,
        side=kyosai.SIDE_BUY,
        auction=True,
    )
    assert ok and not isinstance(why_band, Failure) and why_band.auction is True
    # 売り競り親の直下の買いは（auction=False でも）拒否（競り親直下の異サイド混在は Phase B まで制限）
    auc_parent = _frame(4, min_delta=-10, max_delta=0, unit_price=100, auction=True)
    ok, why2 = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=10,
        seller_cash=0,
        now=NOW,
        parent_chain=[auc_parent],
        min_delta=None,
        max_delta=5,
        unit_price=100,
        target=None,
        expiration=None,
        side=kyosai.SIDE_BUY,
        auction=False,
    )
    assert not ok and isinstance(why2, Failure) and why2.code == "kyosai_buy_no_auction"
    # buy 競り親の直下: 買い定価子（逆バイアウト）は許可、買い競り子（盤統合）は Phase B まで拒否
    buy_auc_parent = _frame(6, side="buy", min_delta=0, max_delta=5, unit_price=100, auction=True)
    ok, why_bo = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=10,
        seller_cash=0,
        now=NOW,
        parent_chain=[buy_auc_parent],
        min_delta=None,
        max_delta=3,
        unit_price=90,
        target=None,
        expiration=None,
        side=kyosai.SIDE_BUY,
        auction=False,
    )
    assert ok and not isinstance(why_bo, Failure) and why_bo.auction is False
    ok, why_ca = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=10,
        seller_cash=0,
        now=NOW,
        parent_chain=[buy_auc_parent],
        min_delta=None,
        max_delta=3,
        unit_price=90,
        target=None,
        expiration=None,
        side=kyosai.SIDE_BUY,
        auction=True,
    )
    assert not ok and isinstance(why_ca, Failure) and why_ca.code == "kyosai_buy_no_auction"
    # 混合バンドを祖先に持つ売り競りは #255 で解禁（standby モデルで共存できる）
    ok, why3 = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=10,
        seller_cash=0,
        now=NOW,
        parent_chain=[root, mixed_band],
        min_delta=-3,
        max_delta=None,
        unit_price=100,
        target=None,
        expiration=None,
        side=kyosai.SIDE_SELL,
        auction=True,
    )
    assert ok and not isinstance(why3, Failure) and why3.auction is True
    # 混合バンド自身の競りも拒否。売り専用バンド（max_delta<=0）の競りは可
    ok, why4 = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=10,
        seller_cash=0,
        now=NOW,
        parent_chain=[root],
        min_delta=-5,
        max_delta=10,
        unit_price=None,
        target=None,
        expiration=None,
        side=kyosai.SIDE_BAND,
        auction=True,
    )
    assert not ok and isinstance(why4, Failure) and why4.code == "kyosai_mixed_band_no_auction"
    ok, ok5 = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=10,
        seller_cash=0,
        now=NOW,
        parent_chain=[root],
        min_delta=-5,
        max_delta=0,
        unit_price=None,
        target=None,
        expiration=None,
        side=kyosai.SIDE_BAND,
        auction=True,
    )
    assert ok and not isinstance(ok5, Failure) and ok5.auction is True
    # 売りルートの競りは可
    ok, ok6 = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=10,
        seller_cash=0,
        now=NOW,
        parent_chain=None,
        min_delta=-10,
        max_delta=None,
        unit_price=100,
        target=None,
        expiration=None,
        side=kyosai.SIDE_SELL,
        auction=True,
    )
    assert ok and not isinstance(ok6, Failure) and ok6.auction is True
    assert sell_only_band.side == "band"


def test_resolve_offer_frame_edit_keeps_net_delta_and_allows_narrowing():
    frame = _frame(1, min_delta=-50, max_delta=0, net_delta=-10, unit_price=100)
    # 編集は net_delta を維持し、設定上限の変更のみ。net_delta より狭い範囲への縮小も許す
    ok, spec = kyosai.resolve_offer_frame_edit(
        frame=frame,
        parent_chain=None,
        seller=A,
        now=NOW,
        min_delta=-5,
        max_delta=None,
        unit_price=120,
        target=kyosai.PUBLIC_TARGET,
        expiration=None,
    )
    assert ok and not isinstance(spec, Failure)
    assert spec.min_delta == -5 and spec.net_delta == -10 and spec.unit_price == 120
    # 帯域外は拒否
    ok, why = kyosai.resolve_offer_frame_edit(
        frame=frame,
        parent_chain=None,
        seller=A,
        now=NOW,
        min_delta=0,
        max_delta=None,
        unit_price=None,
        target=None,
        expiration=None,
    )
    assert not ok and isinstance(why, Failure) and why.code == "kyosai_bad_units"
    # band 編集は L,U 両方
    band = _frame(2, side="band", min_delta=-10, max_delta=10, net_delta=3, unit_price=None)
    ok, bspec = kyosai.resolve_offer_frame_edit(
        frame=band,
        parent_chain=None,
        seller=A,
        now=NOW,
        min_delta=-20,
        max_delta=5,
        unit_price=None,
        target=None,
        expiration=None,
    )
    assert (
        ok
        and not isinstance(bspec, Failure)
        and bspec.min_delta == -20
        and bspec.max_delta == 5
        and bspec.net_delta == 3
        and bspec.unit_price is None
    )
    # #239 Phase A: ルートの買い枠は競り（逆競り）にできる
    buy = _frame(3, side="buy", min_delta=0, max_delta=10, unit_price=100)
    ok, why_b = kyosai.resolve_offer_frame_edit(
        frame=buy,
        parent_chain=None,
        seller=A,
        now=NOW,
        min_delta=None,
        max_delta=None,
        unit_price=None,
        target=None,
        expiration=None,
        auction=True,
    )
    assert ok and not isinstance(why_b, Failure) and why_b.auction is True
    # 競り親の直下の買い枠への競り付与は不可（売り競り親・買い競り親どちらの直下でも）
    sell_auc_parent = _frame(4, min_delta=-10, max_delta=0, unit_price=100, auction=True)
    buy_child = _frame(5, side="buy", min_delta=0, max_delta=10, unit_price=100, parent_id=4)
    ok, why_c = kyosai.resolve_offer_frame_edit(
        frame=buy_child,
        parent_chain=[sell_auc_parent],
        seller=A,
        now=NOW,
        min_delta=None,
        max_delta=None,
        unit_price=None,
        target=None,
        expiration=None,
        auction=True,
    )
    assert not ok and isinstance(why_c, Failure) and why_c.code == "kyosai_buy_no_auction"


def test_build_offer_forest_excludes_expired_parents_and_their_children():
    rows: list[KyosaiOfferFrameRow] = [
        _row(1, parent_id=None, expiration=NOW - 1),  # 親が失効
        _row(2, parent_id=1, expiration=NOW + 100),
        _row(3, parent_id=None, min_delta=-4, max_delta=0, unit_price=200, expiration=NOW + 500, auction=1),
    ]
    forest = kyosai.build_offer_forest(rows, NOW)
    assert [f.id for f in forest] == [3]
    assert forest[0].auction is True
    assert forest[0].min_delta == -4 and forest[0].max_delta == 0 and forest[0].net_delta == 0
    assert kyosai.find_frame_chain(forest, 2, NOW) is None


def test_auction_flag_inheritance_override_and_auto_start_price():
    # ルート省略時は auction=False
    ok, root = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=10,
        seller_cash=0,
        now=NOW,
        parent_chain=None,
        min_delta=-10,
        max_delta=None,
        unit_price=100,
        target=None,
        expiration=None,
    )
    assert ok and not isinstance(root, Failure) and root.auction is False

    # 親が auction=True なら子で省略しても auction=True を継承
    auc_parent = _frame(1, min_delta=-10, max_delta=0, unit_price=100, auction=True)
    ok_c1, c1 = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=10,
        seller_cash=0,
        now=NOW,
        parent_chain=[auc_parent],
        min_delta=None,
        max_delta=None,
        unit_price=None,
        target=kyosai.user_target(B),
        expiration=None,
        side=kyosai.SIDE_SELL,
    )
    assert ok_c1 and not isinstance(c1, Failure) and c1.auction is True and c1.unit_price == 100

    # 親=競り / 子=定価（即決バイアウト）の明示上書きと単価自動算出 (10*100)/4 = 250
    ok_c2, c2 = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=10,
        seller_cash=0,
        now=NOW,
        parent_chain=[auc_parent],
        min_delta=-4,
        max_delta=None,
        unit_price=None,
        target=kyosai.user_target(B),
        expiration=None,
        auction=False,
        side=kyosai.SIDE_SELL,
    )
    assert ok_c2 and not isinstance(c2, Failure) and c2.auction is False and c2.unit_price == 250

    # 親=定価 / 子=競り で単価省略時は (親残口数 × 親単価) ÷ 指定口数 を開始単価にする
    fixed_parent = _frame(2, min_delta=-8, max_delta=0, unit_price=150)
    ok_c3, c3 = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=8,
        seller_cash=0,
        now=NOW,
        parent_chain=[fixed_parent],
        min_delta=-3,
        max_delta=None,
        unit_price=None,
        target=kyosai.PUBLIC_TARGET,
        expiration=None,
        auction=True,
        side=kyosai.SIDE_SELL,
    )
    assert ok_c3 and not isinstance(c3, Failure) and c3.auction is True and c3.unit_price == 400


def test_auction_parent_child_topologies_integrated_buyout_and_fixed_parent():
    # 1) 公開競り + 子枠（バイアウト定価 + 限定競り子枠）の並立
    buyout_b = _frame(
        2,
        min_delta=-4,
        max_delta=0,
        unit_price=500,
        target=kyosai.user_target(B),
        expiration=NOW + 12 * HOUR,
        parent_id=1,
        auction=False,
    )
    vip_auc_c = _frame(
        3,
        min_delta=-6,
        max_delta=0,
        unit_price=150,
        target=kyosai.user_target(C),
        expiration=NOW + 12 * HOUR,
        parent_id=1,
        auction=True,
    )
    pub_auc_root = _frame(
        1,
        min_delta=-10,
        max_delta=0,
        unit_price=200,
        target=kyosai.PUBLIC_TARGET,
        children=(buyout_b, vip_auc_c),
        auction=True,
    )

    # B には公開親競り(#1)と即決バイアウト(#2)の両方が提示される
    offers_b = pub_auc_root.collect_available_offers(B, 10, NOW, total_units=TOTAL)
    assert [
        (o.frame.id, o.board.id if o.board else None, o.buyout_of.id if o.buyout_of else None) for o in offers_b
    ] == [
        (1, 1, None),
        (2, None, 1),
    ]
    # C には公開親競り(#1)と親競り#1に統合された子枠(#3)の両方が提示される
    offers_c = pub_auc_root.collect_available_offers(C, 10, NOW, total_units=TOTAL)
    assert [(o.frame.id, o.board.id if o.board else None, o.effective_units) for o in offers_c] == [
        (1, 1, 10),
        (3, 1, 6),
    ]

    # 2) 親=定価 / 子=競り は親が非表示になり、子競り失効後に親定価がフォールバック復活
    child_auc = _frame(
        21,
        min_delta=-5,
        max_delta=0,
        unit_price=200,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 6 * HOUR,
        parent_id=20,
        auction=True,
    )
    fixed_root = _frame(
        20,
        min_delta=-10,
        max_delta=0,
        unit_price=300,
        target=kyosai.PUBLIC_TARGET,
        children=(child_auc,),
        auction=False,
    )
    during = fixed_root.collect_available_offers(B, 10, NOW, total_units=TOTAL)
    assert len(during) == 1 and during[0].frame.id == 21 and during[0].board is child_auc
    after = fixed_root.collect_available_offers(B, 10, NOW + 6 * HOUR + 1, total_units=TOTAL)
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


def test_pure_allocation_prefers_active_then_promotes_standby_with_cash_and_room_caps():
    """#255: active（エスクロー済み）を優先配分し、余剰があれば standby を残高・ペア上限の範囲で遅延評価する。"""
    node_caps = {1: 10}
    active = [kyosai.AuctionBidInput(1, B, 200, 8, (1,))]
    standby = [
        kyosai.AuctionBidInput(2, C, 180, 6, (1,)),
        kyosai.AuctionBidInput(3, 4, 150, 6, (1,)),
    ]
    allocs, consumed = kyosai.allocate_auction_bids(
        seller_units=10,
        node_caps=node_caps,
        active_bids=active,
        bidder_pelica_room={B: 100_000, C: 1_000, 4: 100_000},  # C はペア上限で 1,000 しか残っていない
        eligible_bidders=frozenset({B, C, 4}),
        standby_bids=standby,
        standby_bidder_room={C: 1_000, 4: 100_000},
        bidder_cash={C: 540, 4: 100_000},  # C は残高 540 → 180単価で 3口 まで
    )
    by_id = {a.bid_id: a for a in allocs}
    # active の B が 8口 受け、残 2口 の余剰だけ standby が評価される
    assert by_id[1].won_units == 8 and by_id[1].status == "won" and by_id[1].wallet_charge == 0
    # standby は高単価順: C(180) が残高 540//180=3口 のうち残枠 2口 → partial、wallet_charge=2*180、返金は 0
    assert by_id[2].won_units == 2 and by_id[2].status == "partial"
    assert by_id[2].refund_amount == 0 and by_id[2].wallet_charge == 2 * 180
    # 残枠が尽きたので 4 は lost（wallet_charge=0・返金 0）
    assert by_id[3].won_units == 0 and by_id[3].status == "lost"
    assert by_id[3].refund_amount == 0 and by_id[3].wallet_charge == 0
    assert consumed == {1: 10}

    # 残高不足・カタギ喪失の standby は 0口 → lost（部分約定も wallet_charge もなし）
    allocs2, consumed2 = kyosai.allocate_auction_bids(
        seller_units=10,
        node_caps=node_caps,
        active_bids=[kyosai.AuctionBidInput(1, B, 200, 3, (1,))],
        bidder_pelica_room={B: 100_000},
        eligible_bidders=frozenset({B, C}),
        standby_bids=[kyosai.AuctionBidInput(2, C, 180, 6, (1,))],
        standby_bidder_room={C: 100_000},
        bidder_cash={C: 100},  # 残高 100 では 180/口 は 0口
    )
    by_id2 = {a.bid_id: a for a in allocs2}
    assert by_id2[1].won_units == 3 and by_id2[2].won_units == 0 and by_id2[2].status == "lost"
    assert by_id2[2].wallet_charge == 0 and consumed2 == {1: 3}

    # カタギでない standby は eligible に入らず lost
    allocs3, _ = kyosai.allocate_auction_bids(
        seller_units=10,
        node_caps=node_caps,
        active_bids=[],
        eligible_bidders=frozenset({B}),
        standby_bids=[kyosai.AuctionBidInput(2, C, 180, 6, (1,))],
    )
    assert allocs3[0].status == "lost" and allocs3[0].won_units == 0


def test_fill_units_takes_sell_buy_caps_and_pair_room():
    assert kyosai.fill_units(sell_cap=10, buy_cap=6, pair_room=1_000, unit_price=100) == 6
    assert kyosai.fill_units(sell_cap=10, buy_cap=6, pair_room=250, unit_price=100) == 2
    assert kyosai.fill_units(sell_cap=10, buy_cap=6, pair_room=0, unit_price=100) == 0
    assert kyosai.fill_units(sell_cap=0, buy_cap=6, pair_room=1_000, unit_price=100) == 0
    assert kyosai.fill_units(sell_cap=10, buy_cap=6, pair_room=1_000, unit_price=0) == 6  # 無償ならペア上限で縮めない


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


def test_auction_sell_band_is_never_exposed_as_direct_auction_offer():
    band_only = _frame(10, side="band", min_delta=-10, max_delta=0, unit_price=200, auction=True)
    assert band_only.collect_available_offers(B, 10, NOW, total_units=TOTAL) == []
    child_sell = _frame(11, side="sell", min_delta=-5, max_delta=0, unit_price=200, parent_id=10, auction=True)
    band_with_child = _frame(
        10, side="band", min_delta=-10, max_delta=0, unit_price=200, auction=True, children=(child_sell,)
    )
    offers = band_with_child.collect_available_offers(B, 10, NOW, total_units=TOTAL)
    assert [o.frame.id for o in offers] == [11]


def test_allocate_auction_bids_deducts_active_win_from_separate_standby_room():
    allocs, _ = kyosai.allocate_auction_bids(
        seller_units=10,
        node_caps={1: 10},
        active_bids=[kyosai.AuctionBidInput(1, B, 200, 4, (1,))],  # 800 ペリカ落札
        bidder_pelica_room={B: 1_000},
        standby_bids=[kyosai.AuctionBidInput(2, B, 100, 5, (1,))],  # 残り 200 ペリカ分 = 最大 2 口まで
        standby_bidder_room={B: 1_000},
        bidder_cash={B: 10_000},
    )
    by_id = {a.bid_id: a for a in allocs}
    assert by_id[1].won_units == 4
    assert by_id[2].won_units == 2 and by_id[2].status == "partial" and by_id[2].wallet_charge == 200


# ----------------------------- 逆競り（buy 枠の競り。#239 Phase A）の純粋関数 ----------------------------- #
def test_max_required_ask_price_and_find_outbid_ask_ids():
    """#239: 逆競りの上限単価は売り競りの min_required_bid_price と対称（ボトルネック p に対し p-1、0 で満杯なら None）。"""
    node_caps = {1: 10, 2: 5}
    asks = [
        kyosai.AuctionBidInput(1, B, 50, 5, (1, 2)),
        kyosai.AuctionBidInput(2, C, 60, 6, (1,)),
        kyosai.AuctionBidInput(3, 4, 80, 4, (1,)),
    ]
    # 安い順: 50@5 が node2(5口) をちょうど埋め、60@6 が node1 の残5口に部分約定されて node1 も満杯 → 80@4 は押し出し
    assert kyosai.find_outbid_ask_ids(node_caps, asks) == [3]
    # 入札対象チェーン (1,) は 60 で埋まったので 59 以下が必要（上限 100 で空きがあれば 100）
    assert kyosai.max_required_ask_price(100, (1,), node_caps, asks) == 59
    # 入札対象が (2,) のみなら、node2 は 50 で埋まっているので 49 以下
    assert kyosai.max_required_ask_price(100, (2,), node_caps, asks) == 49
    # まだ空きがあるチェーンなら上限単価そのまま
    assert kyosai.max_required_ask_price(100, (1,), {1: 100}, []) == 100
    # 0単価で既に満杯なら入札不可（None）
    zero_full = [kyosai.AuctionBidInput(1, B, 0, 5, (1,))]
    assert kyosai.max_required_ask_price(100, (1,), {1: 5}, zero_full) is None


def test_allocate_reverse_auction_bids_cheap_first_with_caps_and_standby():
    """#239: 逆競りの締切配分は安い売り入札順（同単価先着）で、買い手残高・買い枠上限・譲渡可能口数・ペア上限・カタギで絞る。"""
    node_caps = {1: 12}
    active = [
        kyosai.AuctionBidInput(1, B, 80, 6, (1,)),
        kyosai.AuctionBidInput(2, C, 50, 6, (1,)),  # 安いので先に約定
    ]
    standby = [kyosai.AuctionBidInput(3, 4, 60, 5, (1,))]
    allocs, consumed = kyosai.allocate_reverse_auction_bids(
        buyer_units_cap=100,  # 総口数-保有 の物理キャップ（ここでは効かない）
        buyer_cash=1_000,
        node_caps=node_caps,
        active_bids=active,
        seller_transferable={B: 10, C: 4, 4: 5},  # C は譲渡可能 4口 まで
        eligible_sellers=frozenset({B, C, 4}),
        seller_pair_room={B: 100_000, C: 100_000, 4: 100},
        standby_bids=standby,
    )
    by_id = {a.bid_id: a for a in allocs}
    # C(50) が安い順で先に、譲渡可能 4口 → partial 4口（残枠 8・残高 1000-200=800）
    assert by_id[2].won_units == 4 and by_id[2].status == "partial" and by_id[2].refund_amount == 0
    # B(80) は残枠 8 のうち 6口 → won（残高 800//80=10 でもペア上限でも縮まない）
    assert by_id[1].won_units == 6 and by_id[1].status == "won"
    # standby の 4(60) は残枠 2口・ペア残 100 → 100//60=1口 で min → partial 1口（wallet_charge は使わない。返金も 0）
    assert by_id[3].won_units == 1 and by_id[3].status == "partial"
    assert by_id[3].refund_amount == 0 and by_id[3].wallet_charge == 0
    assert consumed == {1: 11}

    # 買い手がカタギでない/買い枠0ならすべて lost、カタギでない売り手は 0口
    allocs2, consumed2 = kyosai.allocate_reverse_auction_bids(
        buyer_units_cap=0,
        buyer_cash=100_000,
        node_caps=node_caps,
        active_bids=[kyosai.AuctionBidInput(1, B, 80, 6, (1,))],
        seller_transferable={B: 10},
        eligible_sellers=frozenset({B}),
    )
    assert allocs2[0].status == "lost" and allocs2[0].won_units == 0 and consumed2 == {}
    allocs3, _ = kyosai.allocate_reverse_auction_bids(
        buyer_units_cap=10,
        buyer_cash=100_000,
        node_caps=node_caps,
        active_bids=[kyosai.AuctionBidInput(1, B, 80, 6, (1,))],
        seller_transferable={B: 10},
        eligible_sellers=frozenset(),  # B はカタギでない
    )
    assert allocs3[0].status == "lost" and allocs3[0].won_units == 0

    # 単価 0（無償）は残高で縮めない
    allocs4, consumed4 = kyosai.allocate_reverse_auction_bids(
        buyer_units_cap=10,
        buyer_cash=0,
        node_caps={1: 5},
        active_bids=[kyosai.AuctionBidInput(1, B, 0, 5, (1,))],
        seller_transferable={B: 10},
    )
    assert allocs4[0].won_units == 5 and allocs4[0].status == "won" and consumed4 == {1: 5}


def test_max_required_ask_price_uses_min_bottleneck_across_chain():
    node_caps = {1: 10, 2: 5}
    bids = [
        kyosai.AuctionBidInput(1, B, 150, 5, (1, 2)),
        kyosai.AuctionBidInput(2, C, 200, 5, (1,)),
    ]
    assert kyosai.max_required_ask_price(300, (1, 2), node_caps, bids) == 149


def test_allocate_reverse_auction_bids_deducts_seller_transferable_across_bids():
    allocs, consumed = kyosai.allocate_reverse_auction_bids(
        buyer_units_cap=10,
        buyer_cash=100_000,
        node_caps={1: 10},
        active_bids=[kyosai.AuctionBidInput(1, B, 80, 4, (1,))],
        seller_transferable={B: 5},
        standby_bids=[kyosai.AuctionBidInput(2, B, 90, 4, (1,))],
    )
    by_id = {a.bid_id: a for a in allocs}
    assert by_id[1].won_units == 4 and by_id[2].won_units == 1 and by_id[2].status == "partial"
    assert consumed == {1: 5}


# ----------------------------- 事後交差の幾何平均約定価格（#251） ----------------------------- #
def test_geometric_cross_price_is_symmetric_and_matches_equal_log_returns():
    import math

    assert kyosai.geometric_cross_price(100, 400) == 200
    assert kyosai.geometric_cross_price(400, 100) == 200  # 対称（売り・買いを入れ替えても同じ）
    assert kyosai.geometric_cross_price(100, 300) == 173  # round(sqrt(30000))
    assert kyosai.geometric_cross_price(200, 250) == 224  # round(sqrt(50000))
    assert kyosai.geometric_cross_price(1, 10_000) == 100
    for s, b in ((100, 400), (37, 913), (999, 1000), (10_000, 90_000)):
        p = kyosai.geometric_cross_price(s, b)
        # 整数丸めの分だけ誤差があるが、対数リターンの絶対値はほぼ一致する（等対数リターン）
        assert abs(math.log(p / s) + math.log(p / b)) < 0.02
    assert kyosai.geometric_cross_price(250, 1_000) == 500  # sqrt が整数なら対数リターンは厳密に一致


def test_geometric_cross_price_handles_zero_and_equal_prices():
    assert kyosai.geometric_cross_price(0, 500) == 0  # P_s = 0 なら 0
    assert kyosai.geometric_cross_price(500, 0) == 0
    assert kyosai.geometric_cross_price(0, 0) == 0
    assert kyosai.geometric_cross_price(-5, 100) == 0  # 負の単価も 0
    assert kyosai.geometric_cross_price(777, 777) == 777  # P_s = P_b ならその値


def test_geometric_cross_price_stays_within_sell_and_buy_range():
    for s in range(0, 2_001, 7):
        for b in range(0, 2_001, 13):
            p = kyosai.geometric_cross_price(s, b)
            assert min(s, b) <= p <= max(s, b)  # 交差時は P_s <= P <= P_b を厳密に保証
