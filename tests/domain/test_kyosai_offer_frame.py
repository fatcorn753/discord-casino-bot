"""帝愛共済（#193・#255 v15）オファー枠 Composite モデル・符号付き相対バンド・継承・自動算出・フォールバックの純粋ドメインテスト。"""

import pytest

from domain import kyosai, kyosai_auction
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
    # #462: 総額が 0 に退化するときは単価 0 を返さず無効（単価 0 の子枠を自動生成しない）
    with pytest.raises(ValueError):
        kyosai.auto_unit_price(10, 0, 3)
    with pytest.raises(ValueError):
        kyosai.auto_unit_price(0, 100, 3)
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
    # #239 Phase B: 混合バンド自身の競りも解禁。売り専用バンド（max_delta<=0）の競りも可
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
    assert ok and not isinstance(why4, Failure) and why4.auction is True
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

    # #239 Phase B: band 競り親の配下には売り競り子・逆競り子・即決買い/売却バイアウト子をすべて置ける
    band_auc = _frame(7, side="band", min_delta=-5, max_delta=10, unit_price=None, auction=True)
    child_cases: list[tuple[OfferSide, bool, int | None, int | None, int]] = [
        (kyosai.SIDE_SELL, True, -3, None, 100),
        (kyosai.SIDE_BUY, True, None, 3, 90),
        (kyosai.SIDE_SELL, False, -3, None, 500),
        (kyosai.SIDE_BUY, False, None, 3, 80),
    ]
    for side, auc, mn, mx, price in child_cases:
        ok_c, why_c = kyosai.resolve_offer_frame_spec(
            seller=A,
            seller_units=10,
            seller_cash=0,
            now=NOW,
            parent_chain=[band_auc],
            min_delta=mn,
            max_delta=mx,
            unit_price=price,
            target=None,
            expiration=None,
            side=side,
            auction=auc,
        )
        assert ok_c and not isinstance(why_c, Failure) and why_c.auction is auc, (side, auc, why_c)
    # 競り親直下の異サイド混在は引き続き不可: 売り競り親の直下の買い・買い競り親の直下の売りは拒否
    ok_b2, why_b2 = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=10,
        seller_cash=0,
        now=NOW,
        parent_chain=[auc_parent],
        min_delta=None,
        max_delta=3,
        unit_price=90,
        target=None,
        expiration=None,
        side=kyosai.SIDE_BUY,
        auction=True,
    )
    assert not ok_b2 and isinstance(why_b2, Failure) and why_b2.code == "kyosai_buy_no_auction"
    ok_s2, why_s2 = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=10,
        seller_cash=0,
        now=NOW,
        parent_chain=[buy_auc_parent],
        min_delta=-3,
        max_delta=None,
        unit_price=90,
        target=None,
        expiration=None,
        side=kyosai.SIDE_SELL,
        auction=False,
    )
    assert not ok_s2 and isinstance(why_s2, Failure) and why_s2.code == "kyosai_sell_no_auction"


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
    assert kyosai_auction.min_required_bid_price(100, (1,), node_caps, bids) == 201
    assert kyosai_auction.find_outbid_ids(node_caps, bids) == [3]

    allocs, consumed = kyosai_auction.allocate_auction_bids(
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
    allocs, consumed = kyosai_auction.allocate_auction_bids(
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
    allocs2, consumed2 = kyosai_auction.allocate_auction_bids(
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
    allocs3, _ = kyosai_auction.allocate_auction_bids(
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


# ----------------------------- 絶対バンド band_abs（#238 v16） ----------------------------- #
def _abs_frame(
    fid: int,
    h_min: int,
    h_max: int,
    *,
    seller: int = A,
    parent_id: int | None = None,
    children: tuple[OfferFrame, ...] = (),
    net_delta: int = 0,
    target: kyosai.OfferTarget = kyosai.PUBLIC_TARGET,
    expiration: float = NOW + 24 * HOUR,
    auction: bool = False,
) -> OfferFrame:
    return OfferFrame(
        id=fid,
        seller=seller,
        min_delta=h_min,
        max_delta=h_max,
        net_delta=net_delta,
        unit_price=None,
        target=target,
        expiration=expiration,
        parent_id=parent_id,
        children=children,
        auction=auction,
        side=kyosai.SIDE_BAND_ABS,
    )


def test_band_abs_create_spec_validation_point_spec_and_price_none():
    # [H_min, H_max] 両方必須で 0 <= H_min <= H_max <= TOTAL。点指定 [T, T] も許可。単価は None 固定
    ok, spec = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=250,
        seller_cash=0,
        now=NOW,
        parent_chain=None,
        min_delta=100,
        max_delta=300,
        unit_price=None,
        target=None,
        expiration=None,
        side=kyosai.SIDE_BAND_ABS,
    )
    assert ok and not isinstance(spec, Failure)
    assert (
        spec.side == "band_abs"
        and spec.min_delta == 100
        and spec.max_delta == 300
        and spec.unit_price is None
        and spec.net_delta == 0
        and spec.auction is False
    )
    # 点指定 [300, 300]（自動リバランス）と境界 [0, 0]・[0, TOTAL]・[TOTAL, TOTAL] も許可
    for lo, hi in ((300, 300), (0, 0), (0, TOTAL), (TOTAL, TOTAL)):
        ok_p, spec_p = kyosai.resolve_offer_frame_spec(
            seller=A,
            seller_units=10,
            seller_cash=0,
            now=NOW,
            parent_chain=None,
            min_delta=lo,
            max_delta=hi,
            unit_price=None,
            target=None,
            expiration=None,
            side=kyosai.SIDE_BAND_ABS,
        )
        assert ok_p and not isinstance(spec_p, Failure) and spec_p.min_delta == lo and spec_p.max_delta == hi
    # 片方欠け・負数・H_min > H_max・TOTAL 超えは拒否
    for bad_min, bad_max in ((None, 10), (10, None), (-1, 10), (10, 5), (0, TOTAL + 1), (TOTAL + 1, TOTAL + 1)):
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
            side=kyosai.SIDE_BAND_ABS,
        )
        assert not ok_x and isinstance(why_x, Failure)
        assert why_x.code in ("kyosai_frame_abs_band_required", "kyosai_bad_abs_band")
    # 単価を渡しても None 固定になる
    ok_u, spec_u = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=10,
        seller_cash=0,
        now=NOW,
        parent_chain=None,
        min_delta=10,
        max_delta=20,
        unit_price=999,
        target=None,
        expiration=None,
        side=kyosai.SIDE_BAND_ABS,
    )
    assert ok_u and not isinstance(spec_u, Failure) and spec_u.unit_price is None


def test_band_abs_nests_freely_under_any_side_and_inherits_target_and_expiration():
    abs_root = _abs_frame(1, 100, 300, target=kyosai.user_target(B), expiration=NOW + 6 * HOUR)
    # 絶対バンド配下に band / sell / buy / 別 band_abs を自由にネストできる
    nest_cases: tuple[tuple[OfferSide, int | None, int | None, int | None], ...] = (
        (kyosai.SIDE_BAND, -5, 5, None),
        (kyosai.SIDE_SELL, -10, None, 100),
        (kyosai.SIDE_BUY, None, 10, 90),
        (kyosai.SIDE_BAND_ABS, 150, 250, None),
    )
    for side, lo, hi, price in nest_cases:
        ok, child = kyosai.resolve_offer_frame_spec(
            seller=A,
            seller_units=250,
            seller_cash=10**9,
            now=NOW,
            parent_chain=[abs_root],
            min_delta=lo,
            max_delta=hi,
            unit_price=price,
            target=None,
            expiration=None,
            side=side,
        )
        assert ok and not isinstance(child, Failure), side
        assert child.side == side and child.target == kyosai.user_target(B) and child.expiration == abs_root.expiration
    # 相対バンド配下にも絶対バンドを作れる（親子ネストは対称）
    rel_band = _frame(2, side="band", min_delta=-20, max_delta=20, unit_price=None)
    ok, child_abs = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=250,
        seller_cash=0,
        now=NOW,
        parent_chain=[rel_band],
        min_delta=100,
        max_delta=300,
        unit_price=None,
        target=None,
        expiration=None,
        side=kyosai.SIDE_BAND_ABS,
    )
    assert ok and not isinstance(child_abs, Failure) and child_abs.side == "band_abs"
    # 子枠で向き省略時は親の向きを継ぐ（band_abs 親の子は band_abs）
    ok, inh = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=250,
        seller_cash=0,
        now=NOW,
        parent_chain=[abs_root],
        min_delta=120,
        max_delta=280,
        unit_price=None,
        target=None,
        expiration=None,
        side=None,
    )
    assert ok and not isinstance(inh, Failure) and inh.side == "band_abs"


