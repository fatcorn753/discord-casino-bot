"""債券: 購入、満期の入金、ポアソン倒産、無差別価格での売却、ランキング、再起動。ラインナップは無リスク社債3満期（1日・3日・7日）＋ジャンク債。"""

import asyncio
import math
import random
from types import SimpleNamespace

import pytest

from cogs.market.bond_cog import describe_done
from domain import bonds, rates, yield_curve
from domain.types import INITIAL_BALANCE
from infra.db.repositories import open_repositories
from tests.fakes import as_interaction, must
from tests.support import make_bond_cog, make_market_cog, make_ranking_repos, make_test_bot, set_test_debt

NOW = 1_000_000.0
DAY = 86400
TOP_UP = 2_000  # 初期残高だけでは債券（元本 2,000〜3,000）が買えないため、ユーザー 1 に足す額
START = INITIAL_BALANCE + TOP_UP  # ユーザー 1 の開始残高


class Always(random.Random):
    """乱数を固定する: random() が常に value を返す。"""

    def __init__(self, value):
        super().__init__(0)
        self.value = value

    def random(self):
        return self.value


@pytest.fixture
def eco(tmp_path):
    e = open_repositories(str(tmp_path / "t.db"))
    e.bank.bank_sync_for(0, NOW)  # 行を作る
    e.bank.bank_set_for(
        0, 1_000_000, 0
    )  # 利息の原資。手元現金を十分に積んでおく（原資が足りない場合は別のテストで確かめる）
    e.wallet.credit(1, TOP_UP, "テスト")
    return e


def test_normal_bond_pays_principal_plus_interest_at_maturity(eco):
    quote = eco.bonds.bond_quote("normal", 2000, NOW)
    assert quote["payout"] > 2000
    assert eco.bonds.bond_buy(1, "normal", 2000, NOW) == (True, "")
    assert eco.wallet.balance(1) == START - 2000
    assert eco.bonds.bond_settle(NOW + 3 * DAY - 1) == []  # まだ満期ではない
    done = eco.bonds.bond_settle(NOW + 3 * DAY)
    assert [(d["status"], d["paid"]) for d in done] == [("paid", quote["payout"])]
    assert eco.wallet.balance(1) == START - 2000 + quote["payout"]
    assert eco.bonds.bond_settle(NOW + 9 * DAY) == []  # 二重に払わない


def test_risk_free_lineup_matures_at_each_term_and_longer_pays_more(eco):
    """短期債(1日)・通常債(3日)・長期債(7日)はそれぞれの満期で決着し、平時は長期ほど利率が高い(#169)。"""
    eco.wallet.credit(1, 50_000, "テスト")
    q1 = eco.bonds.bond_quote("normal_1d", 2000, NOW)
    q3 = eco.bonds.bond_quote("normal", 2000, NOW)
    q7 = eco.bonds.bond_quote("normal_7d", 5000, NOW)
    assert q1["rate"] < q3["rate"] < q7["rate"]
    assert eco.bonds.bond_buy(1, "normal_1d", 2000, NOW) == (True, "")
    assert eco.bonds.bond_buy(1, "normal", 2000, NOW) == (True, "")
    assert eco.bonds.bond_buy(1, "normal_7d", 5000, NOW) == (True, "")
    done_1d = eco.bonds.bond_settle(NOW + DAY)
    assert [(d["kind"], d["paid"]) for d in done_1d] == [("normal_1d", q1["payout"])]
    done_3d = eco.bonds.bond_settle(NOW + 3 * DAY)
    assert [(d["kind"], d["paid"]) for d in done_3d] == [("normal", q3["payout"])]
    assert eco.bonds.bond_settle(NOW + 7 * DAY - 1) == []  # 長期債はまだ満期ではない
    done_7d = eco.bonds.bond_settle(NOW + 7 * DAY)
    assert [(d["kind"], d["paid"]) for d in done_7d] == [("normal_7d", q7["payout"])]


