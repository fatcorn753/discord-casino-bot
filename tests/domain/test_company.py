"""会社（#30）: 数字のロジックと、設立・出資・生産・出荷・増築・維持費・倒産・差し押さえ。"""

import pytest

from domain import company as co
from domain import teiai
from domain.errors import Failure
from infra.db.repositories import open_repositories

pytestmark = pytest.mark.real_scope

G, U, V = 10, 1, 2
DAY = 86400
TZ = 9.0  # 本番の utc_offset_hours
NOON = co.day_start("2026-11-17", TZ) + DAY / 2  # ある日の正午（現地時間）
FOUND_COST = co.found_total_cost()


@pytest.fixture
def eco(tmp_path):
    return open_repositories(str(tmp_path / "t.db"), strict=True).for_guild(G)


def rich(eco, uid, amount=5_000_000):
    eco.wallet.credit(uid, amount, "テスト")


def found(eco, uid=U, kind="mine", now=NOON):
    rich(eco, uid)
    ok, c = eco.company.company_found(uid, "テスト商事", kind, now)
    assert ok, c
    return c


def house(eco):
    return eco.bank.house_account()["balance"]


# ----------------------------- 数字 ----------------------------- #
def test_check_name_rejects_empty_long_and_markup():
    assert co.check_name("  帝愛商事 ") == (True, "帝愛商事")
    for bad, code in [
        ("", "company_name_empty"),
        ("あ" * (co.NAME_MAX + 1), "company_name_too_long"),
        ("@everyone", "company_name_invalid_chars"),
    ]:
        res = co.check_name(bad)
        assert not res[0] and isinstance(res[1], Failure) and res[1].code == code


def test_invested_and_upgrade_cost_follow_the_build_table():
    assert co.invested(1) == co.BUILD_COSTS[0] and co.invested(co.MAX_LEVEL) == sum(co.BUILD_COSTS)
    assert co.upgrade_cost(1) == co.BUILD_COSTS[1] and co.upgrade_cost(co.MAX_LEVEL) is None
    assert co.daily_upkeep(1) == int(co.BUILD_COSTS[0] * co.UPKEEP_RATE)


def test_day_state_is_the_same_for_everyone_on_a_day_and_within_its_price_range():
    a, b = co.day_state("farm", G, "2026-11-17"), co.day_state("farm", G, "2026-11-17")
    assert a == b
    seen = {co.day_state("farm", G, f"2026-{m:02d}-{d:02d}").condition.key for m in (1, 2, 3, 4) for d in range(1, 29)}
    assert len(seen) >= 4  # 日によって、状態が変わる
    for d in range(1, 29):
        s = co.day_state("farm", G, f"2026-05-{d:02d}")
        assert s.condition.price_lo <= s.price <= s.condition.price_hi


def test_produce_accrues_by_time_and_stops_at_the_storage_cap():
    half = co.produce("mine", 1, G, 0.0, NOON, NOON + DAY / 2, TZ)
    assert half == pytest.approx(co.daily_output("mine", 1) / 2)  # 採掘場は、いつも生産 1.0 倍
    assert co.produce("mine", 1, G, 0.0, NOON, NOON + 30 * DAY, TZ) == pytest.approx(co.storage_cap("mine", 1))
    assert co.produce("mine", 1, G, 5.0, NOON, NOON - 10, TZ) == 5.0  # 時刻が戻っても、減らない


def test_day_boundary_follows_the_configured_offset():
    """日付の切り替わりは、注入された時差（utc_offset_hours）で決まる。UTC 15:00 は JST では翌日、UTC では当日。"""
    utc_15 = co.day_start("2026-11-17", 0.0) + 15 * 3600
    assert co.day_of(utc_15, 9.0) == "2026-11-18"
    assert co.day_of(utc_15, 0.0) == "2026-11-17"
    assert co.day_start("2026-11-18", 9.0) == co.day_start("2026-11-17", 0.0) + 15 * 3600


def test_farm_production_follows_each_days_yield():
    start = co.day_start("2026-11-17", TZ)
    total = co.produce("farm", 5, G, 0.0, start, start + 2 * DAY, TZ)
    expected = sum(
        co.daily_output("farm", 5) * co.day_state("farm", G, d).yield_mult for d in ("2026-11-17", "2026-11-18")
    )
    assert total == pytest.approx(min(expected, co.storage_cap("farm", 5)))


def test_sale_takes_pinhane_and_never_pays_more_than_the_budget():
    paid, pinhane, left = co.sale(10_000.0, 1.0, 1_000_000)
    assert paid + pinhane == 10_000 and pinhane == int(10_000 * co.PINHANE_RATE) and left == 0.0
    paid, pinhane, left = co.sale(10_000.0, 1.0, 4_000)
    assert paid <= 4_000 and 0 < left < 10_000  # 払える分だけ出荷し、残りは在庫に残る
    assert co.sale(10_000.0, 1.0, 0) == (0, 0, 10_000.0)
    assert co.sale(0.0, 1.5, 1_000) == (0, 0, 0.0)


# ----------------------------- 設立・資金 ----------------------------- #
def test_found_charges_fee_and_build_cost_and_routes_them_to_teiai(eco):
    rich(eco, U)
    before, bank_before = eco.wallet.balance(U), eco.bank.bank_status(NOON)["cash"]
    ok, c = eco.company.company_found(U, "帝愛商事", "farm", NOON)
    assert (
        ok and c["name"] == "帝愛商事" and c["kind"] == "farm" and c["level"] == 1 and c["funds"] == co.INITIAL_CAPITAL
    )
    assert eco.wallet.balance(U) == before - FOUND_COST
    assert eco.bank.bank_status(NOON)["cash"] == pytest.approx(
        bank_before
    )  # 金融部門とは分離（設立費は銀行に入らない）
    assert (
        house(eco) == co.FOUND_FEE + co.BUILD_COSTS[0]
    )  # 登記費と建設費が帝愛物産の買取プールへ（資本金は会社資金へ）
    assert eco.company.company_found(U, "二社目", "mine", NOON)[1].code == "company_exists"


