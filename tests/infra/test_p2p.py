"""プレイヤー間の取引（定価の市場と競り）: 値段の幅・手数料・入札・預かり・精算・送金の抜け道対策。"""

import asyncio
import time
from types import SimpleNamespace

import pytest

from cogs.p2p import cog as p2p_cog
from domain import horse as horse_mod
from domain import p2p, shop, teiai
from infra.db.repositories import open_repositories
from tests.fakes import as_interaction, invoke, must
from tests.support import make_p2p_cog, make_shop_cog, make_test_bot, set_test_balance, set_test_debt

pytestmark = pytest.mark.real_scope

G = 10
S, B, C = 1, 2, 3  # 売り手・買い手・もう1人
NOW = 1_800_000_000.0
CARROT = shop.CARROT
CARD = next(i.id for i in shop.CATALOG if i.kind == shop.CARD_COLOR and not i.limited)


@pytest.fixture
def eco(tmp_path):
    e = open_repositories(str(tmp_path / "t.db"), strict=True).for_guild(G)
    for uid in (S, B, C):
        e.wallet.credit(uid, 500_000, "テスト")
    return e


def give(eco, uid, item, qty=1):
    eco.db.conn.execute(
        "INSERT INTO inventory (guild_id, user_id, item_id, qty) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(guild_id, user_id, item_id) DO UPDATE SET qty = qty + excluded.qty",
        (G, uid, item, qty),
    )
    eco.db.conn.commit()


def horse(eco, uid=S, name="ホース"):
    give(eco, uid, shop.HORSE_VOUCHER)
    ok, hid = eco.horses.horse_create(uid, name, "栗毛", "🟥")
    assert ok
    return hid


# ----------------------------- 純粋なロジック ----------------------------- #
def test_only_consumables_and_cosmetics_are_tradable():
    assert p2p.tradable(CARROT) and p2p.tradable(CARD) and p2p.tradable(shop.GOLD_CARROT)
    assert not p2p.tradable("title_regular") and not p2p.tradable(shop.INSIDER_MEMO)
    assert not any(
        p2p.tradable(i.id)
        for i in shop.CATALOG
        if i.kind in (shop.COLLECTION, shop.TITLE) or (i.limited and i.kind != shop.RELIC)
    )
    assert all(p2p.tradable(i.id) for i in shop.CATALOG if i.kind == shop.RELIC)  # 発掘品は、買えないが、取引できる
    assert not p2p.tradable("ない品")


def test_price_range_follows_the_list_price_and_the_fee_and_increment_rules():
    carrot_price = shop.BY_ID[CARROT].price
    lo, hi = p2p.price_range("item", CARROT, 3)
    assert lo == max(p2p.MIN_PRICE, int(3 * carrot_price * 0.10)) and hi == 3 * carrot_price * 5
    assert p2p.price_range("horse") == p2p.HORSE_PRICE_RANGE
    assert p2p.fee_of(10_000) == 500
    assert p2p.min_next_bid(1_000, 0) == 1_000  # 最初は開始価格
    assert p2p.min_next_bid(1_000, 1_000) == 1_100  # 5% か 100 の大きいほう
    assert p2p.min_next_bid(1_000, 10_000) == 10_500
    assert p2p.end_after_bid(1_000.0, 100.0) == 1_000.0  # 締切まで十分あれば、延びない
    assert p2p.end_after_bid(1_000.0, 900.0) == 1_200.0  # 締切の5分前を切ったら、5分延びる


def test_pair_daily_limit_for_is_the_working_capital_rate_with_a_floor():
    assert p2p.PAIR_DAILY_LIMIT_FLOOR == 20_000 and p2p.PAIR_DAILY_LIMIT_RATE == 0.20
    assert p2p.pair_daily_limit_for(0) == 20_000  # 運転資本ゼロでも床の 20,000
    assert p2p.pair_daily_limit_for(-5_000) == 20_000  # 運転資本が負でも床（支払いは 0 扱い）
    assert p2p.pair_daily_limit_for(50_000) == 20_000  # 10,000 は床に負ける
    assert p2p.pair_daily_limit_for(500_000) == 100_000
    assert p2p.pair_daily_limit_for(1_234_567) == 246_913  # floor(1,234,567 × 0.20)


# ----------------------------- 出品 ----------------------------- #
def test_listing_an_item_takes_it_from_the_inventory_and_cancel_returns_it(eco):
    give(eco, S, CARROT, 5)
    ok, lid = eco.p2p.p2p_list(S, "item", CARROT, 2, "fixed", 1_500, None, NOW)
    assert ok and eco.shop.inventory(S)[CARROT] == 3  # 出した分は、預かられる
    assert eco.p2p.p2p_cancel(S, lid, NOW + 1)[0] and eco.shop.inventory(S)[CARROT] == 5
    assert not eco.p2p.p2p_cancel(S, lid, NOW + 2)[0]  # もう取り消せない


def test_listing_validates_ownership_price_range_kind_and_the_active_limit(eco):
    give(eco, S, CARROT, 1)
    assert not eco.p2p.p2p_list(S, "item", CARROT, 5, "fixed", 1_000, None, NOW)[0]  # 持っていない数
    assert not eco.p2p.p2p_list(S, "item", CARROT, 1, "fixed", 10, None, NOW)[0]  # 安すぎる（送金の抜け道・投げ売り）
    assert not eco.p2p.p2p_list(S, "item", CARROT, 1, "fixed", 900_000, None, NOW)[0]  # 高すぎる（送金の抜け道）
    assert not eco.p2p.p2p_list(S, "item", "title_regular", 1, "fixed", 5_000, None, NOW)[0]  # 称号は売れない
    assert not eco.p2p.p2p_list(S, "item", CARROT, 1, "auction", 1_000, 5, NOW)[0]  # 競りの長さは決まった中から
    give(eco, S, shop.INSURANCE, 10)
    for _ in range(p2p.MAX_ACTIVE):
        assert eco.p2p.p2p_list(S, "item", shop.INSURANCE, 1, "fixed", 2_000, None, NOW)[0]
    ok, why = eco.p2p.p2p_list(S, "item", shop.INSURANCE, 1, "fixed", 2_000, None, NOW)
    assert not ok and why.code == "p2p_max_active" and why.params["max_active"] == p2p.MAX_ACTIVE


def test_listing_an_equipped_cosmetic_unequips_it(eco):
    give(eco, S, CARD)
    assert eco.shop.equip(S, "card_color", CARD)
    assert eco.shop.get_profile(S)["card_color"] == CARD
    assert eco.p2p.p2p_list(S, "item", CARD, 1, "fixed", shop.BY_ID[CARD].price, None, NOW)[0]
    assert eco.shop.get_profile(S)["card_color"] is None and CARD not in eco.shop.inventory(S)