def test_every_kind_is_sellable_and_junk_sells_at_the_market_price(eco):
    """#190: ジャンク債も満期前に時価で売れる。"""
    eco.wallet.credit(1, 50_000, "テスト")
    for key in ("normal_1d", "normal", "normal_7d", "junk"):
        assert bonds.KINDS[key].sellable
        assert eco.bonds.bond_buy(1, key, 1000, NOW) == (True, "")
    for row in eco.bonds.bond_list(1)["active"]:
        ok, result = eco.bonds.bond_cancel(1, row["id"], NOW)
        assert ok and result == eco.bonds.bond_price(row, NOW)
        kind = bonds.KINDS[row["kind"]]
        face = row.get("face_value") or bonds.maturity_payout(kind, row["principal"], row.get("rate"))
        assert 0 < result <= face
        if kind.default_pct == 0:
            assert 900 < result < 1000  # 買った直後は手数料分だけ元本割れ
        else:
            assert result < 1000  # ジャンク債はさらに生存確率 exp(-λ(t)τ) の分だけ元本割れ


def test_junk_bond_pays_high_interest_or_defaults(eco):
    eco.bonds.bond_buy(1, "junk", 1000, NOW)
    eco.bonds.bond_buy(2, "junk", 1000, NOW)
    # 平時の倒産率は約20%: random() < λ(t) 由来の確率 なら倒産（#190。S が有限だとごくわずかに 20% を超える）
    assert eco.bonds.bond_settle(NOW + DAY, Always(0.19))[0]["status"] == "defaulted"
    assert eco.wallet.balance(1) == START - 1000 and eco.wallet.balance(2) == INITIAL_BALANCE - 1000
    eco.bonds.bond_buy(3, "junk", 1000, NOW)
    want_face = eco.bonds.bond_list(3)["active"][0]["face_value"]
    done = eco.bonds.bond_settle(NOW + DAY, Always(0.21))
    assert [(d["user_id"], d["status"], d["paid"]) for d in done if d["user_id"] == 3] == [(3, "paid", want_face)]
    assert want_face > 1250  # #286: 正の信用リスクプレミアムを含む満期額面


def test_normal_bond_never_defaults(eco):
    eco.bonds.bond_buy(1, "normal", 1000, NOW)
    assert eco.bonds.bond_settle(NOW + 3 * DAY, Always(0.0))[0]["status"] == "paid"


def test_default_rate_is_roughly_twenty_percent():
    rng = random.Random(3)
    eco_n = 4000
    hits = sum(rng.random() * 100 < bonds.JUNK.default_pct for _ in range(eco_n))
    assert 0.18 < hits / eco_n < 0.22
    assert 0.95 < (1 - bonds.JUNK.default_pct / 100) * (1 + bonds.JUNK.rate / 100) < 0.97  # 期待値は約96%


def test_all_kinds_can_be_sold_at_the_current_market_price(eco):
    """#190: ジャンク債も売れる。売値はその時点の時価（無差別買戻価格×生存確率）。"""
    quote = eco.bonds.bond_quote("normal", 2000, NOW)
    jquote = eco.bonds.bond_quote("junk", 1000, NOW)
    eco.bonds.bond_buy(1, "normal", 2000, NOW)
    eco.bonds.bond_buy(1, "junk", 1000, NOW)
    by_kind = {r["kind"]: r["id"] for r in eco.bonds.bond_list(1)["active"]}
    ok_junk, got_junk = eco.bonds.bond_cancel(1, by_kind["junk"], NOW)
    assert ok_junk and got_junk == jquote["sale"] and got_junk < 1000  # 生存確率の分だけ元本割れ
    ok, got = eco.bonds.bond_cancel(1, by_kind["normal"], NOW)  # 買った直後: 無差別価格から手数料を差し引く
    assert ok and got == quote["sale"] and 1900 < got < 2000
    assert eco.wallet.balance(1) == START - 3000 + got + got_junk
    assert (
        not eco.bonds.bond_cancel(1, by_kind["normal"], NOW)[0]
        and not eco.bonds.bond_cancel(2, by_kind["junk"], NOW)[0]
    )  # 二重・他人の債券