def test_found_needs_money_a_valid_name_and_no_debt(eco):
    assert eco.company.company_found(U, "貧乏商事", "mine", NOON)[1].code == "company_found_short"
    rich(eco, U)
    assert eco.company.company_found(U, "<@1>", "mine", NOON)[1].code == "company_name_invalid_chars"
    assert eco.company.company_found(U, "謎の会社", "casino", NOON)[1].code == "company_kind_unknown"
    rich(eco, V)
    with eco.db.tx():
        eco.debt.owe_for(G, V, 10_000_000, "テスト")
    assert eco.debt.status(V) != teiai.KATAGI
    assert eco.company.company_found(V, "借金商事", "mine", NOON)[1].code == "company_katagi_only"


def test_invest_and_withdraw_move_money_between_person_and_company(eco):
    found(eco)
    before = eco.wallet.balance(U)
    cap = co.INITIAL_CAPITAL
    assert eco.company.company_invest(U, 50_000, NOON) == (True, cap + 50_000)
    assert eco.wallet.balance(U) == before - 50_000
    assert eco.company.company_withdraw(U, 20_000, NOON) == (True, 20_000)
    assert eco.company.company_withdraw(U, cap + 99_999, NOON)[1].code == "company_funds_short"
    assert eco.company.company_withdraw(U, None, NOON) == (True, cap + 30_000)  # 空なら全額
    assert eco.wallet.balance(U) == before + cap
    assert eco.company.company_withdraw(U, None, NOON)[1].code == "company_no_funds"
    assert eco.company.company_invest(U, 0, NOON)[1].code == "company_amount_invalid"
    assert eco.company.company_invest(V, 100, NOON)[1].code == "company_none"


# ----------------------------- 生産・出荷 ----------------------------- #
def test_ship_sells_stock_at_todays_price_from_the_house_account(eco):
    found(eco)
    later = NOON + DAY / 2  # 翌日の 0時ちょうど（維持費＋変動費が資本金から引かれる）
    c = eco.company.company_get(U, later)
    assert c["stock"] == pytest.approx(co.daily_output("mine", 1) / 2)
    funds_before, budget = c["funds"], house(eco)
    ok, r = eco.company.company_ship(U, later)
    assert ok and r["paid"] + r["pinhane"] == int(c["stock"] * c["price"]) and r["left"] == 0
    after = eco.company.company_get(U, later)
    assert after["funds"] == funds_before + r["paid"] and after["stock"] == 0 and after["sold_total"] == r["paid"]
    assert house(eco) == budget - r["paid"]  # 代金は、買取プールから出る（新しく作らない）
    assert eco.company.company_ship(U, later)[1].code == "company_nothing_to_ship"


def test_ship_is_limited_by_the_house_budget(eco, monkeypatch):
    monkeypatch.setattr(co, "DAILY_GRANT", 0)  # 全体買取枠なし
    monkeypatch.setattr(co, "COMPANY_DAILY_GUARANTEE_MULT", 0.0)  # 自社保証枠もなし（買取プールだけ）
    found(eco)
    later = NOON + DAY / 2
    eco.company.company_get(U, later)  # 先に日次精算（維持費・変動費のプール入金）を済ませる
    with eco.db.tx():
        eco.bank.house_pay_for(G, house(eco) - 500)  # 買取予算を 500 だけ残す
    ok, r = eco.company.company_ship(U, later)
    assert ok and r["paid"] <= 500 and r["left"] > 0
    with eco.db.tx():
        eco.bank.house_pay_for(G, house(eco))
    assert eco.company.company_ship(U, later)[1].code == "company_no_budget"


def test_daily_grant_covers_the_shortfall_up_to_the_cap_and_resets_next_day(eco, monkeypatch):
    monkeypatch.setattr(co, "DAILY_GRANT", 300)
    monkeypatch.setattr(co, "COMPANY_DAILY_GUARANTEE_MULT", 0.0)
    found(eco)
    t = NOON + DAY / 2
    eco.company.company_get(U, t)  # 先に日次精算を済ませる
    with eco.db.tx():
        eco.bank.house_pay_for(G, house(eco) - 200)  # 買取プールは 200 だけ
    assert eco.company.company_get(U, t)["budget"] == 200 + 300
    ok, r = eco.company.company_ship(U, t)
    assert ok and r["paid"] == 500 and r["left"] > 0  # プールの 200 と、買取枠の 300 まで
    assert house(eco) == 0 and eco.company.company_get(U, t)["budget"] == 0
    assert eco.company.company_ship(U, t)[1].code == "company_no_budget"  # 同じ日は、もう出ない
    with eco.db.tx():  # 維持費・変動費が買取プールに入るので、次の日は空にしてから確かめる
        eco.company.company_get(U, t + DAY)
        eco.bank.house_pay_for(G, house(eco))
    ok, r = eco.company.company_ship(U, t + DAY)
    assert ok and r["paid"] == 300  # 日が変わると、買取枠が戻る


