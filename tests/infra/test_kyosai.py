"""帝愛共済（#34・#93・#94）: 総口数・超過損失の負担・配当・回収・競り・譲渡・動議。"""

import datetime
import time

import pytest

from domain import kyosai, p2p, shop, teiai
from domain.ports.clock import IClock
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

    ok1, r1 = eco.kyosai.kyosai_offer_frame_create(A, NOW, min_delta=-10, unit_price=50, target=kyosai.PUBLIC_TARGET)
    ok2, r2 = eco.kyosai.kyosai_offer_frame_create(A, NOW, min_delta=-10, unit_price=60, target=kyosai.user_target(C))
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

    ok_p, parent = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, min_delta=-10, unit_price=100, target=kyosai.PUBLIC_TARGET
    )
    ok_c1, c1 = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, parent_id=parent.id, min_delta=-5, unit_price=80, target=kyosai.user_target(B)
    )
    ok_r, other = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, min_delta=-7, unit_price=50, target=kyosai.user_target(C)
    )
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
    ok_c2, c2 = eco.kyosai.kyosai_offer_frame_create(A, NOW, parent_id=parent.id, min_delta=-2, unit_price=None)
    assert ok_c2 and c2.unit_price == 150


def test_offer_frame_leaf_only_and_zero_child_fallback(eco):
    """末端かつ非公開でない枠のみ表示され、子枠が期限切れ/削除で0件に戻ると公開/個人親枠が復活し非公開親枠は隠れたまま。"""
    give(eco, A, 10)
    eco.wallet.credit(B, 10_000, "テスト")
    eco.wallet.credit(C, 10_000, "テスト")

    ok_p, pub_parent = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, min_delta=-5, unit_price=100, target=kyosai.PUBLIC_TARGET, expiration=NOW + 24 * 3600
    )
    ok_c, child = eco.kyosai.kyosai_offer_frame_create(
        A,
        NOW,
        parent_id=pub_parent.id,
        min_delta=-5,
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

    # 特定ユーザー宛ての親枠は子枠を手動削除しても B には見えないまま
    ok_pr, priv_parent = eco.kyosai.kyosai_offer_frame_create(
        A, after_12h, min_delta=-5, unit_price=100, target=kyosai.user_target(D)
    )
    ok_pc, priv_child = eco.kyosai.kyosai_offer_frame_create(
        A, after_12h, parent_id=priv_parent.id, min_delta=-3, unit_price=90, target=kyosai.user_target(B)
    )
    assert ok_pr and ok_pc
    assert eco.kyosai.kyosai_offer_frame_delete(A, priv_child.id, after_12h) == (True, 1)
    assert priv_parent.id not in [o["id"] for o in eco.kyosai.kyosai_buyable_offers(B, after_12h)]


def test_offer_frame_inheritance_edit_clamp_and_recursive_delete(eco):
    give(eco, A, 10)
    ok_p, parent = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, unit_price=100, target=kyosai.user_target(B), expiration=NOW + 24 * 3600
    )
    assert ok_p and parent.min_delta == -10 and parent.max_delta == 0  # 売りルートの省略は保有口数

    # 子枠: すべて省略で親から継承（売り子の口数省略は親委譲で min_delta=None）
    ok_c, child = eco.kyosai.kyosai_offer_frame_create(A, NOW, parent_id=parent.id)
    assert ok_c and child.min_delta is None and child.unit_price == 100 and child.target == parent.target
    assert child.expiration == pytest.approx(parent.expiration)

    # 親の期限より先は拒否
    ok_bad, why = eco.kyosai.kyosai_offer_frame_create(A, NOW, parent_id=parent.id, expiration=parent.expiration + 60)
    assert not ok_bad and why.code == "kyosai_frame_expiration_exceeds_parent"

    # 親の期限を縮めると子孫の期限も丸められる
    new_exp = NOW + 6 * 3600
    ok_edit, updated_parent = eco.kyosai.kyosai_offer_frame_edit(A, parent.id, NOW, expiration=new_exp)
    assert ok_edit and updated_parent.children[0].expiration == pytest.approx(new_exp)

    # 孫枠を作成して親を手動削除すると配下まとめて削除される
    ok_gc, _ = eco.kyosai.kyosai_offer_frame_create(A, NOW, parent_id=child.id, min_delta=-2, unit_price=200)
    assert ok_gc
    ok_del, cnt = eco.kyosai.kyosai_offer_frame_delete(A, parent.id, NOW)
    assert ok_del and cnt == 3 and eco.kyosai.kyosai_offer_frames_of(A, NOW) == []


def test_offer_frame_unit_price_has_no_fixed_cap_and_buy_checks_the_payers_dynamic_limit(eco):
    """オファー枠の単価に固定10万キャップは設けない（#254）。約定時に支払う側（買い手）の運転資本ベース上限で検証する。"""
    give(eco, A, 10)
    _bal(eco, B, 1_000_000)  # B の運転資本 1,000,000 → 24時間のこの相手への支払い上限 200,000
    assert eco.assets.working_capital_for(G, B, NOW) == 1_000_000
    ok, frame = eco.kyosai.kyosai_offer_frame_create(
        A,
        NOW,
        min_delta=-1,
        unit_price=250_000,
        target=kyosai.user_target(B),  # 10万超の単価でも枠は作れる
    )
    assert ok
    ok_buy, why = eco.kyosai.kyosai_offer_buy(B, frame.id, 1, NOW)
    assert not ok_buy and why.code == "p2p_pair_limit"
    assert why.params == {"limit": 200_000, "used": 0, "amount": 250_000}

    ok, f1 = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, min_delta=-2, unit_price=150_000, target=kyosai.user_target(B), expiration=NOW + 2 * DAY
    )
    assert ok and eco.kyosai.kyosai_offer_buy(B, f1.id, 1, NOW)[0]  # 上限内なら買える
    ok, why = eco.kyosai.kyosai_offer_buy(B, f1.id, 1, NOW)
    assert not ok and why.code == "p2p_pair_limit"  # 使い切ったら拒否（この時点の上限は現残高ベース）
    assert why.params["limit"] == p2p.pair_daily_limit_for(eco.assets.working_capital_for(G, B, NOW))
    assert eco.kyosai.kyosai_offer_buy(B, f1.id, 1, NOW + DAY + 1)[0]  # 24時間たてばまた買える


def test_p2p_pair_limit_also_counts_kyosai_offer_trades_per_direction(eco):
    """共済オファー購入で支払った分は、同じ方向（買い手→売り手）の P2P 上限に合算される（#254）。"""
    give(eco, A, 10)
    _bal(eco, B, 1_000_000)  # B の上限 200,000
    ok, frame = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, min_delta=-1, unit_price=150_000, target=kyosai.user_target(B)
    )
    assert ok and eco.kyosai.kyosai_offer_buy(B, frame.id, 1, NOW)[0]  # B→A に 150,000 支払い済み
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO inventory (guild_id, user_id, item_id, qty) VALUES (?, ?, ?, 1) "
            "ON CONFLICT(guild_id, user_id, item_id) DO UPDATE SET qty=qty+1",
            (G, A, "relic_tear"),  # 目安 33,000 → 165,000 まで出品できる
        )
    ok, lid = eco.p2p.p2p_list(A, "item", "relic_tear", 1, "fixed", 100_000, None, NOW)
    assert ok
    ok, why = eco.p2p.p2p_buy(B, lid, NOW)
    assert not ok and why.code == "p2p_pair_limit" and why.params["used"] == 150_000  # 同じ方向 B→A に合算
    # 逆方向（A が B の出品を買う）は別枠なので通る
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO inventory (guild_id, user_id, item_id, qty) VALUES (?, ?, ?, 1) "
            "ON CONFLICT(guild_id, user_id, item_id) DO UPDATE SET qty=qty+1",
            (G, B, shop.CARROT),
        )
    ok, lid2 = eco.p2p.p2p_list(B, "item", shop.CARROT, 1, "fixed", 1_000, None, NOW)
    assert ok and eco.p2p.p2p_buy(A, lid2, NOW)[0]


def _lock_reserve(eco, now: float) -> float:
    """コア預金を熟成させた上で銀行現金を落とし、コア準備率 < GATE_RATIO（15%）にしてゲートを閉じる。"""
    depositor = 999
    eco.wallet.credit(depositor, 250_000, "テスト")
    eco.bank.bank_deposit(depositor, 200_000, now)
    later = now + 10 * DAY
    eco.bank.bank_sync_for(G, later)
    with eco.db.tx():
        eco.bank.bank_set_for(G, 10_000, 0)
    return later


def _unlock_reserve(eco) -> None:
    with eco.db.tx():
        eco.bank.bank_set_for(G, 200_000, 0)


def test_offer_frame_locked_during_low_reserve_except_delete(eco):
    give(eco, A, 5)
    eco.wallet.credit(B, 10_000, "テスト")
    later = _lock_reserve(eco, NOW)
    _unlock_reserve(eco)
    ok, frame = eco.kyosai.kyosai_offer_frame_create(
        A, later, min_delta=-5, unit_price=100, target=kyosai.PUBLIC_TARGET
    )
    assert ok
    with eco.db.tx():
        eco.bank.bank_set_for(G, 30_000, 170_000)
    ok_c, why_c = eco.kyosai.kyosai_offer_frame_create(
        A, later, min_delta=-1, unit_price=100, target=kyosai.PUBLIC_TARGET
    )
    ok_e, why_e = eco.kyosai.kyosai_offer_frame_edit(A, frame.id, later, unit_price=120)
    ok_b, why_b = eco.kyosai.kyosai_offer_buy(B, frame.id, 1, later)
    assert not ok_c and why_c.code == "kyosai_gate_locked"
    assert not ok_e and why_e.code == "kyosai_gate_locked"
    assert not ok_b and why_b.code == "kyosai_gate_locked"
    # 手動削除はゲート封鎖中でも許可
    assert eco.kyosai.kyosai_offer_frame_delete(A, frame.id, later) == (True, 1)


def test_grace_debtor_does_not_lock_kyosai_p2p_gate_for_katagi(eco):
    """#419: サーバー内に破産猶予中の人がいても、準備率が健全なら無関係なカタギ同士の P2P 取引は止まらない。"""
    give(eco, A, 5)
    eco.wallet.credit(B, 10_000, "テスト")
    eco.wallet.balance(C)
    with eco.db.tx():
        set_test_debt(eco, C, 100_000, guild_id=G)
        set_test_grace(eco, C, NOW + DAY, guild_id=G)
    ok_c, frame = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, min_delta=-5, unit_price=100, target=kyosai.PUBLIC_TARGET
    )
    assert ok_c
    assert eco.kyosai.kyosai_offer_frame_edit(A, frame.id, NOW, unit_price=120)[0]
    assert eco.kyosai.kyosai_offer_buy(B, frame.id, 1, NOW)[0]
    # 猶予者本人は引き続きカタギ限定で弾かれる
    ok_self, why_self = eco.kyosai.kyosai_offer_buy(C, frame.id, 1, NOW)
    assert not ok_self and why_self.code == "kyosai_katagi_only"


def test_trading_is_locked_when_the_reserve_is_low(eco):
    give(eco, A, 1)
    eco.wallet.credit(A, 300_000, "テスト")
    eco.wallet.balance(B)
    eco.bank.bank_deposit(A, 200_000, NOW)
    later = NOW + 10 * DAY  # コア預金へ熟成させる
    eco.bank.bank_sync_for(G, later)
    with eco.db.tx():
        eco.bank.bank_set_for(G, 30_000, 170_000)  # コア準備率 15% < 20%
    ok, why = eco.kyosai.kyosai_offer_frame_create(A, later, min_delta=-1, unit_price=0, target=kyosai.PUBLIC_TARGET)
    assert not ok and why.code == "kyosai_gate_locked"


def test_offer_frame_requires_katagi_and_auto_cancels_on_enforcement_bankruptcy_and_dormancy(eco):
    give(eco, A, 10)
    eco.wallet.credit(A, 5_000, "テスト")
    eco.wallet.credit(B, 10_000, "テスト")

    # 借金中のユーザーは作成・購入できない
    with eco.db.tx():
        set_test_debt(eco, B, 100, guild_id=G)
    ok_buy_debtor, why_b = eco.kyosai.kyosai_offer_frame_create(B, NOW, min_delta=-1, unit_price=100)
    assert not ok_buy_debtor and why_b.code == "kyosai_katagi_only"

    with eco.db.tx():
        set_test_debt(eco, B, 0, guild_id=G)
    ok, frame = eco.kyosai.kyosai_offer_frame_create(A, NOW, min_delta=-5, unit_price=100, target=kyosai.PUBLIC_TARGET)
    assert ok

    # 1) 強制執行で A のすべてのオファー枠が自動取り消しされる
    with eco.db.tx():
        eco.debt.owe_for(G, A, 10_000, "テスト強制執行")
    assert eco.kyosai.kyosai_offer_frames_of(A, NOW) == []

    # 2) 自己破産で取り消される
    with eco.db.tx():
        set_test_debt(eco, A, 0, guild_id=G)
    ok2, f2 = eco.kyosai.kyosai_offer_frame_create(A, NOW, min_delta=-3, unit_price=100, target=kyosai.PUBLIC_TARGET)
    assert ok2 and f2.id
    with eco.db.tx():
        set_test_debt(eco, A, 50_000, guild_id=G)
    assert eco.debt.bankrupt(A)[0]
    assert eco.kyosai.kyosai_offer_frames_of(A, NOW) == []

    # 3) 休眠回収で取り消される
    give(eco, B, 5)
    ok3, _ = eco.kyosai.kyosai_offer_frame_create(B, NOW, min_delta=-5, unit_price=100, target=kyosai.PUBLIC_TARGET)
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
def test_status_embed_shows_units_auction_motions_and_board_guidance(eco):
    from cogs.kyosai.cog import motion_embed, status_embed
    from domain import kyosai as kyosai_mod

    give(eco, A, 150)
    eco.wallet.balance(B)
    eco.kyosai.kyosai_auction_tick(NOW)
    ok, m = eco.kyosai.kyosai_propose(A, 0.002, NOW)
    assert ok
    eco.kyosai.kyosai_offer_frame_create(A, NOW, min_delta=-1, unit_price=300, target=kyosai.PUBLIC_TARGET)
    s = eco.kyosai.kyosai_status(A, NOW)
    assert s["units"] == 150 and s["total"] == TOTAL and s["holders"] == 1
    depth = kyosai_mod.depth_board(eco.kyosai.kyosai_depth_quotes(NOW), A)
    text = status_embed(s, 1, depth=depth).description or ""
    assert "150口" in text and "1.50%" in text and "競り" in text and "動議 #" in text
    assert "あなたのオファー枠: **1件**" in text
    assert "最良気配: 最良売り @300" in text and "`/共済 板`" in text  # 最良気配サマリと板への案内（#253）
    motion = eco.kyosai.kyosai_motion(m["id"], NOW)
    assert motion is not None and motion["yes"] == 150
    assert f"#{m['id']}" in (motion_embed(motion).title or "")


# ----------------------------- オファー枠の競り（#194） ----------------------------- #
def test_offer_auction_multi_unit_bidding_fifo_immediate_outbid_and_settlement(eco):
    D = 4
    give(eco, A, 10)
    for uid in (B, C, D):
        eco.wallet.credit(uid, 20_000, "テスト")
    a0, b0, c0, d0 = (eco.wallet.balance(u) for u in (A, B, C, D))

    ok, auc = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, min_delta=-10, unit_price=100, target=kyosai.PUBLIC_TARGET, expiration=NOW + 3600, auction=True
    )
    assert ok and auc.auction is True

    # B: 150×6口、C: 150×6口（先着で B が上位、C も 4 口枠が残るため有効）
    ok_b, res_b = eco.kyosai.kyosai_offer_bid(B, auc.id, 150, 6, NOW)
    ok_c, res_c = eco.kyosai.kyosai_offer_bid(C, auc.id, 150, 6, NOW + 1)
    assert ok_b and res_b["escrow"] == 900 and eco.wallet.balance(B) == b0 - 900
    assert ok_c and res_c["escrow"] == 900 and eco.wallet.balance(C) == c0 - 900
    assert eco.assets.asset_parts(NOW)[B]["escrow"] == 900

    # D が 200×6口 を入れる -> B(6口) と D(6口) だけで枠上限 10 口を超え、C(150×6口) は押し出されて
    # 即座に全額返金＋ standby（待機中）へ降格される（#255: レコードは盤に残り、資金は拘束しない）
    ok_d, res_d = eco.kyosai.kyosai_offer_bid(D, auc.id, 200, 6, NOW + 2)
    assert ok_d and res_d["pruned_count"] == 1 and eco.wallet.balance(D) == d0 - 1_200
    assert eco.wallet.balance(C) == c0
    assert [n.code for n in eco.notices.take_notices(C)] == ["kyosai_offer_bid_standby"]
    c_bid = eco.db.conn.execute(
        "SELECT status, escrow FROM kyosai_offer_bids WHERE bidder=? AND board_frame_id=?", (C, auc.id)
    ).fetchone()
    assert c_bid["status"] == "standby" and c_bid["escrow"] == 0
    # standby は B/S の預かり金（escrow）に乗らない（active のみ）
    assert eco.assets.asset_parts(NOW + 2)[C]["escrow"] == 0
    assert eco.assets.asset_parts(NOW + 2)[B]["escrow"] == 900

    # 締切精算: D が 6口@200(1,200)、B が残 4口@150(600) を約定し B に差額 300 返金、手数料 5% は銀行へ
    # 枠に余剰がないため standby の C は未約定のまま lost で終了する
    cash_bank0 = eco.bank.bank_status(NOW + 3601)["cash"]
    settled = eco.kyosai.kyosai_settle_offer_auctions(NOW + 3601)
    assert len(settled) == 1 and settled[0]["status"] == "settled" and settled[0]["sold_units"] == 10
    assert units(eco, A) == 0 and units(eco, D) == 6 and units(eco, B) == 4
    fee_d, fee_b = p2p.fee_of(1_200), p2p.fee_of(600)
    assert eco.wallet.balance(A) == a0 + (1_200 - fee_d) + (600 - fee_b)
    assert eco.wallet.balance(B) == b0 - 600
    assert eco.wallet.balance(D) == d0 - 1_200
    assert eco.wallet.balance(C) == c0  # standby は返金済みのまま（引き落としも返金もなし）
    bank_s = eco.bank.bank_status(NOW + 3601)
    assert bank_s["cash"] == pytest.approx(cash_bank0 + fee_d + fee_b - bank_s["thermostat"]["burned"])
    assert [n.code for n in eco.notices.take_notices(B)] == ["kyosai_offer_bid_partial"]
    assert [n.code for n in eco.notices.take_notices(D)] == ["kyosai_offer_bid_won"]
    c_after = eco.db.conn.execute(
        "SELECT status, won_units, escrow FROM kyosai_offer_bids WHERE bidder=? AND board_frame_id=?", (C, auc.id)
    ).fetchone()
    assert c_after["status"] == "lost" and c_after["won_units"] == 0 and c_after["escrow"] == 0
    lost_notes = eco.notices.take_notices(C)
    assert [n.code for n in lost_notes] == ["kyosai_offer_bid_lost"]
    assert lost_notes[0].params.get("standby") is True and lost_notes[0].params.get("refund") == 0


def test_offer_auction_restricted_parent_unifies_board_and_preserves_child_conditions(eco):
    D = 4
    give(eco, A, 10)
    for uid in (B, C, D):
        eco.wallet.credit(uid, 20_000, "テスト")

    # B宛ての親競り + 子枠2件（B向け上限4・最低120・1800秒、C向け上限8・最低150・3600秒）
    _, parent = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, min_delta=-10, unit_price=100, target=kyosai.user_target(B), expiration=NOW + 3600, auction=True
    )
    _, c1 = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, parent_id=parent.id, min_delta=-4, unit_price=120, target=kyosai.user_target(B), expiration=NOW + 1800
    )
    _, c2 = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, parent_id=parent.id, min_delta=-8, unit_price=150, target=kyosai.user_target(C), expiration=NOW + 3600
    )
    assert eco.kyosai.kyosai_buyable_offers(D, NOW) == []

    # 子の制約（最低単価・口数上限）が維持される
    ok_low, why_low = eco.kyosai.kyosai_offer_bid(B, c1.id, 110, 2, NOW)
    ok_over, why_over = eco.kyosai.kyosai_offer_bid(B, c1.id, 200, 5, NOW)
    assert not ok_low and why_low.code == "kyosai_offer_bid_low"
    assert not ok_over and why_over.code == "kyosai_frame_bid_limit"

    assert eco.kyosai.kyosai_offer_bid(B, c1.id, 200, 4, NOW)[0]

    # c1 期限切れ後も親盤は残り、C の画面では統合盤上の B の上位入札が見える
    later = NOW + 1801
    assert eco.kyosai.kyosai_expire_offer_frames(later) == 1
    c_offers = eco.kyosai.kyosai_buyable_offers(C, later)
    assert (
        len(c_offers) == 1 and c_offers[0]["board_id"] == parent.id and c_offers[0]["top_bids"][0]["unit_price"] == 200
    )
    assert eco.kyosai.kyosai_offer_bid(C, c2.id, 180, 7, later)[0]

    # 親締切で統合配分（B=4口、C=残6口で1口返金）
    settled = eco.kyosai.kyosai_settle_offer_auctions(NOW + 3601)
    assert settled[0]["sold_units"] == 10 and units(eco, B) == 4 and units(eco, C) == 6


