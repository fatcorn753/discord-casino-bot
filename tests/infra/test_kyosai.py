"""帝愛共済（#34・#93・#94）: 総口数・超過損失の負担・配当・回収・競り・譲渡・動議。"""

import time

import pytest

from domain import kyosai, p2p, shop, teiai
from infra.db.repositories import open_repositories
from tests.support import give_test_kyosai_units, set_test_balance, set_test_debt, set_test_grace

G, A, B, C = 10, 1, 2, 3
NOW = time.time()
DAY = 86400
TOTAL = kyosai.TOTAL_UNITS
pytestmark = pytest.mark.real_scope


@pytest.fixture
def eco(tmp_path):
    return open_repositories(str(tmp_path / "t.db"), strict=True).for_guild(G)


def units(eco, uid):
    return eco.kyosai.units_of_for(G, uid)


def bank_row(eco, col):
    mapping = {
        "kyosai_paid": ("kyosai_state", "paid"),
        "kyosai_charged": ("kyosai_state", "charged"),
        "kyosai_div_ts": ("kyosai_state", "div_ts"),
        "thermo_load": ("teiai_thermostat", "load"),
        "excess_unpaid": ("teiai_trust", "excess_unpaid"),
    }
    table, target = mapping.get(col, ("teiai_bank", col))
    row = eco.db.conn.execute(f"SELECT {target} FROM {table} WHERE guild_id=?", (G,)).fetchone()
    return row[0] if row is not None else 0.0


def give(eco, uid, n):
    """帝愛の持ち口から uid へ n 口移す（競りで落札したのと同じ状態）。"""
    eco.wallet.balance(uid)
    with eco.db.tx():
        give_test_kyosai_units(eco, uid, n, guild_id=G, now=NOW)


def total_units(eco):
    users_sum = eco.db.conn.execute(
        "SELECT COALESCE(SUM(units), 0) FROM kyosai_units WHERE guild_id=?", (G,)
    ).fetchone()[0]
    house_row = eco.db.conn.execute("SELECT house_units FROM kyosai_state WHERE guild_id=?", (G,)).fetchone()
    return users_sum + (house_row[0] if house_row is not None else 0)


# ----------------------------- 総口数（#93） ----------------------------- #
def test_new_accounts_get_no_units_and_the_house_holds_the_fixed_total(eco):
    eco.wallet.balance(A)
    with eco.db.tx():
        eco.kyosai.bank_sync(G, NOW)
    assert units(eco, A) == 0 and units(eco, kyosai.HOUSE) == TOTAL == total_units(eco)


def test_migration_rescales_old_holdings_to_the_fixed_total_keeping_the_ratio(tmp_path):
    path = str(tmp_path / "t.db")
    repos = open_repositories(path, strict=True)
    with repos.db.tx():  # 1人1口ずつ配っていた頃: A 1口・B 1口・帝愛 1口
        for uid in (A, B):
            repos.db.conn.execute("INSERT INTO kyosai_units (guild_id, user_id, units) VALUES (?, ?, 1)", (G, uid))
        repos.db.conn.execute(
            "INSERT INTO kyosai_state (guild_id, house_units) VALUES (?, 1) "
            "ON CONFLICT(guild_id) DO UPDATE SET house_units=1",
            (G,),
        )
        repos.db.conn.execute("PRAGMA user_version = 0")
    repos.close()
    for _ in range(2):  # 何度開いても同じ
        again = open_repositories(path, strict=True)
        try:
            got = [again.kyosai.units_of_for(G, u) for u in (A, B, kyosai.HOUSE)]
        finally:
            again.close()
        assert sum(got) == TOTAL and max(got) - min(got) <= 1


