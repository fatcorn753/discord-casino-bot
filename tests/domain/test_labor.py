"""地下作業（クリッカー）: 計算・疲労・受け取り・強化・画面。"""

import asyncio
import random
from types import SimpleNamespace

import pytest

from cogs.labor import cog as labor_cog
from domain import labor as lab
from domain import teiai
from infra.db.repositories import open_repositories
from tests.fakes import as_interaction, button, buttons, freeze_time, invoke, must
from tests.support import make_labor_cog, make_test_bot, set_test_balance, set_test_debt

U = 1
DAY = "2026-11-10"
T0 = 1_700_000_000.0


def text(embed) -> str:
    """埋め込みの、見出し・説明・欄をつなげた文字列。"""
    return "\n".join([embed.title or "", embed.description or ""] + [f"{f.name} {f.value}" for f in embed.fields])


_REAL_ROLL = lab.roll_ores
_REAL_ORE_EV = lab.ore_ev
_REAL_RELICS = lab.roll_relics
_REAL_CRIT_CHANCE = lab.crit_chance


@pytest.fixture(autouse=True)
def no_ores(monkeypatch):
    """ふつうのテストは、鉱石を掘らない（稼ぎを一定にする）。鉱石のテストは、_REAL_ROLL を戻して使う。"""
    monkeypatch.setattr(lab, "roll_ores", lambda *a, **k: {})
    monkeypatch.setattr(lab, "ore_ev", lambda *a, **k: 0.0)  # 稼ぎの見込み（rate）も、鉱石の分を数えない
    monkeypatch.setattr(
        lab, "roll_relics", lambda *a, **k: {}
    )  # 発掘品も、掘らない（まれに出て、テストがぶれるのを防ぐ）
    for kind, rate in (("miner", 1.0), ("excavator", 3.75), ("prospector", 8.25)):
        monkeypatch.setitem(
            lab.WORKER_RATE, kind, rate
        )  # 作業員の稼ぎの数字を固定して、計算の仕組みだけを確かめる（本物の数字は、専用のテストで）
    monkeypatch.setattr(teiai, "LABOR_SKIM_RATE", 0.0)  # 帝愛のピンハネは、専用のテストで確かめる
    monkeypatch.setattr(lab, "crit_chance", lambda *a, **k: 0.0)  # 鉱脈ヒットも、専用のテストで確かめる（#51）


@pytest.fixture
def eco(tmp_path):
    e = open_repositories(str(tmp_path / "t.db"))
    e.wallet.set_balance(U, 0, "テスト")
    return e


def click(eco, n, start=T0, step=1.5):
    last = None
    for i in range(n):
        last = eco.labor.labor_click(U, start + i * step, DAY)
    return last


def test_pure_numbers():
    assert lab.pay_per_click(0) == 5 and lab.pay_per_click(5) == 15 and lab.pay_per_click(99) == 25
    assert lab.pay_rate(0) == 1.0 and lab.pay_rate(100) == 0.0  # 満タンで稼ぎ 0（#375）
    assert lab.fatigue_gain(5) == 1.0
    assert lab.fatigue_now(50, 0, 100) == pytest.approx(50 - 100 * lab.RECOVER_PER_SEC)
    assert lab.fatigue_now(10, 0, 1000) == 0
    assert lab.upgrade_cost(0) == 150 and lab.upgrade_cost(10) is None
    assert lab.click_pay(0, 100) == 0 and lab.click_pay(0, 99) == 0 and lab.click_pay(0, 0) == 5


def test_click_outcome_has_no_accident():
    out = lab.click_outcome(0, 0, 0.0)
    assert out == {"pay": 5, "fatigue": lab.FATIGUE_GAIN}
    assert not hasattr(lab, "accident_chance") and not hasattr(lab, "REST_SECONDS")


def test_works_from_zero_balance_and_pot_flushes_into_balance(eco):
    r = click(eco, 1)
    assert must(r)["ok"] and must(r)["pay"] == 5 and eco.wallet.balance(U) == 0  # まだ受け取る前の稼ぎ
    assert eco.labor.labor_state(U, T0 + 2, DAY)["pot"] == 5
    assert eco.labor.labor_collect(U, T0 + 3, DAY) == 5 and eco.wallet.balance(U) == 5
    assert eco.labor.labor_state(U, T0 + 4, DAY)["pot"] == 0


def test_earnings_stay_in_the_pot_until_collected_all_at_once(eco):
    total = 0
    for i in range(20):  # 押しても、自動では手元に入らない（疲労が満タンになる前まで。満タンなら稼ぎは 0）
        r = eco.labor.labor_click(U, T0 + i * 1.5, DAY)
        assert r["ok"] and "collected" not in r and "accident" not in r and r["pay"] > 0
        total += r["pay"]
    assert eco.wallet.balance(U) == 0 and eco.labor.labor_state(U, T0 + 100, DAY)["pot"] == total
    assert eco.labor.labor_collect(U, T0 + 100, DAY) == total and eco.wallet.balance(U) == total  # まとめて受け取る
    ledger = eco.db.conn.execute("SELECT COUNT(*) c FROM ledger WHERE reason='地下作業:稼ぎ'").fetchone()["c"]
    assert ledger == 1  # 台帳の行は、1つだけ


def test_click_interval(eco):
    assert must(click(eco, 1))["ok"]
    fast = eco.labor.labor_click(U, T0 + 0.2, DAY)
    assert not fast["ok"] and fast["quiet"]
    assert eco.labor.labor_click(U, T0 + 5, DAY)["pay"] > 0  # 事故はなく、毎回稼ぐ
    assert eco.labor.labor_state(U, T0 + 5, DAY)["pot"] > 5


def test_fatigue_reduces_pay_and_recovers_over_time(eco):
    first = must(click(eco, 1))["pay"]
    click(eco, 20, start=T0 + 10)
    s = eco.labor.labor_state(U, T0 + 10 + 20 * 1.5, DAY)
    assert s["fatigue"] > 30
    later = eco.labor.labor_click(U, T0 + 10 + 20 * 1.5 + 1, DAY)["pay"]
    assert later < first
    assert eco.labor.labor_state(U, T0 + 100_000, DAY)["fatigue"] == 0  # 時間がたてば回復


def test_no_balance_limit_and_today_total_resets(eco):
    eco.wallet.set_balance(U, 1_000_000, "テスト")  # 金持ちも、働ける
    for i in range(300):  # 残高に上限はない（疲労で、稼ぎの速さが頭打ちになるだけ）
        assert eco.labor.labor_click(U, T0 + i * 1.5, DAY)["ok"]
    assert eco.labor.labor_state(U, T0 + 500, DAY)["day_earned"] > 50  # 疲労が満タンになるまでの分は稼げている
    assert eco.labor.labor_state(U, T0 + 500, "2026-11-11")["day_earned"] == 0  # 日が変われば、「今日の稼ぎ」は戻る


def test_income_is_withheld_for_debt(eco):
    eco.wallet.set_balance(U, -4_000, "テスト")
    eco.labor.labor_click(U, T0, DAY)
    assert eco.labor.labor_collect(U, T0 + 2, DAY) == 5
    assert eco.debt.debt(U) < 4_000 and eco.wallet.balance(U) < 10  # 収入なので、借金の返済へ天引きされた


def test_upgrade_costs_pelica_and_changes_numbers(eco):
    ok, why = eco.labor.labor_upgrade(U, "pick", T0, DAY)
    assert not ok and why.code == "labor_insufficient_balance"
    eco.wallet.credit(U, 5_000, "テスト")
    assert eco.labor.labor_upgrade(U, "pick", T0, DAY) == (True, "")
    assert eco.wallet.balance(U) == 5_000 - 150 and eco.labor.labor_state(U, T0, DAY)["pick"] == 1
    assert eco.labor.labor_click(U, T0 + 2, DAY, rng=SimpleNamespace(random=lambda: 0.99))["pay"] == 7
    assert eco.labor.labor_upgrade(U, "bogus", T0, DAY)[0] is False
    for _ in range(10):
        eco.labor.labor_upgrade(U, "glove", T0, DAY)
    assert eco.labor.labor_state(U, T0, DAY)["glove"] <= lab.MAX_LEVEL


def test_state_does_not_create_rows(eco):
    s = eco.labor.labor_state(999, T0, DAY)
    assert s["balance"] == 0 and s["day_earned"] == 0
    for tbl in (
        "labor_upgrades",
        "labor_fatigue",
        "labor_pot",
        "labor_daily",
        "labor_totals",
        "labor_pending_ores",
        "labor_pending_relics",
    ):
        assert eco.db.conn.execute(f"SELECT COUNT(*) c FROM {tbl} WHERE user_id=999").fetchone()["c"] == 0


# ------------------------------ 画面 ------------------------------ #
class Resp:
    def __init__(self):
        self.edits, self.sent = [], []

    async def edit_message(self, **kw):
        self.edits.append(kw)

    async def send_message(self, *a, **kw):
        self.sent.append((a, kw))


def make_view(eco, monkeypatch=None, now=None):
    """作業画面。now を渡すと、画面を作る前に時刻をそこへ固定する（画面は作った時点の時刻で状態を読む）。"""
    bot = make_test_bot(repos=eco)
    if now is not None:
        freeze_time(monkeypatch, bot.services.clock, now)
    return labor_cog.LaborView(bot.services.labor, U, 0)


def test_panel_view_buttons_and_owner_check(eco):
    view = make_view(eco)
    labels = [c.label or "" for c in buttons(view)]
    assert len(labels) == len(view.children)  # 画面は、ボタンだけ
    assert labels[0] == "働く" and "休憩" not in labels and any("受け取る" in x for x in labels)
    assert sum("強化" in x for x in labels) == 2
    assert (
        button(view.children[0]).disabled is False and button(view.children[1]).disabled is True
    )  # 稼ぎが無いので、受け取れない
    assert labels[2] == "作業員" and all(c.disabled for c in buttons(view)[3:])  # 元手 0 では、強化できない
    stranger = SimpleNamespace(user=SimpleNamespace(id=U + 1), response=Resp())
    assert asyncio.run(view.interaction_check(as_interaction(stranger))) is False and stranger.response.sent


def test_panel_work_and_collect_update_message(eco):
    view = make_view(eco)
    it = SimpleNamespace(user=SimpleNamespace(id=U), response=Resp())
    asyncio.run(view._work(as_interaction(it)))
    assert it.response.edits and it.response.edits[-1]["embed"].title.startswith("⛏")
    day = view._svc.today_key()
    assert eco.labor.labor_state(U, 0, day)["pot"] == 5 and eco.wallet.balance(U) == 0
    asyncio.run(view._collect(as_interaction(it)))
    assert eco.wallet.balance(U) == 5 and eco.labor.labor_state(U, 0, day)["pot"] == 0
    embed = labor_cog.panel_embed(view.state)
    assert "疲労" in text(embed) and "今日の稼ぎ" in text(embed)