def test_company_operations_never_create_pelica_while_the_house_can_pay(eco, monkeypatch):
    """個人の残高・会社資金・買取プール・銀行の現金の合計は、買取プールで払える間は、会社の操作では増えない。"""
    monkeypatch.setattr(co, "DAILY_GRANT", 0)
    monkeypatch.setattr(co, "COMPANY_DAILY_GUARANTEE_MULT", 0.0)

    def total():
        c = eco.company.company_get(U, t) or {"funds": 0}
        return eco.wallet.balance(U) + c["funds"] + house(eco) + eco.bank.bank_status(t)["cash"]

    t = NOON
    rich(eco, U, 20_000_000)
    start = total()
    eco.company.company_found(U, "循環商事", "farm", t)
    eco.company.company_invest(U, 5_000_000, t)
    for day in range(1, 40):
        t = NOON + day * DAY
        eco.company.company_ship(U, t)
        if day in (5, 12):
            eco.company.company_upgrade(U, t)
        if day == 20:
            eco.company.company_change_kind(U, "mine", t)
    eco.company.company_withdraw(U, None, t)
    assert eco.bank.bank_status(t)["cash"] == pytest.approx(0.0)  # 帝愛銀行とは完全に隔離
    assert total() == pytest.approx(start)  # 行き先が変わるだけ。1ペリカも増えも減りもしない


# ----------------------------- 増築・種類の変更 ----------------------------- #
def test_upgrade_spends_company_funds_and_raises_output(eco):
    found(eco)
    assert eco.company.company_upgrade(U, NOON)[1].code == "company_funds_short"
    cost = co.BUILD_COSTS[1]
    eco.company.company_invest(U, cost, NOON)
    budget = house(eco)
    assert eco.company.company_upgrade(U, NOON) == (True, 2)
    c = eco.company.company_get(U, NOON)
    assert c["funds"] == co.INITIAL_CAPITAL and c["invested"] == co.invested(2) and house(eco) == budget + cost
    assert c["daily_output"] == pytest.approx(co.daily_output("mine", 2))
    assert c["daily_output"] > co.daily_output("mine", 1)


def test_upgrade_stops_at_max_level(eco):
    found(eco)
    rich(eco, U, 10_000_000)
    assert eco.company.company_invest(U, sum(co.BUILD_COSTS[1:]), NOON)[0]  # Lv2〜5 の建設費の合計
    for level in range(2, co.MAX_LEVEL + 1):
        assert eco.company.company_upgrade(U, NOON) == (True, level)
    assert eco.company.company_upgrade(U, NOON)[1].code == "company_max_level"


def test_change_kind_resets_level_and_stock(eco):
    found(eco)
    eco.company.company_invest(U, 1_000_000, NOON)
    eco.company.company_upgrade(U, NOON)
    later = NOON + DAY / 4
    assert eco.company.company_change_kind(U, "mine", later)[1].code == "company_same_kind"
    assert eco.company.company_change_kind(U, "farm", later) == (True, "")
    c = eco.company.company_get(U, later)
    assert c["kind"] == "farm" and c["level"] == 1 and c["stock"] == 0
    refund = int(co.invested(2) * 0.50)
    assert c["funds"] == co.INITIAL_CAPITAL + 1_000_000 - co.BUILD_COSTS[1] + refund - co.BUILD_COSTS[0]


# ----------------------------- 維持費・変動費・倒産 ----------------------------- #
def test_upkeep_is_charged_each_day_from_company_funds(eco):
    found(eco)
    eco.company.company_invest(U, 10_000, NOON)
    budget = house(eco)
    c = eco.company.company_get(U, NOON + 2 * DAY)
    d1 = co.next_day(co.day_of(NOON, TZ))
    d2 = co.next_day(d1)
    cost = 2 * co.daily_upkeep(1) + co.daily_variable_cost("mine", 1, G, d1) + co.daily_variable_cost("mine", 1, G, d2)
    assert c["funds"] == co.INITIAL_CAPITAL + 10_000 - cost and c["unpaid_days"] == 0 and house(eco) == budget + cost


def test_three_unpaid_days_bankrupt_the_company_but_not_the_person(eco):
    found(eco)
    eco.company.company_withdraw(U, None, NOON)  # 資本金を引き出して空にする
    eco.company.company_invest(U, 10, NOON)  # 維持費1日分にも足りない
    personal = eco.wallet.balance(U)
    days = co.BANKRUPT_DAYS
    assert eco.company.company_get(U, NOON + (days - 1) * DAY)["unpaid_days"] == days - 1
    gone = eco.company.company_settle_all(NOON + days * DAY)
    assert gone == [{"user_id": U, "name": "テスト商事"}]
    assert eco.company.company_get(U, NOON + days * DAY) is None
    assert eco.wallet.balance(U) == personal  # 個人の資産は巻き込まない
    assert any(n.code == "company_bankrupt" for n in eco.notices.take_notices(U))
    assert eco.company.company_found(U, "再起商事", "mine", NOON + days * DAY)[0]  # もう一度作れる


def test_paying_again_clears_the_unpaid_streak(eco):
    found(eco)
    eco.company.company_withdraw(U, None, NOON)  # 資金を空にして未払いを作る
    assert eco.company.company_get(U, NOON + 2 * DAY)["unpaid_days"] == 2
    eco.company.company_invest(U, 50_000, NOON + 2 * DAY)
    assert eco.company.company_get(U, NOON + 3 * DAY)["unpaid_days"] == 0