def test_offer_auction_buyout_coexistence_and_dynamic_adjustment(eco):
    give(eco, A, 10)
    eco.wallet.credit(B, 20_000, "テスト")
    eco.wallet.credit(C, 20_000, "テスト")

    # 親=競り / 子=定価（即決バイアウト）の共存
    _, parent = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, min_delta=-10, unit_price=100, target=kyosai.PUBLIC_TARGET, expiration=NOW + 3600, auction=True
    )
    _, buyout = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, parent_id=parent.id, min_delta=-6, unit_price=300, target=kyosai.user_target(B), auction=False
    )
    c0 = eco.wallet.balance(C)
    assert eco.kyosai.kyosai_offer_bid(C, parent.id, 200, 8, NOW)[0]

    # B がバイアウト子枠から 6口即決購入 -> 親競りの有効残口数が即座に 4口へ縮む
    assert eco.kyosai.kyosai_offer_buy(B, buyout.id, 6, NOW)[0]
    c_offers = eco.kyosai.kyosai_buyable_offers(C, NOW)
    assert c_offers[0]["effective_units"] == 4

    # 締切時: 残4口で配分成立＋削られた4口分(800)は自動返金
    res = eco.kyosai.kyosai_settle_offer_auctions(NOW + 3601)
    assert res[0]["status"] == "settled" and res[0]["sold_units"] == 4
    assert units(eco, C) == 4 and eco.wallet.balance(C) == c0 - 800

    # 残口数が 0口 になった場合は自動取消＋全額返金
    give(eco, A, 4)
    _, parent2 = eco.kyosai.kyosai_offer_frame_create(
        A, NOW + 4000, min_delta=-4, unit_price=100, target=kyosai.PUBLIC_TARGET, expiration=NOW + 7600, auction=True
    )
    _, buyout2 = eco.kyosai.kyosai_offer_frame_create(
        A, NOW + 4000, parent_id=parent2.id, min_delta=-4, unit_price=300, target=kyosai.PUBLIC_TARGET, auction=False
    )
    c1 = eco.wallet.balance(C)
    assert eco.kyosai.kyosai_offer_bid(C, parent2.id, 150, 3, NOW + 4000)[0]
    assert eco.kyosai.kyosai_offer_buy(B, buyout2.id, 4, NOW + 4000)[0]
    res2 = eco.kyosai.kyosai_settle_offer_auctions(NOW + 7601)
    assert res2[0]["status"] == "cancelled" and res2[0]["refunded_bids"] == 1
    assert eco.wallet.balance(C) == c1 and units(eco, C) == 4


def test_offer_auction_fixed_parent_child_auction_and_fallback(eco):
    give(eco, A, 10)
    eco.wallet.credit(B, 20_000, "テスト")

    _, fixed_root = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, min_delta=-10, unit_price=200, target=kyosai.PUBLIC_TARGET, expiration=NOW + 7200, auction=False
    )
    _, child_auc = eco.kyosai.kyosai_offer_frame_create(
        A,
        NOW,
        parent_id=fixed_root.id,
        min_delta=-4,
        unit_price=None,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
        auction=True,
    )
    assert child_auc.unit_price == 500 and child_auc.auction is True

    # 子競りがある間は親定価は非表示・直接購入不可
    buyable = eco.kyosai.kyosai_buyable_offers(B, NOW)
    assert [o["id"] for o in buyable] == [child_auc.id]
    assert eco.kyosai.kyosai_offer_buy(B, fixed_root.id, 1, NOW)[1].code == "kyosai_frame_not_leaf"
    assert eco.kyosai.kyosai_offer_buy(B, child_auc.id, 1, NOW)[1].code == "kyosai_frame_is_auction"

    assert eco.kyosai.kyosai_offer_bid(B, child_auc.id, 500, 3, NOW)[0]
    settled = eco.kyosai.kyosai_settle_offer_auctions(NOW + 3601)
    assert settled[0]["sold_units"] == 3 and units(eco, B) == 3

    # 子競り終了後、親定価枠が残 7口 でフォールバック復活する
    after = eco.kyosai.kyosai_buyable_offers(B, NOW + 3601)
    assert len(after) == 1 and after[0]["id"] == fixed_root.id and after[0]["effective_units"] == 7


def test_offer_auction_no_lock_competition_dynamic_adjustment_and_unit_gain_cap(eco):
    give(eco, A, 6)
    eco.wallet.credit(B, 20_000, "テスト")
    eco.wallet.credit(C, 20_000, "テスト")

    _, a1 = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, min_delta=-6, unit_price=100, target=kyosai.PUBLIC_TARGET, expiration=NOW + 3600, auction=True
    )
    _, a2 = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, min_delta=-6, unit_price=100, target=kyosai.PUBLIC_TARGET, expiration=NOW + 3600, auction=True
    )
    _, fixed = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, min_delta=-6, unit_price=120, target=kyosai.PUBLIC_TARGET, expiration=NOW + 7200, auction=False
    )

    assert eco.kyosai.kyosai_offer_bid(B, a1.id, 200, 4, NOW)[0]
    assert eco.kyosai.kyosai_offer_bid(C, a2.id, 180, 5, NOW)[0]

    # 後から保有口数が増えても入札が獲得できる上限は入札時の希望口数(4口)のまま。さらに別枠で2口売却し残8口に
    give(eco, A, 4)
    assert eco.kyosai.kyosai_offer_buy(B, fixed.id, 2, NOW)[0]
    assert units(eco, A) == 8

    # 同時締切: a1 が 4口落札 -> a2 は残 4口へ動的縮小して C が 4口のみ落札・1口返金、並立定価 fixed も残0口へ
    res = eco.kyosai.kyosai_settle_offer_auctions(NOW + 3601)
    assert [(r["frame_id"], r["sold_units"]) for r in res] == [(a1.id, 4), (a2.id, 4)]
    assert units(eco, A) == 0 and units(eco, B) == 6 and units(eco, C) == 4
    assert eco.kyosai.kyosai_buyable_offers(B, NOW + 3601) == []


def test_offer_auction_blocks_edit_and_delete_once_bidded(eco):
    give(eco, A, 10)
    eco.wallet.credit(B, 20_000, "テスト")

    _, fixed_anc = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, min_delta=-10, unit_price=100, target=kyosai.PUBLIC_TARGET, auction=False
    )
    _, auc = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, parent_id=fixed_anc.id, min_delta=-8, unit_price=150, target=kyosai.PUBLIC_TARGET, auction=True
    )
    _, buyout = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, parent_id=auc.id, min_delta=-3, unit_price=400, target=kyosai.PUBLIC_TARGET, auction=False
    )
    # 入札 0 件の間は編集できる
    assert eco.kyosai.kyosai_offer_frame_edit(A, auc.id, NOW, unit_price=160)[0]

    # 1 件入札が付くと競り枠・祖先枠の編集・手動削除が不可に（バイアウト子枠は独立して購入可能）
    assert eco.kyosai.kyosai_offer_bid(B, auc.id, 200, 2, NOW)[0]
    for target_id in (auc.id, fixed_anc.id):
        ok_e, why_e = eco.kyosai.kyosai_offer_frame_edit(A, target_id, NOW, min_delta=-5)
        ok_d, why_d = eco.kyosai.kyosai_offer_frame_delete(A, target_id, NOW)
        assert not ok_e and why_e.code == "kyosai_frame_has_bids"
        assert not ok_d and why_d.code == "kyosai_frame_has_bids"
    assert eco.kyosai.kyosai_offer_buy(B, buyout.id, 1, NOW)[0]


def test_offer_auction_liquidity_gate_defers_settlement_until_unlocked(eco):
    give(eco, A, 10)
    eco.wallet.credit(B, 20_000, "テスト")
    eco.wallet.balance(C)

    t0 = _lock_reserve(eco, NOW)
    _unlock_reserve(eco)
    _, auc = eco.kyosai.kyosai_offer_frame_create(
        A, t0, min_delta=-5, unit_price=100, target=kyosai.PUBLIC_TARGET, expiration=t0 + 3600, auction=True
    )
    assert eco.kyosai.kyosai_offer_bid(B, auc.id, 150, 3, t0)[0]

    # 準備率低下でゲート封鎖中は新規作成・入札・締切精算が停止され、枠も失効しない
    with eco.db.tx():
        eco.bank.bank_set_for(G, 30_000, 170_000)
    assert (
        eco.kyosai.kyosai_offer_frame_create(A, t0, min_delta=-1, unit_price=100, auction=True)[1].code
        == "kyosai_gate_locked"
    )
    assert eco.kyosai.kyosai_offer_bid(B, auc.id, 200, 1, t0)[1].code == "kyosai_gate_locked"

    after = t0 + 3601
    assert eco.kyosai.kyosai_settle_offer_auctions(after) == []
    assert eco.kyosai.kyosai_expire_offer_frames(after) == 0

    # ゲート解除後の精算で正しく約定する
    _unlock_reserve(eco)
    settled = eco.kyosai.kyosai_settle_offer_auctions(after + 60)
    assert len(settled) == 1 and settled[0]["sold_units"] == 3 and units(eco, B) == 3


def test_offer_auction_katagi_pair_limit_and_lifecycle_cancels_and_pullback(eco):
    D = 4
    give(eco, A, 10)
    for uid in (B, C, D):
        _bal(
            eco, uid, 400_000
        )  # 運転資本 400,000 → この相手への24時間上限 80,000（入札預かりは escrow として運転資本に残る）

    # 借金中の人は入札不可
    with eco.db.tx():
        set_test_debt(eco, D, 100, guild_id=G)
    _, auc = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, min_delta=-5, unit_price=1_000, target=kyosai.PUBLIC_TARGET, expiration=NOW + 3600, auction=True
    )
    assert eco.kyosai.kyosai_offer_bid(D, auc.id, 1_500, 1, NOW)[1].code == "kyosai_katagi_only"
    with eco.db.tx():
        set_test_debt(eco, D, 0, guild_id=G)

    # ペア上限: 入札預かり金も支払う側の上限と合算し、先約定で上限に当たったら締切時に次点へ繰り越す
    assert eco.kyosai.kyosai_offer_bid(B, auc.id, 10_000, 4, NOW)[0]  # 40,000 預かり（残 1 口空き）
    ok_over, why_over = eco.kyosai.kyosai_offer_bid(
        B, auc.id, 16_000, 4, NOW
    )  # 10,000×4 が残るため 40,000 + 64,000 > 80,000（B の上限）
    assert not ok_over and why_over.code == "p2p_pair_limit" and why_over.params["limit"] == 80_000
    assert eco.kyosai.kyosai_offer_bid(C, auc.id, 9_000, 5, NOW)[0]

    # 入札後に B が別取引で 50,000 使った場合、締切時は残り枠 20,000 (2口) のみ B へ約定し残り 3口 は C へ繰り越し
    _, fixed = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, min_delta=-1, unit_price=50_000, target=kyosai.user_target(B)
    )
    give(eco, A, 1)  # 計11口: fixed で 1口売っても残 10口
    assert eco.kyosai.kyosai_offer_buy(B, fixed.id, 1, NOW)[0]
    res = eco.kyosai.kyosai_settle_offer_auctions(NOW + 3601)
    assert res[0]["sold_units"] == 5 and units(eco, B) == 3 and units(eco, C) == 3

    # 出品者の強制執行・破産・休眠回収は進行中競りを取り消して全入札者へ返金し、入札者の取引停止は入札を引き戻す
    t2 = NOW + 2 * DAY
    give(eco, A, 5)
    _, auc2 = eco.kyosai.kyosai_offer_frame_create(
        A, t2, min_delta=-5, unit_price=100, target=kyosai.PUBLIC_TARGET, expiration=t2 + 4000, auction=True
    )
    b_before, c_before = eco.wallet.balance(B), eco.wallet.balance(C)
    assert eco.kyosai.kyosai_offer_bid(B, auc2.id, 200, 2, t2)[0]
    assert eco.kyosai.kyosai_offer_bid(C, auc2.id, 150, 2, t2)[0]

    # B が破産猶予入り -> B の入札のみ引き戻されて預かり金が返る
    with eco.db.tx():
        eco.debt.owe_for(G, B, b_before + teiai.GRACE_DEBT + 1_000, "テスト猶予")
    assert eco.wallet.balance(B) == 400  # 引き戻し返金 400 のみ手元へ

    # A が強制執行 -> auc2 が自動取消され、残っていた C の入札預かり金も全額返金
    with eco.db.tx():
        eco.debt.owe_for(G, A, eco.wallet.balance(A) + 10_000, "テスト強制執行")
    assert eco.wallet.balance(C) == c_before
    assert eco.kyosai.kyosai_offer_frames_of(A, t2) == []

    # 自己破産でも競りが自動取消され全額返金される
    with eco.db.tx():
        set_test_debt(eco, B, 0, guild_id=G)
        set_test_grace(eco, B, None, guild_id=G)
        set_test_debt(eco, A, 0, guild_id=G)
    give(eco, A, 4)
    _, auc_bk = eco.kyosai.kyosai_offer_frame_create(
        A, t2 + 100, min_delta=-4, unit_price=100, target=kyosai.PUBLIC_TARGET, expiration=t2 + 5000, auction=True
    )
    assert eco.kyosai.kyosai_offer_bid(C, auc_bk.id, 150, 2, t2 + 100)[0]
    with eco.db.tx():
        set_test_debt(eco, A, 50_000, guild_id=G)
    assert eco.debt.bankrupt(A)[0]
    assert eco.wallet.balance(C) == c_before and eco.kyosai.kyosai_offer_frames_of(A, t2 + 100) == []

    # 休眠回収でも競りが取り消され全額返金される
    t3 = t2 + 5000
    give(eco, D, 3)
    _, auc3 = eco.kyosai.kyosai_offer_frame_create(
        D, t3, min_delta=-3, unit_price=100, target=kyosai.PUBLIC_TARGET, expiration=t3 + 4000, auction=True
    )
    c_before3 = eco.wallet.balance(C)
    assert eco.kyosai.kyosai_offer_bid(C, auc3.id, 120, 2, t3)[0]
    _age_ledger(eco, D, t3 - (kyosai.DORMANT_DAYS + 1) * DAY)
    eco.kyosai.kyosai_daily(t3)
    d_res = eco.kyosai.kyosai_daily(t3 + DAY)
    assert d_res is not None and d_res["recovered"] == 3 and eco.wallet.balance(C) == c_before3


# ----------------------------- 買いオファー・半板・交差の自動約定（#234） ----------------------------- #
D = 4


def _bal(eco, uid, amount):
    eco.wallet.balance(uid)
    with eco.db.tx():
        set_test_balance(eco, uid, amount, guild_id=G)


def _notice_codes(eco, uid):
    return [n.code for n in eco.notices.take_notices(uid)]


def test_buy_offer_root_and_child_inherit_side_fixed_price_only_and_unit_limit(eco):
    _bal(eco, A, 10_000)
    give(eco, A, 100)
    ok, root = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, max_delta=50, unit_price=100, target=kyosai.PUBLIC_TARGET, side=kyosai.SIDE_BUY
    )
    assert ok and root.side == kyosai.SIDE_BUY and root.min_delta == 0 and root.auction is False
    # 子枠は親の向きを継ぎ、口数だけ指定すると (親残口数 × 親単価) ÷ 口数 で単価を自動算出する
    ok_c, child = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, parent_id=root.id, max_delta=10, target=kyosai.user_target(B)
    )
    assert ok_c and child.side == kyosai.SIDE_BUY and child.unit_price == 500
    # 任意の親子ネストが許されるが、逆向きの親の直下では単価の入力が必須（同じ向きの祖先がいないため）
    ok_m, why_m = eco.kyosai.kyosai_offer_frame_create(A, NOW, parent_id=root.id, min_delta=-5, side=kyosai.SIDE_SELL)
    assert not ok_m and why_m.code == "kyosai_frame_price_required"
    ok_m2, m2 = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, parent_id=root.id, min_delta=-5, unit_price=70, side=kyosai.SIDE_SELL
    )
    assert ok_m2 and m2.side == kyosai.SIDE_SELL and m2.unit_price == 70
    # #239 Phase A: ルートの買い枠は逆競り（auction=True）にできる（作成・編集とも）
    ok_a, auc_b = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, max_delta=1, unit_price=100, auction=True, side=kyosai.SIDE_BUY
    )
    assert ok_a and auc_b.auction is True and auc_b.side == kyosai.SIDE_BUY
    ok_ea, ed_a = eco.kyosai.kyosai_offer_frame_edit(A, root.id, NOW, auction=True)
    assert ok_ea and ed_a.auction is True
    # 逆バイアウト子枠: buy 競り親の直下の買い定価子は許可（auction=True の競り親直下の異サイド混在は Phase B まで不可）
    ok_bo, bo = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, parent_id=auc_b.id, max_delta=1, unit_price=90, side=kyosai.SIDE_BUY, auction=False
    )
    assert ok_bo and bo.auction is False
    # buy 競り親の直下の買い競り子は不可（盤統合は Phase B）
    ok_ca, why_ca = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, parent_id=auc_b.id, max_delta=1, unit_price=90, side=kyosai.SIDE_BUY, auction=True
    )
    assert not ok_ca and why_ca.code == "kyosai_buy_no_auction"
    # ルート枠の口数は作成時の保有チェックなしで総口数まで自由（実効口数で動的に絞る）
    ok_l, why_l = eco.kyosai.kyosai_offer_frame_create(A, NOW, max_delta=TOTAL + 1, unit_price=1, side=kyosai.SIDE_BUY)
    assert not ok_l and why_l.code == "kyosai_bad_units"
    ok_free, free = eco.kyosai.kyosai_offer_frame_create(A, NOW, max_delta=TOTAL, unit_price=1, side=kyosai.SIDE_BUY)
    assert ok_free and free.max_delta == TOTAL
    ok_e, edited = eco.kyosai.kyosai_offer_frame_edit(A, root.id, NOW, unit_price=120)
    assert ok_e and edited.unit_price == 120 and edited.side == kyosai.SIDE_BUY
    # 買い枠は買い手向けの一覧（売り枠）には出ず、売り枠として買うこともできない
    give(eco, C, 1)
    assert eco.kyosai.kyosai_buyable_offers(C, NOW) == []
    ok_b, why_b = eco.kyosai.kyosai_offer_buy(C, root.id, 1, NOW)
    assert not ok_b and why_b.code == "kyosai_frame_not_found"
    # 売り・買い合算で1人24枠まで（ここでは削除で配下ごと消えることを確認: root + child + m2）
    assert eco.kyosai.kyosai_offer_frame_delete(A, root.id, NOW) == (True, 3)


def test_sell_into_buy_offer_with_dynamic_budget_fee_and_notice(eco):
    _bal(eco, A, 1_000)
    ok, frame = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, max_delta=50, unit_price=100, target=kyosai.PUBLIC_TARGET, side=kyosai.SIDE_BUY
    )
    assert ok
    # 口を持たない人には売り手向けの半板が出ない
    eco.wallet.balance(B)
    assert eco.kyosai.kyosai_sellable_offers(B, NOW) == []
    give(eco, B, 30)
    offers = eco.kyosai.kyosai_sellable_offers(B, NOW)
    assert [(o["id"], o["buyer"], o["effective_units"]) for o in offers] == [(frame.id, A, 10)]  # 残高 1,000 ÷ 100
    ok_x, why_x = eco.kyosai.kyosai_offer_sell(B, frame.id, 11, NOW)
    assert not ok_x and why_x.code == "kyosai_frame_sell_limit" and why_x.params["max_units"] == 10

    b0 = eco.wallet.balance(B)
    ok_s, res = eco.kyosai.kyosai_offer_sell(B, frame.id, 4, NOW)
    fee = p2p.fee_of(400)
    assert ok_s and res["buyer"] == A and res["seller"] == B and res["total"] == 400 and res["fee"] == fee
    assert res["remaining_effective_units"] == 6
    assert units(eco, A) == 4 and units(eco, B) == 26
    assert eco.wallet.balance(A) == 600 and eco.wallet.balance(B) == b0 + 400 - fee
    assert "kyosai_offer_bought" in _notice_codes(eco, A)
    assert eco.kyosai.kyosai_offer_frames_of(A, NOW)[0].net_delta == 4  # 買い約定で net_delta += 4

    # 残高が減ると実効口数も同時に縮み、0 口になると半板から消えて売れない（ロックしない）
    _bal(eco, A, 250)
    assert eco.kyosai.kyosai_sellable_offers(B, NOW)[0]["effective_units"] == 2
    _bal(eco, A, 0)
    assert eco.kyosai.kyosai_sellable_offers(B, NOW) == []
    ok_0, why_0 = eco.kyosai.kyosai_offer_sell(B, frame.id, 1, NOW)
    assert not ok_0 and why_0.code == "kyosai_buy_frame_exhausted"
    # 自分の買い枠には売れない
    ok_self, why_self = eco.kyosai.kyosai_offer_sell(A, frame.id, 1, NOW)
    assert not ok_self and why_self.code == "kyosai_bad_buyer"


def test_sell_into_buy_offer_respects_pair_limit_katagi_and_gate(eco):
    _bal(eco, A, 1_000_000)  # 買い手 A の運転資本 1,000,000 → この相手への24時間上限 200,000
    give(eco, B, 10)
    ok, frame = eco.kyosai.kyosai_offer_frame_create(
        A,
        NOW,
        max_delta=5,
        unit_price=150_000,
        target=kyosai.PUBLIC_TARGET,
        side=kyosai.SIDE_BUY,  # 10万超の単価でも作成できる
    )
    assert ok
    assert eco.kyosai.kyosai_offer_sell(B, frame.id, 1, NOW)[0]  # 150,000 は買い手の上限内
    ok_p, why_p = eco.kyosai.kyosai_offer_sell(B, frame.id, 1, NOW)
    # 買い手の上限に達したときは相手の上限額を漏らさない専用エラー（#254）
    assert not ok_p and why_p.code == "p2p_pair_limit_counterparty" and why_p.params == {}
    from cogs.shared.messages import format_failure

    text = format_failure(why_p)
    assert not any(s in text for s in ("200,000", "170,000", "150,000", "300,000"))  # 相手の運転資本・上限額は出ない
    # 借金のある人は売れず、買い手がカタギでなくなると枠は半板から消える
    give(eco, C, 5)
    with eco.db.tx():
        set_test_debt(eco, C, 100, guild_id=G)
    ok_k, why_k = eco.kyosai.kyosai_offer_sell(C, frame.id, 1, NOW)
    assert not ok_k and why_k.code == "kyosai_katagi_only"
    with eco.db.tx():
        set_test_debt(eco, C, 0, guild_id=G)
        set_test_debt(eco, A, 100, guild_id=G)
    assert eco.kyosai.kyosai_sellable_offers(C, NOW) == []
    with eco.db.tx():
        set_test_debt(eco, A, 0, guild_id=G)
    later = _lock_reserve(eco, NOW)
    ok_g, why_g = eco.kyosai.kyosai_offer_sell(C, frame.id, 1, later)
    assert not ok_g and why_g.code == "kyosai_gate_locked"