# ----------------------------- 超過損失の負担 ----------------------------- #
def test_excess_loss_is_charged_by_units_and_shortfall_becomes_debt_with_a_ledger_entry(eco):
    give(eco, A, TOTAL // 2)
    give(eco, B, TOTAL // 2)
    eco.wallet.credit(B, 10_000, "テスト")
    cash_b = eco.wallet.balance(B)
    with eco.db.tx():
        set_test_balance(eco, A, 100, guild_id=G)
        charged = eco.kyosai.charge_excess_for(G, 10_000, NOW)
    assert charged == 10_000
    assert eco.wallet.balance(A) == 0 and eco.debt.debt(A) == 4_900  # 手元 100 + 借金 4,900
    assert eco.wallet.balance(B) == cash_b - 5_000 and eco.debt.debt(B) == 0
    assert bank_row(eco, "kyosai_charged") == 10_000
    reasons = [r[0] for r in eco.db.conn.execute("SELECT reason FROM ledger WHERE guild_id=? AND user_id=?", (G, A))]
    assert "共済:超過損失の負担（借金 4,900ペリカ）" in reasons  # 借金になった分も履歴に残る


def test_house_share_of_the_excess_stays_unpaid(eco):
    give(eco, A, TOTAL // 2)  # 残り半分は帝愛の持ち口
    with eco.db.tx():
        paid = eco.bank.bank_pay_for(G, 2_000_000, NOW)  # 預金者なし: 手元も信託もない
    assert eco.debt.debt(A) > 0
    assert bank_row(eco, "excess_unpaid") > 0 and paid < 2_000_000  # 帝愛の持ち口の分は払われない


# ----------------------------- 配当と休眠 ----------------------------- #
def test_dividend_is_paid_once_a_day_by_units_without_going_through_the_thermostat(eco):
    give(eco, A, TOTAL // 2)
    give(eco, B, TOTAL // 2)
    with eco.db.tx():
        eco.bank.bank_income_for(G, 10_000, NOW)
        eco.bank.bank_set_for(G, 10_000_000, 0)  # 余剰融資後も現金が DIVIDEND_CAP 原資を上回る規模
    assert eco.kyosai.kyosai_daily(NOW) is None  # 初回は時計を合わせるだけ
    a0, b0 = eco.wallet.balance(A), eco.wallet.balance(B)
    load0 = bank_row(eco, "thermo_load")
    assert eco.kyosai.kyosai_daily(NOW + DAY / 2) is None  # 1日たっていない
    res = eco.kyosai.kyosai_daily(NOW + DAY)
    assert res is not None and res["pool"] == kyosai.DIVIDEND_CAP and res["paid"] == kyosai.DIVIDEND_CAP
    assert eco.wallet.balance(A) - a0 == kyosai.DIVIDEND_CAP // 2 == eco.wallet.balance(B) - b0
    assert bank_row(eco, "kyosai_paid") == kyosai.DIVIDEND_CAP
    assert bank_row(eco, "thermo_load") == pytest.approx(load0)  # 配当は余剰の分配で、損失ではない


def test_unseasoned_deposit_cannot_inflate_kyosai_dividend(eco):
    """直前の新規預金（未熟成枠）を積み増しても共済配当を水増しできない（#142）。"""
    give(eco, A, TOTAL)
    eco.wallet.credit(A, 1_000_000, "テスト")
    eco.bank.bank_deposit(A, 500_000, NOW)
    assert eco.kyosai.kyosai_daily(NOW) is None
    # 直後に入れたばかりの大口預金を追加しても、未熟成枠は core_available から控除される
    eco.bank.bank_deposit(A, 500_000, NOW + DAY - 10)
    res = eco.kyosai.kyosai_daily(NOW + DAY)
    assert res is not None and res["paid"] == 0  # 新規預金でコア現金余剰は増えず、配当は出ない


def test_negative_net_worth_caps_kyosai_dividend_at_zero(eco):
    """手元現金があっても社債満期債務等で純資産 NW<=0 なら配当を出さない（#142）。"""
    give(eco, A, TOTAL)
    eco.wallet.credit(A, 200_000, "テスト")
    eco.bank.bank_deposit(A, 100_000, NOW - 10 * DAY)  # コア預金化させる
    with eco.db.tx():
        eco.bank.bank_set_for(G, 60_000, 0)  # 現金 60k < コア預金 100k → NW = -40k < 0
    assert eco.kyosai.kyosai_daily(NOW) is None
    res = eco.kyosai.kyosai_daily(NOW + DAY)
    assert res is not None and res["paid"] == 0


def test_dividend_pool_comes_only_from_cash_above_the_target_reserve():
    assert kyosai.dividend_pool(29_000, 100_000) == 0  # 準備率 29% < 目標 30%
    assert kyosai.dividend_pool(30_000, 100_000) == 0
    assert kyosai.dividend_pool(50_000, 100_000) == int(20_000 * kyosai.DIVIDEND_SHARE)
    assert kyosai.dividend_pool(10**9, 0) == kyosai.DIVIDEND_CAP


def _age_ledger(eco, uid, ts):
    with eco.db.tx():
        eco.db.conn.execute("UPDATE ledger SET ts=? WHERE guild_id=? AND user_id=?", (ts, G, uid))
        eco.db.conn.execute("UPDATE accounts SET created_at=? WHERE guild_id=? AND user_id=?", (ts, G, uid))


def test_dormant_accounts_lose_their_units_to_the_house(eco):
    give(eco, A, 100)
    give(eco, B, 100)
    old = NOW - (kyosai.DORMANT_DAYS + 1) * DAY
    _age_ledger(eco, A, old)  # A は 31日前から動いていない
    with eco.db.tx():  # 本人が何もしなくても起きる動きは、動いたことに数えない
        for reason, kind in (
            ("共済:配当", "kyosai_dividend"),
            ("共済:超過損失の負担（借金 10ペリカ）", "kyosai_excess_charge"),
            ("帝愛信託:利息", "trust_interest"),
        ):
            eco.db.conn.execute(
                "INSERT INTO ledger (guild_id, user_id, delta, balance_after, reason, ts, kind) "
                "VALUES (?, ?, 0, 0, ?, ?, ?)",
                (G, A, reason, NOW, kind),
            )
    eco.kyosai.kyosai_daily(NOW)
    res = eco.kyosai.kyosai_daily(NOW + DAY)
    assert res is not None and res["recovered"] == 100
    assert units(eco, A) == 0 and units(eco, B) == 100


def test_trading_units_counts_as_activity(eco):
    give(eco, A, 100)
    old = NOW - (kyosai.DORMANT_DAYS + 1) * DAY
    _age_ledger(eco, A, old)
    with eco.db.tx():  # 口の売買は、本人の操作
        eco.db.conn.execute(
            "INSERT INTO ledger (guild_id, user_id, delta, balance_after, reason, ts) VALUES (?, ?, 0, 0, ?, ?)",
            (G, A, "共済:口の売却", NOW),
        )
    eco.kyosai.kyosai_daily(NOW)
    eco.kyosai.kyosai_daily(NOW + DAY)
    assert units(eco, A) == 100


def test_bankruptcy_recovers_units(eco):
    give(eco, A, 100)
    house = units(eco, kyosai.HOUSE)
    with eco.db.tx():
        eco.debt.owe_for(G, A, 80_000, "テスト")
    ok, _ = eco.debt.bankrupt(A)
    assert ok and units(eco, A) == 0 and units(eco, kyosai.HOUSE) == house + 100


# ----------------------------- 帝愛の競り（#93） ----------------------------- #
def test_house_units_are_sold_by_ascending_auction_and_the_price_goes_to_the_bank(eco):
    events = eco.kyosai.kyosai_auction_tick(NOW)
    assert [e["event"] for e in events] == ["listed"] and events[0]["units"] == kyosai.AUCTION_LOT
    eco.wallet.credit(A, 50_000, "テスト")
    eco.wallet.credit(B, 50_000, "テスト")
    a0, b0 = eco.wallet.balance(A), eco.wallet.balance(B)
    ok, why = eco.kyosai.kyosai_bid(A, 0, NOW)
    assert not ok and why.code == "kyosai_bid_low"
    ok, _ = eco.kyosai.kyosai_bid(A, 1_000, NOW)
    assert ok and eco.wallet.balance(A) == a0 - 1_000  # 入札額は預かる
    ok, why = eco.kyosai.kyosai_bid(B, 1_001, NOW)
    assert not ok and why.code == "kyosai_bid_low"  # 5%（最低100）以上高く
    ok, row = eco.kyosai.kyosai_bid(B, 1_100, NOW)
    assert ok and eco.wallet.balance(A) == a0  # 上回られたら返す
    cash0 = eco.bank.bank_status(NOW)["cash"]
    assert eco.kyosai.kyosai_auction_tick(NOW + 60) == []  # 締切前
    events = eco.kyosai.kyosai_auction_tick(row["ends"] + 1)
    assert [e["event"] for e in events] == ["sold", "listed"]  # 落札のあと、次の口を出す
    assert units(eco, B) == kyosai.AUCTION_LOT and eco.wallet.balance(B) == b0 - 1_100
    s = eco.bank.bank_status(row["ends"] + 1)
    assert s["cash"] == pytest.approx(cash0 + 1_100 - s["thermostat"]["burned"])
    assert total_units(eco) == TOTAL


def test_auction_refuses_debtors_and_relists_quietly_when_unsold(eco):
    eco.kyosai.kyosai_auction_tick(NOW)
    eco.wallet.balance(A)
    with eco.db.tx():
        set_test_debt(eco, A, 100, guild_id=G)
    ok, why = eco.kyosai.kyosai_bid(A, 10, NOW)
    assert not ok and why.code == "debt_blocks"
    events = eco.kyosai.kyosai_auction_tick(NOW + kyosai.AUCTION_HOURS * 3600 + 1)
    assert [e["event"] for e in events] == ["unsold"]  # 出し直しは告知しない
    assert eco.kyosai.kyosai_status(A, NOW + kyosai.AUCTION_HOURS * 3600 + 2)["auction"] is not None


def test_no_auction_is_shown_when_the_house_has_no_units(eco):
    give(eco, A, TOTAL)
    assert eco.kyosai.kyosai_auction_tick(NOW) == []
    s = eco.kyosai.kyosai_status(A, NOW)
    assert s["house"] == 0 and s["auction"] is None


def test_auction_keeps_running_while_transfers_are_gated(eco):
    eco.kyosai.kyosai_auction_tick(NOW)
    eco.wallet.credit(A, 10_000, "テスト")
    eco.wallet.balance(C)
    with eco.db.tx():
        set_test_debt(eco, C, 100_000, guild_id=G)
        set_test_grace(eco, C, NOW + DAY, guild_id=G)
    ok, _ = eco.kyosai.kyosai_bid(A, 500, NOW)
    assert ok


# ----------------------------- オファー枠（#193） ----------------------------- #
def test_offer_frame_partial_buy_and_competition_without_locking(eco):
    """保有口数のロックなしで複数枠を並立でき、片方が売れると他方の実効残口数も動的に縮み、0口でも枠は残る。"""
    give(eco, A, 10)
    eco.wallet.credit(B, 10_000, "テスト")
    eco.wallet.credit(C, 10_000, "テスト")
    a0, b0 = eco.wallet.balance(A), eco.wallet.balance(B)

    ok1, r1 = eco.kyosai.kyosai_offer_frame_create(A, NOW, units=10, unit_price=50, target=kyosai.PUBLIC_TARGET)
    ok2, r2 = eco.kyosai.kyosai_offer_frame_create(A, NOW, units=10, unit_price=60, target=kyosai.user_target(C))
    assert ok1 and ok2

    # R1 から B が 4 口だけ分割購入
    ok, res = eco.kyosai.kyosai_offer_buy(B, r1.id, 4, NOW)
    fee = p2p.fee_of(200)
    assert (
        ok and res["units"] == 4 and res["total"] == 200 and res["fee"] == fee and res["remaining_effective_units"] == 6
    )
    assert units(eco, A) == 6 and units(eco, B) == 4
    assert eco.wallet.balance(A) == a0 + 200 - fee and eco.wallet.balance(B) == b0 - 200

    # R2 は他枠 R1 の売却により実効残口数が 6 口へ連動して縮む
    buyable_c = {o["id"]: o for o in eco.kyosai.kyosai_buyable_offers(C, NOW)}
    assert buyable_c[r2.id]["effective_units"] == 6 and buyable_c[r1.id]["effective_units"] == 6

    # C が R2 の残り 6 口をすべて購入 -> A の保有は 0 口に
    ok, res2 = eco.kyosai.kyosai_offer_buy(C, r2.id, 6, NOW)
    assert ok and res2["remaining_effective_units"] == 0 and units(eco, A) == 0 and units(eco, C) == 6

    # 残口 0 になっても枠自体は active のまま残り、買い手画面からは非表示＆購入拒否される
    assert [f.id for f in eco.kyosai.kyosai_offer_frames_of(A, NOW)] == [r1.id, r2.id]
    assert eco.kyosai.kyosai_buyable_offers(B, NOW) == []
    ok, why = eco.kyosai.kyosai_offer_buy(B, r1.id, 1, NOW)
    assert not ok and why.code == "kyosai_frame_sold_out"


def test_offer_frame_dynamic_adjustment_when_holdings_shrink_from_other_trade(eco):
    """他取引で保有口数が減った際も、既存枠の実効購入上限および子枠の自動単価算出が動的に調節される。"""
    give(eco, A, 10)
    eco.wallet.credit(B, 10_000, "テスト")
    eco.wallet.credit(C, 10_000, "テスト")

    ok_p, parent = eco.kyosai.kyosai_offer_frame_create(A, NOW, units=10, unit_price=100, target=kyosai.PRIVATE_TARGET)
    ok_c1, c1 = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, parent_id=parent.id, units=5, unit_price=80, target=kyosai.user_target(B)
    )
    ok_r, other = eco.kyosai.kyosai_offer_frame_create(A, NOW, units=7, unit_price=50, target=kyosai.user_target(C))
    assert ok_p and ok_c1 and ok_r

    # 別枠 other で C が 7 口買う -> A の保有は 3 口になる
    assert eco.kyosai.kyosai_offer_buy(C, other.id, 7, NOW)[0]
    assert units(eco, A) == 3

    # B に見える c1 の上限も動的に 3 口へ縮む
    buyable_b = eco.kyosai.kyosai_buyable_offers(B, NOW)
    assert len(buyable_b) == 1 and buyable_b[0]["id"] == c1.id and buyable_b[0]["effective_units"] == 3
    ok, why = eco.kyosai.kyosai_offer_buy(B, c1.id, 4, NOW)
    assert not ok and why.code == "kyosai_frame_buy_limit" and why.params["max_units"] == 3

    # 親枠の現在実効残口数（3口）ベースで子枠の単価が自動算出される: (3 * 100) / 2 = 150
    ok_c2, c2 = eco.kyosai.kyosai_offer_frame_create(A, NOW, parent_id=parent.id, units=2, unit_price=None)
    assert ok_c2 and c2.unit_price == 150


def test_offer_frame_leaf_only_and_zero_child_fallback(eco):
    """末端かつ非公開でない枠のみ表示され、子枠が期限切れ/削除で0件に戻ると公開/個人親枠が復活し非公開親枠は隠れたまま。"""
    give(eco, A, 10)
    eco.wallet.credit(B, 10_000, "テスト")
    eco.wallet.credit(C, 10_000, "テスト")

    ok_p, pub_parent = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, units=5, unit_price=100, target=kyosai.PUBLIC_TARGET, expiration=NOW + 24 * 3600
    )
    ok_c, child = eco.kyosai.kyosai_offer_frame_create(
        A,
        NOW,
        parent_id=pub_parent.id,
        units=5,
        unit_price=80,
        target=kyosai.user_target(B),
        expiration=NOW + 12 * 3600,
    )
    assert ok_p and ok_c

    # 子枠がある間は親枠に直接買えず、C にも見えない
    ok, why = eco.kyosai.kyosai_offer_buy(C, pub_parent.id, 1, NOW)
    assert not ok and why.code == "kyosai_frame_not_leaf"
    assert [o["id"] for o in eco.kyosai.kyosai_buyable_offers(C, NOW)] == []
    assert [o["id"] for o in eco.kyosai.kyosai_buyable_offers(B, NOW)] == [child.id]

    # 12h 経過で子枠が期限切れ -> 公開親枠が末端に戻り、C にも再び買えるようになる
    after_12h = NOW + 12 * 3600 + 1
    assert eco.kyosai.kyosai_expire_offer_frames(after_12h) == 1
    assert [o["id"] for o in eco.kyosai.kyosai_buyable_offers(C, after_12h)] == [pub_parent.id]

    # 非公開親枠は子枠を手動削除しても非表示のまま
    ok_pr, priv_parent = eco.kyosai.kyosai_offer_frame_create(
        A, after_12h, units=5, unit_price=100, target=kyosai.PRIVATE_TARGET
    )
    ok_pc, priv_child = eco.kyosai.kyosai_offer_frame_create(
        A, after_12h, parent_id=priv_parent.id, units=3, unit_price=90, target=kyosai.user_target(B)
    )
    assert ok_pr and ok_pc
    assert eco.kyosai.kyosai_offer_frame_delete(A, priv_child.id, after_12h) == (True, 1)
    assert priv_parent.id not in [o["id"] for o in eco.kyosai.kyosai_buyable_offers(B, after_12h)]


def test_offer_frame_inheritance_edit_clamp_and_recursive_delete(eco):
    give(eco, A, 10)
    ok_p, parent = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, units=None, unit_price=100, target=kyosai.user_target(B), expiration=NOW + 24 * 3600
    )
    assert ok_p and parent.units == 10

    # 子枠: すべて省略で親から継承
    ok_c, child = eco.kyosai.kyosai_offer_frame_create(A, NOW, parent_id=parent.id)
    assert ok_c and child.units == 10 and child.unit_price == 100 and child.target == parent.target
    assert child.expiration == pytest.approx(parent.expiration)

    # 親の期限より先は拒否
    ok_bad, why = eco.kyosai.kyosai_offer_frame_create(A, NOW, parent_id=parent.id, expiration=parent.expiration + 60)
    assert not ok_bad and why.code == "kyosai_frame_expiration_exceeds_parent"

    # 親の期限を縮めると子孫の期限も丸められる
    new_exp = NOW + 6 * 3600
    ok_edit, updated_parent = eco.kyosai.kyosai_offer_frame_edit(A, parent.id, NOW, expiration=new_exp)
    assert ok_edit and updated_parent.children[0].expiration == pytest.approx(new_exp)

    # 孫枠を作成して親を手動削除すると配下まとめて削除される
    ok_gc, _ = eco.kyosai.kyosai_offer_frame_create(A, NOW, parent_id=child.id, units=2, unit_price=200)
    assert ok_gc
    ok_del, cnt = eco.kyosai.kyosai_offer_frame_delete(A, parent.id, NOW)
    assert ok_del and cnt == 3 and eco.kyosai.kyosai_offer_frames_of(A, NOW) == []


def test_offer_frame_shares_p2p_daily_pair_limit(eco):
    """高値で譲って 0 で返す送金の抜け道をふさぐ（#34・#193）。"""
    give(eco, A, 10)
    eco.wallet.credit(B, p2p.PAIR_DAILY_LIMIT * 2, "テスト")
    ok, why = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, units=1, unit_price=p2p.PAIR_DAILY_LIMIT + 1, target=kyosai.user_target(B)
    )
    assert not ok and why.code == "p2p_pair_limit"

    ok, f1 = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, units=2, unit_price=p2p.PAIR_DAILY_LIMIT, target=kyosai.user_target(B), expiration=NOW + 2 * DAY
    )
    assert ok and eco.kyosai.kyosai_offer_buy(B, f1.id, 1, NOW)[0]
    ok, why = eco.kyosai.kyosai_offer_buy(B, f1.id, 1, NOW)
    assert not ok and why.code == "p2p_pair_limit"
    assert eco.kyosai.kyosai_offer_buy(B, f1.id, 1, NOW + DAY + 1)[0]  # 24時間たてばまた買える