def test_buyback_price_rises_toward_the_maturity_payout_and_never_exceeds_it():
    from domain import rates

    k = bonds.NORMAL
    rf = rates.BASE_RISK_FREE_PER_DAY
    surplus = 100_000.0
    payout, _ = rates.bond_issue_quote(k, rf, surplus, 1000)
    prices = [rates.bond_buyback_payout(payout, rf, surplus, (72 - h) / 24.0) for h in range(0, 73, 6)]
    assert prices == sorted(prices) and prices[-1] == payout  # 満期の瞬間は、満期の受取額そのもの
    assert all(p <= payout for p in prices) and prices[0] < 1000 < prices[-1]  # 直後は元本割れ、待てば元本より増える


def test_selling_late_beats_selling_early(eco):
    from domain import rates

    eco.bonds.bond_buy(1, "normal", 2_000, NOW)
    bond = eco.bonds.bond_list(1)["active"][0]
    rf = rates.BASE_RISK_FREE_PER_DAY
    early = rates.bond_buyback_payout(bond["face_value"], rf, 100_000.0, 71 / 24.0)
    ok, late = eco.bonds.bond_cancel(1, bond["id"], NOW + 60 * 3600)
    assert ok and late > early


# ----------------------------- ジャンク債の倒産（ポアソン過程）----------------------------- #
def test_hazard_gives_twenty_percent_over_the_term_and_is_additive():
    k = bonds.JUNK
    assert bonds.default_probability(k, k.hours) == pytest.approx(0.20)
    one, two = bonds.default_probability(k, 1), bonds.default_probability(k, 2)
    assert 1 - (1 - one) ** 2 == pytest.approx(two)  # 分けて引いても、まとめて引いても、生き残る確率は同じ
    assert bonds.hazard_per_hour(bonds.NORMAL) == 0 and bonds.default_probability(bonds.NORMAL, 72) == 0


def test_junk_can_default_before_maturity_and_is_not_paid_later(eco):
    eco.bonds.bond_buy(1, "junk", 1000, NOW)
    done = eco.bonds.bond_settle(NOW + 3600, Always(0.0))  # 1時間後（満期の23時間前）に倒産
    assert [(d["status"], d["paid"]) for d in done] == [("defaulted", 0)]
    assert eco.bonds.bond_list(1)["active"] == [] and eco.wallet.balance(1) == START - 1000
    assert eco.bonds.bond_settle(NOW + DAY, Always(0.0)) == []  # 満期が来ても、もう何も起こらない


def test_survivors_are_paid_at_maturity_with_no_extra_lottery(eco):
    eco.bonds.bond_buy(1, "junk", 1000, NOW)
    assert eco.bonds.bond_settle(NOW + 3600, Always(0.99)) == []  # 生き残った
    row = eco.bonds.bond_list(1)["active"][0]
    assert row["checked"] == NOW + 3600  # 抽選済みの時刻が進む
    done = eco.bonds.bond_settle(NOW + DAY + 500, Always(0.99))  # 満期のあとに呼ばれても、満期までの分しか引かない
    assert [(d["status"], d["paid"]) for d in done] == [("paid", row["face_value"])]