def test_sellable_offers_are_sorted_fully_by_unit_price_desc_then_id(eco):
    """売り手向けの半板は公開枠・個人宛て枠を合算して完全に単価の高い順（同単価は id 昇順）。あなた宛ての固定先頭はない（#237）。"""
    give(eco, B, 10)
    for uid in (A, C):
        _bal(eco, uid, 100_000)
    ok1, low = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, max_delta=5, unit_price=100, target=kyosai.PUBLIC_TARGET, side="buy"
    )
    ok2, high = eco.kyosai.kyosai_offer_frame_create(
        C, NOW, max_delta=5, unit_price=300, target=kyosai.PUBLIC_TARGET, side="buy"
    )
    ok3, mine = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, max_delta=5, unit_price=50, target=kyosai.user_target(B), side="buy"
    )
    ok4, _other = eco.kyosai.kyosai_offer_frame_create(
        C, NOW, max_delta=5, unit_price=999, target=kyosai.user_target(A), side="buy"
    )
    ok5, tie = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, max_delta=5, unit_price=300, target=kyosai.PUBLIC_TARGET, side="buy"
    )
    assert ok1 and ok2 and ok3 and ok4 and ok5
    # あなた宛ての mine(単価50) は安いので最後になる（先頭固定ではない）。同単価300は id 昇順（high < tie）
    assert [o["id"] for o in eco.kyosai.kyosai_sellable_offers(B, NOW)] == [high.id, tie.id, low.id, mine.id]
    # ほかの人宛ての枠は見えない
    give(eco, D, 1)
    assert [o["id"] for o in eco.kyosai.kyosai_sellable_offers(D, NOW)] == [high.id, tie.id, low.id]


def test_buyable_offers_are_sorted_fully_by_unit_price_asc_then_id(eco):
    """買い手向けの半板は公開枠・個人宛て枠を合算して完全に単価の安い順（同単価は id 昇順）。あなた宛ての固定先頭はない（#237）。"""
    give(eco, A, 30)
    eco.wallet.credit(B, 100_000, "テスト")
    create = eco.kyosai.kyosai_offer_frame_create
    ok1, cheap = create(A, NOW, min_delta=-5, unit_price=100, target=kyosai.PUBLIC_TARGET)
    ok2, mine = create(A, NOW, min_delta=-5, unit_price=900, target=kyosai.user_target(B))
    ok3, tie = create(A, NOW, min_delta=-5, unit_price=100, target=kyosai.PUBLIC_TARGET)
    assert ok1 and ok2 and ok3
    # あなた宛ての mine(単価900) は高いので最後になる（先頭固定ではない）。同単価100は id 昇順（cheap < tie）
    assert [o["id"] for o in eco.kyosai.kyosai_buyable_offers(B, NOW)] == [cheap.id, tie.id, mine.id]


def test_new_buy_offer_crosses_public_fixed_sell_offers_at_maker_price_in_price_time_order(eco):
    give(eco, B, 30)
    give(eco, C, 10)
    _bal(eco, A, 10_000)
    create = eco.kyosai.kyosai_offer_frame_create
    _, s1 = create(B, NOW, min_delta=-5, unit_price=120, target=kyosai.PUBLIC_TARGET)
    _, s2 = create(C, NOW, min_delta=-5, unit_price=100, target=kyosai.PUBLIC_TARGET)
    _, s3 = create(B, NOW, min_delta=-5, unit_price=100, target=kyosai.PUBLIC_TARGET)
    _, s4 = create(B, NOW, min_delta=-5, unit_price=50, target=kyosai.user_target(A))  # あなた宛ては対象外
    _, s5 = create(B, NOW, min_delta=-5, unit_price=10, target=kyosai.PUBLIC_TARGET, auction=True)  # 競りも対象外
    _, s6 = create(C, NOW, min_delta=-5, unit_price=121, target=kyosai.PUBLIC_TARGET)  # 交差しない
    ok, buy = create(A, NOW, max_delta=12, unit_price=120, target=kyosai.PUBLIC_TARGET, side=kyosai.SIDE_BUY)
    assert ok
    fills = eco.kyosai.kyosai_offer_cross(A, buy.id, NOW)
    assert [(f["maker_frame_id"], f["units"], f["unit_price"]) for f in fills] == [
        (s2.id, 5, 100),
        (s3.id, 5, 100),
        (s1.id, 2, 120),
    ]
    assert all(f["taker_frame_id"] == buy.id and f["buyer"] == A for f in fills)
    assert units(eco, A) == 12 and eco.wallet.balance(A) == 10_000 - 500 - 500 - 240
    frames_b = {f.id: f.net_delta for f in eco.kyosai.kyosai_offer_frames_of(B, NOW)}
    assert frames_b[s1.id] == -2 and frames_b[s3.id] == -5 and frames_b[s4.id] == 0 and frames_b[s5.id] == 0
    assert eco.kyosai.kyosai_offer_frames_of(A, NOW)[0].net_delta == 12  # 買いの交差約定で net_delta += 12
    assert {f.id: f.net_delta for f in eco.kyosai.kyosai_offer_frames_of(C, NOW)}[s6.id] == 0
    assert "kyosai_offer_sold" in _notice_codes(eco, B) and "kyosai_offer_sold" in _notice_codes(eco, C)
    # 取引は先に出ていた枠の番号で記録され、手数料は帝愛銀行の収入になる
    trades = eco.db.conn.execute("SELECT frame_id, fee FROM kyosai_offer_trades ORDER BY id").fetchall()
    assert [t["frame_id"] for t in trades] == [s2.id, s3.id, s1.id]
    assert sum(t["fee"] for t in trades) == p2p.fee_of(500) * 2 + p2p.fee_of(240)


def test_new_sell_offer_crosses_buy_offers_within_budget_and_skips_self_and_non_katagi(eco):
    give(eco, B, 20)
    _bal(eco, C, 600)  # 単価 200 なら 3 口ぶん
    _bal(eco, D, 100_000)
    _bal(eco, A, 100_000)
    create = eco.kyosai.kyosai_offer_frame_create
    _, c_buy = create(C, NOW, max_delta=10, unit_price=200, target=kyosai.PUBLIC_TARGET, side="buy")
    _, a_buy = create(A, NOW, max_delta=10, unit_price=180, target=kyosai.PUBLIC_TARGET, side="buy")
    _, d_buy = create(D, NOW, max_delta=10, unit_price=150, target=kyosai.PUBLIC_TARGET, side="buy")
    _, b_buy = create(B, NOW, max_delta=10, unit_price=170, target=kyosai.PUBLIC_TARGET, side="buy")  # 自分の枠
    with eco.db.tx():
        set_test_debt(eco, A, 100, guild_id=G)  # カタギでない買い手は飛ばす
    ok, sell = create(B, NOW, min_delta=-8, unit_price=100, target=kyosai.PUBLIC_TARGET)
    assert ok
    fills = eco.kyosai.kyosai_offer_cross(B, sell.id, NOW)
    assert [(f["maker_frame_id"], f["buyer"], f["units"], f["unit_price"]) for f in fills] == [
        (c_buy.id, C, 3, 200),
        (d_buy.id, D, 5, 150),
    ]
    assert units(eco, B) == 12 and units(eco, C) == 3 and units(eco, D) == 5 and units(eco, A) == 0
    assert eco.wallet.balance(C) == 0
    assert "kyosai_offer_bought" in _notice_codes(eco, D)
    assert {f.id: f.net_delta for f in eco.kyosai.kyosai_offer_frames_of(B, NOW)}[b_buy.id] == 0
    assert a_buy.net_delta == 0 and a_buy.max_delta == 10


def test_crossing_skips_non_public_frames_and_waits_while_gate_is_locked(eco):
    give(eco, B, 10)
    _bal(eco, A, 100_000)
    t0 = _lock_reserve(eco, NOW)
    _unlock_reserve(eco)
    create = eco.kyosai.kyosai_offer_frame_create
    _, sell = create(B, t0, min_delta=-5, unit_price=100, target=kyosai.PUBLIC_TARGET)
    # あなた宛て（相対）の買い枠は交差しても自動では約定しない
    _, to_b = create(A, t0, max_delta=5, unit_price=200, target=kyosai.user_target(B), side="buy")
    assert eco.kyosai.kyosai_offer_cross(A, to_b.id, t0) == []
    _, pub = create(A, t0, max_delta=5, unit_price=200, target=kyosai.PUBLIC_TARGET, side="buy")
    with eco.db.tx():
        eco.bank.bank_set_for(G, 10_000, 0)
    assert eco.kyosai.kyosai_offer_cross(A, pub.id, t0) == []
    _unlock_reserve(eco)
    fills = eco.kyosai.kyosai_offer_cross(A, pub.id, t0)
    assert [(f["maker_frame_id"], f["units"], f["unit_price"]) for f in fills] == [(sell.id, 5, 100)]


def test_buy_offers_without_units_are_cancelled_on_enforcement_bankruptcy_and_dormancy(eco):
    create = eco.kyosai.kyosai_offer_frame_create
    eco.wallet.credit(A, 5_000, "テスト")
    ok, _ = create(A, NOW, max_delta=5, unit_price=100, target=kyosai.PUBLIC_TARGET, side="buy")
    assert ok
    with eco.db.tx():
        eco.debt.owe_for(G, A, 10_000, "テスト強制執行")
    assert eco.kyosai.kyosai_offer_frames_of(A, NOW) == []

    eco.wallet.credit(B, 5_000, "テスト")
    ok2, why2 = create(B, NOW, max_delta=5, unit_price=100, target=kyosai.PUBLIC_TARGET, side="buy")
    assert ok2, why2
    with eco.db.tx():
        set_test_debt(eco, B, 50_000, guild_id=G)
    assert eco.debt.bankrupt(B)[0]
    assert eco.kyosai.kyosai_offer_frames_of(B, NOW) == []

    # 口を 0 口しか持たない人でも、買い枠があれば休眠回収で取り消される
    eco.wallet.credit(C, 5_000, "テスト")
    ok3, _ = create(C, NOW, max_delta=5, unit_price=100, target=kyosai.PUBLIC_TARGET, side="buy")
    assert ok3 and units(eco, C) == 0
    _age_ledger(eco, C, NOW - (kyosai.DORMANT_DAYS + 1) * DAY)
    eco.kyosai.kyosai_daily(NOW)
    eco.kyosai.kyosai_daily(NOW + DAY)
    assert eco.kyosai.kyosai_offer_frames_of(C, NOW + DAY) == []


# ----------------------------- 気配板（#252） ----------------------------- #
def test_depth_quotes_take_only_public_fixed_leaves_with_effective_units(eco):
    """気配板は全員公開・定価・末端の枠だけを、半板と同じ実効口数で拾う（宛先つき・非公開・競り・即決バイアウト・親・期限切れは除く）。"""
    give(eco, A, 100)
    later = NOW + 120

    def sell(**kw):
        kw["min_delta"] = -kw.pop("units")
        ok, frame = eco.kyosai.kyosai_offer_frame_create(A, NOW, **kw)
        assert ok, frame
        return frame

    sell(units=30, unit_price=100, target=kyosai.PUBLIC_TARGET)
    sell(units=20, unit_price=100, target=kyosai.PUBLIC_TARGET)
    sell(units=10, unit_price=120, target=kyosai.PUBLIC_TARGET)
    sell(units=10, unit_price=90, target=kyosai.user_target(B))  # 特定ユーザー宛て
    sell(units=10, unit_price=80, target=kyosai.user_target(D))  # 特定ユーザー宛ては気配板に出ない
    board = sell(units=10, unit_price=70, target=kyosai.PUBLIC_TARGET, auction=True, expiration=NOW + 3600)
    sell(parent_id=board.id, units=5, unit_price=150, target=kyosai.PUBLIC_TARGET, auction=False)  # 即決バイアウト
    parent = sell(units=10, unit_price=200, target=kyosai.PUBLIC_TARGET)  # 子を持つ親は隠れる
    sell(parent_id=parent.id, units=5, unit_price=210, target=kyosai.PUBLIC_TARGET)
    sell(units=10, unit_price=300, target=kyosai.PUBLIC_TARGET, expiration=NOW + 60)  # later には期限切れ

    _bal(eco, C, 10_000)
    _bal(eco, D, 300)
    _bal(eco, B, 10_000)

    def buy(uid, **kw):
        kw["max_delta"] = kw.pop("units")
        ok, frame = eco.kyosai.kyosai_offer_frame_create(uid, NOW, side=kyosai.SIDE_BUY, **kw)
        assert ok and frame.side == kyosai.SIDE_BUY, frame
        return frame

    buy(C, units=100, unit_price=50, target=kyosai.PUBLIC_TARGET)
    buy(C, units=10, unit_price=40, target=kyosai.PUBLIC_TARGET)
    buy(D, units=10, unit_price=50, target=kyosai.PUBLIC_TARGET)  # 残高 300 ÷ 50 = 6口
    buy(D, units=10, unit_price=60, target=kyosai.user_target(A))  # 特定ユーザー宛て
    buy(B, units=10, unit_price=45, target=kyosai.PUBLIC_TARGET)  # 借金でカタギでなくなる買い手
    with eco.db.tx():
        set_test_debt(eco, B, 100, guild_id=G)

    quotes = eco.kyosai.kyosai_depth_quotes(later)
    got = sorted((q["owner"], q["side"], q["unit_price"], q["units"]) for q in quotes)
    assert got == sorted(
        [
            (A, "sell", 100, 30),
            (A, "sell", 100, 20),
            (A, "sell", 120, 10),
            (A, "sell", 210, 5),
            (C, "buy", 50, 100),
            (C, "buy", 40, 10),
            (D, "buy", 50, 6),
        ]
    )
    depth = kyosai.depth_board(quotes, A)
    assert [(lv.unit_price, lv.units, lv.mine) for lv in depth.asks] == [
        (100, 50, True),
        (120, 10, True),
        (210, 5, True),
    ]
    assert [(lv.unit_price, lv.units, lv.mine) for lv in depth.bids] == [(50, 106, False), (40, 10, False)]


def test_depth_quotes_shrink_with_holdings_and_budget_and_drop_zero(eco):
    """売りは保有口数、買いは残高で実効口数が縮み、0 口になった枠は気配板から消える（ロックしない）。"""
    give(eco, A, 10)
    ok, _ = eco.kyosai.kyosai_offer_frame_create(A, NOW, min_delta=-10, unit_price=100, target=kyosai.PUBLIC_TARGET)
    assert ok
    _bal(eco, C, 500)
    ok, _ = eco.kyosai.kyosai_offer_frame_create(
        C, NOW, max_delta=10, unit_price=50, target=kyosai.PUBLIC_TARGET, side=kyosai.SIDE_BUY
    )
    assert ok
    assert sorted((q["side"], q["units"]) for q in eco.kyosai.kyosai_depth_quotes(NOW)) == [("buy", 10), ("sell", 10)]
    _bal(eco, C, 120)
    with eco.db.tx():
        eco.kyosai._move_units_for(G, A, B, 7, NOW)
    assert sorted((q["side"], q["units"]) for q in eco.kyosai.kyosai_depth_quotes(NOW)) == [("buy", 2), ("sell", 3)]
    _bal(eco, C, 0)
    with eco.db.tx():
        eco.kyosai._move_units_for(G, A, B, 3, NOW)
    assert eco.kyosai.kyosai_depth_quotes(NOW) == []


# ----------------------------- 符号付き相対バンド [L, U]（#234 v15） ----------------------------- #
def _flat(eco, seller, now):
    out = {}
    stack = list(eco.kyosai.kyosai_offer_frames_of(seller, now))
    while stack:
        f = stack.pop()
        out[f.id] = f
        stack.extend(f.children)
    return out


def test_band_frame_create_validation_and_no_unit_price(eco):
    give(eco, A, 10)
    create = eco.kyosai.kyosai_offer_frame_create
    # バンドは [L, U] の両方が必須で、範囲外・L>U は拒否
    ok_b1, why_b1 = create(A, NOW, min_delta=-5, side=kyosai.SIDE_BAND)
    ok_b2, why_b2 = create(A, NOW, max_delta=5, side=kyosai.SIDE_BAND)
    ok_b3, why_b3 = create(A, NOW, min_delta=5, max_delta=-5, side=kyosai.SIDE_BAND)
    ok_b4, why_b4 = create(A, NOW, min_delta=-(TOTAL + 1), max_delta=0, side=kyosai.SIDE_BAND)
    assert not ok_b1 and why_b1.code == "kyosai_frame_band_required"
    assert not ok_b2 and why_b2.code == "kyosai_frame_band_required"
    assert not ok_b3 and why_b3.code == "kyosai_bad_band"
    assert not ok_b4 and why_b4.code == "kyosai_bad_band" and why_b4.params["total"] == TOTAL
    ok, band = create(A, NOW, min_delta=-20, max_delta=20, side=kyosai.SIDE_BAND, target=kyosai.PUBLIC_TARGET)
    assert ok and band.side == kyosai.SIDE_BAND and band.unit_price is None and band.net_delta == 0
    # 0 を含むバンドや売り専用バンドも作れる
    ok_z, band_z = create(A, NOW, min_delta=0, max_delta=0, side="band")
    ok_s, band_s = create(A, NOW, min_delta=-8, max_delta=0, side="band")
    assert ok_z and band_z.min_delta == 0 and band_z.max_delta == 0
    assert ok_s and band_s.min_delta == -8 and band_s.max_delta == 0
    # バンドは半板・気配板のどちらにも露出しない（子枠0件）
    give(eco, B, 5)
    assert eco.kyosai.kyosai_buyable_offers(B, NOW) == []
    assert eco.kyosai.kyosai_sellable_offers(B, NOW) == []
    assert all(q["frame_id"] != band.id for q in eco.kyosai.kyosai_depth_quotes(NOW))
    # バンドの作成・編集では交差の自動約定は走らない
    assert eco.kyosai.kyosai_offer_cross(A, band.id, NOW) == []
    # 売り/買いへの直接の売買はできない
    assert eco.kyosai.kyosai_offer_buy(B, band.id, 1, NOW)[1].code == "kyosai_frame_not_found"
    assert eco.kyosai.kyosai_offer_sell(B, band.id, 1, NOW)[1].code == "kyosai_frame_not_found"


def test_band_tree_buyback_and_net_delta_propagation_through_ancestors(eco):
    """sell [-50,0] の木の中のバンド配下で売り子枠から売れると、バンドと祖先の net_delta が減り、買い子枠はその分だけ買い戻せる。"""
    give(eco, A, 50)
    give(eco, B, 10)
    give(eco, C, 10)
    _bal(eco, A, 100_000)
    _bal(eco, C, 100_000)
    create = eco.kyosai.kyosai_offer_frame_create
    ok, root = create(A, NOW, min_delta=-50, max_delta=0, unit_price=100, target=kyosai.PUBLIC_TARGET)
    ok_b, band = create(A, NOW, parent_id=root.id, min_delta=-20, max_delta=20, side=kyosai.SIDE_BAND)
    ok_s, sc = create(
        A, NOW, parent_id=band.id, min_delta=-10, unit_price=100, side=kyosai.SIDE_SELL, target=kyosai.PUBLIC_TARGET
    )
    ok_buy, bc = create(
        A, NOW, parent_id=band.id, max_delta=8, unit_price=90, side=kyosai.SIDE_BUY, target=kyosai.PUBLIC_TARGET
    )
    assert ok and ok_b and ok_s and ok_buy
    # バンド透過: sc/bc の単価は同じ向きの祖先がいないので入力必須だった（既に指定済み）。band は子枠があっても自身は隠れない
    assert [o["id"] for o in eco.kyosai.kyosai_buyable_offers(B, NOW)] == [sc.id]

    # B が sc から 4 口買う -> sc/band/root すべて net_delta=-4
    ok_buy4, res = eco.kyosai.kyosai_offer_buy(B, sc.id, 4, NOW)
    assert ok_buy4 and res["remaining_effective_units"] == 6
    frames = _flat(eco, A, NOW)
    assert frames[sc.id].net_delta == -4 and frames[band.id].net_delta == -4 and frames[root.id].net_delta == -4

    # 買い子枠 bc は「売られた分」だけ買い戻せる: min(残高//90, bandの買い残 20-(-4)=24, rootの買い残 0-(-4)=4, bc自身 8) = 4
    sellable = {o["id"]: o for o in eco.kyosai.kyosai_sellable_offers(C, NOW)}
    assert sellable[bc.id]["effective_units"] == 4
    ok_sell, sres = eco.kyosai.kyosai_offer_sell(C, bc.id, 3, NOW)
    assert ok_sell and sres["remaining_effective_units"] == 1
    frames = _flat(eco, A, NOW)
    assert frames[bc.id].net_delta == 3 and frames[band.id].net_delta == -1 and frames[root.id].net_delta == -1
    # 売り子枠の実効は連動して縮む: min(保有46, root残 49, band残 19, sc残 6) = 6
    assert {o["id"]: o["effective_units"] for o in eco.kyosai.kyosai_buyable_offers(B, NOW)}[sc.id] == 6


def test_band_frame_edit_keeps_net_delta_and_allows_narrowing(eco):
    """編集は net_delta を維持し、設定上限をすでに約定した分より狭めることも許す（はみ出た側は実効0口へ自動停止）。"""
    give(eco, A, 30)
    eco.wallet.credit(B, 100_000, "テスト")
    create = eco.kyosai.kyosai_offer_frame_create
    _, root = create(A, NOW, min_delta=-30, unit_price=100, target=kyosai.PUBLIC_TARGET)
    assert eco.kyosai.kyosai_offer_buy(B, root.id, 10, NOW)[0]
    assert {f.id: f for f in eco.kyosai.kyosai_offer_frames_of(A, NOW)}[root.id].net_delta == -10
    # 残口数ではなく設定上限を編集する。min_delta を -10 まで縮める編集も許す（net_delta=-10 のまま維持）
    ok_e, edited = eco.kyosai.kyosai_offer_frame_edit(A, root.id, NOW, min_delta=-10)
    assert ok_e and edited.min_delta == -10 and edited.net_delta == -10
    # 狭まったので実効は 0 口（はみ出た側が自動停止）
    assert eco.kyosai.kyosai_buyable_offers(B, NOW) == []
    ok_0, why_0 = eco.kyosai.kyosai_offer_buy(B, root.id, 1, NOW)
    assert not ok_0 and why_0.code == "kyosai_frame_sold_out"
    # 広げ直すと net_delta はそのままで実効が復活する
    ok_e2, edited2 = eco.kyosai.kyosai_offer_frame_edit(A, root.id, NOW, min_delta=-20)
    assert ok_e2 and edited2.net_delta == -10
    assert {o["id"]: o["effective_units"] for o in eco.kyosai.kyosai_buyable_offers(B, NOW)}[root.id] == 10