def test_p2p_pair_limit_also_counts_kyosai_offer_trades(eco):
    """共済オファー購入で 24時間上限まで取引したあとは、同じ2人の自由市場の購入も拒否される（双方向に合算）。"""
    give(eco, A, 10)
    eco.wallet.credit(B, p2p.PAIR_DAILY_LIMIT * 2, "テスト")
    ok, frame = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, units=1, unit_price=p2p.PAIR_DAILY_LIMIT, target=kyosai.user_target(B)
    )
    assert ok and eco.kyosai.kyosai_offer_buy(B, frame.id, 1, NOW)[0]
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO inventory (guild_id, user_id, item_id, qty) VALUES (?, ?, ?, 1) "
            "ON CONFLICT(guild_id, user_id, item_id) DO UPDATE SET qty=qty+1",
            (G, A, shop.CARROT),
        )
    ok, lid = eco.p2p.p2p_list(A, "item", shop.CARROT, 1, "fixed", 1_000, None, NOW)
    assert ok
    ok, why = eco.p2p.p2p_buy(B, lid, NOW)
    assert not ok and why.code == "p2p_pair_limit" and why.params["used"] == p2p.PAIR_DAILY_LIMIT


def test_offer_frame_locked_during_grace_or_low_reserve_except_delete(eco):
    give(eco, A, 5)
    eco.wallet.credit(B, 10_000, "テスト")
    eco.wallet.balance(C)
    ok, frame = eco.kyosai.kyosai_offer_frame_create(A, NOW, units=5, unit_price=100, target=kyosai.PUBLIC_TARGET)
    assert ok
    with eco.db.tx():
        set_test_debt(eco, C, 100_000, guild_id=G)
        set_test_grace(eco, C, NOW + DAY, guild_id=G)
    ok_c, why_c = eco.kyosai.kyosai_offer_frame_create(A, NOW, units=1, unit_price=100, target=kyosai.PUBLIC_TARGET)
    ok_e, why_e = eco.kyosai.kyosai_offer_frame_edit(A, frame.id, NOW, unit_price=120)
    ok_b, why_b = eco.kyosai.kyosai_offer_buy(B, frame.id, 1, NOW)
    assert not ok_c and why_c.code == "kyosai_gate_locked"
    assert not ok_e and why_e.code == "kyosai_gate_locked"
    assert not ok_b and why_b.code == "kyosai_gate_locked"
    # 手動削除はゲート封鎖中でも許可
    assert eco.kyosai.kyosai_offer_frame_delete(A, frame.id, NOW) == (True, 1)