def test_ranking_total_today_and_my_rank(eco):
    no_crit = SimpleNamespace(random=lambda: 0.99)
    for uid, n in ((1, 3), (2, 9), (3, 5)):
        for i in range(n):
            eco.labor.labor_click(uid, T0 + i * 1.5, DAY, rng=no_crit)
    top = eco.labor.labor_top(2, None, 3)
    assert [r[1] for r in top["rows"]] == [2, 3] and top["rows"][0][0] == 1
    assert top["me"][0] == 2 and top["me"][3] == 3  # 3 番目の人が、2位
    assert eco.labor.labor_top(10, None, 1)["me"][0] == 3 and eco.labor.labor_top(10, None, 99)["me"] is None
    day_before = {r[1]: r[2] for r in eco.labor.labor_top(10, DAY)["rows"]}
    eco.labor.labor_click(1, T0 + 100, "2026-11-11")  # 別の日の稼ぎは、元の日の稼ぎとは別に記録される
    day_after = {r[1]: r[2] for r in eco.labor.labor_top(10, DAY)["rows"]}
    assert [r[1] for r in eco.labor.labor_top(10, DAY)["rows"]] == [2, 3, 1] and day_after[1] == day_before[1]
    assert [r[1] for r in eco.labor.labor_top(10, "2026-11-11")["rows"]] == [1]
    assert eco.labor.labor_top(10, "2030-01-01")["rows"] == []


def test_ranking_embed_shows_medals_and_my_rank_below_the_list():
    rows = [(i, 100 + i, 1_000 - i, 50) for i in range(1, 11)]
    e = labor_cog.ranking_embed({"rows": rows, "me": (14, 300, 90, 20)}, False)
    text = must(e.description)
    assert "🥇" in text and "🥉" in text and "あなた" in text and "通算" in must(e.title)
    assert "まだ、だれも" in must(labor_cog.ranking_embed({"rows": [], "me": None}, True).description)


# ------------------------------ 雇用（作業員） ------------------------------ #
H = 3600.0


def test_worker_numbers():
    assert lab.contract_fee("miner") == lab.CONTRACT_FEE["miner"] and lab.CONTRACT_DAYS == 1  # 契約は1日
    assert lab.slots(0) == 5 and lab.slots(99) == 10 and lab.dorm_cost(5) is None and lab.dorm_cost(0) == 2_000
    counts = {"miner": 2, "prospector": 1}
    assert lab.idle_rate(counts) == 2 * 1.0 + 8.25
    assert lab.idle_rate({**counts, "cook": 1}) == 10.25  # 賄い係は、作業員の稼ぎを増やさない
    assert lab.cook_recovery(0) == 0.0 and lab.cook_recovery(1) == pytest.approx(0.25)
    assert lab.cook_recovery(3) == pytest.approx(lab.COOK_RECOVERY_CAP)
    assert lab.idle_hours(0, 100 * H) == lab.STOCK_HOURS and lab.idle_hours(100, 50) == 0


def test_hire_costs_the_contract_fee_and_sets_a_one_day_term(eco):
    ok, why = eco.labor.labor_hire(U, "miner", T0, DAY)
    assert not ok and why.code == "labor_hire_insufficient_balance"
    eco.wallet.credit(U, 5_000, "テスト")
    assert eco.labor.labor_hire(U, "miner", T0, DAY) == (True, "")
    fee = lab.CONTRACT_FEE["miner"]
    assert eco.wallet.balance(U) == 5_000 - fee
    assert eco.labor.labor_hire(U, "miner", T0, DAY) == (True, "")
    assert eco.wallet.balance(U) == 5_000 - fee - fee  # 同じ種類でも、値段は変わらない
    assert eco.labor.labor_state(U, T0, DAY)["expires"]["miner"] == T0 + 86400
    assert eco.labor.labor_hire(U, "bogus", T0, DAY)[0] is False


def test_workers_earn_while_idle_only_inside_the_contract(eco):
    """放置しても稼げるのは、契約のあいだだけ（#464）。切れてからの無契約の時間は、稼ぎに数えない。"""
    eco.wallet.credit(U, 5_000, "テスト")
    eco.labor.labor_hire(U, "miner", T0, DAY)
    eco.labor.labor_hire(U, "miner", T0, DAY)  # 1時間 2ペリカ（作業員の稼ぎ）
    s = eco.labor.labor_state(U, T0 + 2 * H, DAY)
    assert s["rate"] == 2 and s["idle_pending"] == 4 and s["pot_total"] == 4
    assert eco.labor.labor_collect(U, T0 + 2 * H, DAY) == 4
    eco.labor.labor_collect(U, T0 + 2 * H, DAY)
    # 100時間後: 契約は T0+24H で切れているので、数える窓（直近 STOCK_HOURS）は まるごと無契約の時間。稼ぎは 0
    assert eco.labor.labor_collect(U, T0 + 100 * H, DAY) == 0
    s = eco.labor.labor_state(U, T0 + 100 * H, DAY)
    assert s["earned_total"] == 4  # 無契約の時間は、稼ぎに足されない
    assert s["workers"] == 2  # 自動更新オンなら、契約は いまから更新される
    assert eco.wallet.balance(U) == 5_000 - 800 + 4 - 800  # 更新料 2人分は、手元から引かれる


def test_idle_income_is_taxed_for_debt_and_counts_for_ranking(eco):
    eco.wallet.set_balance(U, 1_000, "テスト")
    eco.labor.labor_hire(U, "miner", T0, DAY)
    eco.wallet.set_balance(U, -2_000, "テスト")
    eco.labor.labor_collect(U, T0 + 10 * H, DAY)
    assert eco.debt.debt(U) < 2_000 and eco.labor.labor_top(10, None)["rows"][0][1] == U


def test_slots_and_dorm(eco):
    eco.wallet.credit(U, 1_000_000, "テスト")
    for _ in range(5):
        assert eco.labor.labor_hire(U, "miner", T0, DAY)[0]
    ok, why = eco.labor.labor_hire(U, "miner", T0, DAY)
    assert not ok and why.code == "labor_slots_full"
    assert eco.labor.labor_dorm(U, T0, DAY) == (True, "") and eco.labor.labor_hire(U, "miner", T0, DAY)[0]
    for _ in range(4):
        eco.labor.labor_dorm(U, T0, DAY)
    ok_dorm, why_dorm = eco.labor.labor_dorm(U, T0, DAY)
    assert not ok_dorm and why_dorm.code == "labor_dorm_max"


def test_dismiss_frees_a_slot_without_refund(eco):
    eco.wallet.credit(U, 100_000, "テスト")
    for _ in range(5):
        eco.labor.labor_hire(U, "miner", T0, DAY)
    before = eco.wallet.balance(U)
    assert eco.labor.labor_dismiss(U, "miner", T0, DAY) == (True, "")
    assert eco.wallet.balance(U) == before and eco.labor.labor_hire(U, "prospector", T0, DAY)[0]
    assert eco.labor.labor_dismiss(U, "cook", T0, DAY)[0] is False


def test_cook_speeds_up_fatigue_recovery_up_to_cap(eco):
    eco.wallet.credit(U, 100_000, "テスト")
    click(eco, 10, start=T0)
    f0 = eco.labor.labor_state(U, T0 + 20, DAY)["fatigue"]
    f_plain = eco.labor.labor_state(U, T0 + 20 + 600, DAY)["fatigue"]
    eco.labor.labor_hire(U, "cook", T0 + 20, DAY)
    f_cook1 = eco.labor.labor_state(U, T0 + 20 + 600, DAY)["fatigue"]
    assert f_cook1 < f_plain < f0
    # 上限キャップの確認（3人以上積んでも COOK_RECOVERY_CAP で止まる）
    assert lab.cook_recovery(3) == lab.COOK_RECOVERY_CAP and lab.cook_recovery(10) == lab.COOK_RECOVERY_CAP
    # 発掘品の運ボーナスも LUCK_CAP で止まる
    assert lab.total_luck(0, 0.1) == pytest.approx(0.1) and lab.total_luck(0, 9.0) == lab.LUCK_CAP


def test_hire_tab_buttons_hire_and_dismiss_through_the_panel(eco):
    eco.wallet.credit(U, 5_000, "テスト")
    view = make_view(eco)
    it = SimpleNamespace(user=SimpleNamespace(id=U), response=Resp(), data={})
    asyncio.run(view._goto("hire")(as_interaction(it)))
    assert view.tab == "hire" and it.response.edits[-1]["embed"].title.startswith("👷")
    labels = [c.label for c in buttons(view) if c.label]
    assert any("鉱夫" in x for x in labels) and any("寮を強化" in x for x in labels)
    assert not any("賃金" in x for x in labels)  # 賃金（待遇）の設定は、なくなった
    assert "賃金" not in text(labor_cog.hire_embed(view.state))
    assert not [c for c in view.children if isinstance(c, labor_cog.discord.ui.Select)]  # まだ、誰もいない
    asyncio.run(view._hirer("miner")(as_interaction(it)))
    assert eco.labor.labor_state(U, 0, view._svc.today_key())["miner"] == 1
    selects = [c for c in view.children if isinstance(c, labor_cog.discord.ui.Select)]
    assert len(selects) == 1 and selects[0].options[0].value == "miner"
    it.data = {"values": ["miner"]}
    asyncio.run(view._dismiss(as_interaction(it)))
    assert eco.labor.labor_state(U, 0, view._svc.today_key())["miner"] == 0
    asyncio.run(view._goto("work")(as_interaction(it)))
    assert button(view.children[0]).label == "働く"


def test_hire_embed_shows_prices_slots_and_pending(eco):
    eco.wallet.credit(U, 5_000, "テスト")
    eco.labor.labor_hire(U, "miner", T0, DAY)
    state = eco.labor.labor_state(U, T0 + 3 * H, DAY)
    d = text(labor_cog.hire_embed(state))
    assert (
        "1 / 5人" in d and "鉱夫" in d and str(lab.CONTRACT_FEE["miner"]) in d and "時給 1/時" in d and "自動更新" in d
    )
    assert state["pot_total"] == 3 and "3" in text(labor_cog.panel_embed(state))


def test_fatigue_label_and_no_hints(eco):
    assert labor_cog.fatigue_label(0) == "元気" and labor_cog.fatigue_label(90) == "ぐったり"
    assert not hasattr(labor_cog, "next_goal")  # 画面に、ヒントは出さない
    eco.wallet.credit(U, 1_000, "テスト")
    assert "💡" not in text(labor_cog.panel_embed(eco.labor.labor_state(U, T0, DAY)))