# ----------------------------- 定価で買う ----------------------------- #
def test_buying_pays_the_seller_minus_the_fee_and_moves_the_item(eco):
    give(eco, S, CARROT, 2)
    _, lid = eco.p2p.p2p_list(S, "item", CARROT, 2, "fixed", 2_000, None, NOW)
    s0, b0, cash0 = eco.wallet.balance(S), eco.wallet.balance(B), eco.bank.bank_status(time.time())["cash"]
    ok, paid = eco.p2p.p2p_buy(B, lid, NOW + 1)
    assert ok and paid == 2_000
    assert eco.wallet.balance(B) == b0 - 2_000 and eco.shop.inventory(B)[CARROT] == 2
    assert eco.wallet.balance(S) == s0 + 2_000 - p2p.fee_of(2_000)  # 手数料を引いた額
    assert eco.bank.bank_status(time.time())["cash"] > cash0  # 手数料は帝愛銀行の収入
    assert eco.p2p.p2p_get(lid)["status"] == "sold" and not eco.p2p.p2p_buy(C, lid, NOW + 2)[0]


def test_buy_checks_self_balance_debt_ownership_and_expiry(eco):
    give(eco, S, CARD)
    _, lid = eco.p2p.p2p_list(S, "item", CARD, 1, "fixed", shop.BY_ID[CARD].price, None, NOW)
    assert eco.p2p.p2p_buy(S, lid, NOW + 1)[1].code == "p2p_self_buy"
    give(eco, B, CARD)
    assert eco.p2p.p2p_buy(B, lid, NOW + 1)[1].code == "already_owned"  # 見た目の品は、1つだけ
    set_test_balance(eco, C, 10, guild_id=G)
    assert (
        eco.p2p.p2p_buy(C, lid, NOW + 1)[1].code == "insufficient_balance_need"
        and eco.shop.inventory(S).get(CARD) is None
    )
    assert not eco.p2p.p2p_buy(C, lid, NOW + p2p.FIXED_DAYS * 86400 + 1)[0]  # 期限切れ


def test_a_debtor_cannot_buy(eco):
    give(eco, S, CARROT)
    _, lid = eco.p2p.p2p_list(S, "item", CARROT, 1, "fixed", 1_000, None, NOW)
    with eco.db.tx():
        set_test_debt(eco, B, 5000, guild_id=G)
    ok, why = eco.p2p.p2p_buy(B, lid, NOW + 1)
    assert not ok and why.code == "p2p_katagi_only"


# ----------------------------- 馬の売買 ----------------------------- #
def test_horse_is_escrowed_while_listed_and_moves_to_the_buyer(eco):
    hid = horse(eco, S)
    ok, lid = eco.p2p.p2p_list(S, "horse", str(hid), 1, "fixed", 40_000, None, NOW)
    assert ok and eco.horses.horse_list(S) == [] and eco.horses.horse_get(hid)["owner_id"] == p2p.ESCROW_OWNER
    assert eco.horses.horse_count_for(G, S) == 1  # 出品中も、持ち数に数える
    assert eco.p2p.p2p_buy(B, lid, NOW + 1)[0]
    assert [h["id"] for h in eco.horses.horse_list(B)] == [hid] and eco.horses.horse_get(hid)[
        "name"
    ] == "ホース"  # 名前・ステータスは、そのまま


def test_a_horse_scheduled_for_a_race_cannot_be_listed_and_listing_does_not_free_a_slot(eco):
    hid = horse(eco, S)
    rid = eco.races.race_create_special(NOW, 10, 10)
    assert eco.races.race_register(S, hid, rid, NOW + 1)[0]
    ok, why = eco.p2p.p2p_list(S, "horse", str(hid), 1, "fixed", 40_000, None, NOW + 2)
    assert not ok and why.code == "p2p_horse_in_race"
    eco.races.race_withdraw(S, hid, rid, NOW + 3)
    others = [horse(eco, S, f"馬{i}") for i in range(horse_mod.MAX_HORSES - 1)]
    assert len(others) == horse_mod.MAX_HORSES - 1
    assert eco.p2p.p2p_list(S, "horse", str(hid), 1, "fixed", 40_000, None, NOW + 4)[0]
    give(eco, S, shop.HORSE_VOUCHER)
    ok, why = eco.horses.horse_create(S, "4頭目", "栗毛", "🟥")  # 出品中の馬も数えるので、3頭を超えて持てない
    assert not ok and why.code == "horse_max_owned"


def test_cancelling_a_horse_listing_returns_the_horse(eco):
    hid = horse(eco, S)
    _, lid = eco.p2p.p2p_list(S, "horse", str(hid), 1, "auction", 30_000, 6, NOW)
    assert eco.p2p.p2p_cancel(S, lid, NOW + 1)[0] and eco.horses.horse_get(hid)["owner_id"] == S


def test_buyer_with_three_horses_cannot_buy_another(eco):
    for i in range(horse_mod.MAX_HORSES):
        horse(eco, B, f"持ち馬{i}")
    hid = horse(eco, S)
    _, lid = eco.p2p.p2p_list(S, "horse", str(hid), 1, "fixed", 40_000, None, NOW)
    ok, why = eco.p2p.p2p_buy(B, lid, NOW + 1)
    assert not ok and why.code == "p2p_horse_limit"


# ----------------------------- 競り ----------------------------- #
def test_bidding_escrows_money_refunds_the_outbid_and_extends_near_the_end(eco):
    give(eco, S, CARROT, 3)
    _, lid = eco.p2p.p2p_list(S, "item", CARROT, 3, "auction", 1_000, 1, NOW)
    b0, c0 = eco.wallet.balance(B), eco.wallet.balance(C)
    bid1 = eco.p2p.p2p_bid(B, lid, 900, NOW + 10)[1]
    assert bid1.code == "p2p_bid_min" and bid1.params["need"] == 1_000  # 開始価格より低い
    ok, end = eco.p2p.p2p_bid(B, lid, 1_000, NOW + 10)
    assert ok and eco.wallet.balance(B) == b0 - 1_000  # お金は預かられる
    assert eco.p2p.p2p_bid(B, lid, 1_500, NOW + 11)[1].code == "p2p_already_highest_bidder"
    bid2 = eco.p2p.p2p_bid(C, lid, 1_050, NOW + 12)[1]
    assert bid2.code == "p2p_bid_min" and bid2.params["need"] == 1_100  # 5%（最低100）以上
    ok, _ = eco.p2p.p2p_bid(C, lid, 1_200, NOW + 3_500)  # 締切（NOW+3600）の5分前を切ってから
    assert ok and eco.wallet.balance(B) == b0 and eco.wallet.balance(C) == c0 - 1_200  # 抜かれた人には、戻る
    assert eco.p2p.p2p_get(lid)["end_at"] == NOW + 3_500 + p2p.SNIPE_SECONDS  # 締切が延びた
    assert eco.p2p.p2p_buy(B, lid, NOW + 3_501)[1].code == "p2p_is_auction"  # 競りは「買う」では買えない
    assert not eco.p2p.p2p_cancel(S, lid, NOW + 3_502)[0]  # 入札が入ったら、取り消せない