def test_trading_is_locked_when_the_reserve_is_low(eco):
    give(eco, A, 1)
    eco.wallet.credit(A, 300_000, "テスト")
    eco.wallet.balance(B)
    eco.bank.bank_deposit(A, 200_000, NOW)
    later = NOW + 10 * DAY  # コア預金へ熟成させる
    eco.bank.bank_sync_for(G, later)
    with eco.db.tx():
        eco.bank.bank_set_for(G, 30_000, 170_000)  # コア準備率 15% < 20%
    ok, why = eco.kyosai.kyosai_offer_frame_create(A, later, units=1, unit_price=0, target=kyosai.PUBLIC_TARGET)
    assert not ok and why.code == "kyosai_gate_locked"


def test_offer_frame_requires_katagi_and_auto_cancels_on_enforcement_bankruptcy_and_dormancy(eco):
    give(eco, A, 10)
    eco.wallet.credit(A, 5_000, "テスト")
    eco.wallet.credit(B, 10_000, "テスト")

    # 借金中のユーザーは作成・購入できない
    with eco.db.tx():
        set_test_debt(eco, B, 100, guild_id=G)
    ok_buy_debtor, why_b = eco.kyosai.kyosai_offer_frame_create(B, NOW, units=1, unit_price=100)
    assert not ok_buy_debtor and why_b.code == "kyosai_katagi_only"

    with eco.db.tx():
        set_test_debt(eco, B, 0, guild_id=G)
    ok, frame = eco.kyosai.kyosai_offer_frame_create(A, NOW, units=5, unit_price=100, target=kyosai.PUBLIC_TARGET)
    assert ok

    # 1) 強制執行で A のすべてのオファー枠が自動取り消しされる
    with eco.db.tx():
        eco.debt.owe_for(G, A, 10_000, "テスト強制執行")
    assert eco.kyosai.kyosai_offer_frames_of(A, NOW) == []

    # 2) 自己破産で取り消される
    with eco.db.tx():
        set_test_debt(eco, A, 0, guild_id=G)
    ok2, f2 = eco.kyosai.kyosai_offer_frame_create(A, NOW, units=3, unit_price=100, target=kyosai.PUBLIC_TARGET)
    assert ok2 and f2.id
    with eco.db.tx():
        set_test_debt(eco, A, 50_000, guild_id=G)
    assert eco.debt.bankrupt(A)[0]
    assert eco.kyosai.kyosai_offer_frames_of(A, NOW) == []

    # 3) 休眠回収で取り消される
    give(eco, B, 5)
    ok3, _ = eco.kyosai.kyosai_offer_frame_create(B, NOW, units=5, unit_price=100, target=kyosai.PUBLIC_TARGET)
    assert ok3
    _age_ledger(eco, B, NOW - (kyosai.DORMANT_DAYS + 1) * DAY)
    eco.kyosai.kyosai_daily(NOW)
    res = eco.kyosai.kyosai_daily(NOW + DAY)
    assert res is not None and res["recovered"] == 5
    assert eco.kyosai.kyosai_offer_frames_of(B, NOW + DAY) == []