# ------------------------------ 栄養ドリンコ ------------------------------ #
def buy_drink(eco, qty=1):
    from domain import shop

    it = shop.BY_ID[shop.LABOR_DRINK]
    return eco.shop.purchase(U, it.id, shop.label(it), it.price, it.unique, qty)


def test_drink_is_a_shop_item_and_recovers_fatigue(eco):
    from domain import shop

    item = shop.BY_ID[shop.LABOR_DRINK]
    assert item.price == 300 and item.kind == shop.CONSUMABLE and shop.LABOR_DRINK in shop.AUTO_USED
    click(eco, 25)
    now = T0 + 25 * 1.5
    ok, why = eco.labor.labor_drink(U, now, DAY)
    assert not ok and why.code == "labor_no_drink"  # 買っていない
    eco.wallet.credit(U, 1_000, "テスト")
    assert buy_drink(eco, 3).ok
    assert eco.labor.labor_state(U, now, DAY)["drinks"] == 3
    before = eco.labor.labor_state(U, now, DAY)["fatigue"]
    assert before > 40 and eco.labor.labor_drink(U, now, DAY) == (True, "")
    assert eco.labor.labor_state(U, now, DAY)["fatigue"] == pytest.approx(max(0.0, before - lab.DRINK_RECOVER))
    assert eco.labor.labor_state(U, now, DAY)["drinks"] == 2


def test_drink_is_not_wasted_when_not_tired(eco):

    eco.wallet.credit(U, 1_000, "テスト")
    buy_drink(eco, 1)
    ok_drink, why_drink = eco.labor.labor_drink(U, T0, DAY)
    assert not ok_drink and why_drink.code == "labor_not_tired"
    assert eco.labor.labor_state(U, T0, DAY)["drinks"] == 1  # 減らない


def test_drink_button_in_the_panel(eco):
    view = make_view(eco)
    drink = next(c for c in buttons(view) if c.emoji and str(c.emoji) == "🥤")
    assert drink.disabled and "ショップ" in must(drink.label)  # 持っていない
    eco.wallet.credit(U, 1_000, "テスト")
    buy_drink(eco, 2)
    now = view._svc.clock.now_ts()
    for i in range(30):  # 画面は、いまの時刻で読むので、いまの時刻で押す
        eco.labor.labor_click(U, now - 60 + i * 1.5, view._svc.today_key())
    view.refresh()
    drink = next(c for c in buttons(view) if c.emoji and str(c.emoji) == "🥤")
    assert drink.label == "栄養ドリンコ ×2"
    it = SimpleNamespace(user=SimpleNamespace(id=U), response=Resp(), data={})
    asyncio.run(view._drink(as_interaction(it)))
    assert eco.labor.labor_state(U, now, view._svc.today_key())["drinks"] == 1 and it.response.edits
    assert "回復" in it.response.edits[-1]["embed"].description


# ------------------------------ 契約（7日・自動更新） ------------------------------ #
W = lab.CONTRACT_DAYS * 86400.0
FEE = lab.CONTRACT_FEE  # 契約料（種類ごと）


def worker(i, kind, expires):
    return {"id": i, "kind": kind, "expires_at": expires}


def test_settle_plan_no_renewals_needed():
    plan = lab.settle_plan([worker(1, "miner", T0 + W)], True, T0, T0 + 2 * H, 0, 0)
    assert plan == {
        "gain": 2,
        "ores": {},
        "relics": {},
        "finds": [],
        "pot_spent": 0,
        "balance_spent": 0,
        "renewed": [],
        "removed": [],
    }


def test_settle_plan_renews_from_pot_then_balance():
    now = T0 + 5 * H
    w = [worker(1, "miner", T0 + H)]  # 契約は、1時間で切れた
    plan = lab.settle_plan(w, True, T0, now, 0, 0)  # 払えない（手元 0。切れるまでの稼ぎ 1 が原資に入っても、足りない）
    assert plan["removed"] == [1] and plan["renewed"] == [] and plan["gain"] == 1  # 切れるまでの1時間分だけ稼いだ
    paid_pot = lab.settle_plan(
        [worker(1, "miner", T0 + H), worker(2, "miner", T0 + 9 * H)],
        True,
        T0,
        now,
        FEE["miner"],
        0,
    )
    assert paid_pot["renewed"] == [(1, now + W)] and paid_pot["pot_spent"] == FEE["miner"]
    assert paid_pot["balance_spent"] == 0
    paid_bal = lab.settle_plan(w, True, T0, now, 100, 1_000)
    assert (
        paid_bal["pot_spent"] == 101 and paid_bal["balance_spent"] == FEE["miner"] - 101
    )  # 切れるまでの1時間の稼ぎ 1 も、更新原資に数える（#464）
    assert paid_bal["removed"] == []


def test_settle_plan_renew_off_removes_expired_workers():
    plan = lab.settle_plan([worker(1, "excavator", T0 + H)], False, T0, T0 + 4 * H, 9_999, 9_999)
    assert plan["removed"] == [1] and plan["pot_spent"] == 0 and plan["balance_spent"] == 0 and plan["gain"] == 3


def test_workers_leave_when_contract_ends_and_nothing_pays_for_renewal(eco):
    eco.wallet.credit(U, FEE["miner"], "テスト")
    eco.labor.labor_hire(
        U, "miner", T0, DAY
    )  # 手元は 0。契約が切れるまで、見に来なかった（稼ぎは、24時間分しか数えない）
    now = T0 + W + H
    s = eco.labor.labor_state(U, now, DAY)
    assert s["miner"] == 0 and s["renew_fee"] == 0  # 契約料を払えないので、退職
    eco.labor.labor_collect(U, now, DAY)
    assert eco.labor.labor_state(U, now, DAY)["workers"] == 0


def test_auto_renew_pays_from_the_pot_when_you_visit_regularly(eco, monkeypatch):
    monkeypatch.setitem(lab.WORKER_RATE, "miner", 35)  # 契約料を稼ぎで払える数字にして、仕組みだけを確かめる
    fee = FEE["miner"]
    eco.wallet.credit(U, 5_000, "テスト")
    eco.labor.labor_hire(U, "miner", T0, DAY)  # 1時間 35（1日で 840）
    for k in range(1, 8):  # 3時間ごとに見に来る（クリックでも、決算される）
        eco.labor.labor_click(U, T0 + k * 3 * H, DAY)
    balance_before = eco.wallet.balance(U)
    now = T0 + W + H  # 契約が切れた直後
    after = eco.labor.labor_state(U, now, DAY)
    assert after["miner"] == 1 and after["expires"]["miner"] == now + W and after["renew_fee"] == fee
    got = eco.labor.labor_collect(U, now, DAY)
    assert got > 0 and eco.wallet.balance(U) == balance_before + got  # 契約料は、稼ぎから引かれた（手元は減らない）
    assert got < 840 + 100  # 1日分の稼ぎ（840 + クリック）から、契約料が引かれて、残りが入る
    assert not any(
        "契約の更新" in r["reason"] for r in eco.db.conn.execute("SELECT reason FROM ledger WHERE user_id=?", (U,))
    )


def test_renewal_fee_comes_from_balance_when_the_pot_is_empty(eco):
    fee = FEE["excavator"]
    eco.wallet.credit(U, 5_000 + fee, "テスト")
    eco.labor.labor_hire(U, "excavator", T0, DAY)  # 手元に 5,000 残る
    now = T0 + W + H  # 契約が切れるまで、見に来なかった（pot は 0）
    eco.labor.labor_collect(U, now, DAY)
    assert eco.labor.labor_state(U, now, DAY)["excavator"] == 1
    assert eco.wallet.balance(U) == 5_000 - fee + int(
        3.75 * 23
    )  # 手元から契約料が引かれる。稼ぎは 契約内の23時間分（窓にかかる分）だけで、それが更新料に充てられる（#464）
    assert any(
        "契約の更新" in r["reason"] for r in eco.db.conn.execute("SELECT reason FROM ledger WHERE user_id=?", (U,))
    )


def test_renew_toggle_off_lets_contract_lapse(eco):
    eco.wallet.credit(U, 2_000, "テスト")
    eco.labor.labor_hire(U, "miner", T0, DAY)
    assert eco.labor.labor_state(U, T0, DAY)["renew"] == 1
    assert eco.labor.labor_set_renew(U, False, T0 + H, DAY) == (True, "")
    assert eco.labor.labor_state(U, T0 + H, DAY)["renew"] == 0
    assert eco.labor.labor_state(U, T0 + W + 2 * H, DAY)["miner"] == 0  # 切れて、更新されずに退職


def test_dismiss_removes_the_earliest_expiring_worker(eco):
    eco.wallet.credit(U, 5_000, "テスト")
    eco.labor.labor_hire(U, "miner", T0, DAY)
    eco.labor.labor_hire(U, "miner", T0 + 3 * 86400, DAY)
    assert eco.labor.labor_dismiss(U, "miner", T0 + 3 * 86400, DAY) == (True, "")
    assert eco.labor.labor_state(U, T0 + 3 * 86400, DAY)["expires"]["miner"] == T0 + 3 * 86400 + W  # 古い契約から消える


@pytest.mark.real_scope
def test_old_count_columns_migrate_to_contracts(tmp_path):
    import sqlite3

    from infra.db import schema

    path = str(tmp_path / "v0_counts.db")
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    schema.create_v1_missing_tables(c)
    for col in ("apprentice", "miner", "craftsman", "foreman"):
        c.execute(f"ALTER TABLE labor ADD COLUMN {col} INTEGER NOT NULL DEFAULT 0")
    c.execute("ALTER TABLE labor_workers ADD COLUMN legacy INTEGER NOT NULL DEFAULT 0")
    c.execute("INSERT INTO users (guild_id, user_id, balance, created_at) VALUES (10, ?, 1000, ?)", (U, T0))
    c.execute("INSERT INTO labor (guild_id, user_id, apprentice, miner) VALUES (10, ?, 2, 1)", (U,))
    schema._migrate_labor_counts(c, T0)
    schema._migrate_labor_counts(c, T0)  # 二度動かしても、増えない
    assert c.execute("SELECT apprentice+miner FROM labor WHERE user_id=?", (U,)).fetchone()[0] == 0
    c.commit()
    c.close()

    reopened = open_repositories(path).for_guild(10)
    s = reopened.labor.labor_state(U, T0, DAY)
    # v32 で旧作業員は返金クリアされる
    assert s["workers"] == 0
    assert reopened.wallet.balance(U) == 1000 + 2 * 150 + 520
    assert (
        reopened.db.conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='labor'").fetchone()
        is None
    )


# ------------------------------ 鉱石 ------------------------------ #
class Fixed(random.Random):
    """random() が、決めた値を順に返す（尽きたら 1.0 = 何も出ない）。"""

    def __init__(self, *vals):
        super().__init__()
        self.vals = list(vals)

    def random(self):
        return self.vals.pop(0) if self.vals else 1.0