def test_auction_settles_to_the_highest_bidder_and_pays_the_seller_minus_the_fee(eco):
    give(eco, S, CARROT, 3)
    _, lid = eco.p2p.p2p_list(S, "item", CARROT, 3, "auction", 1_000, 1, NOW)
    eco.p2p.p2p_bid(B, lid, 1_000, NOW + 10)
    eco.p2p.p2p_bid(C, lid, 1_300, NOW + 20)
    s0 = eco.wallet.balance(S)
    assert eco.p2p.p2p_settle(NOW + 100) == []  # まだ締切前
    out = eco.p2p.p2p_settle(NOW + 3_601)
    assert [(r["id"], res) for r, res in out] == [(lid, "sold")]
    assert eco.shop.inventory(C)[CARROT] == 3 and eco.wallet.balance(S) == s0 + 1_300 - p2p.fee_of(1_300)
    done = eco.p2p.p2p_get(lid)
    assert done["status"] == "sold" and done["buyer_id"] == C and done["sold_price"] == 1_300
    assert eco.p2p.p2p_settle(NOW + 7_000) == []  # 二重に精算しない
    assert any(n.code == "p2p_won" for n in eco.notices.take_notices(C)) and any(
        n.code == "p2p_sold" for n in eco.notices.take_notices(S)
    )


def test_unsold_listings_return_to_the_seller(eco):
    give(eco, S, CARROT, 2)
    _, a = eco.p2p.p2p_list(S, "item", CARROT, 1, "auction", 1_000, 1, NOW)
    _, b = eco.p2p.p2p_list(S, "item", CARROT, 1, "fixed", 1_000, None, NOW)
    assert eco.shop.inventory(S).get(CARROT, 0) == 0
    out = eco.p2p.p2p_settle(NOW + p2p.FIXED_DAYS * 86400 + 1)
    assert {res for _, res in out} == {"expired"} and eco.shop.inventory(S)[CARROT] == 2  # 売れ残りは、戻る
    assert eco.p2p.p2p_get(a)["status"] == "expired" and eco.p2p.p2p_get(b)["status"] == "expired"


def test_winner_who_can_no_longer_receive_gets_a_refund_and_the_item_goes_back(eco):
    give(eco, S, CARD)
    _, lid = eco.p2p.p2p_list(S, "item", CARD, 1, "auction", shop.BY_ID[CARD].price, 1, NOW)
    price = shop.BY_ID[CARD].price
    b0 = eco.wallet.balance(B)
    assert eco.p2p.p2p_bid(B, lid, price, NOW + 10)[0]
    give(eco, B, CARD)  # 入札のあと、別の方法で同じ品を手に入れた
    out = eco.p2p.p2p_settle(NOW + 3_601)
    assert [(res) for _, res in out] == ["failed"]
    assert (
        eco.wallet.balance(B) == b0 and eco.shop.inventory(S)[CARD] == 1 and eco.p2p.p2p_get(lid)["status"] == "expired"
    )


# ----------------------------- 送金の抜け道（運転資本ベース・方向別） ----------------------------- #
def test_pair_limit_floor_applies_to_low_working_capital_buyers(eco):
    """運転資本が低い買い手は、最低額（FLOOR=2万）までしかその相手へ支払えない。20,001 で拒否される。"""
    D = 4
    eco.wallet.balance(D)
    with eco.db.tx():
        set_test_balance(eco, D, 30_000, guild_id=G)  # 運転資本 30,000 → 上限は床の 20,000
    assert eco.assets.working_capital_for(G, D, NOW) == 30_000
    assert eco.p2p._pair_limit_for(G, D, NOW) == p2p.PAIR_DAILY_LIMIT_FLOOR == 20_000
    hid = horse(eco, S)
    ok, lid = eco.p2p.p2p_list(S, "horse", str(hid), 1, "fixed", 20_001, None, NOW)
    assert ok  # 単価の固定上限はなく、床超えの値段も出品できる
    ok_buy, why = eco.p2p.p2p_buy(D, lid, NOW + 1)
    assert not ok_buy and why.code == "p2p_pair_limit"
    assert why.params == {"limit": 20_000, "used": 0, "amount": 20_001}  # 20,001 で拒否される
    hid2 = horse(eco, S)
    _, lid2 = eco.p2p.p2p_list(S, "horse", str(hid2), 1, "fixed", 20_000, None, NOW)
    assert eco.p2p.p2p_buy(D, lid2, NOW + 2)[0]  # 20,000 ちょうどは買える


def test_pair_limit_scales_with_the_payers_working_capital_over_100k(eco):
    """現金を多く持つ高運転資本の買い手は運転資本の20%まで大口取引できる（旧10万固定上限を超える）。"""
    with eco.db.tx():
        set_test_balance(eco, B, 1_500_000, guild_id=G)  # 運転資本 1,500,000 → 上限 300,000
    assert eco.assets.working_capital_for(G, B, NOW) == 1_500_000
    limit = eco.p2p._pair_limit_for(G, B, NOW)
    assert limit == 300_000 and limit > 100_000
    hid = horse(eco, S)
    ok, lid = eco.p2p.p2p_list(S, "horse", str(hid), 1, "fixed", 150_000, None, NOW)  # 10万超の高額出品
    assert ok and eco.p2p.p2p_buy(B, lid, NOW + 1)[0]  # 約定時に支払う側の動的上限で通る
    hid2 = horse(eco, S)
    _, lid2 = eco.p2p.p2p_list(S, "horse", str(hid2), 1, "fixed", 150_000, None, NOW)
    ok2, why = eco.p2p.p2p_buy(B, lid2, NOW + 2)
    assert (
        not ok2 and why.code == "p2p_pair_limit" and why.params["used"] == 150_000 and why.params["amount"] == 150_000
    )


def test_pair_limit_ignores_fixed_assets_and_subtracts_liabilities(eco):
    """持ち物・馬・発掘品などの固定資産は運転資本に含めず、負債（帝愛借金）は差し引かれる。"""
    D = 4
    eco.wallet.balance(D)
    with eco.db.tx():
        set_test_balance(eco, D, 200_000, guild_id=G)
    give(eco, D, shop.CARROT, 10)  # 持ち物（固定資産）
    horse(eco, D)  # 馬（固定資産）
    give(eco, D, "relic_vase", 1)  # 発掘品（固定資産）
    assert eco.assets.working_capital_for(G, D, NOW) == 200_000  # 固定資産は運転資本に含まれない
    assert eco.p2p._pair_limit_for(G, D, NOW) == 40_000  # 200,000 × 20%
    with eco.db.tx():
        set_test_debt(eco, D, 60_000, guild_id=G)
    assert eco.assets.working_capital_for(G, D, NOW) == 140_000  # 負債 60,000 が差し引かれる
    assert eco.p2p._pair_limit_for(G, D, NOW) == 28_000