def test_pause_stops_production_and_variable_cost_while_keeping_upkeep(eco):
    """#257: 生産停止中は在庫が増えず変動費も 0 になり、維持費のみかかる。"""
    found(eco)
    assert eco.company.company_set_paused(U, True, NOON) == (True, True)
    c = eco.company.company_get(U, NOON + 2 * DAY)
    assert c is not None and c["paused"] == 1 and c["stock"] == 0 and c["variable_cost"] == 0
    assert c["funds"] == co.INITIAL_CAPITAL - 2 * co.daily_upkeep(1)
    assert eco.company.company_set_paused(U, False, NOON + 2 * DAY) == (True, False)
    resumed = eco.company.company_get(U, NOON + 3 * DAY)
    assert resumed is not None and resumed["paused"] == 0 and resumed["stock"] > 0


# ----------------------------- 純資産・差し押さえ ----------------------------- #
def test_company_counts_toward_net_worth_at_funds_plus_build_cost(eco):
    rich(eco, U)
    before = eco.wallet.rank_of(U)[1]
    eco.company.company_found(U, "資産商事", "mine", NOON)
    eco.company.company_invest(U, 200_000, NOON)
    assert (
        eco.wallet.rank_of(U)[1] == before - co.FOUND_FEE
    )  # 減るのは掛け捨て登記費 2万だけ。資本金・建設費は資産に数える


def test_forced_execution_takes_company_funds_before_the_rest_becomes_debt(eco):
    found(eco)
    eco.company.company_invest(U, 300_000, NOON)
    cash = eco.wallet.balance(U)
    with eco.db.tx():
        eco.debt.owe_for(G, U, cash + 100_000, "テスト")
    c = eco.company.company_get(U, NOON)
    assert (
        c is not None and c["funds"] == co.INITIAL_CAPITAL + 200_000 and c["level"] == 1
    )  # 会社資金から 10万。事業所は残る


def test_total_asset_ranking_counts_the_company_without_crashing(eco):
    """#73: 会社を持つ人がいると、総資産のランキングが KeyError: 'company' で落ちていた。"""
    from domain.types import FIXED_KEYS, asset_groups

    found(eco)
    rows = eco.assets.net_assets(None, NOON)
    me = next(p for uid, _total, p in rows if uid == U)
    assert "company" in FIXED_KEYS and me["company"] == co.invested(1) + co.INITIAL_CAPITAL
    assert asset_groups(me)["fixed"] >= co.invested(1) + co.INITIAL_CAPITAL


# ----------------------------- ほかの人の会社への出資（#71） ----------------------------- #
W = 3


def test_every_kind_has_texts_and_a_net_yield_between_farm_and_mine():
    """漁業（#258）を含め、どの業種の状態にも画面の文言があり、変動費込みの期待純益率は農場〜採掘場の範囲に収まる（#257）。"""
    from cogs.company.texts import CONDITION_TEXT, KIND_BLURB, KIND_MARK
    from domain import company as company_mod

    assert "fishery" in company_mod.KINDS and company_mod.KIND_NAMES["fishery"] == "漁業"

    for key, kind in company_mod.KINDS.items():
        assert key in KIND_MARK and key in KIND_BLURB
        assert all(c.key in CONDITION_TEXT for c in kind.conditions)
    farm_r = company_mod.expected_daily_net_rate("farm")
    fish_r = company_mod.expected_daily_net_rate("fishery")
    mine_r = company_mod.expected_daily_net_rate("mine")
    assert farm_r < fish_r < mine_r
    # #348: Lv1 期待日純利はデイリー(200P)を上回り、Lv5 にかけて収穫逓減（投資効率は逓減）する
    mine_p1 = company_mod.expected_daily_net_profit("mine", 1)
    mine_p5 = company_mod.expected_daily_net_profit("mine", 5)
    assert 500 <= mine_p1 <= 750
    assert 2500 <= mine_p5 <= 3100
    assert company_mod.expected_daily_net_rate("mine", 1) > company_mod.expected_daily_net_rate("mine", 5)


def _seed_legacy_stake(eco, investor: int, owner: int, amount: int) -> None:
    """#71 既存出資レコードを直接投入する（新規出資停止後も既存レコードの配当・評価を維持するテスト用）。"""
    eco.wallet.balance(investor)
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO company_stakes (guild_id, owner_id, investor_id, amount) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(guild_id, owner_id, investor_id) DO UPDATE SET amount = amount + excluded.amount",
            (G, owner, investor, amount),
        )
        eco.db.conn.execute("UPDATE companies SET funds = funds + ? WHERE guild_id=? AND user_id=?", (amount, G, owner))


def _seed_played(eco, user_id: int, games: int = 5) -> None:
    eco.wallet.balance(user_id)
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO user_play_stats (guild_id, user_id, games_played) VALUES (?, ?, ?) "
            "ON CONFLICT(guild_id, user_id) DO UPDATE SET games_played = excluded.games_played",
            (G, user_id, games),
        )


def test_company_valuation_splits_funds_build_cost_and_stakes(eco):
    """資産の内訳に出す内訳: 社長の分は「会社資金 + 建設費 − 出資の合計」、出資者は出資額（目減りがあればその額）。"""
    found(eco)
    rich(eco, V)
    assert eco.company.company_valuation(U)["stakes_total"] == 0  # 出資がなければ、行は1つの数字のまま
    _seed_legacy_stake(eco, V, U, 50_000)
    owner = eco.company.company_valuation(U)
    want_funds = co.INITIAL_CAPITAL + 50_000
    assert owner["funds"] == want_funds and owner["invested"] == co.invested(1) and owner["stakes_total"] == 50_000
    assert owner["owner_value"] == want_funds + co.invested(1) - 50_000  # 純資産に数える額と一致する
    investor = eco.company.company_valuation(V)
    assert investor["held"] == 50_000 and investor["held_value"] == 50_000 and investor["stakes_total"] == 0
    rows = eco.assets.net_assets(None, NOON)
    assert next(p for uid, _t, p in rows if uid == U)["company"] == owner["owner_value"]