def test_ore_numbers_are_a_losing_bet_on_average(monkeypatch):
    monkeypatch.undo()  # 本物の作業員の稼ぎ・鉱石の数字で確かめる
    week_hours = lab.STOCK_HOURS * lab.CONTRACT_DAYS
    # 鉱夫・鉱脈師はペリカ期待値 ~100.0〜100.5%（インフレ抑制）
    for kind in ("miner", "prospector"):
        mean = (lab.WORKER_RATE[kind] + lab.ore_ev(kind)) * week_hours
        assert 0.995 * lab.CONTRACT_FEE[kind] <= mean <= 1.01 * lab.CONTRACT_FEE[kind]
    # 発掘師はペリカ収支が ~80%（発掘品の対価としてペリカを消費する吐き口）
    exc_mean = (lab.WORKER_RATE["excavator"] + lab.ore_ev("excavator")) * week_hours
    assert 0.78 * lab.CONTRACT_FEE["excavator"] <= exc_mean <= 0.85 * lab.CONTRACT_FEE["excavator"]
    # 賄い係は掘らない
    assert lab.WORKER_RATE["cook"] == 0 and lab.ore_ev("cook") == 0


def test_roll_ores_follows_the_table_and_foreman_luck():
    assert _REAL_ROLL("miner", 3, 0.0, Fixed()) == {}  # 全部外れ
    # 銅の区間は [0, p)。最初の抽選だけ当たり、あとは外れ
    copper_p = lab.ORES[0][3] * lab.ORE_POWER["miner"]
    assert _REAL_ROLL("miner", 3, 0.0, Fixed(copper_p * 0.5)) == {"copper": 1}
    just_over = copper_p * 1.01  # 銅を超えて、銀の区間に入る
    assert _REAL_ROLL("miner", 1, 0.0, Fixed(just_over)) == {"silver": 1}
    assert _REAL_ROLL("miner", 1, 0.5, Fixed(just_over)) == {"copper": 1}  # 運がいいと、同じ値でも銅に収まる
    assert _REAL_ROLL("cook", 99, 0.5, Fixed(0.0)) == {}  # 賄い係は掘らない
    legend = _REAL_ROLL(
        "prospector", 1, 0.0, Fixed(sum(o[3] for o in lab.ORES[:-3]) * lab.ORE_POWER["prospector"] + 1e-9)
    )
    assert legend == {"legend": 1}
    vein = _REAL_ROLL(
        "prospector", 1, 0.0, Fixed(sum(o[3] for o in lab.ORES[:-2]) * lab.ORE_POWER["prospector"] + 1e-9)
    )
    assert vein == {"vein": 1}  # 🌋大鉱脈（#365）
    assert lab.ore_gain({"gold": 2, "diamond": 1}) == 2 * lab.ORE_VALUE["gold"] + lab.ORE_VALUE["diamond"]


def test_settle_plan_adds_ore_value_to_the_gain(monkeypatch):
    monkeypatch.setattr(lab, "roll_ores", _REAL_ROLL)
    rng = Fixed(0.0, 0.0)  # 2時間とも、銅
    plan = lab.settle_plan([worker(1, "miner", T0 + W)], True, T0, T0 + 2 * H, 0, 0, rng)
    assert plan["ores"] == {"copper": 2} and plan["gain"] == int(1.0 * 2) + 2 * lab.ORE_VALUE["copper"]


def test_ores_pile_up_until_collected_and_are_reported(eco, monkeypatch):
    monkeypatch.setattr(lab, "roll_ores", lambda kind, h, luck, rng: {"copper": 2, "diamond": 1} if h > 0 else {})
    eco.wallet.credit(U, 5_000, "テスト")
    eco.labor.labor_hire(U, "miner", T0, DAY)
    s1 = eco.labor.labor_state(U, T0 + H, DAY)
    assert s1["ores"] == {}  # 見込みでは、掘らない
    eco.labor.labor_click(U, T0 + H, DAY)  # 触れると決算される
    s2 = eco.labor.labor_state(U, T0 + H, DAY)
    assert s2["ores"] == {"copper": 2, "diamond": 1}
    ores = 2 * lab.ORE_VALUE["copper"] + lab.ORE_VALUE["diamond"]
    assert s2["pot_total"] >= ores + 1
    got = eco.labor.labor_collect(U, T0 + H, DAY, detail=True)
    assert got["ores"] == {"copper": 2, "diamond": 1} and got["amount"] >= ores
    assert eco.labor.labor_state(U, T0 + H, DAY)["ores"] == {}


def test_collect_announces_big_ores_publicly(eco, monkeypatch):
    monkeypatch.setattr(lab, "roll_ores", lambda kind, h, luck, rng: {"copper": 1, "diamond": 1} if h > 0 else {})
    eco.wallet.credit(U, 5_000, "テスト")
    eco.labor.labor_hire(U, "miner", T0, DAY)
    view = make_view(eco)
    sent = []

    async def send(content, **kw):
        sent.append(content)

    it = SimpleNamespace(
        user=SimpleNamespace(id=U, mention="<@1>"), response=Resp(), data={}, followup=SimpleNamespace(send=send)
    )
    freeze_time(monkeypatch, view._svc.clock, T0 + H)
    asyncio.run(view._collect(as_interaction(it)))
    assert sent and "ダイヤ" in sent[0] and "銅" not in sent[0]
    assert "掘り出し" in it.response.edits[-1]["embed"].description


# ------------------------------ 旧契約の返金 ------------------------------ #
def test_old_contracts_are_refunded_and_cancelled_once_when_the_legacy_column_is_added(tmp_path):
    path = str(tmp_path / "old.db")
    e = open_repositories(path)
    e.wallet.set_balance(U, 10_000, "テスト")
    e.db.conn.executemany(
        "INSERT INTO labor_workers (guild_id, user_id, kind, expires_at) VALUES (0, ?, ?, ?)",
        [(U, "craftsman", T0 + 86400), (U, "apprentice", T0 + 86400), (U, "foreman", T0 + 86400)],
    )
    e.db.conn.execute("PRAGMA user_version = 31")
    e.db.conn.commit()
    e.db.conn.close()

    again = open_repositories(path)  # v31 -> v32: 旧契約の契約料が返金され、解約される
    expected = 1160 + 150 + 640
    assert again.wallet.balance(U) == 10_000 + expected
    assert again.labor.labor_state(U, T0, DAY)["workers"] == 0
    assert any(
        "契約料の返金" in r["reason"] and r["delta"] == expected
        for r in again.db.conn.execute("SELECT reason, delta FROM ledger WHERE user_id=?", (U,))
    )
    assert again.labor.labor_hire(U, "miner", T0, DAY)[0]  # 新役職を雇い直せる
    third = open_repositories(path)  # 次の起動では、新しい契約は返金されない
    assert (
        third.labor.labor_state(U, T0, DAY)["miner"] == 1
        and third.wallet.balance(U) == 10_000 + expected - FEE["miner"]
    )


# ------------------------------ 帝愛のピンハネ ------------------------------ #
def test_teiai_skims_the_labor_earnings_when_collected(eco, monkeypatch):
    monkeypatch.setattr(teiai, "LABOR_SKIM_RATE", 0.10)
    eco.wallet.set_balance(U, 0, "テスト")
    click(eco, 10)
    pot = eco.labor.labor_state(U, T0 + 100, DAY)["pot_total"]
    assert pot > 0
    got = eco.labor.labor_collect(U, T0 + 100, DAY, detail=True)
    skim = int(pot * 0.10)
    assert got["skimmed"] == skim and got["amount"] == pot - skim
    assert eco.wallet.balance(U) == pot - skim  # 手元に入るのは、ピンハネの残り
    assert any(
        "慈善団体への寄付（地下作業" in r["reason"]
        for r in eco.db.conn.execute("SELECT reason FROM ledger WHERE user_id=?", (U,))
    )


def test_labor_skim_goes_to_the_teiai_bank(eco, monkeypatch):
    monkeypatch.setattr(teiai, "LABOR_SKIM_RATE", 0.10)
    assert eco.bank.house_account() == {"balance": 0, "skimmed": 0}
    click(eco, 20)
    got = eco.labor.labor_collect(U, T0 + 100, DAY, detail=True)
    assert got["skimmed"] > 0
    assert eco.bank.house_account() == {"balance": 0, "skimmed": 0}  # 帝愛物産プールには入らない
    s1 = eco.bank.bank_status(eco.db.now_ts())
    assert s1["cash"] + s1["thermostat"]["burned"] == pytest.approx(got["skimmed"])  # サーモスタット経由で帝愛銀行へ
    click(eco, 20, start=T0 + 200)
    again = eco.labor.labor_collect(U, T0 + 400, DAY, detail=True)
    s2 = eco.bank.bank_status(eco.db.now_ts())
    assert s2["cash"] + s2["thermostat"]["burned"] == pytest.approx(got["skimmed"] + again["skimmed"])
    assert eco.bank.house_account() == {"balance": 0, "skimmed": 0}


def test_the_skim_applies_to_everyone_and_the_debt_withholding_takes_its_share_of_the_rest(eco, monkeypatch):
    monkeypatch.setattr(teiai, "LABOR_SKIM_RATE", 0.10)
    with eco.db.tx():
        set_test_balance(eco, U, 0)
        set_test_debt(eco, U, 1000)
    click(eco, 20)
    pot = eco.labor.labor_state(U, T0 + 100, DAY)["pot_total"]
    debt_before = eco.debt.debt(U)
    got = eco.labor.labor_collect(U, T0 + 100, DAY, detail=True)
    net = pot - int(pot * 0.10)
    assert got["amount"] == net
    assert eco.debt.debt(U) == debt_before - int(net * teiai.REPAY_RATE)  # 借金の天引きは、ピンハネの残りにかかる