def test_band_abs_effective_units_compose_and_auto_restore_outside_the_band():
    abs_root = _abs_frame(1, 100, 300)
    sell_child = _frame(2, side="sell", min_delta=-50, max_delta=0, unit_price=1_000, parent_id=1)
    buy_child = _frame(3, side="buy", min_delta=0, max_delta=80, unit_price=900, parent_id=1)
    chain_sell = [abs_root, sell_child]
    chain_buy = [abs_root, buy_child]

    # バンド内 H=250: 売り = min(H, H-H_min=150, 売り区間50) = 50、買い = min(TOTAL-H, 残高//単価, H_max-H=50, 買い区間80)
    assert kyosai.chain_abs_sell_cap(chain_sell, holdings=250) == 150
    assert kyosai.chain_abs_buy_cap(chain_buy, holdings=250) == 50
    assert kyosai.effective_sell_units(chain_sell, holdings=250) == 50
    assert kyosai.effective_buy_units(chain_buy, holdings=250, cash=10**9, unit_price=900) == 50
    assert kyosai.effective_buy_units(chain_buy, holdings=250, cash=900 * 10, unit_price=900) == 10  # 残高で縮む

    # H=400（上限超え）: 買い上限 0（買い停止）、売り = min(400, 300, 50) = 50（超過分を含め売りのみ）
    assert kyosai.chain_abs_buy_cap(chain_buy, holdings=400) == 0
    assert kyosai.effective_buy_units(chain_buy, holdings=400, cash=10**9, unit_price=900) == 0
    assert kyosai.effective_sell_units(chain_sell, holdings=400) == 50
    assert kyosai.chain_abs_sell_cap(chain_sell, holdings=400) == 300

    # H=50（下限割れ）: 売り上限 0（売り停止）、買い = min(TOTAL-50, 残高, H_max-H=250, 80) = 80
    assert kyosai.chain_abs_sell_cap(chain_sell, holdings=50) == 0
    assert kyosai.effective_sell_units(chain_sell, holdings=50) == 0
    assert kyosai.chain_abs_buy_cap(chain_buy, holdings=50) == 250
    assert kyosai.effective_buy_units(chain_buy, holdings=50, cash=10**9, unit_price=900) == 80

    # 点指定 [300, 300] で H=300 なら両側とも実効 0（次の変動まで待機）
    point = _abs_frame(10, 300, 300)
    sell_p = _frame(11, side="sell", min_delta=-100, max_delta=0, unit_price=1, parent_id=10)
    buy_p = _frame(12, side="buy", min_delta=0, max_delta=100, unit_price=1, parent_id=10)
    assert kyosai.effective_sell_units([point, sell_p], holdings=300) == 0
    assert kyosai.effective_buy_units([point, buy_p], holdings=300, cash=10**9, unit_price=1) == 0
    # H=400 なら売りのみ 100 口開く（リバランス方向）
    assert kyosai.effective_sell_units([point, sell_p], holdings=400) == 100
    assert kyosai.effective_buy_units([point, buy_p], holdings=400, cash=10**9, unit_price=1) == 0
    # H=250 なら買いのみ 50 口開く
    assert kyosai.effective_sell_units([point, sell_p], holdings=250) == 0
    assert kyosai.effective_buy_units([point, buy_p], holdings=250, cash=10**9, unit_price=1) == 50

    # 複数の絶対バンド祖先があるときは max(0, H-H_min) / max(0, H_max-H) の最小に絞られる
    outer = _abs_frame(20, 0, 1000)
    inner = _abs_frame(21, 100, 300, parent_id=20)
    assert kyosai.chain_abs_sell_cap([outer, inner], holdings=250) == 150
    assert kyosai.chain_abs_buy_cap([outer, inner], holdings=250) == 50
    assert kyosai.chain_abs_sell_cap([outer, inner], holdings=50) == 0
    # 絶対バンドがなければ総口数（制約なし）
    assert kyosai.chain_abs_sell_cap([sell_child], holdings=250) == TOTAL
    assert kyosai.chain_abs_buy_cap([buy_child], holdings=250) == TOTAL

    # 相対バンドとの合成: band [-20..+20]（net_delta=-10）配下の絶対バンド [100..300] の売り子
    rel = _frame(30, side="band", min_delta=-20, max_delta=20, net_delta=-10, unit_price=None)
    abs_c = _abs_frame(31, 100, 300, parent_id=30)
    sell_c = _frame(32, side="sell", min_delta=-40, max_delta=0, unit_price=1, parent_id=31)
    chain = [rel, abs_c, sell_c]
    # 売り = min(H, band区間 20-(-10)=10, abs H-H_min, 売り区間40) → H=250 で 10
    assert kyosai.effective_sell_units(chain, holdings=250) == 10
    # H=350（絶対上限超え）でも相対バンドの売り区間 10 が勝つ
    assert kyosai.effective_sell_units(chain, holdings=350) == 10