def test_band_auction_allowed_for_all_bands_and_band_auction_parent_admits_both_sides(eco):
    """#239 Phase B: すべてのバンド（混合 [-S, +B] 含む）自身を競り盤にでき、band 競り親の配下は両サイド自由に配置できる。"""
    give(eco, A, 20)
    create = eco.kyosai.kyosai_offer_frame_create
    # 売り専用バンドの競りは許可
    ok_sb, sb = create(A, NOW, min_delta=-6, max_delta=0, side=kyosai.SIDE_BAND, auction=True)
    assert ok_sb and sb.auction is True
    # 混合バンド（max_delta>0）自身の競りも Phase B で解禁
    ok_mb, mb = create(A, NOW, min_delta=-6, max_delta=5, side=kyosai.SIDE_BAND, auction=True)
    assert ok_mb and mb.auction is True
    # 混合バンド配下の売り競りは解禁（#255: standby モデルで共存できる）
    _, band = create(A, NOW, min_delta=-10, max_delta=10, side=kyosai.SIDE_BAND)
    ok_sa, sa = create(A, NOW, parent_id=band.id, min_delta=-4, unit_price=100, side=kyosai.SIDE_SELL, auction=True)
    assert ok_sa and sa.auction is True
    # band 競り親の配下には売り競り子・逆競り子・バイアウト子をすべて置ける（#239 Phase B）
    ok_sc, sc = create(A, NOW, parent_id=mb.id, min_delta=-4, unit_price=100, side=kyosai.SIDE_SELL, auction=True)
    ok_bc2, bc2 = create(A, NOW, parent_id=mb.id, max_delta=3, unit_price=90, side=kyosai.SIDE_BUY, auction=True)
    ok_bo, bo = create(A, NOW, parent_id=mb.id, min_delta=-2, unit_price=500, side=kyosai.SIDE_SELL, auction=False)
    ok_bbo, bbo = create(A, NOW, parent_id=mb.id, max_delta=2, unit_price=80, side=kyosai.SIDE_BUY, auction=False)
    assert ok_sc and ok_bc2 and ok_bo and ok_bbo
    # 競り親の直下の異サイド混在は引き続き不可: 売り競り親の直下の買い・買い競り親の直下の売りは拒否
    _, auc = create(A, NOW, min_delta=-5, unit_price=100, auction=True)
    ok_bc, why_bc = create(A, NOW, parent_id=auc.id, max_delta=3, unit_price=90, side=kyosai.SIDE_BUY)
    assert not ok_bc and why_bc.code == "kyosai_buy_no_auction"
    _, auc_b = create(A, NOW, max_delta=5, unit_price=100, side=kyosai.SIDE_BUY, auction=True)
    ok_sc2, why_sc2 = create(A, NOW, parent_id=auc_b.id, min_delta=-3, unit_price=90, side=kyosai.SIDE_SELL)
    assert not ok_sc2 and why_sc2.code == "kyosai_sell_no_auction"
    # 売り専用バンド配下の売り競りは許可
    _, sband = create(A, NOW, min_delta=-10, max_delta=0, side=kyosai.SIDE_BAND)
    ok_ok, child_auc = create(
        A, NOW, parent_id=sband.id, min_delta=-4, unit_price=100, side=kyosai.SIDE_SELL, auction=True
    )
    assert ok_ok and child_auc.auction is True


def test_offer_create_without_holdings_is_allowed_and_squeezed_dynamically(eco):
    """作成時の保有口数チェックは廃止され、保有0でも枠を作れる（実効口数で動的に0口になる）。"""
    eco.wallet.credit(A, 10_000, "テスト")
    ok, frame = eco.kyosai.kyosai_offer_frame_create(A, NOW, min_delta=-10, unit_price=100, target=kyosai.PUBLIC_TARGET)
    assert ok and units(eco, A) == 0
    give(eco, B, 5)
    assert eco.kyosai.kyosai_buyable_offers(B, NOW) == []  # 実効0口なので半板に出ない
    ok_0, why_0 = eco.kyosai.kyosai_offer_buy(B, frame.id, 1, NOW)
    assert not ok_0 and why_0.code == "kyosai_frame_sold_out"
    give(eco, A, 7)  # あとから口が増えると実効が復活する（ロックしない）
    assert {o["id"]: o["effective_units"] for o in eco.kyosai.kyosai_buyable_offers(B, NOW)}[frame.id] == 7


def test_depth_quotes_pick_sell_and_buy_children_inside_band_rooted_tree(eco):
    """バンドがルートの木の中にある売り子・買い子も、気配板・半板で漏らさず拾う。"""
    give(eco, A, 40)
    _bal(eco, A, 10_000)
    _bal(eco, C, 1_000)
    create = eco.kyosai.kyosai_offer_frame_create
    _, band = create(A, NOW, min_delta=-30, max_delta=25, side=kyosai.SIDE_BAND, target=kyosai.PUBLIC_TARGET)
    _, sc = create(
        A, NOW, parent_id=band.id, min_delta=-12, unit_price=100, side=kyosai.SIDE_SELL, target=kyosai.PUBLIC_TARGET
    )
    _, bc = create(
        A, NOW, parent_id=band.id, max_delta=6, unit_price=80, side=kyosai.SIDE_BUY, target=kyosai.PUBLIC_TARGET
    )
    quotes = {(q["frame_id"], q["side"], q["unit_price"], q["units"]) for q in eco.kyosai.kyosai_depth_quotes(NOW)}
    assert (sc.id, "sell", 100, 12) in quotes  # 実効 = min(保有40, band残30, sc残12) = 12
    assert (bc.id, "buy", 80, 6) in quotes  # 実効 = min(総口数-保有40, 残高1000//80=12, band残25, bc残6) = 6
    assert all(q["frame_id"] != band.id for q in eco.kyosai.kyosai_depth_quotes(NOW))
    give(eco, B, 5)
    assert [o["id"] for o in eco.kyosai.kyosai_buyable_offers(B, NOW)] == [sc.id]
    assert [o["id"] for o in eco.kyosai.kyosai_sellable_offers(B, NOW)] == [bc.id]


def test_band_auction_cannot_be_bid_directly_and_mixed_band_edit_is_now_allowed(eco):
    """競り売り専用バンドへの直接入札は拒否するが、競り子孫を持つバンドの混合バンド化編集は #255 で解禁。"""
    give(eco, A, 20)
    give(eco, B, 1)
    _bal(eco, B, 10_000)
    create = eco.kyosai.kyosai_offer_frame_create
    edit = eco.kyosai.kyosai_offer_frame_edit
    ok_sb, sb = create(
        A,
        NOW,
        min_delta=-10,
        max_delta=0,
        unit_price=100,
        side=kyosai.SIDE_BAND,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
    )
    assert ok_sb and sb.auction is True
    # バンド枠自体は入札対象として露出せず、直接入札も拒否される
    assert all(o["id"] != sb.id for o in eco.kyosai.kyosai_buyable_offers(B, NOW))
    ok_bid, why_bid = eco.kyosai.kyosai_offer_bid(B, sb.id, 120, 1, NOW)
    assert not ok_bid and why_bid.code == "kyosai_frame_not_found"

    # 競り売り専用バンド配下に競り子枠がある場合でも、親を混合バンドへ編集できる（#255 解禁: standby で吸収）
    _, sband = create(A, NOW, min_delta=-10, max_delta=0, side=kyosai.SIDE_BAND, target=kyosai.PUBLIC_TARGET)
    ok_sc, child_auc = create(
        A, NOW, parent_id=sband.id, min_delta=-4, unit_price=100, side=kyosai.SIDE_SELL, auction=True
    )
    assert ok_sc and child_auc.auction is True
    ok_mix1, edited1 = edit(A, sband.id, NOW, max_delta=5)
    assert ok_mix1 and edited1.max_delta == 5
    # #239 Phase B: バンド自身が auction=True のまま混合バンド化する編集も許可（band 競り盤は混合バンドでよい）
    ok_mix2, edited2 = edit(A, sb.id, NOW, max_delta=5)
    assert ok_mix2 and edited2.max_delta == 5 and edited2.auction is True


# ----------------------------- 絶対バンド band_abs（#238 v16） ----------------------------- #
def test_band_abs_create_edit_delete_and_auction_guard_at_repo(eco):
    """絶対バンド枠を repo で作成・編集・削除でき、競りは一時ガードされる。"""
    give(eco, A, 250)
    _bal(eco, A, 10_000)
    create = eco.kyosai.kyosai_offer_frame_create
    edit = eco.kyosai.kyosai_offer_frame_edit

    # ルート絶対バンド [100..300]: 単価 NULL・net_delta=0・side='band_abs' で保存される
    ok, abs_root = create(A, NOW, min_delta=100, max_delta=300, side=kyosai.SIDE_BAND_ABS, target=kyosai.PUBLIC_TARGET)
    assert ok and abs_root.side == kyosai.SIDE_BAND_ABS and abs_root.unit_price is None and abs_root.net_delta == 0
    row = eco.db.conn.execute(
        "SELECT side, min_delta, max_delta, net_delta, unit_price, auction FROM kyosai_offer_frames WHERE id=?",
        (abs_root.id,),
    ).fetchone()
    assert tuple(row) == ("band_abs", 100, 300, 0, None, 0)

    # 範囲検証: 片方欠け・負数・H_min>H_max・総口数超えは拒否
    for lo, hi in ((None, 300), (100, None), (-1, 300), (300, 100), (0, TOTAL + 1)):
        ok_x, why_x = create(A, NOW, min_delta=lo, max_delta=hi, side=kyosai.SIDE_BAND_ABS)
        assert not ok_x and why_x.code in ("kyosai_frame_abs_band_required", "kyosai_bad_abs_band")
    # 点指定 [300..300] は許可
    ok_p, point = create(A, NOW, min_delta=300, max_delta=300, side=kyosai.SIDE_BAND_ABS)
    assert ok_p and point.min_delta == 300 and point.max_delta == 300

    # #302: 絶対バンド自身の競り・絶対バンド配下の競りも作成・編集できる
    ok_a, abs_auc = create(A, NOW, min_delta=100, max_delta=300, side=kyosai.SIDE_BAND_ABS, auction=True)
    assert ok_a and abs_auc.side == kyosai.SIDE_BAND_ABS and abs_auc.auction is True
    ok_c, sell_child = create(A, NOW, parent_id=abs_root.id, min_delta=-50, unit_price=1_000, side=kyosai.SIDE_SELL)
    assert ok_c and sell_child.side == kyosai.SIDE_SELL
    ok_ac, sell_auc_child = create(
        A, NOW, parent_id=abs_root.id, min_delta=-5, unit_price=100, side=kyosai.SIDE_SELL, auction=True
    )
    assert ok_ac and sell_auc_child.auction is True
    ok_ea, sell_edited = edit(A, sell_child.id, NOW, auction=True)
    assert ok_ea and sell_edited.auction is True
    # 範囲変更の編集も可
    ok_e, edited = edit(A, abs_root.id, NOW, min_delta=120, max_delta=280)
    assert ok_e and edited.min_delta == 120 and edited.max_delta == 280 and edited.net_delta == 0
    ok_e2, why_e2 = edit(A, abs_root.id, NOW, min_delta=-5, max_delta=100)
    assert not ok_e2 and why_e2.code == "kyosai_bad_abs_band"
    # 削除は配下ごと
    ok_d, n = eco.kyosai.kyosai_offer_frame_delete(A, abs_root.id, NOW)
    assert ok_d and n == 3  # abs_root + sell_child + sell_auc_child
    assert {f.id for f in eco.kyosai.kyosai_offer_frames_of(A, NOW)} == {point.id, abs_auc.id}


def test_band_abs_child_auction_reevaluates_holdings_and_keeps_net_delta_zero(eco):
    """#302: 絶対バンド配下の売り競りは締切時点の保有口数 H で H - H_min を再評価し、H_min を割らずに精算する。"""
    give(eco, A, 150)  # H=150
    _bal(eco, A, 10_000)
    _bal(eco, B, 10**9)
    _bal(eco, C, 10**9)
    create = eco.kyosai.kyosai_offer_frame_create

    ok, abs_root = create(A, NOW, min_delta=100, max_delta=200, side=kyosai.SIDE_BAND_ABS, target=kyosai.PUBLIC_TARGET)
    assert ok
    # H=150, H_min=100 なので実効売り上限は 50 口
    ok2, sell_auc = create(
        A,
        NOW,
        parent_id=abs_root.id,
        min_delta=-50,
        unit_price=100,
        side=kyosai.SIDE_SELL,
        auction=True,
        expiration=NOW + 3600,
    )
    assert ok2
    # B が 40 口 @200、C が 30 口 @150 で入札（C は 10 口枠外になるが active 残、さらに B2 で押し出しも可）
    assert eco.kyosai.kyosai_offer_bid(B, sell_auc.id, 200, 40, NOW + 10)[0]
    assert eco.kyosai.kyosai_offer_bid(C, sell_auc.id, 150, 10, NOW + 20)[0]
    # 締切前に外部取引で A の保有口数が 150 → 120 へ減少（H - H_min = 20 口しか売れなくなる）
    with eco.db.tx():
        eco.kyosai._move_units_for(G, A, 99, 30, NOW + 30)
    assert eco.kyosai.units_of_for(G, A) == 120

    settled = eco.kyosai.kyosai_settle_offer_auctions(NOW + 3601)
    assert len(settled) == 1 and settled[0]["status"] == "settled" and settled[0]["sold_units"] == 20
    # A の保有は H_min=100 を絶対に割らない（B が高値優先で 20 口部分約定、C は全額返金）
    assert eco.kyosai.units_of_for(G, A) == 100
    assert eco.kyosai.units_of_for(G, B) == 20
    assert eco.kyosai.units_of_for(G, C) == 0
    # band_abs の net_delta は 0 のまま維持される
    row = eco.db.conn.execute("SELECT net_delta FROM kyosai_offer_frames WHERE id=?", (abs_root.id,)).fetchone()
    assert row["net_delta"] == 0


def test_band_abs_self_auction_nets_both_sides_within_absolute_bounds(eco):
    """#302: band_abs(auction=True) 両建て競り盤はペア相殺＋片側精算を行い、H は [H_min, H_max] に収まり net_delta=0 を保つ。"""
    give(eco, A, 120)  # H=120（[100..150] 内 → 売り余白 20、買い余白 30）
    give(eco, C, 40)
    _bal(eco, A, 10**6)
    _bal(eco, B, 10**6)
    _bal(eco, C, 10**6)
    create = eco.kyosai.kyosai_offer_frame_create

    ok, abs_board = create(
        A,
        NOW,
        min_delta=100,
        max_delta=150,
        side=kyosai.SIDE_BAND_ABS,
        target=kyosai.PUBLIC_TARGET,
        auction=True,
        expiration=NOW + 3600,
    )
    assert ok and abs_board.auction is True
    ok_s, sell_child = create(
        A,
        NOW,
        parent_id=abs_board.id,
        min_delta=-40,
        unit_price=100,
        side=kyosai.SIDE_SELL,
        auction=True,
        expiration=NOW + 3600,
    )
    ok_b, buy_child = create(
        A,
        NOW,
        parent_id=abs_board.id,
        max_delta=40,
        unit_price=90,
        side=kyosai.SIDE_BUY,
        auction=True,
        expiration=NOW + 3600,
    )
    assert ok_s and ok_b
    # B が売り子に 20 口 @120（買い入札）、C が買い子に 30 口 @80（売り入札）
    assert eco.kyosai.kyosai_offer_bid(B, sell_child.id, 120, 20, NOW + 10)[0]
    assert eco.kyosai.kyosai_offer_ask(C, buy_child.id, 80, 30, NOW + 20)[0]

    settled = eco.kyosai.kyosai_settle_offer_auctions(NOW + 3601)
    assert len(settled) == 1 and settled[0]["status"] == "settled" and settled[0]["side"] == kyosai.SIDE_BAND_ABS
    # 20 口ペア相殺（A の H 不変）＋余り 10 口を A が片側買い → A の H は 120 + 10 = 130（[100..150] 内）
    assert eco.kyosai.units_of_for(G, A) == 130
    assert eco.kyosai.units_of_for(G, B) == 20
    assert eco.kyosai.units_of_for(G, C) == 10
    row = eco.db.conn.execute("SELECT net_delta FROM kyosai_offer_frames WHERE id=?", (abs_board.id,)).fetchone()
    assert row["net_delta"] == 0


def test_band_abs_restricts_fills_and_keeps_net_delta_zero(eco):
    """絶対バンド配下の売り枠は保有口数 H で制約され、約定しても band_abs の net_delta は 0 のまま。"""
    give(eco, A, 250)
    _bal(eco, A, 10_000)
    _bal(eco, B, 10**9)
    create = eco.kyosai.kyosai_offer_frame_create
    edit = eco.kyosai.kyosai_offer_frame_edit
    ok, abs_root = create(A, NOW, min_delta=100, max_delta=300, side=kyosai.SIDE_BAND_ABS, target=kyosai.PUBLIC_TARGET)
    ok_s, sell_child = create(
        A, NOW, parent_id=abs_root.id, min_delta=-50, unit_price=100, side=kyosai.SIDE_SELL, target=kyosai.PUBLIC_TARGET
    )
    assert ok and ok_s

    # H=250 のバンド内: 売り実効 = min(250, H-H_min=150, 50) = 50 → 50 口まで買える
    ok, res = eco.kyosai.kyosai_offer_buy(B, sell_child.id, 50, NOW)
    assert ok and res["remaining_effective_units"] == 0
    assert units(eco, A) == 200 and units(eco, B) == 50
    # 約定後も band_abs の net_delta は 0 のまま（子の売り枠だけ -50）
    rows = {r["id"]: r for r in eco.db.conn.execute("SELECT id, net_delta, side FROM kyosai_offer_frames")}
    assert rows[abs_root.id]["net_delta"] == 0 and rows[abs_root.id]["side"] == "band_abs"
    assert rows[sell_child.id]["net_delta"] == -50

    # 外部取引（帝愛競り落札相当の give）で H=400 にバンド外へ出ると、買いは止まり売りだけ開く
    give(eco, A, 200)
    assert units(eco, A) == 400
    buyable = {o["id"]: o for o in eco.kyosai.kyosai_buyable_offers(B, NOW)}
    # 売り実効 = min(400, 400-100=300, net_delta-(-50)=-50+50=0) = 0 … 実効 0 の枠は半板から消える
    assert sell_child.id not in buyable
    # 買い枠を追加: H=400 > H_max=300 なら買い実効 0（買い停止）
    ok_b, buy_child = create(
        A, NOW, parent_id=abs_root.id, max_delta=100, unit_price=90, side=kyosai.SIDE_BUY, target=kyosai.PUBLIC_TARGET
    )
    assert ok_b
    sellable = {o["id"]: o for o in eco.kyosai.kyosai_sellable_offers(B, NOW)}
    assert buy_child.id not in sellable  # H_max - H = -100 → 実効 0 で半板から消える（買い停止）
    # 売り枠を新設しても H-H_min=300 が上限だが保有 400 → min(400, 300, 区間) で売れる
    ok_s2, sell2 = create(
        A,
        NOW,
        parent_id=abs_root.id,
        min_delta=-400,
        unit_price=100,
        side=kyosai.SIDE_SELL,
        target=kyosai.PUBLIC_TARGET,
    )
    assert ok_s2
    buyable2 = {o["id"]: o for o in eco.kyosai.kyosai_buyable_offers(B, NOW)}
    assert buyable2[sell2.id]["effective_units"] == 300  # min(400, H-H_min=300, 400)
    ok, res2 = eco.kyosai.kyosai_offer_buy(B, sell2.id, 100, NOW)
    assert ok and res2["remaining_effective_units"] == 200
    assert units(eco, A) == 300  # バンド上限ちょうどまで戻った
    # band_abs の net_delta はなお 0
    assert (
        eco.db.conn.execute("SELECT net_delta FROM kyosai_offer_frames WHERE id=?", (abs_root.id,)).fetchone()[0] == 0
    )

    # さらに 200 口売ると H=100 = H_min ちょうど（売りはここで止まる）
    ok, res3 = eco.kyosai.kyosai_offer_buy(B, sell2.id, 200, NOW)
    assert ok and units(eco, A) == 100
    buyable3 = {o["id"]: o for o in eco.kyosai.kyosai_buyable_offers(B, NOW)}
    assert sell2.id not in buyable3  # H-H_min = 0 → 売り停止（実効 0 で消える）

    # 別ルート枠（絶対バンド外）でさらに 50 口売って H=50 に下限割れさせると、買いだけが開く
    ok_o, other = create(A, NOW, min_delta=-100, unit_price=100, side=kyosai.SIDE_SELL, target=kyosai.PUBLIC_TARGET)
    assert ok_o
    ok, res4 = eco.kyosai.kyosai_offer_buy(B, other.id, 50, NOW)
    assert ok and units(eco, A) == 50
    buyable3b = {o["id"]: o for o in eco.kyosai.kyosai_buyable_offers(B, NOW)}
    assert sell2.id not in buyable3b  # 絶対バンド配下は H-H_min < 0 → 売り停止
    assert buyable3b[other.id]["effective_units"] == 50  # バンド外の別ルート枠はブロックされずそのまま
    sellable3 = {o["id"]: o for o in eco.kyosai.kyosai_sellable_offers(B, NOW)}
    assert sellable3[buy_child.id]["effective_units"] == 100  # min(TOTAL-50, 残高//90, H_max-H=250, 買い区間100)
    # 点指定 [300..300] へ編集すると H=50 で買いのみ開く（売りは 0）
    ok_e, point = edit(A, abs_root.id, NOW, min_delta=300, max_delta=300)
    assert ok_e
    buyable4 = {o["id"]: o for o in eco.kyosai.kyosai_buyable_offers(B, NOW)}
    assert sell2.id not in buyable4
    sellable4 = {o["id"]: o for o in eco.kyosai.kyosai_sellable_offers(B, NOW)}
    assert sellable4[buy_child.id]["effective_units"] == 100