def test_the_default_skim_is_one_percent_and_the_screens_call_it_a_charity_donation(eco, monkeypatch):
    monkeypatch.setattr(teiai, "LABOR_SKIM_RATE", 0.01)
    assert teiai.labor_skim(10_000) == 100
    monkeypatch.setattr(lab, "roll_ores", lambda kind, h, luck, rng: {"diamond": 1} if h > 0 else {})
    eco.wallet.credit(U, 5_000, "テスト")
    eco.labor.labor_hire(U, "miner", T0, DAY)
    view = make_view(eco)
    assert "総寄付金額" in must(labor_cog.panel_embed(eco.labor.labor_state(U, T0, DAY)).footer.text)
    sent = []

    async def send(content, **kw):
        sent.append(content)

    it = SimpleNamespace(
        user=SimpleNamespace(id=U, mention="<@1>"), response=Resp(), data={}, followup=SimpleNamespace(send=send)
    )
    freeze_time(monkeypatch, view._svc.clock, T0 + H)
    asyncio.run(view._collect(as_interaction(it)))
    desc = it.response.edits[-1]["embed"].description
    assert "慈善団体に寄付されます" in desc and str(lab.ORE_VALUE["diamond"] // 100) in desc  # ダイヤの1%


def test_cheap_coal_shows_up_often_for_every_worker_and_ignores_power_and_luck():
    assert lab.COAL_P >= 0.3 and lab.ORE_VALUE["coal"] <= 5
    for kind in ("miner", "prospector", "excavator"):
        any_per_hour = lab.COAL_P + sum(p * lab.ORE_POWER[kind] for o, _, _, p, v in lab.ORES if o not in lab.FLAT)
        assert any_per_hour >= 0.4  # 1時間に、4割以上の確率で、何か掘れる
    rng = random.Random(3)
    for kind in ("miner", "prospector"):
        n = 4000
        coal = sum(_REAL_ROLL(kind, 1, 0.0, rng).get("coal", 0) for _ in range(n)) / n
        assert abs(coal - lab.COAL_P) < 0.03  # 作業員の種類で変わらない
    boosted = sum(_REAL_ROLL("miner", 1, 2.0, rng).get("coal", 0) for _ in range(4000)) / 4000
    assert abs(boosted - lab.COAL_P) < 0.03  # 運でも変わらない
    assert _REAL_ROLL("cook", 50, 0.0, rng) == {}  # 賄い係は、掘らない
    assert list(lab.ORE_VALUE)[:1] == ["copper"] and lab.ORE_VALUE["coal"] < lab.ORE_VALUE["copper"]


def test_ore_text_lists_the_most_valuable_first():
    text = labor_cog.ore_text({"coal": 5, "diamond": 1, "copper": 2})
    assert text.index("ダイヤ") < text.index("銅") < text.index("石炭")


def test_uncollected_shows_how_much_of_it_the_workers_earned(eco, monkeypatch):
    from cogs.labor.cog import hire_embed, panel_embed

    monkeypatch.setattr(lab, "roll_ores", lambda kind, h, luck, rng: {"copper": 2} if kind == "miner" and h > 0 else {})
    eco.wallet.credit(U, 10_000, "テスト")
    eco.labor.labor_hire(U, "miner", T0, DAY)
    eco.labor.labor_click(U, T0 + 2 * H, DAY)  # 触れると決済される（クリックの稼ぎも、未受け取りに入る）
    state = eco.labor.labor_state(U, T0 + 2 * H, DAY)
    assert 0 < state["pot_workers_total"] < state["pot_total"]  # 作業員の分は、全体の一部
    worker_part = state["pot_workers_total"]
    for embed in (panel_embed(state), hire_embed(state)):
        field = next(f for f in embed.fields if f.name == "🎒 未受け取り")
        assert f"うち作業員 {worker_part:,}ペリカ" in must(field.value)
    eco.labor.labor_collect(U, T0 + 2 * H, DAY)
    after = eco.labor.labor_state(U, T0 + 2 * H, DAY)
    assert after["pot_workers_total"] == 0  # 受け取ると、0 に戻る


def test_uncollected_hides_the_worker_part_when_there_are_no_workers(eco):
    from cogs.labor.cog import panel_embed

    state = eco.labor.labor_state(U, T0, DAY)
    field = next(f for f in panel_embed(state).fields if f.name == "🎒 未受け取り")
    assert "作業員" not in must(field.value)


def test_finds_are_logged_with_time_and_worker_and_shown_without_coal(eco, monkeypatch):
    from cogs.labor.cog import panel_embed

    monkeypatch.setattr(
        lab, "roll_ores", lambda kind, h, luck, rng: {"copper": 1, "coal": 3, "diamond": 1} if h > 0 else {}
    )
    eco.wallet.credit(U, 10_000, "テスト")
    eco.labor.labor_hire(U, "miner", T0, DAY)
    eco.labor.labor_click(U, T0 + 3 * H, DAY)  # 触れると決済される
    finds = eco.labor.labor_state(U, T0 + 3 * H, DAY)["finds"]
    assert sorted(f["ore"] for f in finds) == ["copper", "diamond"]  # 石炭は出さない
    assert all(T0 < f["at"] <= T0 + 3 * H and f["kind"] == "miner" for f in finds)  # 時刻は、働いた時間のあいだ
    assert eco.labor.labor_state(U, T0 + 3 * H, DAY)["finds"] == finds  # 読むだけでは増えない
    field = next(
        f for f in panel_embed(eco.labor.labor_state(U, T0 + 3 * H, DAY)).fields if must(f.name).startswith("📜")
    )
    assert "鉱夫" in must(field.value) and "ダイヤ" in must(field.value) and "石炭" not in must(field.value)
    # 旧役職（craftsman 等）の未回収掘り出し履歴が残っていても KeyError にならない
    legacy_text = labor_cog.finds_text([{"at": T0 + H, "kind": "craftsman", "ore": "diamond"}])
    assert "職人" in legacy_text and "ダイヤ" in legacy_text
    eco.labor.labor_collect(U, T0 + 3 * H, DAY)
    assert eco.labor.labor_state(U, T0 + 3 * H, DAY)["finds"] == []  # 受け取ると、画面には出なくなる


def test_finds_log_keeps_only_the_latest_entries(eco, monkeypatch):
    monkeypatch.setattr(lab, "roll_ores", lambda kind, h, luck, rng: {"copper": 1} if h > 0 else {})
    monkeypatch.setattr(type(eco.labor), "FINDS_KEEP", 5)
    eco.wallet.credit(U, 50_000, "テスト")
    eco.labor.labor_hire(U, "miner", T0, DAY)
    for i in range(1, 9):
        eco.labor.labor_click(U, T0 + i * H, DAY)
        eco.labor.labor_collect(U, T0 + i * H, DAY)
    count = eco.db.conn.execute("SELECT COUNT(*) FROM labor_finds WHERE user_id=?", (U,)).fetchone()[0]
    assert count == 5


# ----------------------------- 押した記録（自動操作の確認用） ----------------------------- #
def test_each_click_is_logged_per_hour_with_gap_statistics(eco):
    eco.wallet.credit(U, 1_000, "テスト")
    t = T0
    for gap in (3.0, 3.0, 3.0, 3.0):  # 機械のように、きっちり3秒おき
        eco.labor.labor_click(U, t, DAY)
        t += gap
    rows = eco.labor.labor_click_hours(U, T0 - 10)
    assert len(rows) == 1 and rows[0]["clicks"] == 4 and rows[0]["gaps"] == 3  # 最初の1回は、前の押下がない
    report = lab.click_report(rows)
    assert report["clicks"] == 4 and report["active_hours"] == 1
    assert report["rows"][0]["mean_gap"] == pytest.approx(3.0) and report["rows"][0]["cv"] == pytest.approx(
        0.0, abs=1e-6
    )
    assert report["rows"][0]["min_gap"] == pytest.approx(3.0)


def test_human_like_gaps_have_a_large_variation_and_rejected_clicks_are_not_logged(eco):
    eco.wallet.credit(U, 1_000, "テスト")
    t = T0
    for gap in (1.2, 4.0, 2.0, 9.0, 1.5, 6.0):
        eco.labor.labor_click(U, t, DAY)
        t += gap
    assert not eco.labor.labor_click(U, t - 6.0 + 0.2, DAY)["ok"]  # 直前の押下から0.2秒後の連打は、記録しない
    report = lab.click_report(eco.labor.labor_click_hours(U, T0 - 10))
    assert report["clicks"] == 6 and (report["rows"][0]["cv"] or 0) > 0.3


def test_click_report_finds_the_longest_unbroken_run_and_ignores_long_gaps():
    def hour(h, clicks=100):
        return {
            "hour": h,
            "clicks": clicks,
            "pay": 10,
            "gaps": clicks - 1,
            "sum_gap": 200.0,
            "sum_gap2": 400.0,
            "min_gap": 2.0,
        }

    report = lab.click_report([hour(1), hour(2), hour(3), hour(7), hour(8)])
    assert report["active_hours"] == 5 and report["longest_run"] == 3
    assert lab.click_report([])["longest_run"] == 0 and lab.click_report([])["rows"] == []


def test_click_log_keeps_working_across_hours(eco):
    eco.wallet.credit(U, 1_000, "テスト")
    eco.labor.labor_click(U, T0, DAY)
    eco.labor.labor_click(U, T0 + 3700, DAY)  # 次の時間
    rows = eco.labor.labor_click_hours(U, T0 - 10)
    assert [r["clicks"] for r in rows] == [1, 1] and rows[1]["hour"] == rows[0]["hour"] + 1
    assert eco.labor.labor_click_hours(U, T0 + 3700) == [rows[1]]  # since より前は出ない


# ----------------------------- 発掘員と発掘品（#24） ----------------------------- #
def test_contract_is_one_day_and_the_ore_numbers_scale_to_one_day(monkeypatch):
    monkeypatch.undo()  # 本物の作業員の稼ぎ・鉱石の数字で確かめる
    assert lab.CONTRACT_DAYS == 1 and lab.STOCK_HOURS == 24.0
    for kind in ("miner", "prospector"):
        mean = (lab.WORKER_RATE[kind] + lab.ore_ev(kind)) * 24
        assert 0.995 * lab.CONTRACT_FEE[kind] <= mean <= 1.01 * lab.CONTRACT_FEE[kind], kind


def test_ordinary_workers_find_relics_by_chance_and_the_foreman_does_not_dig():
    rng = random.Random(4)
    assert _REAL_RELICS("miner", 5000, 0.0, rng) == {}  # 鉱夫は発掘品を探さない
    assert _REAL_RELICS("cook", 5000, 0.0, rng) == {}  # 賄い係は探さない
    for kind in ("prospector", "excavator"):
        found = _REAL_RELICS(kind, 20000, 0.0, rng)
        assert found and all(i in {r[0] for r in lab.RELICS} for i in found), kind
    total = {k: sum(_REAL_RELICS(k, 60000, 0.0, rng).values()) for k in ("prospector", "excavator")}
    assert total["prospector"] < total["excavator"]  # 発掘師が最も見つけやすい
    per_hour = sum(r[3] for r in lab.RELICS) * lab.RELIC_POWER["excavator"]
    assert 0.002 < per_hour < 0.005  # 発掘師1人で、2週間に1つほど


def test_relic_table_is_ordered_by_rarity_and_price_range_is_the_list_band():
    ps = [r[3] for r in lab.RELICS]
    vs = [r[4] for r in lab.RELICS]
    assert ps == sorted(ps, reverse=True) and vs == sorted(vs)  # 珍しいほど価値が高い
    from domain import p2p, shop

    # 出品単価は固定の上限では切らず定価の5倍まで（#254。ペア上限は約定時に支払う側の運転資本で見る）
    top = max(shop.RELIC_VALUE, key=lambda key: shop.RELIC_VALUE[key])
    lo, hi = p2p.price_range("item", top, 1)
    assert hi == shop.RELIC_VALUE[top] * 5 and lo <= hi


def test_foreman_luck_raises_relic_chances_too():
    rng = random.Random(8)
    plain = sum(sum(_REAL_RELICS("excavator", 1, 0.0, rng).values()) for _ in range(200000))
    lucky = sum(sum(_REAL_RELICS("excavator", 1, 1.0, rng).values()) for _ in range(200000))
    assert lucky > plain * 1.5


def test_relics_pile_up_and_are_collected_into_the_inventory_even_with_no_pelica(eco, monkeypatch):
    monkeypatch.setattr(
        lab,
        "roll_relics",
        lambda kind, h, luck, rng: {"fossil": 2, "crown": 1} if kind == "miner" and h > 0 else {},
    )
    eco.wallet.credit(U, 5_000, "テスト")
    assert eco.labor.labor_hire(U, "miner", T0, DAY)[0]
    seen = eco.labor.labor_state(U, T0 + 3 * H, DAY)
    assert seen["relics"] == {}  # 見込みでは、見つけない
    eco.labor.labor_click(U, T0 + 3 * H, DAY)  # 触れると決済される
    held = eco.labor.labor_state(U, T0 + 3 * H, DAY)["relics"]
    assert held == {"relic_fossil": 2, "relic_crown": 1}
    got = eco.labor.labor_collect(U, T0 + 3 * H, DAY, detail=True)
    assert (
        got["relics"] == held
        and eco.shop.inventory(U)["relic_fossil"] == 2
        and eco.shop.inventory(U)["relic_crown"] == 1
    )
    assert eco.labor.labor_state(U, T0 + 3 * H, DAY)["relics"] == {}  # 受け取ったら、空
    finds = eco.labor.labor_state(U, T0 + 3 * H, DAY)["finds"]
    assert finds == []  # 受け取り済みなので、掘り出しの履歴には出ない


def test_relics_show_on_the_screens_and_a_big_relic_is_announced_publicly(eco, monkeypatch):
    monkeypatch.setattr(
        lab,
        "roll_relics",
        lambda kind, h, luck, rng: {"tear": 1, "fossil": 1} if kind == "excavator" and h > 0 else {},
    )
    eco.wallet.credit(U, 5_000, "テスト")
    eco.labor.labor_hire(U, "excavator", T0, DAY)
    eco.labor.labor_click(U, T0 + H, DAY)
    state = eco.labor.labor_state(U, T0 + H, DAY)
    assert "発掘品" in text(labor_cog.panel_embed(state)) and "竜の涙" in text(labor_cog.panel_embed(state))
    assert "発掘品" in text(labor_cog.hire_embed(state))
    assert "目安" in labor_cog.finds_text(state["finds"])
    view = make_view(eco)
    sent = []

    async def send(content, **kw):
        sent.append(content)

    it = SimpleNamespace(
        user=SimpleNamespace(id=U, mention="<@1>"), response=Resp(), data={}, followup=SimpleNamespace(send=send)
    )
    freeze_time(monkeypatch, view._svc.clock, T0 + H)
    asyncio.run(view._collect(as_interaction(it)))
    assert sent and "竜の涙" in sent[0] and "三葉虫" not in sent[0]  # 大当たりだけ、公開で知らせる
    assert "発掘品が持ち物に入りました" in it.response.edits[-1]["embed"].description


def test_collect_button_works_when_only_relics_are_waiting(eco, monkeypatch):
    monkeypatch.setattr(
        lab, "roll_relics", lambda kind, h, luck, rng: {"fossil": 1} if kind == "excavator" and h > 0 else {}
    )
    eco.wallet.credit(U, 5_000, "テスト")
    eco.labor.labor_hire(U, "excavator", T0, DAY)
    eco.labor.labor_click(U, T0 + H, DAY)
    eco.labor.labor_collect(U, T0 + H, DAY)  # クリックの稼ぎと、最初の発掘品を、先に受け取る
    eco.labor.labor_click(U, T0 + 3 * H, DAY)  # 触れると、次の分が決済される（発掘品が入る）
    with eco.db.tx():
        eco.db.conn.execute(
            "UPDATE labor_pot SET pot=0, pot_workers=0 WHERE guild_id=? AND user_id=?", (eco.labor.guild_id, U)
        )
    view = make_view(eco, monkeypatch, T0 + 3 * H)
    assert view.state["pot_total"] == 0 and view.state["relics"]  # お金はなく、発掘品だけがある
    assert must(button(view.children[1]).label).startswith("受け取る") and button(view.children[1]).disabled is False


def test_old_archaeologist_contracts_are_refunded_and_removed_once(eco):
    from infra.db import schema

    eco.wallet.credit(U, 1_000, "テスト")
    before = eco.wallet.balance(U)
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO labor_workers (guild_id, user_id, kind, expires_at) VALUES (?, ?, 'archaeologist', ?)",
            (eco.labor.guild_id, U, T0 + 86400),
        )
        schema._refund_archaeologists(eco.db.conn, T0)
        schema._refund_archaeologists(eco.db.conn, T0)  # 二度動かしても、増えない
    assert eco.wallet.balance(U) == before + schema.ARCHAEOLOGIST_FEE
    assert eco.labor.labor_state(U, T0, DAY)["workers"] == 0  # 状態を読んでも、落ちない
    assert any(
        "発掘員の廃止" in r["reason"] for r in eco.db.conn.execute("SELECT reason FROM ledger WHERE user_id=?", (U,))
    )