def test_dividend_split_and_stake_values_are_pure_math():
    # #348: デフォルトは変動費控除後の概算利益（50%）ベースで配当する
    assert co.dividend_split(10_000, 0.2, {V: 3000, W: 1000}) == {V: 750, W: 250}
    assert co.dividend_split(10_000, 0.2, {V: 3000, W: 1000}, net_based=False) == {V: 1500, W: 500}
    assert co.dividend_split(10_000, 0.9, {V: 1}) == {
        V: int(co.dividend_base(10_000) * co.DIVIDEND_MAX)
    }  # 上限で止まる
    assert co.dividend_split(10_000, 0.0, {V: 1}) == {} and co.dividend_split(10_000, 0.3, {}) == {}
    assert co.stake_values(500_000, {}) == (500_000, {})
    assert co.stake_values(500_000, {V: 100_000}) == (400_000, {V: 100_000})  # 二重に数えない
    owner, inv = co.stake_values(50_000, {V: 75_000, W: 25_000})  # 会社の価値が出資を下回ると目減り
    assert owner == 0 and inv == {V: 37_500, W: 12_500}


def test_new_stake_invest_is_deprecated(eco):
    """#273: 新規の #71 出資は停止され、company_stake_deprecated を返す。"""
    found(eco)
    rich(eco, V)
    ok, err = eco.company.stake_invest(V, U, 50_000, NOON)
    assert not ok and err.code == "company_stake_deprecated"


def test_owner_cannot_withdraw_investors_money_but_can_upgrade_with_it(eco):
    found(eco)
    eco.company.company_withdraw(U, None, NOON)  # 資本金を先に引き出しておく
    rich(eco, V)
    _seed_legacy_stake(eco, V, U, 200_000)
    assert eco.company.company_withdraw(U, None, NOON)[1].code == "company_funds_locked"
    assert eco.company.company_invest(U, 30_000, NOON)[0]  # 社長自身のお金は引き出せる
    assert eco.company.company_withdraw(U, 30_001, NOON)[1].code == "company_withdraw_over"
    assert eco.company.company_withdraw(U, None, NOON) == (True, 30_000)
    ok, level = eco.company.company_upgrade(U, NOON)  # 増築には、出資者のお金も使える
    assert ok and level == 2


def test_shipping_pays_dividends_to_investors_by_their_stake(eco):
    found(eco)
    rich(eco, V)
    rich(eco, W)
    _seed_legacy_stake(eco, V, U, 30_000)
    _seed_legacy_stake(eco, W, U, 10_000)
    assert eco.company.company_set_dividend(U, 0.4, NOON) == (True, 0.4)
    assert eco.company.company_set_dividend(U, co.DIVIDEND_MAX + 0.01, NOON)[1].code == "dividend_rate_range"
    v0, w0 = eco.wallet.balance(V), eco.wallet.balance(W)
    later = NOON + DAY / 2
    funds0 = eco.company.company_get(U, later)["funds"]
    ok, r = eco.company.company_ship(U, later)
    assert ok and r["paid"] > 0
    want = co.dividend_split(r["paid"], 0.4, {V: 30_000, W: 10_000})
    assert r["dividends"] == sum(want.values()) > 0
    assert eco.wallet.balance(V) == v0 + want[V] and eco.wallet.balance(W) == w0 + want[W]
    assert eco.company.company_get(U, later)["funds"] == funds0 + r["paid"] - r["dividends"]
    assert {h["owner_id"]: h["dividends"] for h in eco.company.stake_holdings(V, later)} == {U: want[V]}


def test_net_worth_splits_the_company_between_owner_and_investors(eco):
    found(eco)
    rich(eco, V)
    values: dict[int, int] = {}
    with eco.db.tx():
        eco.company.collect_values(G, values)
    assert values == {U: co.invested(1) + co.INITIAL_CAPITAL}
    _seed_legacy_stake(eco, V, U, 40_000)
    values = {}
    with eco.db.tx():
        eco.company.collect_values(G, values)
    assert values == {U: co.invested(1) + co.INITIAL_CAPITAL, V: 40_000}


def test_bankruptcy_of_the_company_wipes_the_stakes(eco):
    found(eco)
    rich(eco, V)
    _seed_legacy_stake(eco, V, U, 20_000)
    # 満庫時は維持費のみで減少するため、維持費で会社資金を使い切って倒産するまで待つ
    far = NOON + DAY * 1500
    eco.company.company_settle_all(far)
    assert eco.company.company_get(U, far) is None
    assert eco.company.stake_holdings(V, far) == []
    assert eco.db.conn.execute("SELECT COUNT(*) FROM company_stakes").fetchone()[0] == 0