def test_per_minute_rolls_and_one_big_roll_default_equally_often():
    """1分ごとに引いても、止まっていたあとに1回で引いても、満期までに倒産する割合は約20%（同じ）。"""
    rng_a, rng_b, n = random.Random(1), random.Random(2), 3000
    minute = 1 - bonds.default_probability(bonds.JUNK, 1 / 60)
    survived_a = sum(all(rng_a.random() >= 1 - minute for _ in range(24 * 60)) for _ in range(n // 6))
    one_roll = bonds.default_probability(bonds.JUNK, 24)
    survived_b = sum(rng_b.random() >= one_roll for _ in range(n))
    assert abs(survived_a / (n // 6) - 0.80) < 0.04 and abs(survived_b / n - 0.80) < 0.03


def test_buy_guards(eco):
    assert not eco.bonds.bond_buy(1, "normal", 999, NOW)[0]  # 最低額
    assert not eco.bonds.bond_buy(1, "normal", START + 1, NOW)[0]  # 残高不足
    eco.wallet.stats(2)
    with eco.db.tx():
        set_test_debt(eco, 2, 500)
    assert not eco.bonds.bond_buy(2, "normal", 1000, NOW)[0]  # 借金中
    eco.wallet.credit(3, 20_000, "テスト")
    assert eco.bonds.bond_buy(3, "junk", 6000, NOW)[0] is True
    assert eco.bonds.bond_buy(3, "junk", 6000, NOW)[0] is True  # 保有の合計に上限は無い
    assert eco.bonds.bond_buy(3, "normal", 1000, NOW)[0]


def test_principal_counts_toward_ranking_and_not_stats(eco):
    eco.wallet.balance(1)
    before = eco.wallet.rank_of(1)[1]
    quote = eco.bonds.bond_quote("normal", 2000, NOW)
    eco.bonds.bond_buy(1, "normal", 2000, NOW)
    assert eco.wallet.rank_of(1)[1] == before
    s = eco.wallet.stats(1)
    assert s["games_played"] == 0 and s["total_wagered"] == 0
    eco.bonds.bond_settle(NOW + 3 * DAY)
    assert eco.wallet.rank_of(1)[1] == before + (quote["payout"] - 2000)  # 払い済みは残高に入っている


def test_bonds_survive_a_restart_and_list_shows_recent_results(tmp_path):
    path = str(tmp_path / "t.db")
    first = open_repositories(path)
    first.wallet.credit(1, TOP_UP, "テスト")
    first.bonds.bond_buy(1, "junk", 1000, NOW)
    first.bonds.bond_buy(1, "normal", 1000, NOW)
    second = open_repositories(path)
    assert len(second.bonds.bond_list(1)["active"]) == 2
    second.bonds.bond_settle(NOW + DAY, Always(0.0))  # ジャンク債だけ満期
    data = second.bonds.bond_list(1)
    assert len(data["active"]) == 1 and data["done"][0]["status"] == "defaulted"
    assert "倒産" in describe_done(data["done"][0])


def test_cog_run_once_settles_every_guild(eco, monkeypatch):
    monkeypatch.setattr("domain.approval.is_allowed", lambda *a: True)
    bot = make_test_bot(repos=eco)
    bot.guilds = [SimpleNamespace(id=1)]
    quote = eco.bonds.bond_quote("normal", 1000, 1.0)
    eco.bonds.bond_buy(1, "normal", 1000, 1.0)  # とっくに満期
    make_bond_cog(bot).run_once()
    assert eco.bonds.bond_list(1)["active"] == [] and eco.wallet.balance(1) == START + quote["payout"] - 1000


def test_buy_command_settles_first_and_replies(eco):
    from cogs.market import orders

    bot = make_test_bot(repos=eco)
    cog = make_market_cog(bot)
    sent = []

    class Resp:
        async def send_message(self, **kw):
            sent.append(kw["embed"].title)

    inter = SimpleNamespace(
        user=SimpleNamespace(id=1, display_name="テスト"), guild=SimpleNamespace(id=1), guild_id=1, response=Resp()
    )
    asyncio.run(orders.bond_buy(cog, as_interaction(inter), "junk", 2000))
    asyncio.run(orders.bond_buy(cog, as_interaction(inter), "junk", 9000))  # 上限超え
    assert sent == ["✅ 🗑️ テスト がジャンク債を買いました", "❌ 買えません"]


def test_ranking_total_and_display_include_the_bond_principal(eco):
    from cogs.shared import ranking

    eco.wallet.balance(1)
    eco.wallet.balance(2)
    eco.bonds.bond_buy(1, "normal", 2000, NOW)
    eco.bonds.bond_buy(1, "junk", 1000, NOW)
    assert eco.bonds.bond_values() == {1: 3000}
    assert [(r, u, t) for r, u, t in eco.wallet.top(5)] == [
        (1, 1, START),
        (2, 2, INITIAL_BALANCE),
    ]  # 債券を買っても総資産は変わらない
    e = ranking.build_embed(make_ranking_repos(eco), None, "ランキング")
    text = must(e.description)
    assert f"**{START:,}ペリカ**" in text  # 現金は減っても、預けた債券の元本が流動資産に入り、純資産は変わらない
    assert "（流動" not in text  # 主数値と同額の小計は重複なので括弧に出さない
    eco.bonds.bond_settle(NOW + 3 * DAY, Always(0.99))  # 満期で残高に戻っても、純資産は同じ
    assert f"**{INITIAL_BALANCE:,}ペリカ**" in must(
        ranking.build_embed(make_ranking_repos(eco), None, "ランキング").description
    )
    assert eco.bonds.bond_values() == {}


def test_interest_is_paid_in_full_even_when_the_house_cash_runs_short(eco):
    """社債はシニア: 利息も手元の現金で打ち切らず、足りない分は信託・共済が負担する（#35）。"""
    eco.bank.bank_set_for(0, 30, 0)  # 利息の原資がほとんどない
    eco.bonds.bond_buy(1, "normal", 2000, NOW)
    done = eco.bonds.bond_settle(NOW + 3 * DAY)
    paid = done[0]["paid"]
    assert done[0]["status"] == "paid" and paid > 2000 + 30  # 手元の 30 で打ち切らない
    assert eco.wallet.balance(1) == START - 2000 + paid
    s = eco.bank.bank_status(NOW + 3 * DAY)
    # 共済の口の持ち主がいなければ、熱浴の肩代わりを除いた分が未払いとして残る
    assert s["cash"] == 0 and s["excess_unpaid"] + s["thermostat"]["bailed"] == pytest.approx(paid - 2000 - 30, abs=1)


def test_interest_is_still_paid_when_the_house_has_no_cash(eco):
    eco.bank.bank_set_for(0, 0, 0)
    eco.bonds.bond_buy(1, "normal", 2000, NOW)
    done = eco.bonds.bond_settle(NOW + 3 * DAY)
    assert done[0]["paid"] > 2000  # 元本も利息も満額（満期まで持つほうが、途中で売るより得）


# ------------------------------------------------------------------ #
# 帝愛社債（#35）: 発行体は帝愛銀行。元本は銀行の現金に入り、銀行から返す
# ------------------------------------------------------------------ #
def _cash(eco, now=NOW):
    return eco.bank.bank_sync_for(0, now)["cash"]


def test_bond_principal_goes_into_the_bank_and_counts_as_a_liability(eco):
    eco.bonds.bond_buy(1, "normal", 2000, NOW)
    eco.bonds.bond_buy(2, "junk", 1000, NOW)
    s = eco.bank.bank_status(NOW)
    assert s["cash"] == pytest.approx(1_003_000) and s["bonds"] == 3000
    assert s["ratio"] == pytest.approx(1_003_000 / 3000)  # 信託がなくても、社債の元本に対する準備率が出る


def test_maturity_returns_the_principal_from_the_bank_and_only_the_interest_is_the_banks_cost(eco):
    eco.bank.bank_set_for(0, 10_000, 0)  # deploy_buffer 以下にしてトランシェ自動貸出を分離した現金検証
    quote = eco.bonds.bond_quote("normal", 2000, NOW)
    eco.bonds.bond_buy(1, "normal", 2000, NOW)
    eco.bonds.bond_settle(NOW + 3 * DAY)
    s = eco.bank.bank_status(NOW + 3 * DAY)
    assert _cash(eco, NOW + 3 * DAY) == pytest.approx(10_000 - (quote["payout"] - 2000) + s["thermostat"]["bailed"])
    assert s["bonds"] == 0


def test_a_sale_pays_the_refund_from_the_bank_and_the_discount_stays_with_the_bank(eco):
    eco.bonds.bond_buy(1, "normal", 2000, NOW)
    bond_id = eco.bonds.bond_list(1)["active"][0]["id"]
    ok, got = eco.bonds.bond_cancel(1, bond_id, NOW)
    assert ok and got < 2000
    assert _cash(eco) == pytest.approx(1_000_000 + 2000 - got)  # 銀行の儲けは、元本と手取りの差だけ
    assert eco.wallet.balance(1) == START - 2000 + got


def test_a_late_sale_above_the_principal_is_paid_by_the_bank(eco):
    eco.bank.bank_set_for(0, 10_000, 0)
    eco.bonds.bond_buy(1, "normal", 2000, NOW)
    bond_id = eco.bonds.bond_list(1)["active"][0]["id"]
    late = NOW + 3 * DAY - 3600
    ok, got = eco.bonds.bond_cancel(1, bond_id, late)
    assert ok and got > 2000
    s = eco.bank.bank_status(late)
    assert _cash(eco, late) == pytest.approx(10_000 - (got - 2000) + s["thermostat"]["bailed"])


def test_a_default_leaves_the_principal_with_the_bank(eco):
    eco.bank.bank_set_for(0, 10_000, 0)
    eco.bonds.bond_buy(1, "junk", 1000, NOW)
    eco.bonds.bond_settle(NOW + 3600, Always(0.0))
    s = eco.bank.bank_status(NOW + 3600)
    assert _cash(eco, NOW + 3600) == pytest.approx(11_000 - s["thermostat"]["burned"])
    assert s["bonds"] == 0


def test_the_bankruptcy_write_off_pays_the_seize_rate_from_the_bank(eco):
    eco.bonds.bond_buy(1, "junk", 1000, NOW)
    bond_id = eco.bonds.bond_list(1)["active"][0]["id"]
    with eco.db.tx():
        eco.bonds.bond_write_off_for(0, 1, bond_id, 500, NOW)
    s = eco.bank.bank_status(NOW)
    assert _cash(eco) == pytest.approx(1_000_500 - s["thermostat"]["burned"])
    assert eco.wallet.balance(1) == START - 1000 + 500
    row = eco.db.conn.execute("SELECT status, paid FROM bonds WHERE id=?", (bond_id,)).fetchone()
    assert tuple(row) == ("cancelled", 500)


def test_bond_flows_net_into_the_thermostat_only_as_the_banks_gain(eco):
    """元本の出し入れは熱量に数えず、倒産で残った元本だけが流入になる。"""
    eco.bonds.bond_buy(1, "junk", 1000, NOW)
    assert eco.bank.bank_status(NOW)["thermostat"]["load"] == pytest.approx(0)
    eco.bonds.bond_settle(NOW + 3600, Always(0.0))
    assert eco.bank.bank_status(NOW + 3600)["thermostat"]["load"] > 0


def test_panel_shows_the_bond_principal_outstanding(eco):
    from cogs.teiai.panel import bank_lines

    assert "帝愛社債" not in bank_lines(eco.bank.bank_status(NOW))
    eco.bonds.bond_buy(1, "normal", 2000, NOW)
    assert "帝愛社債の元本残高" in bank_lines(eco.bank.bank_status(NOW))


# ------------------------------------------------------------------ #
# 信用スプレッド λ(t) とジャンク債の途中売却（#190）
# ------------------------------------------------------------------ #
def test_credit_spread_is_baseline_when_flush_and_rises_monotonically_as_surplus_falls():
    liq = rates.LIQ_PARAMS
    k = bonds.JUNK
    lam_flush = bonds.credit_spread_per_day(k, 1e12, liq)
    lam_mid = bonds.credit_spread_per_day(k, liq.capacity, liq)
    lam_zero = bonds.credit_spread_per_day(k, 0.0, liq)
    lam_neg = bonds.credit_spread_per_day(k, -10_000.0, liq)
    assert lam_flush == pytest.approx(-math.log(0.8))  # 平時は λ0（満期までの倒産確率が 20% の基準値）
    assert lam_flush < lam_mid < lam_zero == lam_neg  # S が減るほど単調に上がり、S <= 0 で頭打ち
    assert lam_zero == pytest.approx(-math.log(0.8) + bonds.CRUNCH_SPREAD_PER_DAY)
    assert bonds.credit_spread_per_day(bonds.NORMAL, -10_000.0, liq) == 0.0  # 倒産しない債券は 0
    assert bonds.default_probability_at(k, k.hours, 1e12, liq) == pytest.approx(0.20)  # 平時は満期までに 20%
    assert bonds.default_probability_at(k, k.hours, 0.0, liq) == pytest.approx(1.0 - math.exp(-lam_zero))
    assert bonds.default_probability_at(k, 0.0, 0.0, liq) == 0.0  # 境界: 経過時間 0 なら倒産しない


def test_junk_sale_price_rises_with_elapsed_time_and_drops_in_a_credit_crunch():
    k = bonds.JUNK
    r = rates.BASE_RISK_FREE_PER_DAY
    face = 1200.0
    flush = [rates.bond_sale_payout(k, face, r, 1e12, tau) for tau in (1.0, 0.5, 0.1, 0.0)]
    assert flush == sorted(flush) and flush[-1] == 1200  # 生き残って経過するほど上がり、満期の瞬間は満期受取額そのもの
    assert all(0 < p <= face for p in flush)
    tight = [rates.bond_sale_payout(k, face, r, 0.0, tau) for tau in (1.0, 0.5, 0.1)]
    assert all(t < f for t, f in zip(tight, flush[:3], strict=True))  # 逼迫で λ(t) が跳ねると即座に時価が下がる
    assert rates.bond_sale_payout(k, face, r, 0.0, 0.0) == 1200  # 境界: 残り 0 日では生存割引を掛けない
    assert rates.bond_sale_payout(k, 0.0, r, 0.0, 1.0) == 0  # 境界: 満期受取額 0 なら 0
    assert rates.bond_sale_payout(bonds.NORMAL, face, r, 0.0, 1.0) == rates.bond_buyback_payout(face, r, 0.0, 1.0)


def test_junk_roundtrip_buy_then_sell_never_exceeds_the_payment():
    """無裁定: ジャンク債を買ってすぐ売っても、支払額を超えて戻らない（手数料＋信用スプレッド＋流動性）。#190"""
    r = rates.BASE_RISK_FREE_PER_DAY
    for surplus in (1e12, 100_000.0, 0.0, -50_000.0):  # 平時〜全力逼迫まで
        face, _rate = rates.bond_issue_quote(bonds.JUNK, r, surplus, 10_000)
        sale = rates.bond_sale_payout(bonds.JUNK, float(face), r, surplus, 1.0)
        assert 0 < sale < 10_000


def test_the_same_roll_survives_when_flush_but_defaults_in_a_crunch(eco):
    """倒産抽選もリアルタイムの λ(t) を参照する（#190）: 同じ乱数 0.30 でも、逼迫時は倒産する。"""
    eco.bank.bank_set_for(0, 1_000_000, 0)  # 潤沢
    eco.bonds.bond_buy(1, "junk", 1000, NOW)
    assert eco.bonds.bond_settle(NOW + DAY - 1, Always(0.30)) == []  # 平時の 24h 倒産確率は約 20% < 0.30
    eco.bank.bank_set_for(0, 0, 0)  # 超過準備ゼロ → 逼迫（λ(t) が上限まで上がる）
    eco.bonds.bond_buy(2, "junk", 1000, NOW)
    done = eco.bonds.bond_settle(NOW + 2 * DAY - 1, Always(0.30))
    assert {d["user_id"]: d["status"] for d in done} == {1: "paid", 2: "defaulted"}  # 逼迫時は約 38% > 0.30


def test_a_junk_bond_can_be_sold_midterm_and_the_bank_pays_the_market_price(eco):
    eco.bonds.bond_buy(1, "junk", 1000, NOW)
    row = eco.bonds.bond_list(1)["active"][0]
    price = eco.bonds.bond_price(row, NOW)
    assert 0 < price < 1000  # 倒産リスク（生存確率）＋手数料の分だけ元本割れ
    ok, got = eco.bonds.bond_cancel(1, row["id"], NOW)
    assert ok and got == price
    assert eco.wallet.balance(1) == START - 1000 + got
    assert _cash(eco) == pytest.approx(1_000_000 + 1000 - got)  # 元本と手取りの差だけが銀行の儲け
    assert eco.bonds.bond_list(1)["active"] == []


def test_a_surviving_junk_bond_is_worth_more_as_time_passes(eco):
    eco.bonds.bond_buy(1, "junk", 1000, NOW)
    row = eco.bonds.bond_list(1)["active"][0]
    early = eco.bonds.bond_price(row, NOW)
    later = eco.bonds.bond_price(row, NOW + 12 * 3600)
    assert later > early  # 半日生き残った分だけ時価が上がる（#190）
    ok, got = eco.bonds.bond_cancel(1, row["id"], NOW + 12 * 3600)
    assert ok and got == later


def test_junk_protection_pays_on_default_expires_worthless_and_sells_midterm(eco):
    """#286: ジャンク保護（CDS 買い）は倒産イベント発火で想定元本を受け取り、無事故満了で失効し、逼迫時は時価が上がる。"""
    eco.wallet.credit(1, 50_000, "テスト")
    eco.wallet.credit(2, 50_000, "テスト")
    eco.wallet.credit(3, 50_000, "テスト")

    # 1: 倒産イベント発火で想定元本を受け取る
    ok, _ = eco.bonds.bond_buy(1, "junk_prot", 5_000, NOW)
    assert ok
    row1 = eco.bonds.bond_list(1)["active"][0]
    notional1 = row1["face_value"]
    assert notional1 > 5_000
    done1 = eco.bonds.bond_settle(NOW + 3600, Always(0.0))
    assert [(d["user_id"], d["status"], d["paid"]) for d in done1] == [(1, "paid", notional1)]

    # 2: 無事故で満期を迎えると失効（paid=0）
    assert eco.bonds.bond_buy(2, "junk_prot", 5_000, NOW)[0]
    done2 = eco.bonds.bond_settle(NOW + DAY, Always(0.99))
    assert [(d["user_id"], d["status"], d["paid"]) for d in done2] == [(2, "defaulted", 0)]

    # 3: 銀行逼迫で λ(t) が上がるとプロテクションの途中売却時価が上昇する
    eco.bank.bank_set_for(0, 1_000_000, 0)
    assert eco.bonds.bond_buy(3, "junk_prot", 5_000, NOW)[0]
    row3 = eco.bonds.bond_list(3)["active"][0]
    calm_price = eco.bonds.bond_price(row3, NOW)
    eco.bank.bank_set_for(0, 0, 0)
    tight_price = eco.bonds.bond_price(row3, NOW)
    assert tight_price > calm_price


def test_loan_tranche_credit_loss_reduces_loaned_and_uses_duffie_singleton_yield(eco):
    """#286: 地下融資トランシェは Duffie-Singleton リスク調整金利で貸し出され、信用イベントで LGD 分だけ減損する。"""
    eco.bank.bank_set_for(0, 500_000, 0)
    with eco.db.tx():
        eco.bank.bank_sync_for(0, NOW)
        eco.bank.bank_sync_for(0, NOW + DAY)
    tranches = eco.db.conn.execute(
        "SELECT principal, rate_per_day FROM teiai_loan_tranches WHERE status='active'"
    ).fetchall()
    assert len(tranches) >= 1
    rf_yield = yield_curve.cir_yield(rates.CIR_PARAMS, rates.BASE_RISK_FREE_PER_DAY, 3.0)
    assert float(tranches[0]["rate_per_day"]) > rf_yield  # 無リスク金利 + λ^Q * LGD

    before_principal = float(tranches[0]["principal"])
    loss = eco.bank.bank_loan_credit_tick(NOW + DAY + 60, 1.0, Always(0.0))
    assert loss == pytest.approx(before_principal * bonds.LOAN_LGD)
    after_principal = float(
        eco.db.conn.execute("SELECT principal FROM teiai_loan_tranches WHERE status='active'").fetchone()[0]
    )
    assert after_principal == pytest.approx(before_principal * (1.0 - bonds.LOAN_LGD))