# ----------------------------- 取引停止時の入札の引き戻し ----------------------------- #
def _open_auction_row(eco):
    return eco.db.conn.execute(
        "SELECT id, top_bid, top_bidder FROM kyosai_auctions WHERE guild_id=? AND status='open'", (G,)
    ).fetchone()


def test_grace_enter_cancels_the_open_auction_bid_and_refunds_the_escrow(eco):
    """破産猶予に入ったら、進行中の競りの入札が取り消されて預かり金が手元へ戻る（#25 同型の逃避をふさぐ）。"""
    eco.kyosai.kyosai_auction_tick(NOW)
    eco.wallet.credit(A, 50_000, "テスト")
    a0 = eco.wallet.balance(A)
    ok, _ = eco.kyosai.kyosai_bid(A, 1_000, NOW)
    assert ok and eco.wallet.balance(A) == a0 - 1_000
    with eco.db.tx():
        eco.debt.owe_for(G, A, a0 + teiai.GRACE_DEBT + 5_000, "テスト")  # 手元を全額差し押さえたうえで借金 → 破産猶予へ
    assert eco.bank.grace_until(A) is not None
    row = _open_auction_row(eco)
    assert row["top_bid"] == 0 and row["top_bidder"] is None
    assert eco.wallet.balance(A) == 1_000  # 入札の返金のみ（借金が大きいので種銭は貸さない）
    reasons = [r[0] for r in eco.db.conn.execute("SELECT reason FROM ledger WHERE guild_id=? AND user_id=?", (G, A))]
    assert "共済:競りの入札の返金（取引停止）" in reasons