def test_pair_limit_is_counted_per_direction_and_per_pair(eco):
    """A→B の支払いが上限に達しても、B→A は別枠（B の上限まで）。別の相手とも別枠。"""
    D = 4
    eco.wallet.balance(D)
    with eco.db.tx():
        set_test_balance(eco, D, 30_000, guild_id=G)  # D の上限は床の 20,000
    give(eco, S, shop.INSURANCE, 8)
    price = 10_000
    for i in range(2):
        _, lid = eco.p2p.p2p_list(S, "item", shop.INSURANCE, 2, "fixed", price, None, NOW)
        assert eco.p2p.p2p_buy(D, lid, NOW + i + 1)[0]  # D→S が 20,000 に達する
    _, lid = eco.p2p.p2p_list(S, "item", shop.INSURANCE, 2, "fixed", price, None, NOW)
    ok, why = eco.p2p.p2p_buy(D, lid, NOW + 3)
    assert not ok and why.code == "p2p_pair_limit" and why.params["limit"] == 20_000  # D→S は上限
    ok, lid2 = eco.p2p.p2p_list(S, "item", shop.INSURANCE, 2, "fixed", price, None, NOW)
    assert eco.p2p.p2p_buy(C, lid2, NOW + 4)[0]  # 別の相手（C→S）なら買える
    give(eco, D, shop.CARROT, 1)
    _, lid3 = eco.p2p.p2p_list(D, "item", shop.CARROT, 1, "fixed", 1_000, None, NOW)
    assert eco.p2p.p2p_buy(S, lid3, NOW + 5)[0]  # 逆方向 S→D は S の上限の別枠なので買える


def test_the_pair_cap_resets_after_24_hours(eco):
    D = 4
    eco.wallet.balance(D)
    with eco.db.tx():
        set_test_balance(eco, D, 30_000, guild_id=G)
    give(eco, S, shop.INSURANCE, 8)
    price = 10_000
    for i in range(2):
        _, lid = eco.p2p.p2p_list(S, "item", shop.INSURANCE, 2, "fixed", price, None, NOW)
        assert eco.p2p.p2p_buy(D, lid, NOW + i + 1)[0]
    _, lid = eco.p2p.p2p_list(S, "item", shop.INSURANCE, 2, "fixed", price, None, NOW)
    assert not eco.p2p.p2p_buy(D, lid, NOW + 3)[0]  # 20,000 使い切りで拒否
    assert eco.p2p.p2p_buy(D, lid, NOW + 86_400 + 3)[0]  # 24時間たてばまた買える


# ----------------------------- 一覧 ----------------------------- #
def test_active_and_mine_lists(eco):
    give(eco, S, CARROT, 2)
    hid = horse(eco, S)
    _, a = eco.p2p.p2p_list(S, "item", CARROT, 1, "fixed", 1_000, None, NOW)
    _, b = eco.p2p.p2p_list(S, "horse", str(hid), 1, "auction", 30_000, 6, NOW)
    assert {r["id"] for r in eco.p2p.p2p_active(None, NOW + 1)} == {a, b}
    assert [r["id"] for r in eco.p2p.p2p_active("horse", NOW + 1)] == [b]
    eco.p2p.p2p_bid(B, b, 30_000, NOW + 2)
    assert {r["id"] for r in eco.p2p.p2p_mine(S, NOW + 3)["selling"]} == {a, b}
    assert [r["id"] for r in eco.p2p.p2p_mine(B, NOW + 3)["bidding"]] == [b]
    assert eco.p2p.p2p_active(None, NOW + 10 * 86400) == []  # 期限を過ぎたものは出ない


# ----------------------------- Cog ----------------------------- #
class Chan:
    def __init__(self):
        self.sent = []

    async def send(self, **kw):
        self.sent.append(kw)


class It:
    def __init__(self, uid, gid=G, values=None):
        self.user = SimpleNamespace(id=uid)
        self.guild_id = gid
        self.data = {"values": values or []}
        self.sent = []
        self.response = SimpleNamespace(send_message=self._send, send_modal=self._modal)
        self.followup = SimpleNamespace(send=self._send)

    async def _send(self, *a, **kw):
        self.sent.append(kw)

    async def _modal(self, modal):
        self.sent.append({"modal": modal})


@pytest.fixture
def bot(eco):
    return make_test_bot(repos=eco)


@pytest.fixture
def cog(bot):
    return make_p2p_cog(bot)


def _auction_view(cog_shop, uid):
    from cogs.shop import cog as shop_cog

    return shop_cog.ShopView(cog_shop, uid, G, screen="auction")


@pytest.fixture
def shop_cog_obj(bot, cog):
    return make_shop_cog(bot)


def test_sell_view_lists_tradable_items_and_horses_and_the_modal_lists_it(cog, eco):
    give(eco, S, CARROT, 2)
    give(eco, S, "title_regular")  # 称号は、候補に出ない
    hid = horse(eco, S)
    view = p2p_cog.SellView(cog, S, G)
    values = [o.value for _, page in view.pages for o in page]
    assert f"item:{CARROT}" in values and f"horse:{hid}" in values and "item:title_regular" not in values
    go = view.children[1]
    no_pick = It(S)
    asyncio.run(invoke(go, no_pick))
    assert "先に選んでください" in no_pick.sent[-1]["embed"].title  # 選ぶ前に押すと、案内
    asyncio.run(view._on_pick(as_interaction(_PickIt(S, f"item:{CARROT}"))))
    opened = It(S)
    asyncio.run(invoke(go, opened))
    modal = opened.sent[-1]["modal"]
    assert (
        isinstance(modal, p2p_cog.SellModal) and modal.qty is not None and modal.hours is None
    )  # 定価・消耗品: 個数あり
    asyncio.run(view._on_pick(as_interaction(_PickIt(S, f"horse:{hid}"))))
    horse_modal = It(S)
    asyncio.run(view.children[2].callback(as_interaction(horse_modal)))
    m2 = horse_modal.sent[-1]["modal"]
    assert m2.qty is None and m2.hours is not None  # 競り・馬: 個数なし・長さあり


class _PickIt(It):
    def __init__(self, uid, value):
        super().__init__(uid, values=[value])
        self.response = SimpleNamespace(send_message=self._send, send_modal=self._modal, edit_message=self._edit)

    async def _edit(self, **kw):
        self.sent.append(kw)


def test_sell_modal_lists_the_item_and_validates_numbers(cog, eco):
    give(eco, S, CARROT, 3)
    view = p2p_cog.SellView(cog, S, G)
    view.target = f"item:{CARROT}"
    modal = p2p_cog.SellModal(view, "fixed")
    modal.price._value = "abc"
    bad = It(S)
    asyncio.run(modal.on_submit(as_interaction(bad)))
    assert "数字で入れて" in bad.sent[-1]["embed"].description and eco.shop.inventory(S)[CARROT] == 3
    modal.price._value = "1,500"
    must(modal.qty)._value = "2"
    done = It(S)
    asyncio.run(modal.on_submit(as_interaction(done)))
    assert "出品しました" in done.sent[-1]["embed"].title and eco.shop.inventory(S)[CARROT] == 1
    listing = eco.p2p.p2p_active(None)[0]
    assert listing["price"] == 1_500 and listing["qty"] == 2 and listing["mode"] == "fixed"
    view.target = f"item:{CARROT}"
    auction = p2p_cog.SellModal(view, "auction")
    auction.price._value = "1000"
    must(auction.qty)._value = "1"
    must(auction.hours)._value = "6"
    asyncio.run(auction.on_submit(as_interaction(It(S))))
    assert any(r["mode"] == "auction" and r["end_at"] > 0 for r in eco.p2p.p2p_active(None))