# ----------------------------- 寄付総額 ----------------------------- #
def test_donation_total_accumulates_across_collections_and_shows_on_the_screens(eco, monkeypatch):
    monkeypatch.setattr(teiai, "LABOR_SKIM_RATE", 0.10)  # 1回ごとに、はっきり出る率にする
    eco.wallet.credit(U, 5_000, "テスト")
    assert eco.labor.labor_state(U, T0, DAY)["donated"] == 0
    first = eco.labor.labor_collect(U, T0, DAY, detail=True)
    assert first["donated"] == 0  # まだ稼いでいない
    for k in range(40):
        eco.labor.labor_click(U, T0 + 5 + k * 2, DAY)
    one = eco.labor.labor_collect(U, T0 + 100, DAY, detail=True)
    assert one["skimmed"] > 0 and one["donated"] == one["skimmed"]
    for k in range(30):
        eco.labor.labor_click(U, T0 + 200 + k * 2, DAY)
    two = eco.labor.labor_collect(U, T0 + 300, DAY, detail=True)
    assert two["donated"] == one["skimmed"] + two["skimmed"]  # 合計が増えていく
    state = eco.labor.labor_state(U, T0 + 300, DAY)
    assert state["donated"] == two["donated"]
    assert state["donated_all"] >= two["donated"]  # サーバー全員の合計は、記録として残る（画面には出さない）


def test_collect_message_shows_the_donation_total_instead_of_the_rate(eco, monkeypatch):
    monkeypatch.setattr(teiai, "LABOR_SKIM_RATE", 0.10)
    eco.wallet.credit(U, 5_000, "テスト")
    for k in range(50):
        eco.labor.labor_click(U, T0 + k * 2, DAY)
    view = make_view(eco)
    it = SimpleNamespace(user=SimpleNamespace(id=U, mention="<@1>"), response=Resp(), data={}, followup=None)
    freeze_time(monkeypatch, view._svc.clock, T0 + 200)
    asyncio.run(view._collect(as_interaction(it)))
    desc = it.response.edits[-1]["embed"].description
    assert "慈善団体に寄付されます" in desc and "寄付総額" not in desc and "稼ぎの" not in desc


def test_the_wage_setting_is_gone_and_workers_do_not_quit(eco):
    """待遇（標準 / 低賃金）の設定と、辞める仕組みは、なくなった。作業員は、契約が切れて更新できないときだけ、いなくなる。"""
    assert not hasattr(lab, "WAGES") and not hasattr(lab, "WAGE_MULT") and not hasattr(lab, "QUIT_PER_DAY")
    assert not hasattr(eco.labor, "labor_set_wage")
    eco.wallet.credit(U, 5_000, "テスト")
    for kind in ("miner", "prospector", "excavator"):
        eco.labor.labor_hire(U, kind, T0, DAY)
    plan = lab.settle_plan([worker(1, "miner", T0 + W)], True, T0, T0 + 10 * H, 0, 0, random.Random(1))
    assert "quit" not in plan
    assert eco.labor.labor_state(U, T0 + 10 * H, DAY)["workers"] == 3  # 契約のあいだは、必ず残る


def test_opening_the_workplace_again_deletes_the_previous_panel(eco, monkeypatch):
    deleted, n = [], iter(range(100, 200))

    class Partial:
        def __init__(self, cid):
            self.cid = cid

        def get_partial_message(self, mid):
            return SimpleNamespace(delete=lambda: self._del(mid))

        async def _del(self, mid):
            deleted.append((self.cid, mid))

    class It:
        guild_id, user = 0, SimpleNamespace(id=U)

        def __init__(self):
            self.response = SimpleNamespace(send_message=self._send)
            self.mid = next(n)

        async def _send(self, **kw):
            pass

        async def original_response(self):
            return SimpleNamespace(channel=SimpleNamespace(id=7), id=self.mid)

    bot = make_test_bot(repos=eco)
    bot.get_partial_messageable = Partial
    cog = make_labor_cog(bot)
    first, second = It(), It()
    asyncio.run(invoke(cog.work, cog, first))
    assert deleted == []
    asyncio.run(invoke(cog.work, cog, second))
    assert deleted == [(7, first.mid)]  # 前に開いた作業場だけが消える


def test_merge_select_appears_only_with_ten_and_merges(eco):
    def give_relic(n):
        with eco.db.tx():
            eco.db.conn.execute(
                "INSERT INTO inventory (guild_id, user_id, item_id, qty) VALUES (?, ?, 'relic_fossil', ?) "
                "ON CONFLICT(guild_id, user_id, item_id) DO UPDATE SET qty = ?",
                (eco.labor.guild_id, U, n, n),
            )

    import discord

    give_relic(9)
    assert not any(isinstance(c, discord.ui.Select) for c in make_view(eco).children)
    give_relic(10)
    view = make_view(eco)
    select = next(c for c in view.children if isinstance(c, discord.ui.Select))
    assert "★" in select.options[0].label
    it = SimpleNamespace(user=SimpleNamespace(id=U), response=Resp(), data={"values": ["relic_fossil"]})
    asyncio.run(view._merge(as_interaction(it)))
    assert eco.relics.relic_stock(U) == {"relic_fossil_s1": 1}
    assert "合体した" in it.response.edits[-1]["embed"].description