# ---------------------------------------------------------------------- #
# 業績連動型の会社債（#273）
# ---------------------------------------------------------------------- #
def test_company_bond_offer_buy_bonus_and_maturity_repay(eco):
    """#273: 募集→引受→出荷で業績ボーナス加算→満期自動償還（元本・利息の台帳分離と引き出し制限）。"""
    found(eco)
    rich(eco, V)
    _seed_played(eco, V, games=5)

    # 条件バリデーション
    assert eco.company.company_bond_offer(U, 500, 3, 0.02, 0.10, NOON)[1].code == "company_bond_min"
    assert eco.company.company_bond_offer(U, 10_000, 2, 0.02, 0.10, NOON)[1].code == "company_bond_term_range"
    assert eco.company.company_bond_offer(U, 10_000, 8, 0.02, 0.10, NOON)[1].code == "company_bond_term_range"
    assert eco.company.company_bond_offer(U, 10_000, 3, 0.05, 0.10, NOON)[1].code == "company_bond_base_rate_range"
    assert eco.company.company_bond_offer(U, 10_000, 3, 0.02, 0.30, NOON)[1].code == "company_bond_bonus_rate_range"
    assert eco.company.company_bond_offer(U, 150_000, 3, 0.02, 0.10, NOON)[1].code == "company_bond_cap"

    ok, offer = eco.company.company_bond_offer(U, 10_000, 3, 0.02, 0.20, NOON)
    assert ok and offer["remaining"] == 10_000
    assert eco.company.company_bond_offer(U, 5_000, 3, 0.01, 0.0, NOON)[1].code == "company_bond_offer_exists"

    # 引受バリデーション（自己引受・min_games 未満）
    assert eco.company.company_bond_buy(U, U, 5_000, NOON)[1].code == "company_bond_self"
    rich(eco, W)
    assert eco.company.company_bond_buy(W, U, 5_000, NOON)[1].code == "company_bond_min_games"

    # V が 10,000 引受（満額で募集 filled）
    v_before = eco.wallet.balance(V)
    ok, bought = eco.company.company_bond_buy(V, U, 10_000, NOON)
    assert ok and bought["principal"] == 10_000 and bought["base_interest"] == 200
    assert eco.wallet.balance(V) == v_before - 10_000
    assert eco.company.company_bond_offers_open(NOON) == []

    # 引き出し制限: 社債引当分（元本 10,000 + 基礎利息 200 = 10,200）は引き出せない
    c = eco.company.company_get(U, NOON)
    assert c["funds"] == co.INITIAL_CAPITAL + 10_000
    assert c["bonds_principal"] == 10_000 and c["bonds_owed"] == 10_200
    assert c["withdrawable"] == c["funds"] - 10_200

    # 出荷で業績連動ボーナスが積み上がる
    t1 = NOON + DAY
    ok_ship, ship = eco.company.company_ship(U, t1)
    assert ok_ship and ship["paid"] > 0
    [holding] = eco.company.company_bond_holdings(V, t1)
    assert holding["accrued_bonus"] == min(co.bond_bonus_cap(10_000), int(ship["paid"] * 0.20))
    assert holding["accrued_bonus"] > 0

    # B/S: 3日社債は流動資産（company_bonds_short）、社長側の会社評価から未償還残高が控除される
    parts = {uid: p for uid, _t, p in eco.assets.net_assets(None, t1)}
    assert parts[V]["company_bonds_short"] == holding["remaining"]
    assert parts[V]["company_bonds_long"] == 0
    c_t1 = eco.company.company_get(U, t1)
    assert parts[U]["company"] == c_t1["funds"] + co.invested(1) - holding["remaining"]

    # 満期到来（+3日）で自動償還
    due = NOON + 3 * DAY + 1
    assert eco.company.company_get(U, due) is not None
    assert eco.company.company_bond_holdings(V, due) == []
    want_total = 10_000 + 200 + holding["accrued_bonus"]
    assert eco.wallet.balance(V) == v_before - 10_000 + want_total
    kinds = {
        r[0] for r in eco.db.conn.execute("SELECT kind FROM ledger WHERE guild_id=? AND user_id=?", (G, V)).fetchall()
    }
    assert {"company_bond_buy", "company_bond_repay", "company_bond_interest"} <= kinds


def test_company_bond_overdue_default_and_bs_long_term(eco):
    """#273: 4日超社債は固定資産（company_bonds_long）。満期不足→延滞→7日連続で倒産し残余資金を按分配当。"""
    found(eco)
    eco.company.company_withdraw(U, None, NOON)  # 初期資本金を空にする
    rich(eco, V)
    _seed_played(eco, V, games=5)
    assert eco.company.company_bond_offer(U, 10_000, 5, 0.02, 0.0, NOON)[0]
    assert eco.company.company_bond_buy(V, U, 10_000, NOON)[0]

    # 5日社債は固定資産（company_bonds_long）
    parts = {uid: p for uid, _t, p in eco.assets.net_assets(None, NOON)}
    assert parts[V]["company_bonds_long"] == 10_200 and parts[V]["company_bonds_short"] == 0

    # 会社資金を減らして満期返済不能にする（3,000 だけ残す）
    with eco.db.tx():
        eco.db.conn.execute("UPDATE companies SET funds = 3000 WHERE guild_id=? AND user_id=?", (G, U))

    # 満期到来（+5日）で 3,000 未満のみ返済され、残りは延滞
    due = NOON + 5 * DAY + 1
    assert eco.company.company_get(U, due) is not None
    [b] = eco.company.company_bond_holdings(V, due)
    assert b["status"] == "overdue" and b["remaining"] > 0

    # さらに 7 日放置すると延滞継続で倒産・デフォルト
    far = due + co.BANKRUPT_DAYS * DAY
    gone = eco.company.company_settle_all(far)
    assert len(gone) == 1 and gone[0]["user_id"] == U
    assert eco.company.company_bond_holdings(V, far) == []
    assert any(n.code == "company_bond_defaulted" for n in eco.notices.take_notices(V))