def test_band_abs_container_is_never_exposed_and_children_use_holdings_in_tree():
    sell_child = _frame(2, side="sell", min_delta=-50, max_delta=0, unit_price=1_000, parent_id=1)
    buy_child = _frame(3, side="buy", min_delta=0, max_delta=80, unit_price=900, parent_id=1)
    root = _abs_frame(1, 100, 300, children=(sell_child, buy_child))

    # band_abs は子枠 0 件でも半板へ露出しない（直接約定しない親コンテナ）
    leaf_only = _abs_frame(9, 100, 300)
    assert leaf_only.is_container() is True
    assert leaf_only.collect_available_offers(B, 250, NOW, total_units=TOTAL) == []

    # 子枠は H=250 で絞られて提示される（売り 50 / 買い 50）
    offers = root.collect_available_offers(B, 250, NOW, total_units=TOTAL, owner_cash=10**9)
    assert [(o.frame.id, o.effective_units) for o in offers] == [(2, 50), (3, 50)]
    # H=400（上限超え）では買い子が消え、売り子だけ残る
    offers_over = root.collect_available_offers(B, 400, NOW, total_units=TOTAL, owner_cash=10**9)
    assert [(o.frame.id, o.effective_units) for o in offers_over] == [(2, 50)]
    # H=50（下限割れ）では売り子が消え、買い子だけ残る（買いは H_max-H=250 だが買い区間80で 80）
    offers_under = root.collect_available_offers(B, 50, NOW, total_units=TOTAL, owner_cash=10**9)
    assert [(o.frame.id, o.effective_units) for o in offers_under] == [(3, 80)]

    # flatten でも実効売り/買いが H 由来で縮む（ツリー表示用）
    rows = root.flatten(250, NOW, total_units=TOTAL, owner_cash=10**9)
    by_id = {f.id: (s, b) for f, _, s, b, _ in rows}
    assert by_id[1] == (150, 50)  # band_abs 自身: 実効売り=H-H_min, 実効買い=H_max-H
    assert by_id[2] == (50, 0)
    assert by_id[3] == (0, 50)
    rows_over = root.flatten(400, NOW, total_units=TOTAL, owner_cash=10**9)
    by_id_over = {f.id: (s, b) for f, _, s, b, _ in rows_over}
    assert by_id_over[1] == (300, 0) and by_id_over[2] == (50, 0) and by_id_over[3] == (0, 0)