def test_band_abs_auto_cross_fill_is_limited_by_holdings_band(eco):
    """絶対バンド配下の売り枠と他人の公開買い枠の自動交差約定も、H 由来の実効で制限される。"""
    give(eco, A, 250)
    _bal(eco, A, 10_000)
    _bal(eco, C, 10**9)
    create = eco.kyosai.kyosai_offer_frame_create
    ok, abs_root = create(A, NOW, min_delta=100, max_delta=300, side=kyosai.SIDE_BAND_ABS, target=kyosai.PUBLIC_TARGET)
    ok_s, sell_child = create(
        A,
        NOW,
        parent_id=abs_root.id,
        min_delta=-500,
        unit_price=100,
        side=kyosai.SIDE_SELL,
        target=kyosai.PUBLIC_TARGET,
    )
    assert ok and ok_s
    # C の公開買い枠（単価 100 で交差）を作ると自動約定。売り実効 = min(250, H-H_min=150, 500) = 150 口まで
    ok_c, buy_c = create(C, NOW, max_delta=500, unit_price=100, side=kyosai.SIDE_BUY, target=kyosai.PUBLIC_TARGET)
    assert ok_c
    fills = eco.kyosai.kyosai_offer_cross(C, buy_c.id, NOW)
    assert len(fills) == 1 and fills[0]["units"] == 150 and fills[0]["unit_price"] == 100
    assert units(eco, A) == 100 and units(eco, C) == 150
    # H=100 = H_min ちょうど → 売り実効 0・買い実効 H_max-H=200
    rows = {r["id"]: r for r in eco.db.conn.execute("SELECT id, net_delta FROM kyosai_offer_frames")}
    assert rows[abs_root.id]["net_delta"] == 0 and rows[sell_child.id]["net_delta"] == -150
    buyable = {o["id"]: o for o in eco.kyosai.kyosai_buyable_offers(C, NOW)}
    assert sell_child.id not in buyable  # H=H_min ちょうどで売り実効 0（半板から消える）


# ----------------------------- standby（返金済み補欠）遅延評価（#255） ----------------------------- #
D = 4


def _bid_row(eco, bidder, board_id):
    return eco.db.conn.execute(
        "SELECT id, status, escrow, won_units FROM kyosai_offer_bids WHERE bidder=? AND board_frame_id=?",
        (bidder, board_id),
    ).fetchone()


def test_standby_promotes_at_deadline_when_buy_fill_grows_mixed_band_capacity(eco):
    """混合バンド配下の売り競り子＋買い定価子の並立（#255 解禁）。買い約定で増枠した分だけ standby が締切で繰り上がる。"""
    give(eco, A, 20)
    give(eco, D, 8)
    _bal(eco, A, 100_000)
    for uid in (B, C):
        eco.wallet.credit(uid, 20_000, "テスト")
    b0, c0 = eco.wallet.balance(B), eco.wallet.balance(C)
    create = eco.kyosai.kyosai_offer_frame_create
    _, band = create(A, NOW, min_delta=-10, max_delta=10, side=kyosai.SIDE_BAND, target=kyosai.PUBLIC_TARGET)
    _, sc = create(
        A, NOW, parent_id=band.id, side=kyosai.SIDE_SELL, unit_price=100, auction=True, target=kyosai.PUBLIC_TARGET
    )
    _, bc = create(
        A, NOW, parent_id=band.id, max_delta=8, unit_price=90, side=kyosai.SIDE_BUY, target=kyosai.PUBLIC_TARGET
    )
    assert sc.min_delta is None and sc.auction is True and bc.side == kyosai.SIDE_BUY

    # B が 200×10口（枠上限10を埋める）→ C の 250×10口 が上位から B を押し出し、B は返金済み standby へ
    assert eco.kyosai.kyosai_offer_bid(B, sc.id, 200, 10, NOW)[0]
    ok_c, res_c = eco.kyosai.kyosai_offer_bid(C, sc.id, 250, 10, NOW + 1)
    assert ok_c and res_c["pruned_count"] == 1
    b_row = _bid_row(eco, B, sc.id)
    assert b_row["status"] == "standby" and b_row["escrow"] == 0
    assert eco.wallet.balance(B) == b0  # 全額返金済み
    assert eco.wallet.balance(C) == c0 - 2_500
    assert [n.code for n in eco.notices.take_notices(B)] == ["kyosai_offer_bid_standby"]
    # standby は一覧に出る（盤情報つき）
    listed = eco.kyosai.kyosai_standby_bids_of(B, NOW + 1)
    assert len(listed) == 1 and listed[0]["board_frame_id"] == sc.id and listed[0]["seller"] == A
    assert listed[0]["unit_price"] == 200 and listed[0]["units"] == 10

    # D が買い定価子へ 8口 売る → バンドの net_delta=+8・A の保有も 28口 になり、売り競りの実効枠が 10→18口 へ増枠
    ok_sell, sres = eco.kyosai.kyosai_offer_sell(D, bc.id, 8, NOW + 2)
    assert ok_sell and sres["units"] == 8
    frames = _flat(eco, A, NOW + 2)
    assert frames[band.id].net_delta == 8
    assert units(eco, A) == 28 and units(eco, D) == 0
    buyable = {o["id"]: o for o in eco.kyosai.kyosai_buyable_offers(B, NOW + 2)}
    assert buyable[sc.id]["effective_units"] == 18

    # 締切精算: active の C が 10口@250 で優先配分され、余剰 8口 だけ standby の B が 200×8口 で繰り上げ約定（wallet から引き落とし）
    with eco.db.tx():
        eco.db.conn.execute("UPDATE kyosai_offer_frames SET expiration=? WHERE id=?", (NOW + 3600, sc.id))
    settled = eco.kyosai.kyosai_settle_offer_auctions(NOW + 3601)
    assert len(settled) == 1 and settled[0]["status"] == "settled" and settled[0]["sold_units"] == 18
    winners = {w["buyer"]: (w["units"], w["unit_price"]) for w in settled[0]["winners"]}
    assert winners == {C: (10, 250), B: (8, 200)}
    assert units(eco, A) == 10 and units(eco, C) == 10 and units(eco, B) == 8
    assert eco.wallet.balance(C) == c0 - 2_500
    assert eco.wallet.balance(B) == b0 - 1_600  # standby は預かりゼロなので約定分 8×200=1,600 だけ引き落とし
    b_after = _bid_row(eco, B, sc.id)
    assert b_after["status"] == "partial" and b_after["won_units"] == 8 and b_after["escrow"] == 0
    notes = eco.notices.take_notices(B)
    assert [n.code for n in notes] == ["kyosai_offer_bid_partial"]
    assert notes[0].params["standby"] is True and notes[0].params["total"] == 1_600
    # 売り競り盤 sc は expired で閉じる（バンドと買い子枠 bc は active のまま）
    statuses = {
        int(r["id"]): r["status"]
        for r in eco.db.conn.execute("SELECT id, status FROM kyosai_offer_frames WHERE guild_id=? AND seller=?", (G, A))
    }
    assert statuses == {band.id: "active", sc.id: "expired", bc.id: "active"}


def test_standby_promotes_when_top_bidder_pullback_frees_capacity(eco):
    """単独売り競りでも、上位入札者の破産猶予入り（引き戻し）で枠が空き、standby が締切で繰り上がる（#255）。"""
    give(eco, A, 10)
    for uid in (B, C):
        eco.wallet.credit(uid, 20_000, "テスト")
    b0, c0 = eco.wallet.balance(B), eco.wallet.balance(C)
    _, auc = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, min_delta=-10, unit_price=100, target=kyosai.PUBLIC_TARGET, expiration=NOW + 3600, auction=True
    )
    assert eco.kyosai.kyosai_offer_bid(B, auc.id, 200, 10, NOW)[0]
    ok_c, res_c = eco.kyosai.kyosai_offer_bid(C, auc.id, 250, 10, NOW + 1)
    assert ok_c and res_c["pruned_count"] == 1  # B が standby へ
    assert _bid_row(eco, B, auc.id)["status"] == "standby"
    eco.notices.take_notices(B)  # standby 降格の通知はここで消費

    # 上位の C が破産猶予入り → C の active 入札が引き戻され（cancelled）、盤には standby の B だけが残る
    with eco.db.tx():
        eco.debt.owe_for(G, C, c0 + teiai.GRACE_DEBT + 1_000, "テスト猶予")
    assert _bid_row(eco, C, auc.id)["status"] == "cancelled"
    # 猶予を抜ける（ゲート解除）
    with eco.db.tx():
        set_test_debt(eco, C, 0, guild_id=G)
        set_test_grace(eco, C, None, guild_id=G)
    # standby しかない盤は編集ブロックの対象外（資金拘束・他者ブロックを起こさない）
    ok_e, edited = eco.kyosai.kyosai_offer_frame_edit(A, auc.id, NOW + 2, unit_price=111)
    assert ok_e and edited.unit_price == 111

    settled = eco.kyosai.kyosai_settle_offer_auctions(NOW + 3601)
    assert len(settled) == 1 and settled[0]["status"] == "settled" and settled[0]["sold_units"] == 10
    assert settled[0]["winners"] == [
        {"buyer": B, "units": 10, "unit_price": 200, "total": 2_000, "fee": p2p.fee_of(2_000)}
    ]
    assert units(eco, B) == 10 and units(eco, A) == 0
    assert eco.wallet.balance(B) == b0 - 2_000  # 繰り上げ約定分を wallet から引き落とし
    b_after = _bid_row(eco, B, auc.id)
    assert b_after["status"] == "won" and b_after["won_units"] == 10 and b_after["escrow"] == 0
    notes = eco.notices.take_notices(B)
    assert [n.code for n in notes] == ["kyosai_offer_bid_won"] and notes[0].params["standby"] is True


def test_standby_manual_cancel_listing_and_pullback_cancels_standby(eco):
    """standby 入札は本人がいつでも手動キャンセルでき、他人や active 入札は取消できない。破産猶予入りでは standby も自動キャンセル。"""
    give(eco, A, 10)
    for uid in (B, C, D):
        eco.wallet.credit(uid, 20_000, "テスト")
    _, auc = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, min_delta=-10, unit_price=100, target=kyosai.PUBLIC_TARGET, expiration=NOW + 3600, auction=True
    )
    assert eco.kyosai.kyosai_offer_bid(B, auc.id, 200, 10, NOW)[0]
    ok_c, res_c = eco.kyosai.kyosai_offer_bid(C, auc.id, 250, 10, NOW + 1)
    assert ok_c and res_c["pruned_count"] == 1
    b_id = _bid_row(eco, B, auc.id)["id"]
    c_id = _bid_row(eco, C, auc.id)["id"]
    assert _bid_row(eco, B, auc.id)["status"] == "standby"

    # 一覧: B の待機入札だけ
    listed = eco.kyosai.kyosai_standby_bids_of(B, NOW + 1)
    assert [b["id"] for b in listed] == [b_id]
    assert eco.kyosai.kyosai_standby_bids_of(C, NOW + 1) == []

    # 他人の入札・active 入札は取消できない
    ok_x, why_x = eco.kyosai.cancel_standby_bid(C, b_id, NOW + 2)
    assert not ok_x and why_x.code == "kyosai_bid_not_found"
    ok_a, why_a = eco.kyosai.cancel_standby_bid(C, c_id, NOW + 2)
    assert not ok_a and why_a.code == "kyosai_bid_not_standby"
    # 本人はいつでも取消できる（返金済みなので残高は変わらない）
    b0 = eco.wallet.balance(B)
    ok_ok, board_id = eco.kyosai.cancel_standby_bid(B, b_id, NOW + 2)
    assert ok_ok and board_id == auc.id
    assert _bid_row(eco, B, auc.id)["status"] == "cancelled"
    assert eco.wallet.balance(B) == b0
    assert eco.kyosai.kyosai_standby_bids_of(B, NOW + 2) == []

    # D の新規入札で C が standby へ降格 → C が破産猶予入りすると standby も自動キャンセルされる
    ok_d, res_d = eco.kyosai.kyosai_offer_bid(D, auc.id, 260, 10, NOW + 3)
    assert ok_d and res_d["pruned_count"] == 1
    assert _bid_row(eco, C, auc.id)["status"] == "standby"
    c0 = eco.wallet.balance(C)
    with eco.db.tx():
        eco.debt.owe_for(G, C, c0 + teiai.GRACE_DEBT + 1_000, "テスト猶予")
    assert _bid_row(eco, C, auc.id)["status"] == "cancelled"
    assert eco.kyosai.kyosai_standby_bids_of(C, NOW + 4) == []


def test_simultaneous_deadline_settles_in_expiration_then_frame_id_order(eco):
    """同一 tick の複数競り盤は (expiration ASC, frame_id ASC) で 1 盤ずつ決定論的に精算され、前の盤の net_delta 更新が次へ反映される。"""
    give(eco, A, 6)
    for uid in (B, C):
        eco.wallet.credit(uid, 20_000, "テスト")
    create = eco.kyosai.kyosai_offer_frame_create
    # あえて「後で締切の盤」を先に作る（frame_id は小さい）: 締切が早い盤が先に精算されることを見る
    _, a_late = create(
        A, NOW, min_delta=-6, unit_price=100, target=kyosai.PUBLIC_TARGET, expiration=NOW + 7200, auction=True
    )
    _, a_early = create(
        A, NOW, min_delta=-6, unit_price=100, target=kyosai.PUBLIC_TARGET, expiration=NOW + 3600, auction=True
    )
    assert a_late.id < a_early.id
    assert eco.kyosai.kyosai_offer_bid(B, a_early.id, 200, 4, NOW)[0]
    assert eco.kyosai.kyosai_offer_bid(C, a_late.id, 180, 6, NOW)[0]

    res = eco.kyosai.kyosai_settle_offer_auctions(NOW + 7201)
    # (expiration ASC, frame_id ASC) なので a_early が先: B が 4口約定して売り手残は 2口 → a_late の C は 2口だけ部分約定
    assert [(r["frame_id"], r["sold_units"]) for r in res] == [(a_early.id, 4), (a_late.id, 2)]
    assert units(eco, A) == 0 and units(eco, B) == 4 and units(eco, C) == 2
    c_row = _bid_row(eco, C, a_late.id)
    assert c_row["status"] == "partial" and c_row["won_units"] == 2


# ----------------------------- 逆競り（buy 枠の競り）と譲渡ロック（#239 Phase A） ----------------------------- #
D = 4
E = 5


def _ask_row(eco, bidder, board_id):
    return eco.db.conn.execute(
        "SELECT id, status, escrow, locked_units, won_units, unit_price, units FROM kyosai_offer_bids "
        "WHERE bidder=? AND board_frame_id=? AND side='sell'",
        (bidder, board_id),
    ).fetchone()