def test_company_bond_protects_from_president_seizure_and_seizes_on_lender_bankrupt(eco):
    """#273: 社長の強制執行・破産では社債権者を優先保護し、貸し手の自己破産では SEIZE_RATE で回収する。"""
    found(eco)
    rich(eco, V)
    _seed_played(eco, V, games=5)
    assert eco.company.company_bond_offer(U, 10_000, 3, 0.02, 0.0, NOON)[0]
    assert eco.company.company_bond_buy(V, U, 10_000, NOON)[0]
    # 会社資金 = 10,000 + 10,000 = 20,000、社債残高 = 10,200 → 差押え可能額は 9,800 まで
    with eco.db.tx():
        taken = eco.company._company_take_for(G, U, 15_000)
    assert taken == 9_800
    assert eco.company.company_get(U, NOON)["funds"] == 10_200

    # 社長個人の自己破産時、残った 10,200 は全額社債権者 V へ優先弁済され、社長破産財団へは 0
    v_before = eco.wallet.balance(V)
    with eco.db.tx():
        left = eco.company._company_dissolve_for(G, U)
    assert left == 0 and eco.wallet.balance(V) == v_before + 10_200

    # 貸し手個人の自己破産: 保有社債が SEIZE_RATE で換金回収され status='seized'
    rich(eco, U)
    assert eco.company.company_found(U, "再起商事", "mine", NOON)[0]
    assert eco.company.company_bond_offer(U, 10_000, 3, 0.0, 0.0, NOON)[0]
    assert eco.company.company_bond_buy(V, U, 10_000, NOON)[0]
    with eco.db.tx():
        seized_val = eco.company._seize_held_bonds_for(G, V)
    assert seized_val == int(10_000 * teiai.SEIZE_RATE)
    assert eco.company.company_bond_holdings(V, NOON) == []


# ---------------------------------------------------------------------- #
# 会社間のゆるい間接依存（#282: 業種混雑補正・多様性シナジー）
# ---------------------------------------------------------------------- #
def test_crowd_and_diversity_multipliers_pure_math():
    assert co.crowd_mult(0) == 1.0 and co.crowd_mult(1) == 1.0
    assert co.crowd_mult(2) == pytest.approx(0.95)
    assert co.crowd_mult(3) == pytest.approx(0.90)
    assert co.crowd_mult(10) == pytest.approx(co.CROWD_FLOOR)
    assert co.diversity_mult(0) == 1.0 and co.diversity_mult(1) == 1.0
    assert co.diversity_mult(2) == pytest.approx(1.03)
    assert co.diversity_mult(3) == pytest.approx(1.06)
    assert co.diversity_mult(20) == pytest.approx(1.0 + co.DIVERSITY_CAP)


def test_crowd_and_diversity_affect_price_and_production_and_ignore_paused(eco):
    """#282: 同業種2社で買取相場が95%に薄まり、別業種2社で生産+3%の多様性シナジーが乗る。停止中は数えない。"""
    found(eco, U, "mine", NOON)
    base_price = co.day_state("mine", G, co.day_of(NOON, TZ)).price
    c_solo = eco.company.company_get(U, NOON)
    assert c_solo["same_kind_active"] == 1 and c_solo["crowd_mult"] == 1.0
    assert c_solo["active_kinds"] == 1 and c_solo["diversity_mult"] == 1.0
    assert c_solo["price"] == pytest.approx(base_price)

    # 2社目が同じ mine で設立 → 混雑 ×0.95、多様性はまだ 1業種（×1.0）
    found(eco, V, "mine", NOON)
    c_crowded = eco.company.company_get(U, NOON)
    assert c_crowded["same_kind_active"] == 2 and c_crowded["crowd_mult"] == pytest.approx(0.95)
    assert c_crowded["price"] == pytest.approx(round(base_price * 0.95, 4))
    assert c_crowded["active_kinds"] == 1 and c_crowded["diversity_mult"] == 1.0

    # V が生産停止すると混雑が解消される
    assert eco.company.company_set_paused(V, True, NOON)[0]
    assert eco.company.company_get(U, NOON)["crowd_mult"] == 1.0

    # W が別業種（farm）で設立 → 稼働 2業種となり、多様性シナジー +3% で生産量が増える
    found(eco, W, "farm", NOON)
    c_div = eco.company.company_get(U, NOON)
    assert c_div["active_kinds"] == 2 and c_div["diversity_mult"] == pytest.approx(1.03)
    later = NOON + DAY / 2
    c_after = eco.company.company_get(U, later)
    expected_stock = co.produce("mine", 1, G, 0.0, NOON, later, TZ, diversity=1.03)
    assert c_after["stock"] == pytest.approx(expected_stock)


# ----------------------------- 会社からの発信（お知らせ IR・決算速報） ----------------------------- #
def test_check_ir_body_rejects_blank_and_too_long():
    assert co.check_ir_body("  新製品を出します \n") == (True, "新製品を出します")
    assert co.check_ir_body("あ" * co.IR_BODY_MAX) == (True, "あ" * co.IR_BODY_MAX)
    for bad, code in [("", "company_ir_body_empty"), (" \n\t", "company_ir_body_empty")]:
        ok, f = co.check_ir_body(bad)
        assert not ok and isinstance(f, Failure) and f.code == code
    ok, f = co.check_ir_body("あ" * (co.IR_BODY_MAX + 1))
    assert not ok and isinstance(f, Failure) and f.code == "company_ir_body_too_long"