def test_tools_go_up_to_level_ten_with_doubling_costs():
    assert lab.MAX_LEVEL == 10 and len(lab.UPGRADE_COST) == 10
    assert lab.pay_per_click(10) == 25 and lab.pay_per_click(5) == 15
    assert lab.fatigue_gain(5) == 1.0 and lab.fatigue_gain(10) == 0.5  # 手袋は Lv6 から緩やかに（0 以下にならない）
    assert all(lab.fatigue_gain(a) > lab.fatigue_gain(a + 1) > 0 for a in range(10) if a + 1 <= 10)
    assert lab.upgrade_cost(5) == 7_000 and lab.upgrade_cost(9) == 112_000 and lab.upgrade_cost(10) is None


def test_donation_total_is_the_sum_of_everyone_in_the_server(eco, monkeypatch):
    monkeypatch.setattr(teiai, "LABOR_SKIM_RATE", 0.10)
    eco.wallet.credit(2, 5_000, "テスト")
    for uid in (U, 2):
        for k in range(50):
            eco.labor.labor_click(uid, T0 + k * 2, DAY)
    a = eco.labor.labor_collect(U, T0 + 200, DAY, detail=True)
    b = eco.labor.labor_collect(2, T0 + 201, DAY, detail=True)
    assert a["donated"] > 0 and b["donated"] > 0
    assert b["donated_all"] == a["donated"] + b["donated"] == eco.labor.labor_donated_total()
    assert eco.labor.labor_state(U, T0 + 202, DAY)["donated_all"] == a["donated"] + b["donated"]


def test_exhausted_click_pays_nothing_and_resets_next_day(eco, monkeypatch):
    """疲労が満タンなら、押しても 0（鉱脈ヒットもコンボも起きない）。負荷にも数えない。日が変われば、また稼げる（#375）。"""
    monkeypatch.setattr(lab, "crit_chance", lambda *a, **k: 1.0)
    eco.db.conn.execute(
        "INSERT INTO labor_fatigue (guild_id, user_id, fatigue, fatigue_at, last_click) VALUES (0, ?, 100, ?, 0)",
        (U, T0),
    )
    r = must(eco.labor.labor_click(U, T0, DAY, rng=_AlwaysCrit()))
    assert r["pay"] == 0 and not r["crit"] and r["ore"] is None and not r["combo"]
    s = eco.labor.labor_state(U, T0, DAY)
    assert s["day_click"] == 0 and s["fatigue"] == lab.FATIGUE_MAX  # 空振りは、負荷に数えない
    assert eco.labor.labor_click(U, T0 + 100_000, "2026-11-20")["pay"] > 0  # 休めば、また稼げる


def test_clicking_every_second_near_full_fatigue_earns_almost_nothing(eco, monkeypatch):
    """満タン近くで毎秒押しても、回復した分しか稼げない（「少なくとも 1」の下駄をはかせない。#375）。"""
    monkeypatch.setattr(lab, "crit_chance", lambda *a, **k: 0.0)
    eco.db.conn.execute(
        "INSERT INTO labor_fatigue (guild_id, user_id, fatigue, fatigue_at, last_click) VALUES (0, ?, 100, ?, 0)",
        (U, T0),
    )
    total = sum(must(eco.labor.labor_click(U, T0 + 1 + i, DAY))["pay"] for i in range(200))
    # 200秒で回復するのは疲労 3.7 ぶん。稼ぎの期待値は 1 に届かない（以前は、毎回少なくとも 1 で 200 になった）
    assert total <= 3


def test_daily_load_makes_each_click_heavier_and_resets_by_day():
    """その日に押した回数が LOAD_DOUBLE_CLICKS 回増えるごとに、1回の疲労が2倍（#375）。"""
    base = lab.fatigue_gain(0)
    assert lab.load_mult(0) == 1.0
    assert lab.fatigue_gain(0, int(lab.LOAD_DOUBLE_CLICKS)) == pytest.approx(2 * base)
    assert lab.fatigue_gain(10, int(lab.LOAD_DOUBLE_CLICKS)) == pytest.approx(2 * lab.fatigue_gain(10))  # 手袋も効く
    assert lab.fatigue_gain(0, 10**9) == lab.FATIGUE_MAX  # 溢れず、1回で満タンまでで止まる


def test_daily_load_is_read_from_todays_clicks(eco, monkeypatch):
    monkeypatch.setattr(lab, "crit_chance", lambda *a, **k: 0.0)
    monkeypatch.setattr(lab, "terrain_today", lambda day: "none")
    n = int(lab.LOAD_DOUBLE_CLICKS)
    for k in range(n):  # 間をあけて、疲労は毎回 0 に戻す
        eco.labor.labor_click(U, T0 + k * 10_000, DAY)
    t = T0 + n * 10_000
    eco.labor.labor_click(U, t, DAY)
    assert eco.labor.labor_state(U, t, DAY)["fatigue"] == pytest.approx(2 * lab.FATIGUE_GAIN)
    eco.labor.labor_click(U, t + 10_000, "2026-11-20")  # 日が替われば、負荷は戻る
    assert eco.labor.labor_state(U, t + 10_000, "2026-11-20")["fatigue"] == pytest.approx(lab.FATIGUE_GAIN)


def test_drink_lets_an_exhausted_worker_earn_again(eco):
    eco.db.conn.execute(
        "INSERT INTO labor_fatigue (guild_id, user_id, fatigue, fatigue_at, last_click) VALUES (0, ?, 100, ?, 0)",
        (U, T0),
    )
    assert must(eco.labor.labor_click(U, T0, DAY))["pay"] == 0
    eco.wallet.credit(U, 1_000, "テスト")
    assert buy_drink(eco, 1).ok
    ok, _ = eco.labor.labor_drink(U, T0 + 1, DAY)
    assert ok and eco.labor.labor_state(U, T0 + 1, DAY)["fatigue"] < lab.FATIGUE_MAX - lab.DRINK_RECOVER + 1
    assert must(eco.labor.labor_click(U, T0 + 2, DAY))["pay"] > 0


def test_full_recovery_takes_one_to_two_hours():
    assert 3600 <= lab.full_recover_seconds(lab.FATIGUE_MAX) <= 7200
    assert lab.full_recover_seconds(lab.FATIGUE_MAX, 0.3) < lab.full_recover_seconds(lab.FATIGUE_MAX)  # 🏺壺で速くなる


# ----------------------------- 自動操作の疑いがあるときの、早めの打ち止め ----------------------------- #
def test_is_mechanical_hour_needs_enough_clicks_and_low_variation():
    base = {"gaps": 200, "sum_gap": 200.0, "sum_gap2": 200.0, "clicks": 200}  # 間隔はすべて1.0秒（ばらつき0）
    assert lab.is_mechanical_hour(base)
    assert not lab.is_mechanical_hour({**base, "clicks": lab.MECH_MIN_CLICKS - 1})  # 回数が足りない
    assert not lab.is_mechanical_hour({**base, "gaps": 300, "sum_gap": 300.0, "sum_gap2": 3_000.0})  # ばらつきが大きい
    assert not lab.is_mechanical_hour(
        {**base, "gaps": 1, "sum_gap": 1.0, "sum_gap2": 1.0}
    )  # サンプルが1回では判定しない


def test_auto_click_suspected_needs_consecutive_mechanical_hours():
    mech = {"clicks": 200, "gaps": 200, "sum_gap": 200.0, "sum_gap2": 200.0}
    rows = [{"hour": h, **mech} for h in (10, 11, 12)]
    assert lab.auto_click_suspected(rows, 13)  # 直近3時間、ずっと機械的
    assert not lab.auto_click_suspected(rows[1:], 13)  # 2時間しかない
    assert not lab.auto_click_suspected(rows, 14)  # 「いまの時間」が13になり、直近3時間に抜けが出る
    human = {"clicks": 50, "gaps": 50, "sum_gap": 100.0, "sum_gap2": 400.0}  # ばらつきも回数も、人間らしい
    assert not lab.auto_click_suspected([{"hour": h, **human} for h in (10, 11, 12)], 13)