def test_auction_screen_shows_player_listings_with_sell_and_mine_buttons(shop_cog_obj, eco):
    give(eco, S, CARROT, 2)
    _, lid = eco.p2p.p2p_list(S, "item", CARROT, 1, "fixed", 1_500, None, time_now())
    view = _auction_view(shop_cog_obj, B)
    labels = [getattr(c, "label", "") for c in view.children]
    assert "📤 出品する" in labels and "📋 自分の取引" in labels and "🛍️ ショップ" in labels
    assert view.auction_tab == "players"  # 出品があるので、最初に、プレイヤーの出品のタブが開く
    assert any(
        isinstance(c, p2p_cog.discord.ui.Select) and "見る出品を選ぶ" in must(c.placeholder) for c in view.children
    )
    text = "\n".join(must(f.value) for f in view.embed().fields)
    assert "にんじん" in text and f"#{lid}" in text  # 競売の画面に、プレイヤーの出品が並ぶ
    assert all(c.row is not None and c.row <= 4 for c in view.children)  # 画面の段に収まっている


def test_picking_a_player_listing_opens_the_detail_and_the_button_buys(shop_cog_obj, cog, eco, monkeypatch):
    give(eco, S, CARROT, 2)
    _, lid = eco.p2p.p2p_list(S, "item", CARROT, 2, "fixed", 1_500, None, time_now())

    async def yes(*a, **k):
        return True

    monkeypatch.setattr(p2p_cog, "confirm_action", yes)
    view = _auction_view(shop_cog_obj, B)
    pick = It(B, values=[str(lid)])
    asyncio.run(view._on_player(as_interaction(pick)))
    sent = pick.sent[-1]
    assert "にんじん" in sent["embed"].title and sent["view"].children and sent["ephemeral"] is True
    asyncio.run(sent["view"]._on_go(It(B)))
    assert eco.shop.inventory(B)[CARROT] == 2
    seller_pick = It(S, values=[str(eco.p2p.p2p_active(None)[0]["id"])]) if eco.p2p.p2p_active(None) else None
    assert seller_pick is None  # 売れたので、もう出ていない


def test_own_listing_has_no_buy_button_and_mine_view_cancels(cog, eco):
    give(eco, S, CARROT)
    _, lid = eco.p2p.p2p_list(S, "item", CARROT, 1, "fixed", 1_000, None, time_now())
    own = It(S)
    asyncio.run(cog.open_detail(own, lid))
    assert not own.sent[-1]["view"].children  # 自分の出品は、買えない
    mine = p2p_cog.MineView(cog, S, G)
    assert f"#{lid}" in must(mine.embed().fields[0].value) and mine.children
    gone = It(S, values=[str(lid)])
    asyncio.run(mine._on_cancel(as_interaction(gone)))
    assert "取り消しました" in gone.sent[-1]["embed"].title and eco.shop.inventory(S)[CARROT] == 1
    empty = p2p_cog.MineView(cog, S, G)
    assert not empty.children and "出していません" in must(empty.embed().fields[0].value)


def test_sell_screen_without_anything_to_sell_says_so(cog, eco):
    nothing = It(C)
    asyncio.run(cog.open_sell(nothing))
    assert "出せるものがありません" in nothing.sent[-1]["embed"].title


def time_now():
    import time

    return time.time()


def test_bid_through_the_modal_and_settlement_announces_the_winner(cog, eco, monkeypatch):
    give(eco, S, CARROT, 2)
    _, lid = eco.p2p.p2p_list(S, "item", CARROT, 2, "auction", 1_000, 1, NOW)
    it = It(B)
    asyncio.run(cog.do_bid(it, lid, 1_200))
    assert "入札しました" in it.sent[-1]["embed"].title and eco.p2p.p2p_get(lid)["bid"] == 1_200
    chan = Chan()
    guild = SimpleNamespace(id=G)
    monkeypatch.setattr(p2p_cog, "announce_channel", lambda g, e: chan)
    monkeypatch.setattr(eco.p2p, "p2p_settle", lambda now=None: eco.p2p.__class__.p2p_settle(eco.p2p, NOW + 5_000))
    asyncio.run(cog._settle_guild(guild))
    assert chan.sent and "落札" in chan.sent[0]["embed"].title and f"<@{B}>" in chan.sent[0]["embed"].description


# ----------------------------- 発掘品の取引（#24） ----------------------------- #
def test_relics_can_be_traded_within_their_reference_value_range(eco):
    rid = "relic_vase"
    value = shop.RELIC_VALUE[rid]
    give(eco, S, rid, 2)
    lo, hi = p2p.price_range("item", rid, 1)
    assert lo == max(p2p.MIN_PRICE, int(value * 0.10)) and hi == value * 5  # 固定のペア上限では切らない
    assert not eco.p2p.p2p_list(S, "item", rid, 1, "fixed", lo - 1, None, NOW)[0]  # 安すぎる
    ok, lid = eco.p2p.p2p_list(S, "item", rid, 1, "fixed", value, None, NOW)
    assert ok and eco.shop.inventory(S)[rid] == 1
    assert eco.p2p.p2p_buy(B, lid, NOW + 1)[0] and eco.shop.inventory(B)[rid] == 1  # 発掘品は、いくつでも持てる
    ok, lid2 = eco.p2p.p2p_list(S, "item", rid, 1, "auction", value, 6, NOW)
    assert ok and eco.p2p.p2p_bid(B, lid2, value, NOW + 10)[0]
    assert eco.p2p.p2p_settle(NOW + 7 * 3600)[0][1] == "sold" and eco.shop.inventory(B)[rid] == 2


def test_price_range_is_the_list_price_band_without_a_fixed_pair_cap(eco):
    """出品単価に10万の固定上限は設けない（★つきの高価な発掘品も定価の5倍まで出せる）。ペア上限は約定時に支払う側で見る。"""
    top = max(shop.RELIC_VALUE, key=lambda key: shop.RELIC_VALUE[key])
    lo, hi = p2p.price_range("item", top, 1)
    assert hi == shop.RELIC_VALUE[top] * 5 and lo <= hi
    plain = "relic_fossil"
    lo, hi = p2p.price_range("item", plain, 1)
    assert hi == shop.RELIC_VALUE[plain] * 5 and lo < shop.RELIC_VALUE[plain] <= hi


def test_listing_over_100k_is_allowed_and_rejected_only_by_the_payers_dynamic_limit(eco):
    """10万超の出品も作成でき、買うときに支払う側の運転資本ベースの上限でのみ拒否される。"""
    give(eco, S, "relic_tear", 1)  # 目安 33,000 → 定価の5倍 = 165,000 まで出せる
    price = 125_000
    ok, lid = eco.p2p.p2p_list(S, "item", "relic_tear", 1, "fixed", price, None, NOW)
    assert ok and price > 100_000
    # C は運転資本 500,000 → 上限 100,000 なので 125,000 は買えない
    with eco.db.tx():
        set_test_balance(eco, C, 500_000, guild_id=G)
    ok_c, why_c = eco.p2p.p2p_buy(C, lid, NOW + 1)
    assert not ok_c and why_c.code == "p2p_pair_limit" and why_c.params["limit"] == 100_000
    # 高運転資本の B なら買える
    with eco.db.tx():
        set_test_balance(eco, B, 1_500_000, guild_id=G)  # 運転資本 1,500,000 → 上限 300,000
    assert eco.p2p.p2p_buy(B, lid, NOW + 2)[0]