def test_ir_commit_charges_the_fee_to_the_pool_once_a_day(eco):
    funds = found(eco)["funds"]
    pool = house(eco)
    ok, draft = eco.company.company_ir_prepare(U, " 新製品 ", NOON)
    assert ok and draft == {"user_id": U, "name": "テスト商事", "kind": "mine", "level": 1, "body": "新製品"}
    assert eco.company.company_get(U, NOON)["funds"] == funds  # 下書きでは会社資金は動かない
    ok, left = eco.company.company_ir_commit(U, NOON)
    assert ok and left == funds - co.IR_FEE
    assert house(eco) == pool + co.IR_FEE
    assert eco.company.company_get(U, NOON)["ir_done_today"] is True
    for attempt in (
        eco.company.company_ir_prepare(U, "もう一度", NOON + 60),
        eco.company.company_ir_commit(U, NOON + 60),
    ):
        ok, f = attempt
        assert not ok and isinstance(f, Failure) and f.code == "company_ir_once_a_day"
    assert eco.company.company_get(U, NOON + 60)["funds"] == left
    ok, _ = eco.company.company_ir_prepare(U, "翌日", NOON + DAY)  # 日付が変わると、また出せる
    assert ok


def test_ir_is_refused_when_funds_are_short_or_the_body_is_bad(eco):
    found(eco)
    eco.company.company_withdraw(U, None, NOON)
    funds = eco.company.company_get(U, NOON)["funds"]
    assert funds < co.IR_FEE
    for attempt in (eco.company.company_ir_prepare(U, "お知らせ", NOON), eco.company.company_ir_commit(U, NOON)):
        ok, f = attempt
        assert not ok and isinstance(f, Failure) and f.code == "company_funds_short"
    ok, f = eco.company.company_ir_prepare(U, "あ" * (co.IR_BODY_MAX + 1), NOON)
    assert not ok and isinstance(f, Failure) and f.code == "company_ir_body_too_long"
    ok, f = eco.company.company_ir_prepare(V, "会社なし", NOON)
    assert not ok and isinstance(f, Failure) and f.code == "company_none"
    assert eco.company.company_get(U, NOON)["funds"] == funds


def test_flash_take_reports_each_close_once_and_only_when_on(eco):
    found(eco)
    eco.company.company_ship(U, NOON + DAY / 4)
    assert eco.company.company_flash_take(NOON + DAY) == []  # 初期値はオフ
    assert eco.company.company_get(U, NOON + DAY)["flash_on"] == 0
    # オンにした時点で締め済みの日（11-17）は出さず、次の締めから出す
    assert eco.company.company_set_flash(U, True, NOON + DAY) == (True, True)
    assert eco.company.company_flash_take(NOON + DAY) == []
    eco.company.company_ship(U, NOON + DAY + DAY / 4)
    sold = eco.company.company_get(U, NOON + DAY + DAY / 4)
    eco.company.company_settle_all(NOON + 2 * DAY)
    flashes = eco.company.company_flash_take(NOON + 2 * DAY)
    assert len(flashes) == 1
    f = flashes[0]
    assert f["day"] == "2026-11-18" and f["name"] == "テスト商事" and f["sales"] > 0
    assert f["profit"] == f["sales"] - (co.daily_upkeep(1) + co.daily_variable_cost("mine", 1, G, "2026-11-18"))
    assert set(f) == {"user_id", "name", "kind", "level", "day", "sales", "profit", "dividend_rate"}  # 資金・在庫は無い
    assert sold["funds"] not in f.values()
    assert eco.company.company_flash_take(NOON + 2 * DAY + 60) == []  # 同じ決算は二度出さない
    assert eco.company.company_set_flash(U, False, NOON + 2 * DAY) == (True, False)
    eco.company.company_settle_all(NOON + 3 * DAY)
    assert eco.company.company_flash_take(NOON + 3 * DAY) == []
    ok, f2 = eco.company.company_set_flash(V, True, NOON)
    assert not ok and isinstance(f2, Failure) and f2.code == "company_none"


# ---------------------------------------------------------------------- #
# 会社一覧（#345）
# ---------------------------------------------------------------------- #
def test_company_list_orders_by_level_then_stakes_and_shows_open_bond_offer(eco):
    assert eco.company.company_list(NOON) == []
    found(eco, U, "mine")
    found(eco, V, "farm")
    _seed_legacy_stake(eco, W, V, 200_000)
    rows = eco.company.company_list(NOON)
    assert [r["owner_id"] for r in rows] == [V, U]  # 同じ Lv なら出資の合計が多い方が先
    assert rows[0]["stakes_total"] == 200_000 and rows[1]["stakes_total"] == 0
    assert {r["bond_remaining"] for r in rows} == {0}
    assert "funds" not in rows[0] and "stock" not in rows[0]  # 会社資金・在庫は出さない

    assert eco.company.company_invest(U, 500_000, NOON)[0]  # 増築の費用を会社資金へ
    assert eco.company.company_upgrade(U, NOON)[0]
    assert eco.company.company_bond_offer(U, 30_000, 3, 0.02, 0.10, NOON)[0]
    rows = eco.company.company_list(NOON)
    assert [r["owner_id"] for r in rows] == [U, V]  # Lv が高い方が先
    assert rows[0]["level"] == 2 and rows[0]["bond_remaining"] == 30_000 and rows[1]["bond_remaining"] == 0
    assert rows[0]["name"] == "テスト商事" and rows[0]["dividend_rate"] == 0.0


def test_company_list_drops_bankrupt_companies_and_is_per_guild(tmp_path):
    repos = open_repositories(str(tmp_path / "t.db"), strict=True)
    eco, other = repos.for_guild(G), repos.for_guild(G + 1)
    found(eco)
    assert other.company.company_list(NOON) == []  # 他のサーバーの会社は出ない
    later = NOON + DAY * (co.BANKRUPT_DAYS + 30)
    eco.company.company_withdraw(U, None, NOON)  # 会社資金を空にして、維持費を払えなくする
    assert eco.company.company_list(later) == []