def test_labor_click_stops_early_after_three_mechanical_hours(eco):
    hour0 = int(T0 // 3600)
    mech = (200, 200, 200.0, 200.0, 1.0)  # clicks, gaps, sum_gap, sum_gap2, min_gap
    with eco.db.tx():
        for h in (hour0 - 3, hour0 - 2, hour0 - 1):
            eco.db.conn.execute(
                "INSERT INTO labor_click_hours (guild_id, user_id, hour, clicks, pay, gaps, sum_gap, sum_gap2, min_gap) "
                "VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?)",
                (eco.labor.guild_id, U, h, *mech[:1], *mech[1:]),
            )
    r = eco.labor.labor_click(U, T0, DAY)
    assert r["ok"] and r["pay"] == 0  # 疲れていないのに、早めに打ち止め


# ----------------------------- 鉱脈ヒット・コンボ・今日の地層（#40） ----------------------------- #
class _AlwaysCrit:
    def random(self):
        return 0.0  # しきい値より必ず下（ヒットし、鉱石も出る）

    def choices(self, pop, weights, k=1):
        return [pop[0]]


class _NeverCrit:
    def random(self):
        return 1.0


def test_crit_multiplies_pay_and_can_add_an_ore(eco, monkeypatch):
    monkeypatch.setattr(lab, "crit_chance", lambda *a, **k: 1.0)  # 必ずヒットさせる
    r = eco.labor.labor_click(U, T0, DAY, rng=_AlwaysCrit())
    assert r["crit"] and r["ore"] == "coal"
    assert r["pay"] == 5 * lab.CRIT_MULT + lab.ORE_VALUE["coal"]  # Lv0・疲労なしの通常5が5倍、鉱石の売値も乗る
    state = eco.labor.labor_state(U, T0 + 1, DAY)
    assert state["ores"]["coal"] == 1


def test_crit_chance_rises_with_pick_level_and_workers():
    base = _REAL_CRIT_CHANCE(0, 0, "none")
    assert _REAL_CRIT_CHANCE(10, 0, "none") > base
    assert _REAL_CRIT_CHANCE(0, 5, "none") > base
    assert _REAL_CRIT_CHANCE(10, 100, "hit") == lab.CRIT_MAX  # 上限で止まる


def test_combo_bonus_applies_every_tenth_click(eco, monkeypatch):
    monkeypatch.setattr(lab, "crit_chance", lambda *a: 0.0)  # ヒットを混ぜない
    pays = [eco.labor.labor_click(U, T0 + k * 2000, DAY)["pay"] for k in range(10)]  # 疲労が回復するほど間をあける
    assert pays[9] == round(5 * (1 + lab.COMBO_BONUS)) and all(p == 5 for p in pays[:9])


def test_terrain_is_shared_and_stable_for_the_same_day():
    a = lab.terrain_today("2026-11-15")
    assert a == lab.terrain_today("2026-11-15")
    assert a in lab.TERRAIN_KINDS


def test_fatigue_terrain_reduces_fatigue_gain(eco, monkeypatch):
    monkeypatch.setattr(lab, "terrain_today", lambda day: "fatigue")
    monkeypatch.setattr(lab, "crit_chance", lambda *a: 0.0)
    eco.labor.labor_click(U, T0, DAY)
    fat = eco.labor.labor_state(U, T0, DAY)["fatigue"]  # クリックと同じ時刻で読んで、自然回復ぶんを混ぜない
    assert abs(fat - lab.FATIGUE_GAIN * (1 - lab.TERRAIN_FATIGUE_CUT)) < 1e-6


def test_collected_finds_disappear_but_new_ones_after_collecting_still_show(eco, monkeypatch):
    monkeypatch.setattr(lab, "roll_ores", lambda kind, h, luck, rng: {"copper": 1} if h > 0 else {})
    eco.wallet.credit(U, 10_000, "テスト")
    eco.labor.labor_hire(U, "miner", T0, DAY)
    eco.labor.labor_click(U, T0 + H, DAY)
    assert {f["ore"] for f in eco.labor.labor_state(U, T0 + H, DAY)["finds"]} == {"copper"}
    eco.labor.labor_collect(U, T0 + H, DAY)
    assert eco.labor.labor_state(U, T0 + H, DAY)["finds"] == []  # 受け取り済みは消える
    monkeypatch.setattr(lab, "roll_ores", lambda kind, h, luck, rng: {"silver": 1} if h > 0 else {})
    eco.labor.labor_click(U, T0 + 2 * H, DAY)
    finds = eco.labor.labor_state(U, T0 + 2 * H, DAY)["finds"]
    assert {f["ore"] for f in finds} == {"silver"}  # 新しい分は、収集済みに埋もれず出る


def test_hand_dug_ore_value_is_paid_out_on_collect(eco, monkeypatch):
    monkeypatch.setattr(lab, "crit_chance", lambda *a, **k: 1.0)
    before = eco.wallet.balance(U)
    r = eco.labor.labor_click(U, T0, DAY, rng=_AlwaysCrit())
    assert r["ore"] == "coal"
    got = eco.labor.labor_collect(U, T0 + 1, DAY, detail=True)
    assert got["amount"] == r["pay"]  # 鉱石の売値を含めて、ちゃんとペリカになる
    assert eco.wallet.balance(U) == before + got["amount"]


def test_combo_flag_is_reported_on_the_tenth_click(eco, monkeypatch):
    monkeypatch.setattr(lab, "crit_chance", lambda *a, **k: 0.0)
    pays = [eco.labor.labor_click(U, T0 + k * 2000, DAY) for k in range(10)]
    assert not any(p["combo"] for p in pays[:9]) and pays[9]["combo"]


def test_daily_click_cap_is_gone():
    """1日のクリック上限（#357）は、疲労の累積負荷に置き換えた（#375）。"""
    assert not hasattr(lab, "max_clicks") and not hasattr(lab, "MAX_CLICKS_PER_DAY")


# ----------------------------- #396: 3% ピンハネ廃止と週次超過累進課税への統合 ----------------------------- #
def test_default_labor_skim_is_zero_and_tax_tracks_net_income_excluding_upgrades(eco, monkeypatch):
    """#396: デフォルトで都度ピンハネ 0%、受取額と現金契約/更新料のみ週次課税へ計上され、工具・寮強化費は除外される。"""
    monkeypatch.setattr(lab, "roll_ores", lambda *a, **k: {})
    monkeypatch.setattr(lab, "roll_relics", lambda *a, **k: {})
    assert teiai.LABOR_SKIM_RATE == 0.0
    eco.wallet.credit(U, 50_000, "テスト")
    # 1. 作業員契約 (-cost) は経費として計上される
    ok, _ = eco.labor.labor_hire(U, "prospector", T0, DAY)
    assert ok
    fee = lab.contract_fee("prospector")
    # 2. 工具強化・寮強化は設備投資なので課税損益に含まれない
    assert eco.labor.labor_upgrade(U, "pick", T0 + 1, DAY)[0]
    assert eco.labor.labor_dorm(U, T0 + 2, DAY)[0]
    pnl_after_hire = eco.db.conn.execute(
        "SELECT COALESCE(SUM(pnl), 0) FROM tax_realized_pnl WHERE user_id=?", (U,)
    ).fetchone()[0]
    assert pnl_after_hire == -fee

    # 3. 24時間後の受取額 (+gain) はピンハネ 0 で全額計上される
    got = eco.labor.labor_collect(U, T0 + 24 * H, DAY, detail=True)
    assert got["skimmed"] == 0
    state = eco.labor.labor_state(U, T0 + 24 * H, DAY)
    pnl_after_collect = eco.db.conn.execute(
        "SELECT COALESCE(SUM(pnl), 0) FROM tax_realized_pnl WHERE user_id=?", (U,)
    ).fetchone()[0]
    # 24時間ちょうどで自動更新 1 回（pot_spent + balance_spent = fee）
    # 課税純所得 = -fee + (earned_total - pot_spent) - balance_spent = earned_total - 2*fee
    assert pnl_after_collect == state["earned_total"] - 2 * fee


def test_daily_collect_and_pot_auto_renew_produce_identical_weekly_taxable_income(eco, monkeypatch):
    """#396: 毎日受取＋現金更新と、ポット自動更新＋最終受取で週次課税純所得が数学的に完全一致する。"""
    monkeypatch.setattr(lab, "roll_ores", lambda *a, **k: {})
    monkeypatch.setattr(lab, "roll_relics", lambda *a, **k: {})
    u_daily, u_pot = 101, 102
    for uid in (u_daily, u_pot):
        eco.wallet.credit(uid, 50_000, "テスト")
        assert eco.labor.labor_hire(uid, "prospector", T0, DAY)[0]
        # 両者のポットに同額 2,000（契約料 1,100 を上回る額）を入れて比較する
        eco.db.conn.execute("UPDATE labor_pot SET pot = pot + 2000 WHERE user_id=?", (uid,))
    eco.db.conn.commit()

    # u_daily: 更新前にポット 2,000 を回収 → 24h 時点で現金から更新（balance_spent > 0）
    eco.labor.labor_collect(u_daily, T0, DAY)
    eco.labor.labor_collect(u_daily, T0 + 24 * H, DAY)

    # u_pot: 24h 時点まで回収せず、更新料を全額ポットから相殺（balance_spent == 0）→ 残りを回収
    eco.labor.labor_collect(u_pot, T0 + 24 * H, DAY)

    pnl_daily = eco.db.conn.execute(
        "SELECT COALESCE(SUM(pnl), 0) FROM tax_realized_pnl WHERE user_id=?", (u_daily,)
    ).fetchone()[0]
    pnl_pot = eco.db.conn.execute(
        "SELECT COALESCE(SUM(pnl), 0) FROM tax_realized_pnl WHERE user_id=?", (u_pot,)
    ).fetchone()[0]
    assert pnl_daily == pnl_pot


# ----------------------------- #393: 作業員収支 60% 時給＋鉱石グラデーション（期待値 100.5%） ----------------------------- #
def test_worker_ev_is_60pct_wage_plus_ores_totaling_100_5pct_with_monotonic_ore_probs():
    """4役職のインフレ抑制収支（鉱夫100%・鉱脈師100.5%・発掘師80%・賄い係0%）と単調減少鉱石確率を検証する。"""
    from domain.ports import get_catalogs

    cfg = get_catalogs().labor()
    flat = set(cfg.flat_ores)
    scaled = [(o.id, o.value, o.prob) for o in cfg.ores if o.prob is not None and o.id not in flat]
    scaled.sort(key=lambda x: x[1])
    probs = [p for _, _, p in scaled]
    assert probs == sorted(probs, reverse=True) and len(set(probs)) == len(probs)

    base_scaled_24h = sum(v * p * 24.0 for _, v, p in scaled)
    coal_val = next(o.value for o in cfg.ores if o.id == "coal")
    coal_24h = cfg.coal_p * coal_val * 24.0
    by_key = {w.key: w for w in cfg.workers}
    assert set(by_key) == {"miner", "prospector", "excavator", "cook"}
    for key, (lo, hi) in (("miner", (0.995, 1.005)), ("prospector", (1.00, 1.01)), ("excavator", (0.78, 0.85))):
        w = by_key[key]
        total_ev = w.rate * 24.0 + coal_24h + base_scaled_24h * w.ore_power
        assert lo <= total_ev / w.contract_fee <= hi, key
    assert by_key["cook"].rate == 0 and by_key["cook"].ore_power == 0 and by_key["cook"].relic_power == 0


def test_work_panel_is_edited_once_right_after_opening():
    """最初から「(編集済)」にして、のちの更新でボタンがずれないようにする（#444）。"""
    from cogs.shared import ui

    calls: list[str] = []

    class Response:
        async def send_message(self, **kw):
            calls.append("send")

    class Inter:
        response = Response()

        async def edit_original_response(self, **kw):
            calls.append("edit")

    asyncio.run(ui.send_pre_edited(Inter(), embed=object(), view=object()))  # type: ignore[arg-type]
    assert calls == ["send", "edit"]


def test_send_pre_edited_keeps_send_kwargs_but_drops_edit_only_kwargs():
    """送信には全引数を渡し、編集には渡せない引数（ephemeral・file 系）を除いて同じ内容で1回だけ直す（#444）。"""
    from cogs.shared import ui

    calls: list[tuple[str, dict]] = []

    class Response:
        async def send_message(self, *args, **kw):
            calls.append(("send", kw))

    class Inter:
        response = Response()

        async def edit_original_response(self, *args, **kw):
            calls.append(("edit", kw))

    asyncio.run(
        ui.send_pre_edited(Inter(), embed=object(), view=object(), ephemeral=True, file=object())  # type: ignore[arg-type]
    )
    assert [c[0] for c in calls] == ["send", "edit"]
    assert calls[0][1]["ephemeral"] is True and "file" in calls[0][1]
    assert "ephemeral" not in calls[1][1] and "file" not in calls[1][1]
    assert calls[1][1]["view"] is calls[0][1]["view"]


def test_pre_edit_message_edits_a_sent_message_once_with_the_same_content():
    """channel.send 等で送信済みの盤面に、同じ内容で1回だけ編集して「(編集済)」を先に付ける（#444）。"""
    from cogs.shared import ui

    calls: list[dict] = []

    class Msg:
        async def edit(self, *args, **kw):
            calls.append(kw)

    asyncio.run(ui.pre_edit_message(Msg(), embed=object(), view=object(), ephemeral=True))  # type: ignore[arg-type]
    assert len(calls) == 1
    assert "ephemeral" not in calls[0] and "view" in calls[0]