def test_self_bankruptcy_pulls_the_bid_back_into_the_estate_and_leaves_no_escape(eco):
    """自己破産でも預かり金が引き戻されて破産財団に組み込まれ、破産後に手元や共済口へ逃がせない。"""
    eco.kyosai.kyosai_auction_tick(NOW)
    eco.wallet.credit(A, 50_000, "テスト")
    a0 = eco.wallet.balance(A)
    ok, row = eco.kyosai.kyosai_bid(A, 1_000, NOW)
    assert ok
    with eco.db.tx():
        set_test_debt(eco, A, 200_000, guild_id=G)
    ok, result = eco.debt.bankrupt(A)
    assert ok and eco.debt.status(A) == teiai.BANKRUPT and eco.debt.debt(A) > 0
    auction = _open_auction_row(eco)
    assert auction["top_bid"] == 0 and auction["top_bidder"] is None
    assert result["seized"] == a0  # 戻った預かり金も現金ごと破産財団へ
    assert eco.wallet.balance(A) == 0 and result["seed"] == 0 and units(eco, A) == 0
    events = eco.kyosai.kyosai_auction_tick(row["ends"] + 1)
    assert [e["event"] for e in events] == ["unsold"]  # 締めても A には口が渡らない（出し直しは告知しない）
    assert units(eco, A) == 0 and _open_auction_row(eco)["top_bidder"] is None