# ----------------------------- 競売の画面（タブ・絞り込み・並び順） ----------------------------- #
def test_auction_screen_opens_on_the_shelf_when_no_player_listings_and_tabs_switch(shop_cog_obj, eco):
    view = _auction_view(shop_cog_obj, B)
    assert view.auction_tab == "teiai"  # 出品がなければ、帝愛の棚
    labels = [getattr(c, "label", "") for c in view.children]
    assert any(label.startswith("🤝 プレイヤーの出品（0）") for label in labels)
    give(eco, S, CARROT)
    eco.p2p.p2p_list(S, "item", CARROT, 1, "fixed", 1_000, None, time_now())
    again = _auction_view(shop_cog_obj, B)
    assert again.auction_tab == "players"
    labels = [getattr(c, "label", "") for c in again.children]
    assert any(label.startswith("🤝 プレイヤーの出品（1）") for label in labels)
    tab_it = _PickIt(B, "")
    asyncio.run(again._make_auction_tab("teiai")(as_interaction(tab_it)))
    assert again.auction_tab == "teiai" and "帝愛の棚" in must(again.embed().title)
    assert all(c.row is not None and c.row <= 4 for c in again.children)


def test_player_tab_filters_sorts_and_shows_two_line_entries(shop_cog_obj, eco):
    import time

    now = time.time()
    give(eco, S, CARROT, 2)
    give(eco, S, shop.INSURANCE)
    hid = horse(eco, S)
    _, cheap = eco.p2p.p2p_list(S, "item", CARROT, 1, "fixed", 1_000, None, now)
    _, pricey = eco.p2p.p2p_list(S, "item", shop.INSURANCE, 1, "auction", 3_000, 6, now + 1)
    _, mount = eco.p2p.p2p_list(S, "horse", str(hid), 1, "fixed", 40_000, None, now + 2)
    view = _auction_view(shop_cog_obj, B)
    text = must(view.embed().fields[0].value)
    assert (
        f"#{cheap}" in must(text)
        and f"#{pricey}" in must(text)
        and f"#{mount}" in must(text)
        and "出品 <@1>" in must(text)
        and "締切" in must(text)
    )
    assert text.index(f"#{pricey}") < text.index(f"#{cheap}")  # 締切が近い順（競りの6時間が、定価の7日より先）
    horse_only = _PickIt(B, "")
    asyncio.run(view._make_p2p_filter("horse")(as_interaction(horse_only)))
    assert f"#{mount}" in must(view.embed().fields[0].value) and f"#{cheap}" not in must(view.embed().fields[0].value)
    asyncio.run(view._make_p2p_filter("auction")(as_interaction(_PickIt(B, ""))))
    only_auction = must(view.embed().fields[0].value)
    assert f"#{pricey}" in must(only_auction) and f"#{cheap}" not in must(only_auction)
    asyncio.run(view._make_p2p_filter("all")(as_interaction(_PickIt(B, ""))))
    asyncio.run(view._on_p2p_order(as_interaction(_PickIt(B, "price_desc"))))
    ordered = must(view.embed().fields[0].value)
    assert ordered.index(f"#{mount}") < ordered.index(f"#{pricey}") < ordered.index(f"#{cheap}")  # 高い順
    asyncio.run(view._on_p2p_order(as_interaction(_PickIt(B, "new"))))
    newest = must(view.embed().fields[0].value)
    assert newest.index(f"#{mount}") < newest.index(f"#{pricey}") < newest.index(f"#{cheap}")


def test_empty_player_tab_invites_the_first_seller(shop_cog_obj, eco):
    view = _auction_view(shop_cog_obj, B)
    asyncio.run(view._make_auction_tab("players")(as_interaction(_PickIt(B, ""))))
    assert "最初の出品者" in must(view.embed().fields[0].value)
    assert not any(
        isinstance(c, p2p_cog.discord.ui.Select) and "見る出品" in must(c.placeholder) for c in view.children
    )


# ----------------------------- 出品の告知（チャンネルへの投稿） ----------------------------- #
class PostChan:
    id = 77

    def __init__(self):
        self.sent, self.edits = [], []

    async def send(self, **kw):
        self.sent.append(kw)
        return SimpleNamespace(id=500 + len(self.sent))

    def get_partial_message(self, mid):
        chan = self

        class Partial:
            async def edit(self, **kw):
                chan.edits.append((mid, kw))

        return Partial()


def _guild(chan):
    return SimpleNamespace(id=G, get_channel=lambda cid: chan if cid == chan.id else None, me=object())


def test_listing_is_announced_in_the_channel_and_the_post_follows_bids_and_the_sale(cog, eco, monkeypatch):
    chan = PostChan()
    monkeypatch.setattr(p2p_cog, "announce_channel", lambda g, e: chan)
    guild = _guild(chan)
    give(eco, S, CARROT, 2)
    _, lid = eco.p2p.p2p_list(S, "item", CARROT, 2, "auction", 1_000, 6, NOW)
    assert asyncio.run(cog.announce(guild, lid)) is True
    post = chan.sent[0]
    assert "出品" in post["embed"].title and "にんじん" in post["embed"].title
    assert post["view"].children[0].custom_id == f"p2p:open:{lid}"  # 「見る・買う・入札」のボタン
    row = eco.p2p.p2p_get(lid)
    assert row["channel_id"] == chan.id and row["message_id"] == 501
    eco.p2p.p2p_bid(B, lid, 1_200, NOW + 10)
    asyncio.run(cog.refresh_post(guild, lid))
    mid, kw = chan.edits[-1]
    assert (
        mid == 501
        and "入札あり" not in kw["embed"].title
        and "1,200" in kw["embed"].description + kw["embed"].title + "".join(f.value for f in kw["embed"].fields)
    )
    assert "view" not in kw  # 出ている間は、ボタンを残す
    eco.p2p.p2p_settle(NOW + 7 * 3600)
    asyncio.run(cog.refresh_post(guild, lid))
    mid, kw = chan.edits[-1]
    assert "売れました" in kw["embed"].title and kw["view"] is None  # 売れたら、結果に書き換わり、ボタンが外れる


def test_each_bid_is_announced_as_a_new_post_with_the_bid_button(cog, eco, monkeypatch):
    """出品の投稿の書き換えだけでは流れて気づかれないので、入札のたびに新しく投稿する（メンションは鳴らさない）。"""
    chan = PostChan()
    monkeypatch.setattr(p2p_cog, "announce_channel", lambda g, e: chan)
    give(eco, S, CARROT, 2)
    _, lid = eco.p2p.p2p_list(S, "item", CARROT, 2, "auction", 1_000, 6, NOW)
    it = It(B)
    setattr(it, "guild", _guild(chan))  # noqa: B010  入札の告知だけ、サーバーを持たせる
    asyncio.run(cog.do_bid(it, lid, 1_200))
    post = chan.sent[-1]
    assert (
        "入札" in post["embed"].title
        and f"<@{B}>" in post["embed"].description
        and "1,200" in post["embed"].description
    )
    assert post["view"].children[0].custom_id == f"p2p:open:{lid}"  # その場で入札できるボタン
    assert post["allowed_mentions"].users is False
    before = len(chan.sent)
    asyncio.run(cog.do_bid(it, lid, 1_000))  # 上回らない入札は、告知しない
    assert len(chan.sent) == before