def test_reverse_auction_ask_locks_units_and_blocks_double_sell(eco):
    """売り入札は譲渡ロックされ、保有はそのまま・譲渡可能口数だけが他の売却に使える（二重売り防止）。"""
    _bal(eco, A, 100_000)
    give(eco, B, 10)
    create = eco.kyosai.kyosai_offer_frame_create
    _, auc = create(
        A,
        NOW,
        max_delta=10,
        unit_price=100,
        side=kyosai.SIDE_BUY,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    _, fixed = create(A, NOW, max_delta=10, unit_price=50, side=kyosai.SIDE_BUY, target=kyosai.PUBLIC_TARGET)
    # B 自身の売りオファー（定価・競り）: 実効口数は B の譲渡可能口数で絞られる
    _, b_fixed = create(B, NOW, min_delta=-10, unit_price=100, target=kyosai.PUBLIC_TARGET)
    _, b_auc = create(
        B, NOW, min_delta=-10, unit_price=100, auction=True, target=kyosai.PUBLIC_TARGET, expiration=NOW + 3600
    )

    assert eco.kyosai.locked_units_of_for(G, B) == 0 and eco.kyosai.transferable_units_of_for(G, B) == 10
    ok, res = eco.kyosai.kyosai_offer_ask(B, auc.id, 80, 6, NOW)
    assert (
        ok and res["side"] == "sell" and res["escrow"] == 0 and res["locked_units"] == 6 and res["board_id"] == auc.id
    )
    row = _ask_row(eco, B, auc.id)
    assert row["status"] == "active" and row["locked_units"] == 6 and row["escrow"] == 0
    # 所有権は動かない（配当・投票権は本人のまま）
    assert units(eco, B) == 10
    assert eco.kyosai.locked_units_of_for(G, B) == 6 and eco.kyosai.transferable_units_of_for(G, B) == 4

    # 新規売り入札は譲渡可能口数まで
    ok_x, why_x = eco.kyosai.kyosai_offer_ask(B, auc.id, 70, 5, NOW + 1)
    assert not ok_x and why_x.code == "kyosai_frame_ask_limit" and why_x.params["max_units"] == 4
    # 別の買い定価枠への売却も譲渡可能口数まで（同じ口の二重売り防止）
    ok_y, why_y = eco.kyosai.kyosai_offer_sell(B, fixed.id, 5, NOW + 1)
    assert not ok_y and why_y.code == "kyosai_frame_sell_limit" and why_y.params["max_units"] == 4
    # 自分の売りオファーの実効口数（気配板の売り側・買い手側半板）も譲渡可能口数まで
    quotes = {q["frame_id"]: q["units"] for q in eco.kyosai.kyosai_depth_quotes(NOW + 1)}
    assert quotes[b_fixed.id] == 4
    buyable_c = {o["id"]: o for o in eco.kyosai.kyosai_buyable_offers(C, NOW + 1)}
    assert buyable_c[b_auc.id]["effective_units"] == 4
    # 売り競りへの買い入札も実効 4口 まで
    ok_b, why_b = eco.kyosai.kyosai_offer_bid(C, b_auc.id, 200, 5, NOW + 1)
    assert not ok_b and why_b.code == "kyosai_frame_bid_limit" and why_b.params["max_units"] == 4

    ok_s, sres = eco.kyosai.kyosai_offer_sell(B, fixed.id, 4, NOW + 2)
    assert ok_s and sres["units"] == 4
    assert eco.kyosai.transferable_units_of_for(G, B) == 0
    ok_z, why_z = eco.kyosai.kyosai_offer_ask(B, auc.id, 70, 1, NOW + 3)
    assert not ok_z and why_z.code == "kyosai_no_units"
    ok_b2, why_b2 = eco.kyosai.kyosai_offer_bid(C, b_auc.id, 200, 1, NOW + 3)
    assert not ok_b2 and why_b2.code == "kyosai_frame_sold_out"


def test_reverse_auction_ask_price_guards_and_sellable_board_listing(eco):
    """希望売却単価のガード（上限超過・押し出し・0単価で満杯）と、売る板に逆競り枠が単価順で載ること（#239）。"""
    _bal(eco, A, 100_000)
    _bal(eco, C, 100_000)
    give(eco, B, 10)
    give(eco, D, 10)
    give(eco, E, 10)
    create = eco.kyosai.kyosai_offer_frame_create
    _, fixed = create(A, NOW, max_delta=5, unit_price=100, side=kyosai.SIDE_BUY, target=kyosai.PUBLIC_TARGET)
    _, auc_hi = create(
        A,
        NOW,
        max_delta=8,
        unit_price=200,
        side=kyosai.SIDE_BUY,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    _, auc_mid = create(
        C,
        NOW,
        max_delta=8,
        unit_price=150,
        side=kyosai.SIDE_BUY,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    # 売る板は買い提示上限単価の高い順（同単価は id 昇順）: 逆競り枠も混ざって並ぶ
    sellable = eco.kyosai.kyosai_sellable_offers(B, NOW)
    assert [o["id"] for o in sellable] == [auc_hi.id, auc_mid.id, fixed.id]
    assert sellable[0]["auction"] is True and sellable[0]["max_ask_unit_price"] == 200 and sellable[0]["bid_count"] == 0
    assert sellable[2]["auction"] is False

    # 希望売却単価は買い提示上限単価以下・定価枠には入札できない
    ok_h, why_h = eco.kyosai.kyosai_offer_ask(B, auc_hi.id, 201, 1, NOW)
    assert not ok_h and why_h.code == "kyosai_offer_ask_high" and why_h.params["need"] == 200
    ok_n, why_n = eco.kyosai.kyosai_offer_ask(B, fixed.id, 50, 1, NOW)
    assert not ok_n and why_n.code == "kyosai_frame_not_auction"
    # B が 50×3口 → 枠に空きがあるので max_ask は上限 200 のまま
    assert eco.kyosai.kyosai_offer_ask(B, auc_hi.id, 50, 3, NOW + 1)[0]
    s1 = next(o for o in eco.kyosai.kyosai_sellable_offers(B, NOW + 1) if o["id"] == auc_hi.id)
    assert s1["bid_count"] == 1 and s1["max_ask_unit_price"] == 200 and s1["top_bids"][0]["unit_price"] == 50
    # D が 60×8口: 安い順で 50×3 → 60×5 と部分消化され bottleneck 60 → max_ask は 59 に下がる（誰も押し出されない）
    ok_d, res_d = eco.kyosai.kyosai_offer_ask(D, auc_hi.id, 60, 8, NOW + 2)
    assert ok_d and res_d["pruned_count"] == 0
    s2 = next(o for o in eco.kyosai.kyosai_sellable_offers(B, NOW + 2) if o["id"] == auc_hi.id)
    assert s2["bid_count"] == 2 and s2["max_ask_unit_price"] == 59 and s2["top_bids"][0]["unit_price"] == 50
    # 59 より高い希望売却単価は拒否
    ok_o, why_o = eco.kyosai.kyosai_offer_ask(E, auc_hi.id, 100, 1, NOW + 3)
    assert not ok_o and why_o.code == "kyosai_offer_ask_outbid" and why_o.params["need"] == 59
    # 0単価で枠が埋まると（ボトルネック単価 0）満杯 → 入札不可
    assert eco.kyosai.kyosai_offer_ask(E, auc_mid.id, 0, 8, NOW + 4)[0]
    ok_f, why_f = eco.kyosai.kyosai_offer_ask(D, auc_mid.id, 0, 1, NOW + 5)
    assert not ok_f and why_f.code == "kyosai_offer_ask_full"


def test_reverse_auction_pushout_to_standby_and_settlement(eco):
    """安い売り入札が枠を埋めると高単価側は即座に standby へ（ロック解除）。締切で安い順に約定し、買い手が代金を払い売り手へ手数料控除後が入る。"""
    _bal(eco, A, 10_000)
    give(eco, B, 10)
    give(eco, C, 10)
    give(eco, D, 10)
    a0 = eco.wallet.balance(A)
    b0, c0, d0 = eco.wallet.balance(B), eco.wallet.balance(C), eco.wallet.balance(D)
    _, auc = eco.kyosai.kyosai_offer_frame_create(
        A,
        NOW,
        max_delta=10,
        unit_price=100,
        side=kyosai.SIDE_BUY,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    assert eco.kyosai.kyosai_offer_ask(B, auc.id, 90, 6, NOW)[0]
    # C の 80×10 が安い順で枠10を埋め、高単価の B 90×6 は 0口 になり即 standby へ（ロック解除）
    ok_c, res_c = eco.kyosai.kyosai_offer_ask(C, auc.id, 80, 10, NOW + 1)
    assert ok_c and res_c["pruned_count"] == 1
    b_row = _ask_row(eco, B, auc.id)
    assert b_row["status"] == "standby" and b_row["locked_units"] == 0
    assert eco.kyosai.locked_units_of_for(G, B) == 0 and eco.kyosai.transferable_units_of_for(G, B) == 10
    assert [n.code for n in eco.notices.take_notices(B)] == ["kyosai_offer_ask_standby"]
    # standby の売り入札も一覧に出て、本人は手動取消できる（ロックはすでに解除済み）
    listed = eco.kyosai.kyosai_standby_bids_of(B, NOW + 2)
    assert len(listed) == 1 and listed[0]["side"] == "sell" and listed[0]["board_frame_id"] == auc.id
    ok_x, board_id = eco.kyosai.cancel_standby_bid(B, b_row["id"], NOW + 2)
    assert ok_x and board_id == auc.id and _ask_row(eco, B, auc.id)["status"] == "cancelled"
    # D の 70×5 は入る（ボトルネックは 80 → max_req 79。誰も押し出されない）
    ok_d, res_d = eco.kyosai.kyosai_offer_ask(D, auc.id, 70, 5, NOW + 3)
    assert ok_d and res_d["pruned_count"] == 0

    # 締切精算: 安い順に D 70×5 → C 80×10 は残5口で部分約定。B は取消済みで対象外
    settled = eco.kyosai.kyosai_settle_offer_auctions(NOW + 3601)
    assert len(settled) == 1 and settled[0]["frame_id"] == auc.id and settled[0]["side"] == "buy"
    assert settled[0]["status"] == "settled" and settled[0]["sold_units"] == 10
    winners = {w["buyer"]: (w["units"], w["unit_price"]) for w in settled[0]["winners"]}
    assert winners == {D: (5, 70), C: (5, 80)}
    fee_d, fee_c = p2p.fee_of(350), p2p.fee_of(400)
    assert eco.wallet.balance(A) == a0 - 350 - 400  # 買い手が代金を全額負担
    assert eco.wallet.balance(D) == d0 + 350 - fee_d  # 売り手は手数料 5% 控除後を受け取り
    assert eco.wallet.balance(C) == c0 + 400 - fee_c
    assert eco.wallet.balance(B) == b0  # standby を取消したので残高不変
    assert units(eco, A) == 10 and units(eco, B) == 10 and units(eco, C) == 5 and units(eco, D) == 5
    # 買いなので net_delta は +won（盤は expired で閉じているので DB から直接見る）
    nd = eco.db.conn.execute("SELECT net_delta FROM kyosai_offer_frames WHERE id=?", (auc.id,)).fetchone()[0]
    assert nd == 10
    assert _ask_row(eco, D, auc.id)["status"] == "won" and _ask_row(eco, D, auc.id)["locked_units"] == 0
    c_after = _ask_row(eco, C, auc.id)
    assert c_after["status"] == "partial" and c_after["won_units"] == 5 and c_after["locked_units"] == 0
    assert eco.kyosai.locked_units_of_for(G, C) == 0
    statuses = {
        int(r["id"]): r["status"]
        for r in eco.db.conn.execute("SELECT id, status FROM kyosai_offer_frames WHERE guild_id=? AND seller=?", (G, A))
    }
    assert statuses == {auc.id: "expired"}
    assert "kyosai_offer_auction_bought" in _notice_codes(eco, A)
    assert [n.code for n in eco.notices.take_notices(D)] == ["kyosai_offer_ask_won"]
    assert [n.code for n in eco.notices.take_notices(C)] == ["kyosai_offer_ask_partial"]


def test_reverse_auction_standby_promotes_when_top_asker_pulled_back(eco):
    """上位の売り入札者が破産猶予で引き戻されると枠が空き、締切で standby の売り入札が繰り上がって約定する（#239）。"""
    _bal(eco, A, 10_000)
    give(eco, B, 10)
    give(eco, C, 10)
    a0 = eco.wallet.balance(A)
    b0, c0 = eco.wallet.balance(B), eco.wallet.balance(C)
    _, auc = eco.kyosai.kyosai_offer_frame_create(
        A,
        NOW,
        max_delta=10,
        unit_price=100,
        side=kyosai.SIDE_BUY,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    assert eco.kyosai.kyosai_offer_ask(B, auc.id, 90, 10, NOW)[0]  # 枠10を埋める
    ok_c, res_c = eco.kyosai.kyosai_offer_ask(C, auc.id, 80, 10, NOW + 1)
    assert ok_c and res_c["pruned_count"] == 1  # 安い C が active、高い B は standby へ
    assert _ask_row(eco, B, auc.id)["status"] == "standby"
    eco.notices.take_notices(B)

    # 上位の C が破産猶予入り → C の active 売り入札が取消＋ロック解除（保有は本人のまま）
    with eco.db.tx():
        eco.debt.owe_for(G, C, c0 + teiai.GRACE_DEBT + 1_000, "テスト猶予")
    assert _ask_row(eco, C, auc.id)["status"] == "cancelled" and _ask_row(eco, C, auc.id)["locked_units"] == 0
    assert eco.kyosai.locked_units_of_for(G, C) == 0 and units(eco, C) == 10
    with eco.db.tx():
        set_test_debt(eco, C, 0, guild_id=G)
        set_test_grace(eco, C, None, guild_id=G)

    # 締切: standby の B が繰り上がり 90×10 で全口約定
    settled = eco.kyosai.kyosai_settle_offer_auctions(NOW + 3601)
    assert len(settled) == 1 and settled[0]["status"] == "settled" and settled[0]["sold_units"] == 10
    assert settled[0]["winners"] == [{"buyer": B, "units": 10, "unit_price": 90, "total": 900, "fee": p2p.fee_of(900)}]
    assert units(eco, A) == 10 and units(eco, B) == 0 and units(eco, C) == 10
    assert eco.wallet.balance(A) == a0 - 900
    assert eco.wallet.balance(B) == b0 + 900 - p2p.fee_of(900)
    b_after = _ask_row(eco, B, auc.id)
    assert b_after["status"] == "won" and b_after["won_units"] == 10
    notes = eco.notices.take_notices(B)
    assert [n.code for n in notes] == ["kyosai_offer_ask_won"] and notes[0].params["standby"] is True


def test_reverse_auction_edit_delete_blocked_and_bankruptcy_pullback_recovers_all_units(eco):
    """有効な売り入札（active/standby）がある逆競り盤は編集・削除不可。売り手の破産では売り入札が取消・ロック解除され全保有が回収され、枠作成者の破産では盤ごと取消される（資産逃避防止）。"""
    _bal(eco, A, 100_000)
    give(eco, B, 10)
    give(eco, C, 10)
    _, auc = eco.kyosai.kyosai_offer_frame_create(
        A,
        NOW,
        max_delta=10,
        unit_price=100,
        side=kyosai.SIDE_BUY,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    assert eco.kyosai.kyosai_offer_ask(B, auc.id, 90, 6, NOW)[0]
    ok_c, res_c = eco.kyosai.kyosai_offer_ask(C, auc.id, 80, 10, NOW + 1)
    assert ok_c and res_c["pruned_count"] == 1  # B は standby へ
    assert _ask_row(eco, B, auc.id)["status"] == "standby"

    ok_e, why_e = eco.kyosai.kyosai_offer_frame_edit(A, auc.id, NOW + 2, unit_price=120)
    assert not ok_e and why_e.code == "kyosai_frame_has_bids"
    ok_d, why_d = eco.kyosai.kyosai_offer_frame_delete(A, auc.id, NOW + 2)
    assert not ok_d and why_d.code == "kyosai_frame_has_bids"

    # 売り手 B の自己破産: standby 売り入札も取消＋ロック解除され、保有 10口 がすべて帝愛へ回収される
    with eco.db.tx():
        set_test_debt(eco, B, 50_000, guild_id=G)
    ok_b, _ = eco.debt.bankrupt(B)
    assert ok_b
    assert units(eco, B) == 0
    assert eco.kyosai.locked_units_of_for(G, B) == 0 and eco.kyosai.transferable_units_of_for(G, B) == 0
    b_row = _ask_row(eco, B, auc.id)
    assert b_row["status"] == "cancelled" and b_row["locked_units"] == 0
    # 盤は閉じず、残った active の C はそのまま精算される
    assert _ask_row(eco, C, auc.id)["status"] == "active"
    settled = eco.kyosai.kyosai_settle_offer_auctions(NOW + 3601)
    assert len(settled) == 1 and settled[0]["sold_units"] == 10  # C の 80×10 が全口約定
    assert units(eco, C) == 0 and units(eco, A) == 10

    # 枠作成者 A が破産 → 盤ごと取消され C の売り入札もロック解除される
    _, auc2 = eco.kyosai.kyosai_offer_frame_create(
        A,
        NOW,
        max_delta=4,
        unit_price=100,
        side=kyosai.SIDE_BUY,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 7200,
    )
    give(eco, C, 4)
    assert eco.kyosai.kyosai_offer_ask(C, auc2.id, 70, 4, NOW + 5)[0]
    with eco.db.tx():
        set_test_debt(eco, A, 500_000, guild_id=G)
    eco.debt.bankrupt(A)
    assert eco.kyosai.kyosai_offer_frames_of(A, NOW + 6) == []
    c_row2 = _ask_row(eco, C, auc2.id)
    assert c_row2["status"] == "cancelled" and c_row2["locked_units"] == 0
    assert eco.kyosai.locked_units_of_for(G, C) == 0


def test_reverse_buyout_child_sell_and_pair_limit_at_ask(eco):
    """逆バイアウト子枠（buy 競り親の直下の買い定価子）へ売れて親の net_delta が + される。ペア日次上限は売り入札の成立見込み額で評価。"""
    _bal(eco, A, 1_000_000)
    give(eco, B, 10)
    give(eco, D, 10)
    create = eco.kyosai.kyosai_offer_frame_create
    _, auc = create(
        A,
        NOW,
        max_delta=10,
        unit_price=100,
        side=kyosai.SIDE_BUY,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    _, child = create(
        A,
        NOW,
        parent_id=auc.id,
        max_delta=4,
        unit_price=90,
        side=kyosai.SIDE_BUY,
        auction=False,
        target=kyosai.PUBLIC_TARGET,
    )
    assert child.auction is False
    # 売る板にはバイアウト子枠が buyout_of_id つきで載り、逆競り親も board_id 付きで載る
    sellable = {o["id"]: o for o in eco.kyosai.kyosai_sellable_offers(B, NOW)}
    assert sellable[child.id]["buyout_of_id"] == auc.id and sellable[child.id]["auction"] is False
    assert sellable[auc.id]["auction"] is True and sellable[auc.id]["board_id"] == auc.id
    ok_s, sres = eco.kyosai.kyosai_offer_sell(B, child.id, 4, NOW)
    assert ok_s and sres["units"] == 4
    assert units(eco, A) == 4 and units(eco, B) == 6
    assert _flat(eco, A, NOW)[auc.id].net_delta == 4  # 親（買い）の net_delta に +4

    # ペア日次上限: 成立見込み額 units×ask が既存取引（ペア A-D は無取引）と合算で買い手 A の運転資本ベース上限へ
    pair_limit_a = p2p.pair_daily_limit_for(eco.assets.working_capital_for(G, A, NOW + 1))
    _, big = create(
        A,
        NOW + 1,
        max_delta=5,
        unit_price=pair_limit_a,
        side=kyosai.SIDE_BUY,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    ok1, _ = eco.kyosai.kyosai_offer_ask(D, big.id, pair_limit_a, 1, NOW + 2)
    assert ok1  # used=0 + 1×LIMIT = LIMIT は超過ではない
    ok2, why2 = eco.kyosai.kyosai_offer_ask(D, big.id, 1, 1, NOW + 3)
    assert not ok2 and why2.code == "p2p_pair_limit_counterpart"


def test_simultaneous_deadline_settles_sell_and_reverse_boards_in_order(eco):
    """同一 tick の売り競り盤と逆競り盤は (expiration ASC, frame_id ASC) で決定論的に順に精算される（#239）。"""
    give(eco, A, 6)
    give(eco, C, 4)
    _bal(eco, A, 10_000)
    eco.wallet.credit(B, 20_000, "テスト")
    create = eco.kyosai.kyosai_offer_frame_create
    # 後で締切の逆競り盤を先に作る（frame_id は小さい）: 締切が早い売り競り盤が先に精算されることを見る
    _, rev_late = create(
        A,
        NOW,
        max_delta=4,
        unit_price=100,
        side=kyosai.SIDE_BUY,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 7200,
    )
    _, sell_early = create(
        A, NOW, min_delta=-6, unit_price=100, target=kyosai.PUBLIC_TARGET, expiration=NOW + 3600, auction=True
    )
    assert rev_late.id < sell_early.id
    assert eco.kyosai.kyosai_offer_bid(B, sell_early.id, 200, 4, NOW)[0]
    assert eco.kyosai.kyosai_offer_ask(C, rev_late.id, 80, 4, NOW)[0]

    res = eco.kyosai.kyosai_settle_offer_auctions(NOW + 7201)
    assert [(r["frame_id"], r["side"], r["sold_units"]) for r in res] == [
        (sell_early.id, "sell", 4),
        (rev_late.id, "buy", 4),
    ]
    assert units(eco, B) == 4 and units(eco, C) == 0 and units(eco, A) == 6  # 売り競りで 4口減り逆競りで 4口増


def test_offer_ask_validation_failure_does_not_double_count_or_demote_others(eco):
    """譲渡可能口数不足で拒否された売り入札は、既存 active 入札の降格や押し出し分の二重加算を起こさない（#239）。"""
    give(eco, B, 5)
    give(eco, C, 5)
    _bal(eco, A, 50_000)
    _, rev = eco.kyosai.kyosai_offer_frame_create(
        A, NOW, max_delta=6, unit_price=100, side=kyosai.SIDE_BUY, target=kyosai.PUBLIC_TARGET, auction=True
    )
    assert eco.kyosai.kyosai_offer_ask(B, rev.id, 90, 4, NOW)[0]
    assert eco.kyosai.kyosai_offer_ask(C, rev.id, 95, 2, NOW + 1)[0]
    # B は保有5のうち4をロック中。6口で全押し出し上書き入札しても、押し出し4口を二重加算（5+4=9）せず max_units=5 で拒否し、既存 active を守る
    ok_fail, why = eco.kyosai.kyosai_offer_ask(B, rev.id, 80, 6, NOW + 2)
    assert not ok_fail and why.code == "kyosai_frame_ask_limit" and why.params["max_units"] == 5
    rows = eco.db.conn.execute(
        "SELECT bidder, status, locked_units FROM kyosai_offer_bids WHERE board_frame_id=? ORDER BY id",
        (rev.id,),
    ).fetchall()
    assert [(r["bidder"], r["status"], r["locked_units"]) for r in rows] == [(B, "active", 4), (C, "active", 2)]


# ----------------------------- 両建て band 競り盤と同時ネッティング精算（#239 Phase B） ----------------------------- #
def _frame_row(eco, frame_id):
    return eco.db.conn.execute("SELECT status, net_delta FROM kyosai_offer_frames WHERE id=?", (frame_id,)).fetchone()


def test_band_auction_board_both_sides_pushout_and_netting_settlement(eco):
    """band 競り盤に買い入札（高単価優先・現金エスクロー）と売り入札（安単価優先・譲渡ロック）が同時に入り、
    押し出し後に締切でペア相殺ネッティング精算される。保有 0 ・残高 0 のオーナーでもネットキャッシュが
    非負ならブローカー仲介が成立し、ペア分は net_delta と保有がともに不変になる。"""
    D = 4
    for uid in (B, C, D):
        eco.wallet.credit(uid, 20_000, "テスト")
    give(eco, C, 10)
    _bal(eco, A, 0)  # オーナーは保有 0 口・残高 0 のブローカー
    a0, b0, c0, d0 = (eco.wallet.balance(u) for u in (A, B, C, D))
    create = eco.kyosai.kyosai_offer_frame_create
    _, root = create(A, NOW, min_delta=-20, max_delta=20, side=kyosai.SIDE_BAND, target=kyosai.PUBLIC_TARGET)
    _, band = create(
        A,
        NOW,
        parent_id=root.id,
        min_delta=-10,
        max_delta=10,
        side=kyosai.SIDE_BAND,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    _, sc = create(
        A,
        NOW,
        parent_id=band.id,
        min_delta=-8,
        unit_price=100,
        side=kyosai.SIDE_SELL,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    _, bc = create(
        A,
        NOW,
        parent_id=band.id,
        max_delta=6,
        unit_price=100,
        side=kyosai.SIDE_BUY,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    # band 自身は入札対象に露出せず、両サイドの競り子が board=band で買う板・売る板に出る
    buyable = {o["id"]: o for o in eco.kyosai.kyosai_buyable_offers(B, NOW)}
    assert set(buyable) == {sc.id} and buyable[sc.id]["board_id"] == band.id
    sellable = {o["id"]: o for o in eco.kyosai.kyosai_sellable_offers(C, NOW)}
    assert set(sellable) == {bc.id} and sellable[bc.id]["board_id"] == band.id

    ok_b, res_b = eco.kyosai.kyosai_offer_bid(B, sc.id, 200, 5, NOW)
    assert ok_b and res_b["board_id"] == band.id and res_b["escrow"] == 1_000
    ok_c, res_c = eco.kyosai.kyosai_offer_ask(C, bc.id, 100, 5, NOW + 1)
    assert ok_c and res_c["board_id"] == band.id and res_c["locked_units"] == 5
    assert eco.kyosai.locked_units_of_for(G, C) == 5 and units(eco, C) == 10
    # D の 300×8 で売り側上限 8（min(root20, band10, sc8)）を B+D=13 口が超過し、低い B は即座に standby へ全額返金
    ok_d, res_d = eco.kyosai.kyosai_offer_bid(D, sc.id, 300, 8, NOW + 2)
    assert ok_d and res_d["pruned_count"] == 1
    assert eco.wallet.balance(B) == b0 and _bid_row(eco, B, band.id)["status"] == "standby"
    assert eco.wallet.balance(D) == d0 - 2_400 and _bid_row(eco, D, band.id)["status"] == "active"
    assert [n.code for n in eco.notices.take_notices(B)] == ["kyosai_offer_bid_standby"]  # 押し出し通知を消費

    # 締切の同時ネッティング精算: active の D(300×8) と C(100×5) が 5 口ずつペア相殺で約定
    settled = eco.kyosai.kyosai_settle_offer_auctions(NOW + 3601)
    assert len(settled) == 1
    r = settled[0]
    assert r["frame_id"] == band.id and r["side"] == "band" and r["status"] == "settled"
    assert r["sold_units"] == 10 and r["fee"] == p2p.fee_of(1_500) + p2p.fee_of(500)
    assert {(w["buyer"], w["unit_price"]): w["units"] for w in r["winners"]} == {(D, 300): 5, (A, 100): 5}
    # ペア相殺でオーナーの保有は不変のまま、C→D へ 5 口が移動する
    assert units(eco, A) == 0 and units(eco, C) == 5 and units(eco, D) == 5 and total_units(eco) == TOTAL
    # 買い脚はオーナーが売り手（手数料オーナー負担）、売り脚はオーナーが買い手（手数料売り手負担）
    assert eco.wallet.balance(A) == a0 + (1_500 - p2p.fee_of(1_500)) - 500
    assert eco.wallet.balance(C) == c0 + 500 - p2p.fee_of(500)
    assert eco.wallet.balance(D) == d0 - 1_500  # 8 口中 5 口約定で差額 900 は返金済み
    assert eco.wallet.balance(B) == b0  # standby は返金済みのまま lost
    d_row = _bid_row(eco, D, band.id)
    assert d_row["status"] == "partial" and d_row["won_units"] == 5  # 差額 900 は残高へ返金済み（上で検証）
    c_row = _ask_row(eco, C, band.id)
    assert c_row["status"] == "won" and c_row["won_units"] == 5 and c_row["locked_units"] == 0
    assert _bid_row(eco, B, band.id)["status"] == "lost"
    assert eco.kyosai.locked_units_of_for(G, C) == 0
    # net_delta は売り子チェーンに -5、買い子チェーンに +5。共有の root は相殺され 0 のまま生き残る
    assert _frame_row(eco, band.id)["status"] == "expired"
    assert _frame_row(eco, root.id)["status"] == "active" and _frame_row(eco, root.id)["net_delta"] == 0
    assert _frame_row(eco, sc.id)["net_delta"] == -5 and _frame_row(eco, bc.id)["net_delta"] == 5
    assert "kyosai_offer_band_auction_settled" in _notice_codes(eco, A)
    assert [n.code for n in eco.notices.take_notices(D)] == ["kyosai_offer_bid_partial"]
    assert [n.code for n in eco.notices.take_notices(C)] == ["kyosai_offer_ask_won"]
    lost = eco.notices.take_notices(B)
    assert [n.code for n in lost] == ["kyosai_offer_bid_lost"] and lost[0].params.get("standby") is True


def test_band_auction_buyout_children_and_frame_lock_while_bids_active(eco):
    """band 競り盤の配下では即決バイアウト子（売り定価・買い定価）と競り子が共存でき、active 入札がある間は
    盤と競り子の編集・削除が kyosai_frame_has_bids で拒否される（#239 Phase B）。"""
    give(eco, A, 10)
    give(eco, C, 5)
    _bal(eco, A, 100_000)
    _bal(eco, B, 20_000)
    _bal(eco, C, 20_000)
    create = eco.kyosai.kyosai_offer_frame_create
    _, band = create(
        A,
        NOW,
        min_delta=-10,
        max_delta=10,
        side=kyosai.SIDE_BAND,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    _, sc = create(
        A,
        NOW,
        parent_id=band.id,
        min_delta=-4,
        unit_price=100,
        side=kyosai.SIDE_SELL,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    _, bo = create(
        A,
        NOW,
        parent_id=band.id,
        min_delta=-2,
        unit_price=500,
        side=kyosai.SIDE_SELL,
        auction=False,
        target=kyosai.PUBLIC_TARGET,
    )
    _, bbo = create(
        A,
        NOW,
        parent_id=band.id,
        max_delta=2,
        unit_price=80,
        side=kyosai.SIDE_BUY,
        auction=False,
        target=kyosai.PUBLIC_TARGET,
    )
    assert eco.kyosai.kyosai_offer_bid(B, sc.id, 200, 2, NOW)[0]
    ok_e, why_e = eco.kyosai.kyosai_offer_frame_edit(A, band.id, NOW + 1, max_delta=5)
    assert not ok_e and why_e.code == "kyosai_frame_has_bids"
    ok_d, why_d = eco.kyosai.kyosai_offer_frame_delete(A, band.id, NOW + 1)
    assert not ok_d and why_d.code == "kyosai_frame_has_bids"
    ok_e2, why_e2 = eco.kyosai.kyosai_offer_frame_edit(A, sc.id, NOW + 1, unit_price=150)
    assert not ok_e2 and why_e2.code == "kyosai_frame_has_bids"
    # バイアウト子への即決取引は別サブツリーなので、競り盤の入札と並行して動く
    ok_buy, _ = eco.kyosai.kyosai_offer_buy(C, bo.id, 2, NOW + 2)
    assert ok_buy and units(eco, C) == 7 and units(eco, A) == 8
    ok_sell, _ = eco.kyosai.kyosai_offer_sell(C, bbo.id, 1, NOW + 3)
    assert ok_sell and units(eco, C) == 6 and units(eco, A) == 9
    # 締切: band 競り盤は片側（買いのみ）だが保有 9 口・売り枠内なので B が 2 口約定して閉じる
    settled = eco.kyosai.kyosai_settle_offer_auctions(NOW + 3601)
    assert len(settled) == 1 and settled[0]["frame_id"] == band.id and settled[0]["status"] == "settled"
    assert settled[0]["sold_units"] == 2 and units(eco, B) == 2 and units(eco, A) == 7
    assert _bid_row(eco, B, band.id)["status"] == "won"
    # 精算で盤が閉じたあとは has_bids ロックはもう効かない（expired なので not_found になる）
    ok_e3, why_e3 = eco.kyosai.kyosai_offer_frame_edit(A, band.id, NOW + 3602, max_delta=8)
    assert not ok_e3 and why_e3.code == "kyosai_frame_not_found"


def test_band_auction_broker_board_cancels_only_when_nothing_can_settle(eco):
    """保有 0 ・残高 0 で始まった band 競り盤は、ペア相殺の可能性を評価してから 1 口も約定できない
    ときだけ自動取消する。片側のみ・またはオーナーのネットキャッシュが負になる組合せでは取消＋全額返金・ロック解除。"""
    eco.wallet.credit(B, 20_000, "テスト")
    give(eco, C, 10)
    _bal(eco, A, 0)  # オーナーは保有 0 口・残高 0
    b0 = eco.wallet.balance(B)
    create = eco.kyosai.kyosai_offer_frame_create
    # 片側（買い入札のみ）: 保有 0 のオーナーには片側売却ができないので不成立 → 自動取消＋エスクロー全額返金
    _, band1 = create(
        A,
        NOW,
        min_delta=-10,
        max_delta=10,
        side=kyosai.SIDE_BAND,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    _, sc1 = create(
        A,
        NOW,
        parent_id=band1.id,
        min_delta=-8,
        unit_price=100,
        side=kyosai.SIDE_SELL,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    assert eco.kyosai.kyosai_offer_bid(B, sc1.id, 200, 3, NOW)[0]
    settled = eco.kyosai.kyosai_settle_offer_auctions(NOW + 3601)
    assert len(settled) == 1 and settled[0]["frame_id"] == band1.id
    assert settled[0]["status"] == "cancelled" and settled[0]["side"] == "band"
    assert _bid_row(eco, B, band1.id)["status"] == "cancelled"
    assert eco.wallet.balance(B) == b0
    # 両サイドあっても 0.95*bid < ask でオーナーのネットキャッシュが負になる組合せはペア相殺せず取消
    _, band2 = create(
        A,
        NOW + 10,
        min_delta=-10,
        max_delta=10,
        side=kyosai.SIDE_BAND,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 7200,
    )
    _, sc2 = create(
        A,
        NOW + 10,
        parent_id=band2.id,
        min_delta=-8,
        unit_price=100,
        side=kyosai.SIDE_SELL,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 7200,
    )
    _, bc2 = create(
        A,
        NOW + 10,
        parent_id=band2.id,
        max_delta=6,
        unit_price=200,
        side=kyosai.SIDE_BUY,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 7200,
    )
    assert eco.kyosai.kyosai_offer_bid(B, sc2.id, 100, 5, NOW + 11)[0]
    assert eco.kyosai.kyosai_offer_ask(C, bc2.id, 200, 5, NOW + 12)[0]
    assert eco.kyosai.locked_units_of_for(G, C) == 5
    settled2 = eco.kyosai.kyosai_settle_offer_auctions(NOW + 7201)
    assert len(settled2) == 1 and settled2[0]["status"] == "cancelled"
    assert _bid_row(eco, B, band2.id)["status"] == "cancelled" and eco.wallet.balance(B) == b0
    c_row = _ask_row(eco, C, band2.id)
    assert c_row["status"] == "cancelled" and c_row["locked_units"] == 0
    assert eco.kyosai.locked_units_of_for(G, C) == 0 and units(eco, C) == 10


def test_band_auction_bankruptcy_pullback_cancels_both_sides(eco):
    """band 競り盤で売り手の破産時は売り入札が取消＋ロック解除され、買い手の破産猶予時は買い入札が取消＋
    エスクロー全額返金される。両サイドの入札がなくなれば締切で盤は自然閉鎖（unsold）になる。"""
    eco.wallet.credit(B, 20_000, "テスト")
    give(eco, C, 10)
    b0 = eco.wallet.balance(B)
    create = eco.kyosai.kyosai_offer_frame_create
    _, band = create(
        A,
        NOW,
        min_delta=-10,
        max_delta=10,
        side=kyosai.SIDE_BAND,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    _, sc = create(
        A,
        NOW,
        parent_id=band.id,
        min_delta=-8,
        unit_price=100,
        side=kyosai.SIDE_SELL,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    _, bc = create(
        A,
        NOW,
        parent_id=band.id,
        max_delta=6,
        unit_price=100,
        side=kyosai.SIDE_BUY,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    assert eco.kyosai.kyosai_offer_bid(B, sc.id, 200, 3, NOW)[0]
    assert eco.kyosai.kyosai_offer_ask(C, bc.id, 100, 4, NOW + 1)[0]
    assert eco.kyosai.locked_units_of_for(G, C) == 4
    # 売り手 C の破産: 売り入札は取消・ロック解除され、保有 10 口は帝愛へ回収される
    with eco.db.tx():
        set_test_debt(eco, C, 50_000, guild_id=G)
    ok_c, _ = eco.debt.bankrupt(C)
    assert ok_c
    c_row = _ask_row(eco, C, band.id)
    assert c_row["status"] == "cancelled" and c_row["locked_units"] == 0
    assert units(eco, C) == 0 and eco.kyosai.locked_units_of_for(G, C) == 0
    # 盤は閉じず、B の買い入札は active のまま残る
    assert _bid_row(eco, B, band.id)["status"] == "active"
    # 買い手 B の破産猶予: 買い入札が取消されエスクロー 600 が全額返金される
    with eco.db.tx():
        eco.debt.owe_for(G, B, b0 + teiai.GRACE_DEBT + 5_000, "テスト猶予")
    assert _bid_row(eco, B, band.id)["status"] == "cancelled"
    # 手元を全額差し押さえたうえでの猶予入りなので、入札の返金 600 だけが手元に戻る
    assert eco.wallet.balance(B) == 600
    # 猶予中は締切精算が停止されるので、猶予を解除してから精算する
    with eco.db.tx():
        set_test_debt(eco, B, 0, guild_id=G)
        set_test_grace(eco, B, None, guild_id=G)
    # 両サイドとも入札がなくなったので締切で盤は自然閉鎖（unsold）
    settled = eco.kyosai.kyosai_settle_offer_auctions(NOW + 3601)
    assert len(settled) == 1 and settled[0]["frame_id"] == band.id
    assert settled[0]["status"] == "unsold" and settled[0]["side"] == "band" and settled[0]["sold_units"] == 0


def test_simultaneous_deadline_band_boards_settle_in_order_with_net_carryover(eco):
    """同一 tick の複数 band 競り盤は (expiration ASC, frame_id ASC) で 1 盤ずつ精算され、先に精算された盤の
    net_delta 更新が共有祖先の売り枠を通じて後の盤の約定可能口数へ即座に反映される（#239 Phase B）。"""
    give(eco, A, 10)
    for uid in (B, C):
        eco.wallet.credit(uid, 20_000, "テスト")
    create = eco.kyosai.kyosai_offer_frame_create
    _, root = create(A, NOW, min_delta=-6, unit_price=100, target=kyosai.PUBLIC_TARGET)
    # あえて「後で締切の盤」を先に作る（frame_id は小さい）: 締切が早い盤が先に精算されることを見る
    _, band_late = create(
        A,
        NOW,
        parent_id=root.id,
        min_delta=-10,
        max_delta=10,
        side=kyosai.SIDE_BAND,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 7200,
    )
    _, band_early = create(
        A,
        NOW,
        parent_id=root.id,
        min_delta=-10,
        max_delta=10,
        side=kyosai.SIDE_BAND,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    assert band_late.id < band_early.id
    _, sc_late = create(
        A,
        NOW,
        parent_id=band_late.id,
        min_delta=-10,
        unit_price=100,
        side=kyosai.SIDE_SELL,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 7200,
    )
    _, sc_early = create(
        A,
        NOW,
        parent_id=band_early.id,
        min_delta=-10,
        unit_price=100,
        side=kyosai.SIDE_SELL,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    assert eco.kyosai.kyosai_offer_bid(B, sc_early.id, 200, 4, NOW)[0]
    assert eco.kyosai.kyosai_offer_bid(C, sc_late.id, 150, 5, NOW)[0]

    res = eco.kyosai.kyosai_settle_offer_auctions(NOW + 7201)
    # (expiration ASC, frame_id ASC) で band_early が先: B が 4 口約定して root の売り残は 2 口になり、
    # band_late の C は 5 口希望のうち 2 口だけ部分約定になる
    assert [(r["frame_id"], r["side"], r["sold_units"]) for r in res] == [
        (band_early.id, "band", 4),
        (band_late.id, "band", 2),
    ]
    assert units(eco, A) == 4 and units(eco, B) == 4 and units(eco, C) == 2 and total_units(eco) == TOTAL
    assert _bid_row(eco, B, band_early.id)["status"] == "won"
    c_row = _bid_row(eco, C, band_late.id)
    assert c_row["status"] == "partial" and c_row["won_units"] == 2
    assert _frame_row(eco, root.id)["net_delta"] == -6


# ----------------------------- 事後交差の自動約定（幾何平均・#251） ----------------------------- #
def test_post_cross_scan_fills_balance_revived_buy_frame_at_geometric_mean(eco):
    """残高増加（配当・カジノ等）で実効0だった買い枠が復活し、待機していた売り枠と事後交差したら幾何平均で約定する。"""
    give(eco, B, 10)
    _bal(eco, A, 0)
    create = eco.kyosai.kyosai_offer_frame_create
    _, sell = create(B, NOW, min_delta=-10, unit_price=100, target=kyosai.PUBLIC_TARGET)
    _, buy = create(A, NOW, max_delta=10, unit_price=400, target=kyosai.PUBLIC_TARGET, side=kyosai.SIDE_BUY)
    # 作成時は残高0で実効0口なので即時交差は約定しない（メイカー値の100でも約定しない）
    assert eco.kyosai.kyosai_offer_cross(A, buy.id, NOW) == []
    b0 = eco.wallet.balance(B)
    _bal(eco, A, 10_000)  # 残高増加で買い枠が復活
    fills = eco.kyosai.kyosai_post_cross_scan(NOW)
    assert [(f["unit_price"], f["units"], f["seller"], f["buyer"]) for f in fills] == [(200, 10, B, A)]
    assert fills[0]["total"] == 2_000 and fills[0]["fee"] == p2p.fee_of(2_000)  # sqrt(100*400)=200（幾何平均）
    assert units(eco, A) == 10 and units(eco, B) == 0
    assert eco.wallet.balance(A) == 10_000 - 2_000 and eco.wallet.balance(B) == b0 + 2_000 - p2p.fee_of(2_000)
    # 双方へお知らせ・祖先チェーンの net_delta 更新・取引記録は先に出ていた枠の番号
    assert "kyosai_offer_bought" in _notice_codes(eco, A) and "kyosai_offer_sold" in _notice_codes(eco, B)
    assert {f.id: f.net_delta for f in eco.kyosai.kyosai_offer_frames_of(A, NOW)}[buy.id] == 10
    assert {f.id: f.net_delta for f in eco.kyosai.kyosai_offer_frames_of(B, NOW)}[sell.id] == -10
    trades = eco.db.conn.execute("SELECT frame_id, unit_price, units FROM kyosai_offer_trades").fetchall()
    assert [(t["frame_id"], t["unit_price"], t["units"]) for t in trades] == [(sell.id, 200, 10)]
    assert eco.kyosai.kyosai_post_cross_scan(NOW) == []  # もう交差している枠はない


def test_house_auction_settlement_triggers_post_cross_scan_at_geometric_mean(eco):
    """帝愛競りの落札で口を得た人の売り枠が復活し、待機中の買い枠と事後交差したら競り精算直後のスキャンが幾何平均で約定する。"""
    _bal(eco, A, 1_000_000)
    create = eco.kyosai.kyosai_offer_frame_create
    _, buy = create(
        A, NOW, max_delta=5, unit_price=300, target=kyosai.PUBLIC_TARGET, side=kyosai.SIDE_BUY, expiration=NOW + 7 * DAY
    )
    _, sell = create(B, NOW, min_delta=-5, unit_price=100, target=kyosai.PUBLIC_TARGET, expiration=NOW + 7 * DAY)
    assert eco.kyosai.kyosai_offer_cross(B, sell.id, NOW) == []  # B はまだ口を持たず実効0口
    _bal(eco, B, 50_000)
    assert [e["event"] for e in eco.kyosai.kyosai_auction_tick(NOW)] == ["listed"]
    ok, _ = eco.kyosai.kyosai_bid(B, 1_000, NOW)
    assert ok
    later = NOW + kyosai.AUCTION_HOURS * 3600 + 1
    events = eco.kyosai.kyosai_auction_tick(later)
    assert any(e["event"] == "sold" and e["top_bidder"] == B for e in events)
    # 落札で B が 100口 得て売り枠が復活し、tick 内の事後交差スキャンが round(sqrt(100*300))=173 で約定
    trades = eco.db.conn.execute(
        "SELECT frame_id, unit_price, units, seller, buyer FROM kyosai_offer_trades"
    ).fetchall()
    assert [(t["frame_id"], t["unit_price"], t["units"], t["seller"], t["buyer"]) for t in trades] == [
        (min(buy.id, sell.id), 173, 5, B, A)
    ]
    assert units(eco, B) == 95 and units(eco, A) == 5


def test_create_cross_keeps_maker_price_then_post_cross_picks_revived_band_child_at_geomean(eco):
    """作成時の即時交差はメイカー値のまま約定し、その結果バンドが回復して玉突き復活した別の待機枠だけを事後交差スキャンが幾何平均で拾う。"""
    give(eco, B, 10)
    _bal(eco, B, 100_000)
    give(eco, C, 10)
    _bal(eco, A, 100_000)
    create = eco.kyosai.kyosai_offer_frame_create
    _, c_sell = create(C, NOW, min_delta=-5, unit_price=200, target=kyosai.PUBLIC_TARGET)
    _, root = create(B, NOW, min_delta=-10, max_delta=0, side=kyosai.SIDE_BAND, target=kyosai.PUBLIC_TARGET)
    _, sc = create(
        B, NOW, parent_id=root.id, min_delta=-10, unit_price=100, side=kyosai.SIDE_SELL, target=kyosai.PUBLIC_TARGET
    )
    _, bc = create(
        B, NOW, parent_id=root.id, max_delta=5, unit_price=250, side=kyosai.SIDE_BUY, target=kyosai.PUBLIC_TARGET
    )
    _, a_buy = create(A, NOW, max_delta=5, unit_price=150, target=kyosai.PUBLIC_TARGET, side=kyosai.SIDE_BUY)
    fills = eco.kyosai.kyosai_offer_cross(A, a_buy.id, NOW)
    # 1件目は即時交差（メイカーの売り子枠 sc の単価 100）、2件目は sc の約定でバンドが回復して復活した買い子枠 bc と
    # C の売り枠の事後交差（round(sqrt(200*250))=224）
    assert [(f["unit_price"], f["units"]) for f in fills] == [(100, 5), (224, 5)]
    assert fills[0]["maker_frame_id"] == sc.id and fills[0]["taker_frame_id"] == a_buy.id
    frames = _flat(eco, B, NOW)
    assert frames[sc.id].net_delta == -5 and frames[bc.id].net_delta == 5 and frames[root.id].net_delta == 0
    assert units(eco, A) == 5 and units(eco, B) == 10 and units(eco, C) == 5
    trades = eco.db.conn.execute("SELECT frame_id, unit_price, units FROM kyosai_offer_trades ORDER BY id").fetchall()
    assert [(t["frame_id"], t["unit_price"], t["units"]) for t in trades] == [(sc.id, 100, 5), (c_sell.id, 224, 5)]


def test_offer_auction_settlement_triggers_post_cross_scan(eco):
    """オファー競りの精算で落札者に口が移り、その人の待機売り枠が復活して事後交差したら幾何平均で約定する。"""
    _bal(eco, A, 1_000_000)
    _bal(eco, C, 1_000)  # C = 落札者 W
    give(eco, D, 10)  # D = 競りの出品者 S
    create = eco.kyosai.kyosai_offer_frame_create
    _, buy = create(
        A, NOW, max_delta=5, unit_price=300, target=kyosai.PUBLIC_TARGET, side=kyosai.SIDE_BUY, expiration=NOW + 7 * DAY
    )
    _, w_sell = create(C, NOW, min_delta=-5, unit_price=100, target=kyosai.PUBLIC_TARGET, expiration=NOW + 7 * DAY)
    _, auc = create(
        D, NOW, min_delta=-5, unit_price=50, target=kyosai.PUBLIC_TARGET, auction=True, expiration=NOW + 3600
    )
    ok, _ = eco.kyosai.kyosai_offer_bid(C, auc.id, 60, 5, NOW)
    assert ok
    results = eco.kyosai.kyosai_settle_offer_auctions(NOW + 7200)
    assert results[0]["status"] == "settled" and results[0]["sold_units"] == 5
    # 競り精算で C に 5口 移った売り枠が復活し、A の買い枠と round(sqrt(100*300))=173 で事後交差
    trades = eco.db.conn.execute(
        "SELECT frame_id, unit_price, units, seller, buyer FROM kyosai_offer_trades ORDER BY id"
    ).fetchall()
    assert [(t["unit_price"], t["units"], t["seller"], t["buyer"]) for t in trades] == [(60, 5, D, C), (173, 5, C, A)]
    assert units(eco, C) == 0 and units(eco, A) == 5 and units(eco, D) == 5


def test_offer_buy_triggers_post_cross_scan_for_revived_band_buy_child(eco):
    """オファー購入直後のスキャンで、バンド回復により復活した買い子枠の事後交差を幾何平均で拾う。"""
    give(eco, B, 10)
    _bal(eco, B, 100_000)
    give(eco, C, 10)
    _bal(eco, A, 100_000)
    create = eco.kyosai.kyosai_offer_frame_create
    _, c_sell = create(C, NOW, min_delta=-5, unit_price=200, target=kyosai.PUBLIC_TARGET)
    _, root = create(B, NOW, min_delta=-10, max_delta=0, side=kyosai.SIDE_BAND, target=kyosai.PUBLIC_TARGET)
    _, sc = create(
        B, NOW, parent_id=root.id, min_delta=-10, unit_price=100, side=kyosai.SIDE_SELL, target=kyosai.PUBLIC_TARGET
    )
    _, bc = create(
        B, NOW, parent_id=root.id, max_delta=5, unit_price=250, side=kyosai.SIDE_BUY, target=kyosai.PUBLIC_TARGET
    )
    # A が sc から 5口購入 -> バンドが回復して bc が復活し、C の売り枠 @200 と事後交差（224）
    ok, _ = eco.kyosai.kyosai_offer_buy(A, sc.id, 5, NOW)
    assert ok
    trades = eco.db.conn.execute("SELECT frame_id, unit_price, units FROM kyosai_offer_trades ORDER BY id").fetchall()
    assert [(t["frame_id"], t["unit_price"], t["units"]) for t in trades] == [(sc.id, 100, 5), (c_sell.id, 224, 5)]
    assert units(eco, A) == 5 and units(eco, B) == 10 and units(eco, C) == 5


def test_offer_sell_triggers_post_cross_scan_for_revived_sell_child(eco):
    """買いオファーへの売却直後のスキャンで、保有口数の増加により復活した売り子枠の事後交差を幾何平均で拾う。"""
    give(eco, B, 10)
    _bal(eco, C, 100_000)
    _bal(eco, A, 100_000)
    create = eco.kyosai.kyosai_offer_frame_create
    _, c_buy = create(C, NOW, max_delta=5, unit_price=200, target=kyosai.PUBLIC_TARGET, side=kyosai.SIDE_BUY)
    _, root = create(A, NOW, min_delta=-10, max_delta=0, side=kyosai.SIDE_BAND, target=kyosai.PUBLIC_TARGET)
    _, sc = create(
        A, NOW, parent_id=root.id, min_delta=-5, unit_price=100, side=kyosai.SIDE_SELL, target=kyosai.PUBLIC_TARGET
    )
    _, ab = create(A, NOW, max_delta=5, unit_price=300, target=kyosai.PUBLIC_TARGET, side=kyosai.SIDE_BUY)
    # B が A の買い枠 ab へ 5口売る -> A の保有が増えて売り子枠 sc が復活し、C の買い枠 @200 と事後交差（141）
    ok_s, _ = eco.kyosai.kyosai_offer_sell(B, ab.id, 5, NOW)
    assert ok_s
    trades = eco.db.conn.execute("SELECT frame_id, unit_price, units FROM kyosai_offer_trades ORDER BY id").fetchall()
    # 事後交差の取引は先に出ていた枠（ここでは買い枠 c_buy）の番号で記録される
    assert [(t["frame_id"], t["unit_price"], t["units"]) for t in trades] == [
        (ab.id, 300, 5),
        (min(sc.id, c_buy.id), 141, 5),
    ]
    # B->A へ 5口動き、続く事後交差で A->C へ 5口動く
    assert units(eco, A) == 0 and units(eco, B) == 5 and units(eco, C) == 5


def test_post_cross_scan_skips_self_user_target_auction_non_katagi_pair_limit_and_gate(eco):
    """事後交差スキャンの対象外・安全条件: 自己約定・あなた宛て・競り枠・カタギでない人・ペア上限・封鎖中は約定しない。"""
    give(eco, A, 10)
    _bal(eco, A, 100_000)
    create = eco.kyosai.kyosai_offer_frame_create
    _, s_a = create(A, NOW, min_delta=-5, unit_price=100, target=kyosai.PUBLIC_TARGET)
    _, b_a = create(A, NOW, max_delta=5, unit_price=200, target=kyosai.PUBLIC_TARGET, side=kyosai.SIDE_BUY)
    assert eco.kyosai.kyosai_post_cross_scan(NOW) == []  # 自分の売り枠と買い枠どうしは約定しない
    give(eco, B, 5)
    _bal(eco, B, 100_000)
    create(B, NOW, min_delta=-5, unit_price=50, target=kyosai.user_target(A))  # あなた宛ては対象外
    create(B, NOW, min_delta=-5, unit_price=10, target=kyosai.PUBLIC_TARGET, auction=True)  # 競りも対象外
    assert eco.kyosai.kyosai_post_cross_scan(NOW) == []  # B の公開定価の売り枠がまだない
    _, s_b = create(B, NOW, min_delta=-5, unit_price=100, target=kyosai.PUBLIC_TARGET)
    with eco.db.tx():
        set_test_debt(eco, A, 100, guild_id=G)  # 買い手がカタギでない間は約定しない
    assert eco.kyosai.kyosai_post_cross_scan(NOW) == []
    with eco.db.tx():
        set_test_debt(eco, A, 0, guild_id=G)
    fills = eco.kyosai.kyosai_post_cross_scan(NOW)
    assert [(f["unit_price"], f["units"], f["seller"], f["buyer"]) for f in fills] == [(141, 5, B, A)]  # sqrt(100*200)
    # ペア日次上限: A-B は上限一杯なら約定せず、別ペア A-C なら約定する
    pair_limit_a = p2p.pair_daily_limit_for(eco.assets.working_capital_for(G, A, NOW))
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO kyosai_offer_trades (guild_id, frame_id, seller, buyer, units, unit_price, total, fee, traded_at) "
            "VALUES (?, ?, ?, ?, 1, ?, ?, 0, ?)",
            (G, s_b.id, B, A, pair_limit_a, pair_limit_a, NOW),
        )
    give(eco, C, 5)
    _, s_c = create(C, NOW, min_delta=-5, unit_price=100, target=kyosai.PUBLIC_TARGET)
    give(eco, B, 5)
    _, s_b2 = create(B, NOW, min_delta=-5, unit_price=100, target=kyosai.PUBLIC_TARGET)
    _, b_a2 = create(A, NOW, max_delta=5, unit_price=200, target=kyosai.PUBLIC_TARGET, side=kyosai.SIDE_BUY)
    fills = eco.kyosai.kyosai_post_cross_scan(NOW)
    assert [(f["unit_price"], f["units"], f["seller"], f["buyer"]) for f in fills] == [
        (141, 5, C, A)
    ]  # B とはペア上限で約定しない
    # 封鎖中（破産猶予の人がいる）はスキャンしない
    with eco.db.tx():
        eco.wallet.balance(D)
        set_test_debt(eco, D, 100_000, guild_id=G)
        set_test_grace(eco, D, NOW + DAY, guild_id=G)
    _, b_a3 = create(A, NOW, max_delta=5, unit_price=900, target=kyosai.PUBLIC_TARGET, side=kyosai.SIDE_BUY)
    give(eco, B, 5)
    create(B, NOW, min_delta=-5, unit_price=100, target=kyosai.PUBLIC_TARGET)
    assert eco.kyosai.kyosai_post_cross_scan(NOW) == []


def test_post_cross_scan_stops_at_max_fills_safety_valve(eco):
    """1回のスキャンの約定回数には上限（POST_CROSS_MAX_FILLS）があり、無限往復を防ぐ。"""
    _bal(eco, A, 0)
    create = eco.kyosai.kyosai_offer_frame_create
    for _i in range(kyosai.OFFER_MAX_FRAMES_PER_USER):
        ok, _ = create(A, NOW, max_delta=10, unit_price=200, target=kyosai.PUBLIC_TARGET, side=kyosai.SIDE_BUY)
        assert ok
    for uid in (B, C, D):
        for _i in range(kyosai.OFFER_MAX_FRAMES_PER_USER):
            ok, _ = create(uid, NOW, min_delta=-1, unit_price=100, target=kyosai.PUBLIC_TARGET)
            assert ok
    _bal(eco, A, 10_000_000)
    for uid in (B, C, D):
        give(eco, uid, 24)
    fills = eco.kyosai.kyosai_post_cross_scan(NOW)
    assert len(fills) == kyosai.POST_CROSS_MAX_FILLS  # 72ペア交差しうるが上限で止まる
    assert sum(f["units"] for f in fills) == kyosai.POST_CROSS_MAX_FILLS
    assert all(f["unit_price"] == 141 for f in fills)  # round(sqrt(100*200))


class _FixedClock(IClock):
    def __init__(self, ts: float) -> None:
        self._ts = ts

    def now(self):
        return datetime.datetime.fromtimestamp(self._ts, tz=datetime.UTC)

    def today(self):
        return self.now().date()

    def offset_hours(self) -> float:
        return 0.0


def test_service_tick_runs_post_cross_scan(eco):
    """毎分の見回り tick でも事後交差スキャンが走り、復活した公開定価枠の交差を幾何平均で約定する。"""
    from services.kyosai import KyosaiService

    give(eco, B, 10)
    _bal(eco, A, 0)
    create = eco.kyosai.kyosai_offer_frame_create
    _, sell = create(B, NOW, min_delta=-10, unit_price=100, target=kyosai.PUBLIC_TARGET)
    _, buy = create(A, NOW, max_delta=10, unit_price=400, target=kyosai.PUBLIC_TARGET, side=kyosai.SIDE_BUY)
    _bal(eco, A, 10_000)  # tick までの間に残高が増える（配当・カジノ等）
    svc = KyosaiService(eco.kyosai, _FixedClock(NOW))
    svc.tick(G)
    trades = eco.db.conn.execute(
        "SELECT frame_id, unit_price, units, seller, buyer FROM kyosai_offer_trades"
    ).fetchall()
    assert [(t["frame_id"], t["unit_price"], t["units"], t["seller"], t["buyer"]) for t in trades] == [
        (sell.id, 200, 10, B, A)
    ]


def test_post_cross_after_teiai_auction_tick_skips_when_gate_locked(eco):
    """流動性ゲート封鎖中は帝愛競りの落札自体が進んでも、直後の事後交差スキャンは走らない。"""
    _bal(eco, A, 100_000)
    _bal(eco, B, 50_000)
    create = eco.kyosai.kyosai_offer_frame_create
    t0 = _lock_reserve(eco, NOW)
    _unlock_reserve(eco)
    create(
        A,
        t0,
        max_delta=5,
        unit_price=300,
        target=kyosai.PUBLIC_TARGET,
        side=kyosai.SIDE_BUY,
        expiration=t0 + 7 * DAY,
    )
    create(B, t0, min_delta=-5, unit_price=100, target=kyosai.PUBLIC_TARGET, expiration=t0 + 7 * DAY)
    assert [e["event"] for e in eco.kyosai.kyosai_auction_tick(t0)] == ["listed"]
    assert eco.kyosai.kyosai_bid(B, 1_000, t0)[0]
    later = t0 + kyosai.AUCTION_HOURS * 3600 + 1
    with eco.db.tx():
        eco.bank.bank_set_for(G, 10_000, 0)
    events = eco.kyosai.kyosai_auction_tick(later)
    assert any(e["event"] == "sold" and e["top_bidder"] == B for e in events)
    assert units(eco, B) == 100 and units(eco, A) == 0
    assert eco.db.conn.execute("SELECT COUNT(*) FROM kyosai_offer_trades").fetchone()[0] == 0


# ----------------------------- #462・#463 の回帰テスト ----------------------------- #
def test_post_cross_scan_respects_reverse_auction_locks_and_settlement_does_not_crash(eco):
    """#462-1: 逆競りで全口を譲渡ロックした人の公開売り枠を、事後交差スキャンが二重売却しない。
    ロック中の口をスキャンが売ってしまうと、後の逆競り精算の口の移動で CHECK (units >= 0) 違反になる。"""
    _bal(eco, B, 100_000)
    _bal(eco, C, 100_000)
    give(eco, A, 10)
    create = eco.kyosai.kyosai_offer_frame_create
    _, c_buy = create(
        C,
        NOW,
        max_delta=10,
        unit_price=200,
        target=kyosai.PUBLIC_TARGET,
        side=kyosai.SIDE_BUY,
        expiration=NOW + 7 * DAY,
    )
    _, board = create(
        B,
        NOW,
        max_delta=10,
        unit_price=100,
        side=kyosai.SIDE_BUY,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    ok, res = eco.kyosai.kyosai_offer_ask(A, board.id, 90, 10, NOW)
    assert ok and res["locked_units"] == 10
    assert eco.kyosai.transferable_units_of_for(G, A) == 0
    _, a_sell = create(A, NOW, min_delta=-10, unit_price=100, target=kyosai.PUBLIC_TARGET, expiration=NOW + 7 * DAY)
    # 作成時の即時交差も譲渡可能口数 0 なので約定しない
    assert eco.kyosai.kyosai_offer_cross(A, a_sell.id, NOW) == []
    # 事後交差スキャンもロック中の口を売らない（修正前はここで A の 10口 が C へ二重売却されていた）
    assert eco.kyosai.kyosai_post_cross_scan(NOW + 1) == []
    assert units(eco, A) == 10
    assert eco.db.conn.execute("SELECT COUNT(*) FROM kyosai_offer_trades").fetchone()[0] == 0
    # 逆競りの締切精算でロックが解除されて A→B へ 10口 が移り、CHECK 違反（IntegrityError）にならない
    settled = eco.kyosai.kyosai_settle_offer_auctions(NOW + 3601)
    assert len(settled) == 1 and settled[0]["status"] == "settled" and settled[0]["sold_units"] == 10
    assert units(eco, A) == 0 and units(eco, B) == 10


def test_child_offer_auto_price_falls_back_to_parent_price_when_parent_effective_zero(eco):
    """#462-3: 親の実効口数が 0 のとき、口数指定＋単価省略の子枠は単価 0 に退化せず親単価を継承する。"""
    create = eco.kyosai.kyosai_offer_frame_create
    # A は口を 1 つも持たない（親の実効口数 0）。作成時の保有チェックはないので親枠は作れる
    _, parent = create(A, NOW, min_delta=-10, unit_price=100, target=kyosai.PUBLIC_TARGET)
    ok, child = create(A, NOW, parent_id=parent.id, min_delta=-5, target=kyosai.PUBLIC_TARGET)
    assert ok and child.unit_price == 100  # 修正前は自動算出が 0 に退化して単価 0 の子枠ができていた
    ok2, child2 = create(A, NOW, parent_id=parent.id, min_delta=-3, unit_price=250, target=kyosai.PUBLIC_TARGET)
    assert ok2 and child2.unit_price == 250  # 明示単価はそのまま通る


def test_child_offer_auto_price_rejects_when_parent_price_zero(eco):
    """#462-3: 親単価が 0 のとき自動算出は単価 0 に退化するので、単価省略＋口数指定の子枠はエラーにする。"""
    give(eco, A, 10)
    create = eco.kyosai.kyosai_offer_frame_create
    _, parent = create(A, NOW, min_delta=-10, unit_price=0, target=kyosai.PUBLIC_TARGET)
    ok, why = create(A, NOW, parent_id=parent.id, min_delta=-5, target=kyosai.PUBLIC_TARGET)
    assert not ok and why.code == "kyosai_frame_price_required"


def test_pair_reservation_counts_each_payment_direction_separately(eco):
    """#462-4: ペア日次上限の予約額は支払方向ごとに集計する（逆方向の入札まで差し引かない）。
    入札者 SL が枠作成者 OWN の盤に買い入札（SL→OWN の支払い）と売り入札（OWN→SL の支払い）を両方持つとき、
    買い方向の予約はエスクローだけ・売り方向の予約は代金見込みだけを数える。"""
    OWN, SL = 5, 6
    _bal(eco, OWN, 100_000)
    _bal(eco, SL, 100_000)
    give(eco, OWN, 20)
    give(eco, SL, 20)
    create = eco.kyosai.kyosai_offer_frame_create
    _, sell_board = create(
        OWN, NOW, min_delta=-10, unit_price=100, auction=True, target=kyosai.PUBLIC_TARGET, expiration=NOW + 3600
    )
    _, reverse_board = create(
        OWN,
        NOW,
        max_delta=10,
        unit_price=100,
        side=kyosai.SIDE_BUY,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    ok, _ = eco.kyosai.kyosai_offer_bid(SL, sell_board.id, 100, 3, NOW)  # SL→OWN のエスクロー 300
    assert ok
    ok, _ = eco.kyosai.kyosai_offer_ask(SL, reverse_board.id, 90, 4, NOW + 1)  # OWN→SL の代金見込み 360
    assert ok
    assert eco.kyosai._seller_pair_active_reserved(G, OWN, SL, side="buy") == 300
    assert eco.kyosai._seller_pair_active_reserved(G, OWN, SL, side="sell") == 360
    assert eco.kyosai._seller_pair_active_reserved_outside_board(G, OWN, SL, reverse_board.id, side="buy") == 300
    assert eco.kyosai._seller_pair_active_reserved_outside_board(G, OWN, SL, sell_board.id, side="sell") == 360


def test_ask_pair_limit_ignores_reverse_direction_reservations(eco):
    """#462-4: 逆競りの売り入札時、入札者が同じ枠作成者へ払う買い入札のエスクローは
    枠作成者（支払う側）のペア上限から差し引かれない（修正前は方向混同で拒否されていた）。"""
    OWN, SL = 5, 6
    _bal(eco, OWN, 100_000)
    _bal(eco, SL, 100_000)
    give(eco, OWN, 20)
    give(eco, SL, 20)
    create = eco.kyosai.kyosai_offer_frame_create
    _, sell_board = create(
        OWN, NOW, min_delta=-10, unit_price=100, auction=True, target=kyosai.PUBLIC_TARGET, expiration=NOW + 3600
    )
    # SL が OWN の売り競り盤に買い入札（SL→OWN 方向のエスクロー 100）。これが OWN の支払上限を食うと誤判定のもと
    assert eco.kyosai.kyosai_offer_bid(SL, sell_board.id, 100, 1, NOW)[0]
    # OWN の対 SL 支払上限ちょうどの代金見込みなら、逆方向の予約を数えなければちょうど通る
    limit_o = eco.kyosai._pair_limit_for(G, OWN, NOW + 2)
    _, reverse_board = create(
        OWN,
        NOW + 1,
        max_delta=10,
        unit_price=limit_o,
        side=kyosai.SIDE_BUY,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    ok, res = eco.kyosai.kyosai_offer_ask(SL, reverse_board.id, limit_o, 1, NOW + 2)
    assert ok and res["unit_price"] == limit_o


def test_board_stats_treat_band_abs_like_band(eco):
    """#462-4: band_abs 競り盤の代表単価も band と同じく買い入札側の最高単価で集計する
    （修正前は ELSE MAX(b.unit_price) に落ちて売り入札の高単価が代表値になっていた）。"""
    _bal(eco, B, 100_000)
    _bal(eco, C, 100_000)
    give(eco, A, 10)
    give(eco, C, 10)
    create = eco.kyosai.kyosai_offer_frame_create
    _, board = create(
        A,
        NOW,
        min_delta=0,
        max_delta=20,
        side=kyosai.SIDE_BAND_ABS,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    _, sc = create(
        A,
        NOW,
        parent_id=board.id,
        min_delta=-5,
        unit_price=100,
        side=kyosai.SIDE_SELL,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    _, bc = create(
        A,
        NOW,
        parent_id=board.id,
        max_delta=5,
        unit_price=500,
        side=kyosai.SIDE_BUY,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    assert eco.kyosai.kyosai_offer_bid(B, sc.id, 100, 5, NOW)[0]  # 買い入札 100
    assert eco.kyosai.kyosai_offer_ask(C, bc.id, 500, 5, NOW + 1)[0]  # 売り入札 500
    # 代表単価は買い入札側の最高 100（両サイド合算の最大 500 ではない）
    assert eco.kyosai._board_stats_for(G, {board.id}) == {board.id: (2, 100)}


def test_readonly_offer_listings_leave_no_open_transaction(eco):
    """#463: 売る板・気配板（with self._lock: のみで動く参照系）が、借金照会に伴う書き込み
    （利息計上・行の整理）を tx() 外に未コミットで残さない。"""
    _bal(eco, A, 100_000)
    _bal(eco, B, 100_000)
    give(eco, B, 10)
    create = eco.kyosai.kyosai_offer_frame_create
    create(
        A, NOW, max_delta=5, unit_price=100, side=kyosai.SIDE_BUY, target=kyosai.PUBLIC_TARGET, expiration=NOW + 7 * DAY
    )
    create(B, NOW, min_delta=-5, unit_price=100, target=kyosai.PUBLIC_TARGET, expiration=NOW + 7 * DAY)
    # 借金照会が書き込みを起こす状態（debt=0 の残存行: 照会時に行整理の DELETE が走る）
    with eco.db.tx():
        eco.wallet.balance(A)
        eco.db.conn.execute(
            "INSERT INTO teiai_debts (guild_id, user_id, debt, principal, interest_at, bank_claim) "
            "VALUES (?, ?, 0, 0, ?, 0)",
            (G, A, NOW - 2 * DAY),
        )
    assert eco.db.conn.in_transaction is False
    eco.kyosai.kyosai_sellable_offers(B, NOW)
    assert eco.db.conn.in_transaction is False  # 修正前はここで True（tx() 外の書き込みが残留）
    eco.kyosai.kyosai_depth_quotes(NOW)
    assert eco.db.conn.in_transaction is False


def test_band_abs_auction_netting_keeps_holdings_within_absolute_band(eco):
    """#462: band 競り盤のネッティング精算で、band_abs 祖先の絶対バンド [H_min, H_max] を保有口数 H が逸脱しない。
    入札から締切までの間に H が増えて真の買い残が縮んでいても、ペア相殺時の caps シフトで水増しされた
    残枠で過剰約定しない（修正前は H=13 のところ売り入札が 5口 約定して H=18 > H_max=15 になった）。"""
    D, E = 4, 7
    _bal(eco, A, 100_000)
    for uid in (B, C, D, E):
        _bal(eco, uid, 100_000)
    give(eco, A, 10)
    for uid in (C, D, E):
        give(eco, uid, 20)
    create = eco.kyosai.kyosai_offer_frame_create
    _, root = create(
        A,
        NOW,
        min_delta=-100,
        max_delta=100,
        side=kyosai.SIDE_BAND,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 7 * DAY,
    )
    _, board = create(
        A,
        NOW,
        parent_id=root.id,
        min_delta=-10,
        max_delta=10,
        side=kyosai.SIDE_BAND,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    _, ba = create(
        A,
        NOW,
        parent_id=board.id,
        min_delta=5,
        max_delta=15,
        side=kyosai.SIDE_BAND_ABS,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    _, sc = create(
        A,
        NOW,
        parent_id=ba.id,
        min_delta=-5,
        unit_price=200,
        side=kyosai.SIDE_SELL,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    _, bc = create(
        A,
        NOW,
        parent_id=board.id,
        max_delta=5,
        unit_price=100,
        side=kyosai.SIDE_BUY,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    _, bc2 = create(
        A,
        NOW,
        parent_id=ba.id,
        max_delta=10,
        unit_price=100,
        side=kyosai.SIDE_BUY,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 3600,
    )
    _, fixbuy = create(
        A,
        NOW,
        parent_id=root.id,
        max_delta=10,
        unit_price=50,
        side=kyosai.SIDE_BUY,
        auction=False,
        target=kyosai.PUBLIC_TARGET,
        expiration=NOW + 7 * DAY,
    )
    # 入札: B が sc 経由で買い入札 200×3、C が bc 経由で売り入札 100×3、D が bc2 経由で売り入札 100×5
    assert eco.kyosai.kyosai_offer_bid(B, sc.id, 200, 3, NOW)[0]
    assert eco.kyosai.kyosai_offer_ask(C, bc.id, 100, 3, NOW + 1)[0]
    assert eco.kyosai.kyosai_offer_ask(D, bc2.id, 100, 5, NOW + 1)[0]
    # 締切までに A が別の買い定価枠で 3口 買い、H が 10→13 に増える（band_abs の真の買い残は 15−13=2 に縮む）
    ok, _ = eco.kyosai.kyosai_offer_sell(E, fixbuy.id, 3, NOW + 2)
    assert ok and units(eco, A) == 13
    # 締切のネッティング精算: ペア B×C が 3口（H 不変）、D の売り入札は真の買い残 2口 までしか約定しない
    settled = eco.kyosai.kyosai_settle_offer_auctions(NOW + 3601)
    assert len(settled) == 1 and settled[0]["status"] == "settled"
    d_row = _ask_row(eco, D, board.id)
    assert d_row["won_units"] == 2 and d_row["status"] == "partial"  # 修正前は 5口 約定していた
    assert units(eco, A) == 15  # H は絶対バンド [5, 15] の内側に収まる（修正前は 18 で逸脱）