# ----------------------------- 動議（#94） ----------------------------- #
CLOSE = kyosai.MOTION_HOURS * 3600 + 1


def test_motion_needs_more_yes_than_no_and_the_minimum_yes_share(eco):
    give(eco, A, 2_000)
    give(eco, B, 1_000)
    give(eco, C, 7_000)  # 流通 10,000口 → 賛成 2,500口 以上が要る
    ok, m = eco.kyosai.kyosai_propose(A, 0.003, NOW)  # 提案者は自動で賛成
    assert ok
    eco.kyosai.kyosai_vote(B, False, NOW)
    assert eco.kyosai.kyosai_close_motions(NOW + 60) == []  # 締切前
    [res] = eco.kyosai.kyosai_close_motions(NOW + CLOSE)
    assert res["id"] == m["id"] and (res["yes"], res["no"]) == (2_000, 1_000)
    assert res["status"] == "rejected"  # 賛成が多くても、2,000 < 2,500 で否決（棄権が多い）
    ok, m = eco.kyosai.kyosai_propose(C, 0.003, NOW + CLOSE)
    [res] = eco.kyosai.kyosai_close_motions(NOW + 2 * CLOSE)
    assert res["status"] == "passed" and eco.bank.trust_premium_for(G) == pytest.approx(0.003)