def test_cancelled_and_expired_posts_are_rewritten_and_missing_channels_are_ignored(cog, eco, monkeypatch):
    chan = PostChan()
    monkeypatch.setattr(p2p_cog, "announce_channel", lambda g, e: chan)
    guild = _guild(chan)
    give(eco, S, CARROT, 2)
    _, a = eco.p2p.p2p_list(S, "item", CARROT, 1, "fixed", 1_000, None, NOW)
    asyncio.run(cog.announce(guild, a))
    eco.p2p.p2p_cancel(S, a, NOW + 1)
    asyncio.run(cog.refresh_post(guild, a))
    assert "取り消されました" in chan.edits[-1][1]["embed"].title
    _, b = eco.p2p.p2p_list(S, "item", CARROT, 1, "auction", 1_000, 1, NOW)
    asyncio.run(cog.announce(guild, b))
    eco.p2p.p2p_settle(NOW + 3_601)
    asyncio.run(cog.refresh_post(guild, b))
    assert "売れ残り" in chan.edits[-1][1]["embed"].title
    assert asyncio.run(cog.announce(None, b)) is False  # サーバーがなければ、何もしない
    monkeypatch.setattr(p2p_cog, "announce_channel", lambda g, e: None)
    assert asyncio.run(cog.announce(guild, b)) is False  # 告知チャンネルがなければ、投稿しない（出品は、そのまま）
    asyncio.run(cog.refresh_post(None, b))  # 投稿を覚えていなくても、落ちない


def test_selling_through_the_modal_posts_the_announcement(cog, eco, monkeypatch):
    chan = PostChan()
    monkeypatch.setattr(p2p_cog, "announce_channel", lambda g, e: chan)
    give(eco, S, CARROT, 2)
    view = p2p_cog.SellView(cog, S, G)
    view.target = f"item:{CARROT}"
    modal = p2p_cog.SellModal(view, "fixed")
    modal.price._value = "1500"
    must(modal.qty)._value = "1"
    done = It(S)
    monkeypatch.setattr(done, "guild", _guild(chan), raising=False)
    asyncio.run(modal.on_submit(as_interaction(done)))
    assert chan.sent and "告知チャンネルに" in done.sent[-1]["embed"].description
    assert eco.p2p.p2p_active(None)[0]["message_id"] == 501


def test_the_announce_button_opens_the_detail_for_anyone(cog, eco, monkeypatch):
    from cogs.shared.bridges import BotBridges, IP2PListingBridge

    give(eco, S, CARROT)
    _, lid = eco.p2p.p2p_list(S, "item", CARROT, 1, "fixed", 1_000, None, time_now())
    button = p2p_cog.ListingButton(lid)
    bridges = BotBridges()
    bridges.register(IP2PListingBridge, cog)
    it = It(B)
    monkeypatch.setattr(it, "client", SimpleNamespace(bridges=bridges), raising=False)
    asyncio.run(invoke(button, it))
    assert "にんじん" in it.sent[-1]["embed"].title and it.sent[-1]["view"].children
    gone = It(B)
    monkeypatch.setattr(gone, "client", SimpleNamespace(bridges=BotBridges()), raising=False)
    asyncio.run(invoke(button, gone))
    assert "いまは使えません" in gone.sent[-1]["embed"].title


# ----------------------------- 破産猶予・破産中の取引の遮断（#25） ----------------------------- #
def _into_grace(eco, uid):
    """uid を、破産猶予に入る借金の額にする。"""
    eco.wallet.balance(uid)
    with eco.db.tx():
        set_test_balance(eco, uid, 0, guild_id=G)
        eco.debt.owe_for(G, uid, teiai.GRACE_DEBT + 5_000, "テスト")
    assert eco.bank.grace_until(uid) is not None


def test_a_user_in_grace_cannot_list_buy_or_bid(eco):
    give(eco, S, CARROT, 2)
    _, fixed = eco.p2p.p2p_list(S, "item", CARROT, 1, "fixed", 1_000, None, NOW)
    _, auction = eco.p2p.p2p_list(S, "item", CARROT, 1, "auction", 1_000, 6, NOW)
    _into_grace(eco, B)
    give(eco, B, CARROT)
    ok, why = eco.p2p.p2p_list(B, "item", CARROT, 1, "fixed", 1_000, None, NOW)
    assert not ok and why.code == "grace_lock" and eco.shop.inventory(B)[CARROT] == 1  # 出品できない（品は、動かない）
    ok, why = eco.p2p.p2p_buy(B, fixed, NOW + 1)
    assert not ok and why.code == "grace_lock"
    ok, why = eco.p2p.p2p_bid(B, auction, 1_000, NOW + 1)
    assert not ok and why.code == "grace_lock" and eco.p2p.p2p_get(auction)["bid"] == 0


def test_entering_grace_pulls_back_the_listings_and_refunds_the_top_bidder(eco):
    give(eco, B, CARROT, 2)
    horse_id = horse(eco, B)
    _, fixed = eco.p2p.p2p_list(B, "item", CARROT, 1, "fixed", 1_000, None, NOW)
    _, auction = eco.p2p.p2p_list(B, "item", CARROT, 1, "auction", 1_000, 6, NOW)
    _, mount = eco.p2p.p2p_list(B, "horse", str(horse_id), 1, "fixed", 40_000, None, NOW)
    assert eco.shop.inventory(B).get(CARROT, 0) == 0 and eco.horses.horse_list(B) == []  # 預かり中
    c0 = eco.wallet.balance(C)
    assert eco.p2p.p2p_bid(C, auction, 1_200, NOW + 5)[0] and eco.wallet.balance(C) == c0 - 1_200
    _into_grace(eco, B)
    assert eco.shop.inventory(B)[CARROT] == 2 and [h["id"] for h in eco.horses.horse_list(B)] == [
        horse_id
    ]  # 持ち物へ戻った
    assert all(eco.p2p.p2p_get(i)["status"] == "cancelled" for i in (fixed, auction, mount))
    assert eco.wallet.balance(C) == c0  # 入札のお金は、戻る
    assert any(n.code == "p2p_seller_pulled_back" for n in eco.notices.take_notices(C))
    assert not eco.p2p.p2p_cancel(B, fixed, NOW + 10)[0]  # もう取り消せるものはない


def test_entering_grace_cancels_the_bids_the_user_holds_and_returns_the_escrowed_cash(eco):
    give(eco, S, CARROT)
    _, auction = eco.p2p.p2p_list(S, "item", CARROT, 1, "auction", 1_000, 6, NOW)
    b0 = eco.wallet.balance(B)
    assert eco.p2p.p2p_bid(B, auction, 3_000, NOW + 5)[0] and eco.wallet.balance(B) == b0 - 3_000
    _into_grace(eco, B)
    listing = eco.p2p.p2p_get(auction)
    assert (
        listing["status"] == "active" and listing["bid"] == 0 and listing["bidder_id"] == 0
    )  # 入札だけが、取り消された
    # 預けていたお金が現金に戻っているので、差し押さえの対象になる（隠せない）
    assert eco.wallet.balance(B) >= 0 and eco.debt.debt(B) > 0