def test_band_abs_auction_is_temporarily_guarded():
    abs_root = _abs_frame(1, 100, 300)
    # #302: 絶対バンド自身の競り（両建て絶対バンド競り盤）も許可
    ok, abs_auc = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=250,
        seller_cash=0,
        now=NOW,
        parent_chain=None,
        min_delta=100,
        max_delta=300,
        unit_price=None,
        target=None,
        expiration=None,
        side=kyosai.SIDE_BAND_ABS,
        auction=True,
    )
    assert ok and not isinstance(abs_auc, Failure) and abs_auc.side == kyosai.SIDE_BAND_ABS and abs_auc.auction is True
    # 絶対バンドを祖先に持つ売り枠の競りも許可（作成時）
    ok2, sell_auc = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=250,
        seller_cash=0,
        now=NOW,
        parent_chain=[abs_root],
        min_delta=-10,
        max_delta=None,
        unit_price=100,
        target=None,
        expiration=None,
        side=kyosai.SIDE_SELL,
        auction=True,
    )
    assert ok2 and not isinstance(sell_auc, Failure) and sell_auc.auction is True
    # 絶対バンドを祖先に持つ枠の編集で競りにするのも許可
    sell_child = _frame(2, side="sell", min_delta=-10, max_delta=0, unit_price=100, parent_id=1)
    ok3, sell_edited = kyosai.resolve_offer_frame_edit(
        frame=sell_child,
        parent_chain=[abs_root],
        seller=A,
        now=NOW,
        min_delta=None,
        max_delta=None,
        unit_price=None,
        target=None,
        expiration=None,
        auction=True,
    )
    assert ok3 and not isinstance(sell_edited, Failure) and sell_edited.auction is True
    # 絶対バンド競り親の配下には売り競り子・逆競り子・定価バイアウト子を自由に置ける
    abs_auc_frame = OfferFrame(
        id=9,
        seller=A,
        parent_id=None,
        min_delta=100,
        max_delta=300,
        net_delta=0,
        unit_price=None,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 86_400,
        auction=True,
        side=kyosai.SIDE_BAND_ABS,
    )
    ok3b, buy_under_abs = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=250,
        seller_cash=0,
        now=NOW,
        parent_chain=[abs_auc_frame],
        min_delta=None,
        max_delta=20,
        unit_price=90,
        target=None,
        expiration=None,
        side=kyosai.SIDE_BUY,
        auction=True,
    )
    assert ok3b and not isinstance(buy_under_abs, Failure) and buy_under_abs.auction is True
    # 絶対バンド配下の定価売り・買いは作れる（競りでなければ可）
    ok4, fixed = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=250,
        seller_cash=0,
        now=NOW,
        parent_chain=[abs_root],
        min_delta=-10,
        max_delta=None,
        unit_price=100,
        target=None,
        expiration=None,
        side=kyosai.SIDE_SELL,
        auction=False,
    )
    assert ok4 and not isinstance(fixed, Failure) and fixed.auction is False
    # 絶対バンドを持たないルートの売り競りは従来どおり可
    ok5, plain = kyosai.resolve_offer_frame_spec(
        seller=A,
        seller_units=250,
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
    assert ok5 and not isinstance(plain, Failure) and plain.auction is True


def test_band_abs_edit_caps_keep_net_delta_zero_and_validate_range():
    frame = _abs_frame(1, 100, 300, net_delta=0)
    # None は現在値維持。net_delta は band_abs では意味を持たず 0 のまま
    ok, spec = kyosai.resolve_offer_frame_edit(
        frame=frame,
        parent_chain=None,
        seller=A,
        now=NOW,
        min_delta=None,
        max_delta=None,
        unit_price=None,
        target=None,
        expiration=None,
    )
    assert ok and not isinstance(spec, Failure)
    assert spec.min_delta == 100 and spec.max_delta == 300 and spec.net_delta == 0 and spec.unit_price is None
    # 編集で範囲を変えられる（点指定への変更も可）
    ok2, spec2 = kyosai.resolve_offer_frame_edit(
        frame=frame,
        parent_chain=None,
        seller=A,
        now=NOW,
        min_delta=300,
        max_delta=300,
        unit_price=None,
        target=None,
        expiration=None,
    )
    assert ok2 and not isinstance(spec2, Failure) and spec2.min_delta == 300 and spec2.max_delta == 300
    # 範囲外・負数・H_min > H_max は拒否
    for bad_min, bad_max in ((-1, 100), (300, 100), (0, TOTAL + 1)):
        ok_x, why_x = kyosai.resolve_offer_frame_edit(
            frame=frame,
            parent_chain=None,
            seller=A,
            now=NOW,
            min_delta=bad_min,
            max_delta=bad_max,
            unit_price=None,
            target=None,
            expiration=None,
        )
        assert not ok_x and isinstance(why_x, Failure) and why_x.code == "kyosai_bad_abs_band"
    # 編集で単価を渡しても None 固定
    ok3, spec3 = kyosai.resolve_offer_frame_edit(
        frame=frame,
        parent_chain=None,
        seller=A,
        now=NOW,
        min_delta=None,
        max_delta=None,
        unit_price=500,
        target=None,
        expiration=None,
    )
    assert ok3 and not isinstance(spec3, Failure) and spec3.unit_price is None


def test_allocate_auction_bids_deducts_active_win_from_separate_standby_room():
    allocs, _ = kyosai_auction.allocate_auction_bids(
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
    assert kyosai_auction.find_outbid_ask_ids(node_caps, asks) == [3]
    # 入札対象チェーン (1,) は 60 で埋まったので 59 以下が必要（上限 100 で空きがあれば 100）
    assert kyosai_auction.max_required_ask_price(100, (1,), node_caps, asks) == 59
    # 入札対象が (2,) のみなら、node2 は 50 で埋まっているので 49 以下
    assert kyosai_auction.max_required_ask_price(100, (2,), node_caps, asks) == 49
    # まだ空きがあるチェーンなら上限単価そのまま
    assert kyosai_auction.max_required_ask_price(100, (1,), {1: 100}, []) == 100
    # 0単価で既に満杯なら入札不可（None）
    zero_full = [kyosai.AuctionBidInput(1, B, 0, 5, (1,))]
    assert kyosai_auction.max_required_ask_price(100, (1,), {1: 5}, zero_full) is None


def test_allocate_reverse_auction_bids_cheap_first_with_caps_and_standby():
    """#239: 逆競りの締切配分は安い売り入札順（同単価先着）で、買い手残高・買い枠上限・譲渡可能口数・ペア上限・カタギで絞る。"""
    node_caps = {1: 12}
    active = [
        kyosai.AuctionBidInput(1, B, 80, 6, (1,)),
        kyosai.AuctionBidInput(2, C, 50, 6, (1,)),  # 安いので先に約定
    ]
    standby = [kyosai.AuctionBidInput(3, 4, 60, 5, (1,))]
    allocs, consumed = kyosai_auction.allocate_reverse_auction_bids(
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
    allocs2, consumed2 = kyosai_auction.allocate_reverse_auction_bids(
        buyer_units_cap=0,
        buyer_cash=100_000,
        node_caps=node_caps,
        active_bids=[kyosai.AuctionBidInput(1, B, 80, 6, (1,))],
        seller_transferable={B: 10},
        eligible_sellers=frozenset({B}),
    )
    assert allocs2[0].status == "lost" and allocs2[0].won_units == 0 and consumed2 == {}
    allocs3, _ = kyosai_auction.allocate_reverse_auction_bids(
        buyer_units_cap=10,
        buyer_cash=100_000,
        node_caps=node_caps,
        active_bids=[kyosai.AuctionBidInput(1, B, 80, 6, (1,))],
        seller_transferable={B: 10},
        eligible_sellers=frozenset(),  # B はカタギでない
    )
    assert allocs3[0].status == "lost" and allocs3[0].won_units == 0

    # 単価 0（無償）は残高で縮めない
    allocs4, consumed4 = kyosai_auction.allocate_reverse_auction_bids(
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
    assert kyosai_auction.max_required_ask_price(300, (1, 2), node_caps, bids) == 149


def test_allocate_reverse_auction_bids_deducts_seller_transferable_across_bids():
    allocs, consumed = kyosai_auction.allocate_reverse_auction_bids(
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


# ----------------------------- 両建て band 競り盤の同時ネッティング精算（#239 Phase B） ----------------------------- #


def _band_caps():
    """band #1 [-10, +10]・売り子 #2 (cap 8)・買い子 #3 (cap 6) のノード残枠。"""
    return {1: 10, 2: 8}, {1: 10, 3: 6}


def _bid(bid_id: int, bidder: int, price: int, units: int, chain: tuple[int, ...]) -> kyosai.AuctionBidInput:
    return kyosai.AuctionBidInput(bid_id, bidder, price, units, chain)


def test_band_netting_pairs_settle_with_zero_holdings_and_cash_broker():
    """元手口数 0・残高 0 のオーナーでも、0.95*bid >= ask ならペア相殺でブローカー仲介が成立する（#239 Phase B）。"""
    sell_caps, buy_caps = _band_caps()
    res = kyosai_auction.allocate_band_auction_netting(
        node_sell_caps=sell_caps,
        node_buy_caps=buy_caps,
        owner_holdings=0,
        owner_cash=0,
        total_units=TOTAL,
        active_buy_bids=[_bid(1, B, 200, 5, (1, 2))],
        active_sell_bids=[_bid(2, C, 100, 5, (1, 3))],
    )
    by_id = {a.bid_id: a for a in res.allocations}
    assert by_id[1].won_units == 5 and by_id[1].status == "won" and by_id[1].side == "buy"
    assert by_id[2].won_units == 5 and by_id[2].status == "won" and by_id[2].side == "sell"
    # ペアは net_delta も保有も不変相当: 消費は両チェーンに同じだけ乗り、正味 0
    assert res.won_sell_units == 5 and res.won_buy_units == 5
    assert res.consumed_sell == {1: 5, 2: 5} and res.consumed_buy == {1: 5, 3: 5}


def test_band_netting_rejects_pair_when_owner_cash_would_go_negative():
    """0.95*bid < ask で元手 0 ならペアは成立せず、保有 0 なら片側精算もできないので全落選（#239 Phase B）。"""
    sell_caps, buy_caps = _band_caps()
    res = kyosai_auction.allocate_band_auction_netting(
        node_sell_caps=sell_caps,
        node_buy_caps=buy_caps,
        owner_holdings=0,
        owner_cash=0,
        total_units=TOTAL,
        active_buy_bids=[_bid(1, B, 100, 5, (1, 2))],  # 0.95*100=95 < 190
        active_sell_bids=[_bid(2, C, 190, 5, (1, 3))],
    )
    by_id = {a.bid_id: a for a in res.allocations}
    assert by_id[1].won_units == 0 and by_id[1].status == "lost" and by_id[1].refund_amount == 500
    assert by_id[2].won_units == 0 and by_id[2].status == "lost"
    assert res.won_sell_units == 0 and res.won_buy_units == 0
    # 残高がある分だけペアは成立する: cash 500 なら 95*5=475 <= 500 なので 5口ペア成立
    res2 = kyosai_auction.allocate_band_auction_netting(
        node_sell_caps=sell_caps,
        node_buy_caps=buy_caps,
        owner_holdings=0,
        owner_cash=500,
        total_units=TOTAL,
        active_buy_bids=[_bid(1, B, 100, 5, (1, 2))],
        active_sell_bids=[_bid(2, C, 190, 5, (1, 3))],
    )
    by_id2 = {a.bid_id: a for a in res2.allocations}
    assert by_id2[1].won_units == 5 and by_id2[2].won_units == 5


def test_band_netting_one_sided_fills_respect_band_room_holdings_and_caps():
    """ペア後の片側精算はバンド余枠 [-S, +B]・保有 H・子枠上限・総口数-H の範囲で約定する。"""
    sell_caps, buy_caps = _band_caps()
    # 保有 H=6: 買い入札のみ。band 売り余枠 10・子枠 8・H 6 の min で 6口約定
    res = kyosai_auction.allocate_band_auction_netting(
        node_sell_caps=sell_caps,
        node_buy_caps=buy_caps,
        owner_holdings=6,
        owner_cash=0,
        total_units=TOTAL,
        active_buy_bids=[_bid(1, B, 200, 5, (1, 2)), _bid(2, C, 150, 5, (1, 2))],
        active_sell_bids=[],
    )
    by_id = {a.bid_id: a for a in res.allocations}
    assert by_id[1].won_units == 5 and by_id[1].status == "won"  # 高単価順
    assert by_id[2].won_units == 1 and by_id[2].status == "partial" and by_id[2].refund_amount == 4 * 150
    assert res.won_sell_units == 6 and res.won_buy_units == 0
    # 売り入札のみ: band 買い余枠 10・子枠 6・総口数-H の範囲。オーナー残高で代金を払える分だけ
    res2 = kyosai_auction.allocate_band_auction_netting(
        node_sell_caps=sell_caps,
        node_buy_caps=buy_caps,
        owner_holdings=6,
        owner_cash=500,
        total_units=TOTAL,
        active_buy_bids=[],
        active_sell_bids=[_bid(1, B, 100, 4, (1, 3)), _bid(2, C, 80, 4, (1, 3))],
        seller_transferable={B: 10, C: 10},
    )
    by_id2 = {a.bid_id: a for a in res2.allocations}
    assert by_id2[2].won_units == 4 and by_id2[2].status == "won"  # 安単価順: C(80) が残高 500//80=6 口で 4口
    assert by_id2[1].won_units == 1 and by_id2[1].status == "partial"  # 残高 500-320=180 → 100 で 1口だけ
    assert res2.won_sell_units == 0 and res2.won_buy_units == 5


def test_band_netting_standby_promotes_via_remaining_pair_and_wallet_charge():
    """standby は返金済みのまま、残存ペア相殺で繰り上がり、買い脚は wallet_charge（現金引き落とし）になる。"""
    sell_caps, buy_caps = _band_caps()
    res = kyosai_auction.allocate_band_auction_netting(
        node_sell_caps=sell_caps,
        node_buy_caps=buy_caps,
        owner_holdings=0,
        owner_cash=0,
        total_units=TOTAL,
        active_buy_bids=[_bid(1, B, 200, 5, (1, 2))],
        active_sell_bids=[],  # active の売り入札がないので phase 1 ではペアは組めない
        standby_buy_bids=[_bid(2, C, 210, 5, (1, 2))],  # standby の買い入札（active より高単価なので先にペアへ）
        standby_sell_bids=[_bid(3, 4, 100, 5, (1, 3))],  # standby の売り入札
        bidder_cash={C: 2_100},  # standby 買い手のその時点の残高（210*5=2100 足りる）
        seller_transferable={4: 5},
    )
    by_id = {a.bid_id: a for a in res.allocations}
    # 残存ペア相殺は高単価順: standby 買い C(210) × standby 売り(100) が 5口ペアで成立（0.95*210=199.5 >= 100）
    assert by_id[2].won_units == 5 and by_id[2].status == "won"
    assert by_id[2].refund_amount == 0 and by_id[2].wallet_charge == 1_050  # standby は預かりゼロ → 全額 wallet_charge
    assert by_id[3].won_units == 5 and by_id[3].status == "won"
    # active B(200) は売り脚が尽きて lost（エスクロー全額返金）
    assert by_id[1].won_units == 0 and by_id[1].status == "lost" and by_id[1].refund_amount == 1_000
    assert res.won_sell_units == 5 and res.won_buy_units == 5


def test_band_netting_standby_buy_wins_with_wallet_charge_when_room_remains():
    """片側の standby 買い入札は、バンド売り余枠と保有 H が残っていれば wallet_charge で繰り上がる。"""
    sell_caps, buy_caps = _band_caps()
    res = kyosai_auction.allocate_band_auction_netting(
        node_sell_caps=sell_caps,
        node_buy_caps=buy_caps,
        owner_holdings=4,
        owner_cash=0,
        total_units=TOTAL,
        active_buy_bids=[],
        active_sell_bids=[],
        standby_buy_bids=[_bid(1, B, 200, 6, (1, 2))],
        bidder_cash={B: 1_200},  # 200*6=1200 ちょうど
    )
    by_id = {a.bid_id: a for a in res.allocations}
    # 保有 H=4 が上限なので 4口だけ partial。預かりゼロなので refund 0・wallet_charge=800
    assert by_id[1].won_units == 4 and by_id[1].status == "partial"
    assert by_id[1].refund_amount == 0 and by_id[1].wallet_charge == 800
    assert res.won_sell_units == 4
    # 残高不足の standby は約定できない
    res2 = kyosai_auction.allocate_band_auction_netting(
        node_sell_caps=sell_caps,
        node_buy_caps=buy_caps,
        owner_holdings=4,
        owner_cash=0,
        total_units=TOTAL,
        active_buy_bids=[],
        active_sell_bids=[],
        standby_buy_bids=[_bid(1, B, 200, 6, (1, 2))],
        bidder_cash={B: 100},
    )
    assert {a.bid_id: a for a in res2.allocations}[1].won_units == 0


def test_band_netting_child_caps_and_pair_rooms_limit_and_result_is_commutative():
    """子枠個別上限・ペア日次上限で縮み、結果は入札の提示順に依らず不変（可換）。"""
    sell_caps, buy_caps = _band_caps()
    args: dict = {
        "node_sell_caps": sell_caps,
        "node_buy_caps": buy_caps,
        "owner_holdings": 0,
        "owner_cash": 0,
        "total_units": TOTAL,
        "active_buy_bids": [_bid(1, B, 200, 8, (1, 2)), _bid(2, C, 210, 3, (1, 2))],  # 子枠 cap 8・band 売り余枠 10
        "active_sell_bids": [_bid(3, 4, 90, 9, (1, 3))],  # 子枠 cap 6・band 買い余枠 10・transferable は後で
        "seller_transferable": {4: 9},
        "buyer_pair_room": {B: 1_500, C: 100_000},  # B は 200 で 7口分まで
        "seller_pair_room": {4: 100_000},
    }
    res = kyosai_auction.allocate_band_auction_netting(**args)
    by_id = {a.bid_id: a for a in res.allocations}
    # ペアは高買い C(210)×売り(90) から: 子枠買い cap 6・売り子 cap 8・B のペア残 1500 で 7口…順に C3口 → 残5口を B と
    assert by_id[2].won_units == 3 and by_id[2].status == "won"
    assert by_id[3].won_units == 6 and by_id[3].status == "partial"  # 売り子は買い子 cap 6 まで
    assert (
        by_id[1].won_units == 3 and by_id[1].status == "partial"
    )  # 残り売り 3口 を B(200) とペア（pair 残 1500-600=900 充足）
    assert res.won_sell_units == 6 and res.won_buy_units == 6
    # 提示順を逆にしても同じ結果（可換）
    args2 = dict(args)
    args2["active_buy_bids"] = [_bid(2, C, 210, 3, (1, 2)), _bid(1, B, 200, 8, (1, 2))]
    res2 = kyosai_auction.allocate_band_auction_netting(**args2)
    assert {a.bid_id: (a.won_units, a.status) for a in res2.allocations} == {
        a.bid_id: (a.won_units, a.status) for a in res.allocations
    }


def test_band_netting_pairs_exceed_band_single_side_caps_and_skip_broke_standby():
    """共有バンド [-3, +3] の単体上限を超えてもペア相殺なら子枠上限まで成立し、残高不足 standby はスキップして後続と組む。"""
    sell_caps = {1: 3, 2: 6}
    buy_caps = {1: 3, 3: 6}
    res = kyosai_auction.allocate_band_auction_netting(
        node_sell_caps=sell_caps,
        node_buy_caps=buy_caps,
        owner_holdings=0,
        owner_cash=0,
        total_units=TOTAL,
        active_buy_bids=[_bid(1, B, 200, 3, (1, 2))],
        active_sell_bids=[_bid(2, C, 100, 3, (1, 3))],
        standby_buy_bids=[
            _bid(3, 4, 250, 3, (1, 2)),  # 残高 100 で 1口も買えないためスキップされるべき
            _bid(4, 5, 200, 3, (1, 2)),  # 後続の standby 買いが 3口ペア成立
        ],
        standby_sell_bids=[_bid(5, 6, 100, 3, (1, 3))],
        bidder_cash={4: 100, 5: 1_000},
        seller_transferable={C: 3, 6: 3},
    )
    by_id = {a.bid_id: a for a in res.allocations}
    assert by_id[1].won_units == 3 and by_id[2].won_units == 3
    assert by_id[3].won_units == 0 and by_id[3].status == "lost"
    assert by_id[4].won_units == 3 and by_id[4].wallet_charge == 600
    assert by_id[5].won_units == 3
    assert res.won_sell_units == 6 and res.won_buy_units == 6
    assert res.consumed_sell == {1: 6, 2: 6} and res.consumed_buy == {1: 6, 3: 6}


def test_band_netting_band_abs_room_derives_from_running_holdings_not_pair_shifts():
    """#462: ペア相殺は保有口数 H を変えないのに band_abs ノードの caps をシフトすると残枠が水増しされ、
    その後の片側精算で H が絶対バンド [H_min, H_max] を逸脱しうる。band_abs の残枠は実行中の H から導出する。

    再現: H=10・絶対バンド [5,15]。ノード 3 が band_abs、買い入札 b1 は 3 配下の売り子 4 経由、
    売り入札 s1 は盤直下の買い子 5 経由、s2 は 3 配下の買い子 6 経由。ペア b1×s1（H 不変）の
    キャップシフトで 3 の買い残が 5→8 に水増しされ、s2 が 8口 約定して H=18 > 15 になる（修正前）。
    修正後は s2 は実行中の H から導出した真の買い残 5口 までしか約定しない。"""
    H, H_MIN, H_MAX = 10, 5, 15
    sell_caps = {1: 100, 2: 10, 3: H - H_MIN, 4: 5, 5: 0, 6: 0}
    buy_caps = {1: 100, 2: 10, 3: H_MAX - H, 4: 0, 5: 5, 6: 10}
    b1 = _bid(1, B, 200, 3, (1, 2, 3, 4))
    s1 = _bid(2, C, 100, 3, (1, 2, 5))
    s2 = _bid(3, 4, 100, 8, (1, 2, 3, 6))
    res = kyosai_auction.allocate_band_auction_netting(
        node_sell_caps=sell_caps,
        node_buy_caps=buy_caps,
        owner_holdings=H,
        owner_cash=100_000,
        total_units=TOTAL,
        active_buy_bids=[b1],
        active_sell_bids=[s1, s2],
        seller_transferable={C: 10, 4: 10},
        abs_bands={3: (H_MIN, H_MAX)},
    )
    by_id = {a.bid_id: a for a in res.allocations}
    assert by_id[1].won_units == 3 and by_id[2].won_units == 3  # ペア相殺（H は不変）
    assert by_id[3].won_units == 5  # 真の買い残 H_max−H=5 まで（修正前は水増しされた 8口 が約定した）
    h_final = H - res.won_sell_units + res.won_buy_units
    assert h_final == H_MAX and H_MIN <= h_final <= H_MAX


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