def test_voting_no_never_helps_a_motion_pass(eco):
    """最低「賛成率」なので、反対を入れて定足数を満たしてしまう逆転が起きない。"""
    give(eco, A, 2_000)
    give(eco, B, 3_000)
    eco.wallet.balance(C)
    eco.kyosai.kyosai_propose(A, 0.003, NOW)
    eco.kyosai.kyosai_vote(B, False, NOW)
    [res] = eco.kyosai.kyosai_close_motions(NOW + CLOSE)
    assert res["status"] == "rejected"


def test_parallel_motions_apply_in_closing_order_last_write_wins(eco):
    for uid in (A, B, C):
        give(eco, uid, 3_000)
    ok, first = eco.kyosai.kyosai_propose(A, 0.002, NOW)
    ok2, second = eco.kyosai.kyosai_propose(B, 0.004, NOW + 60)
    assert ok and ok2  # いくつも並行できる
    ok, why = eco.kyosai.kyosai_vote(C, True, NOW + 120)
    assert not ok and why.code == "kyosai_motion_ambiguous"  # 2件あるときは番号が要る
    for mid in (first["id"], second["id"]):
        assert eco.kyosai.kyosai_vote(C, True, NOW + 120, mid)[0]
    res = eco.kyosai.kyosai_close_motions(NOW + 60 + CLOSE)
    assert [r["id"] for r in res] == [first["id"], second["id"]] and all(r["status"] == "passed" for r in res)
    assert eco.bank.trust_premium_for(G) == pytest.approx(0.004)  # あとで締めたほうが勝つ


def test_motion_spam_guards(eco, monkeypatch):
    give(eco, A, kyosai.MOTION_MIN_UNITS)
    give(eco, B, kyosai.MOTION_MIN_UNITS - 1)
    ok, why = eco.kyosai.kyosai_propose(B, 0.002, NOW)
    assert not ok and why.code == "kyosai_motion_units"
    assert eco.kyosai.kyosai_propose(A, 0.002, NOW)[0]
    ok, why = eco.kyosai.kyosai_propose(A, 0.003, NOW + 60)
    assert not ok and why.code == "kyosai_motion_open"  # 1人1件まで
    monkeypatch.setattr(kyosai, "MOTION_MAX_OPEN_PER_USER", 2)
    ok, why = eco.kyosai.kyosai_propose(A, 0.003, NOW + 60)
    assert not ok and why.code == "kyosai_motion_cooldown"  # 前に出してから、まだ時間がたっていない
    assert eco.kyosai.kyosai_propose(A, 0.003, NOW + kyosai.MOTION_COOLDOWN_HOURS * 3600 + 1)[0]


def test_premium_must_be_positive_but_has_no_policy_cap(eco):
    give(eco, A, kyosai.MOTION_MIN_UNITS)
    for bad in (0.0, -0.001, kyosai.PREMIUM_LIMIT + 0.001):
        ok, why = eco.kyosai.kyosai_propose(A, bad, NOW)
        assert not ok and why.code == "kyosai_bad_premium"
    assert eco.kyosai.kyosai_propose(A, 0.05, NOW)[0]  # 旧上限 0.5%/日 を超えても出せる


# ----------------------------- 画面 ----------------------------- #
def test_status_embed_shows_units_auction_motions_and_offers(eco):
    from cogs.kyosai.cog import motion_embed, status_embed

    give(eco, A, 150)
    eco.wallet.balance(B)
    eco.kyosai.kyosai_auction_tick(NOW)
    ok, m = eco.kyosai.kyosai_propose(A, 0.002, NOW)
    assert ok
    eco.kyosai.kyosai_offer_frame_create(A, NOW, units=1, unit_price=300, target=kyosai.PUBLIC_TARGET)
    s = eco.kyosai.kyosai_status(A, NOW)
    assert s["units"] == 150 and s["total"] == TOTAL and s["holders"] == 1
    text = status_embed(s, eco.kyosai.kyosai_buyable_offers(B, NOW), 1).description or ""
    assert "150口" in text and "1.50%" in text and "競り" in text and "動議 #" in text and "オファー #" in text
    assert "あなたのオファー枠: **1件**" in text
    motion = eco.kyosai.kyosai_motion(m["id"], NOW)
    assert motion is not None and motion["yes"] == 150
    assert f"#{m['id']}" in (motion_embed(motion).title or "")