def test_bankruptcy_pulls_back_listings_so_they_are_seized_not_hidden(eco):
    give(eco, B, CARROT, 3)
    eco.p2p.p2p_list(B, "item", CARROT, 3, "fixed", 1_500, None, NOW)
    with eco.db.tx():
        set_test_debt(eco, B, 2000, guild_id=G)  # 猶予の手前の借金
    assert eco.bank.grace_until(B) is None and eco.shop.inventory(B).get(CARROT, 0) == 0
    ok, result = eco.debt.bankrupt(B)
    assert ok
    assert not eco.p2p.p2p_active(None, NOW + 1)  # 出品は、なくなった
    assert any(r["status"] == "cancelled" for r in eco.db.conn.execute("SELECT status FROM market_listings"))
    assert eco.shop.inventory(B).get(CARROT, 0) == 0  # 持ち物に戻ったあと、差し押さえられた
    assert result["shop_value"] == int(
        3 * shop.BY_ID[CARROT].price * teiai.SEIZE_RATE
    )  # 隠していた3個ぶんも、差し押さえの額に入っている


def test_ended_posts_are_synced_once_even_when_the_listing_was_pulled_back_elsewhere(cog, eco, monkeypatch):
    chan = PostChan()
    monkeypatch.setattr(p2p_cog, "announce_channel", lambda g, e: chan)
    guild = _guild(chan)
    give(eco, B, CARROT)
    _, lid = eco.p2p.p2p_list(B, "item", CARROT, 1, "fixed", 1_000, None, NOW)
    asyncio.run(cog.announce(guild, lid))
    _into_grace(eco, B)  # 取り下げられる（告知の書き換えは、まだ）
    assert [r["id"] for r in eco.p2p.p2p_unsynced_posts()] == [lid]
    asyncio.run(cog._settle_guild(guild))  # 定期の確認で、告知が「取り消されました」に書き換わる
    assert "取り消されました" in chan.edits[-1][1]["embed"].title and chan.edits[-1][1]["view"] is None
    assert eco.p2p.p2p_unsynced_posts() == []
    n = len(chan.edits)
    asyncio.run(cog._settle_guild(guild))
    assert len(chan.edits) == n  # 二度目は、書き換えない


# ----------------------------- 帝愛の発掘品の競り ----------------------------- #
@pytest.fixture
def daily(monkeypatch):
    monkeypatch.setattr(teiai, "RELIC_AUCTION_PER_DAY", 1)


def test_teiai_lists_one_relic_auction_a_day_at_its_reference_value(eco, daily):
    import random

    from domain import teiai_market as tm

    [lid] = eco.p2p.p2p_teiai_daily(NOW, random.Random(1))
    row = eco.p2p.p2p_get(lid)
    assert row["seller_id"] == tm.TEIAI_SELLER and row["mode"] == "auction" and row["kind"] == "item"
    assert row["ref"] in shop.RELIC_VALUE and row["price"] == shop.RELIC_VALUE[row["ref"]]  # 開始価格は定価
    assert row["end_at"] == NOW + teiai.RELIC_AUCTION_HOURS * 3600
    assert eco.p2p.p2p_teiai_daily(NOW + 60, random.Random(2)) == []  # 同じ日は、もう出さない
    assert len(eco.p2p.p2p_teiai_daily(tm.day_start(NOW) + 86400, random.Random(3))) == 1  # 次の日は、また出す


def test_teiai_relic_auction_pays_the_bank_and_skips_the_pair_limit(eco, daily):
    import random

    eco.wallet.credit(B, 200_000, "テスト")
    [lid] = eco.p2p.p2p_teiai_daily(NOW, random.Random(1))
    relic = eco.p2p.p2p_get(lid)["ref"]
    bid = 500_000  # 帝愛からなら、支払う側の1日の上限を超えても買える
    assert eco.p2p.p2p_bid(B, lid, bid, NOW + 10)[0]
    b0, st0 = eco.wallet.balance(B), eco.bank.bank_status(time.time())
    assert [res for _r, res in eco.p2p.p2p_settle(NOW + 2 * 86400)] == ["sold"]
    assert eco.shop.inventory(B)[relic] == 1 and eco.wallet.balance(B) == b0  # 入札の時点で払っている
    st = eco.bank.bank_status(time.time())
    assert st["cash"] > st0["cash"]
    assert (st["cash"] - st0["cash"]) + (st["thermostat"]["burned"] - st0["thermostat"]["burned"]) == pytest.approx(
        bid, abs=1
    )  # 代金はサーモスタット経由で帝愛銀行へ


def test_unsold_teiai_relic_auction_just_disappears(eco, daily):
    import random

    from domain import teiai_market as tm

    [lid] = eco.p2p.p2p_teiai_daily(NOW, random.Random(1))
    assert [res for _r, res in eco.p2p.p2p_settle(NOW + 2 * 86400)] == ["expired"]
    assert eco.p2p.p2p_get(lid)["status"] == "expired"
    assert not eco.db.conn.execute("SELECT 1 FROM inventory WHERE user_id=?", (tm.TEIAI_SELLER,)).fetchall()


def test_settle_loop_posts_the_teiai_auction_with_teiai_as_the_seller(cog, eco, daily, monkeypatch):
    chan = PostChan()
    monkeypatch.setattr(p2p_cog, "announce_channel", lambda g, e: chan)
    guild = _guild(chan)
    asyncio.run(cog._settle_guild(guild))
    asyncio.run(cog._settle_guild(guild))  # 2回目の確認では、もう出さない
    assert len(chan.sent) == 1
    text = str(chan.sent[0]["embed"].to_dict())
    assert "帝愛" in text and "<@0>" not in text
    row = eco.p2p.p2p_active(mode="auction")[0]
    assert "🕴️ 帝愛" in p2p_cog.entry_text(row, "x") and "<@0>" not in p2p_cog.entry_text(row, "x")


def test_sell_view_reaches_every_item_when_there_are_many(cog, eco):
    """26 件目からの品も、種類を選べば出品できる（前は、切り捨てられて選べなかった）。"""
    items = [i.id for i in shop.CATALOG if p2p.tradable(i.id)][:40]
    for item_id in items:
        give(eco, S, item_id)
    view = p2p_cog.SellView(cog, S, G)
    assert len(items) > 25 and sorted(o.value for _, page in view.pages for o in page) == sorted(
        f"item:{i}" for i in items
    )
    last = len(view.pages) - 1
    asyncio.run(view._on_page(as_interaction(_PickIt(S, str(last)))))
    value = view.pages[last][1][0].value
    asyncio.run(view._on_pick(as_interaction(_PickIt(S, value))))
    assert view.target == value and view.page == last
    asyncio.run(view._on_page(as_interaction(_PickIt(S, "0"))))
    assert view.target is None  # 種類を変えたら、見えていない品を出品しない
