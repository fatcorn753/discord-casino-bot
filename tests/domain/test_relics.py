"""発掘品の効果（種類ごとの素の効果・上限、双曲線型飽和）。"""

import random
from typing import cast

import pytest

from domain import horse as horse_mod
from domain import labor as lab
from domain import p2p, relics, shop, teiai
from domain.ports.contracts import LaborClickOk
from infra.db.repositories import open_repositories

pytestmark = pytest.mark.real_scope

G, U = 10, 1
DAY = "2026-11-10"
T0 = 1_700_000_000.0
H = 3600.0


@pytest.fixture
def eco(tmp_path):
    e = open_repositories(str(tmp_path / "t.db"), strict=True).for_guild(G)
    e.wallet.credit(U, 50_000, "テスト")
    return e


def give(eco, item, qty=1, uid=U):
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO inventory (guild_id, user_id, item_id, qty) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(guild_id, user_id, item_id) DO UPDATE SET qty = qty + excluded.qty",
            (eco.relics.guild_id, uid, item, qty),
        )


# ----------------------------- 純粋なロジック ----------------------------- #
def test_every_relic_has_buff_and_a_description():
    assert set(relics.BUFFS) == {
        i for i in shop.RELIC_VALUE if relics.split_id(i)[1] == 0
    }  # 全部の発掘品に、効果がある
    assert len({name for name, _ in relics.BUFFS.values()}) == len(relics.BUFFS)  # 効果は、種類ごとに別
    assert relics.BUFF_RATE == 0.01
    for item_id, (name, _) in relics.BUFFS.items():
        rate = relics.BUFF_RATES[item_id]
        cap = relics.BUFF_CAPS[name]
        one = relics.capped(rate, cap)
        assert f"+{one:.1%}" in relics.buff_text(item_id) and "重なります" in shop.BY_ID[item_id].desc


def test_buffs_stack_per_item_and_unknown_items_are_ignored():
    got = relics.buffs_of(["relic_fossil", "relic_fossil", "relic_crown", "carrot"])
    c = relics.capped
    assert got == {
        "click": round(c(0.02, 0.30), 6),
        "ore_big": round(c(0.05, 0.50), 6),
    }
    assert relics.buffs_of({"relic_bone": 3, "relic_tear": 0, "carrot": 5}) == {"crit": round(c(0.03, 0.30), 6)}
    assert relics.buffs_of([]) == {}


def test_chance_round_keeps_the_average_exact():
    rng = random.Random(1)
    mean = sum(relics.chance_round(10.1, rng) for _ in range(20000)) / 20000
    assert 10.07 < mean < 10.13 and relics.chance_round(7.0, rng) == 7


# ----------------------------- 効果 ----------------------------- #
class _NoCrit(random.Random):  # 鉱脈ヒットを起こさない（random() が 1.0 なら、しきい値を超えない）
    def random(self):
        return 1.0

    def choices(self, *a, **kw):
        return random.choices(*a, **kw)


def test_fossil_raises_click_pay_by_one_percent_on_average(eco, monkeypatch):
    monkeypatch.setattr(lab, "COMBO_SIZE", 10**9)  # コンボ（10回ごとの上乗せ）で平均がずれないようにする
    monkeypatch.setattr(lab, "LOAD_DOUBLE_CLICKS", 10**9)  # その日の累積負荷で疲労が重くならないようにする
    plain = 0
    for k in range(1000):
        r = eco.labor.labor_click(U, T0 + k * 2000, DAY, rng=_NoCrit())  # 疲労が回復するほど、間をあける
        assert r["ok"] is True
        plain += r["pay"]
    other = open_repositories(eco.db.db_path, strict=True).for_guild(G)
    give(other, "relic_fossil", uid=2)
    other.wallet.credit(2, 1_000, "テスト")
    buffed = sum(
        cast("LaborClickOk", other.labor.labor_click(2, T0 + k * 2000, DAY, rng=_NoCrit()))["pay"] for k in range(1000)
    )
    assert plain == 5 * 1000  # 工具なし・疲労なしで、1回5
    assert 5_010 < buffed < 5_100  # 平均で +1%（確率で切り上げる）


def test_bone_raises_crit_pay_without_changing_idle_wage(eco, monkeypatch):
    monkeypatch.setattr(lab, "COMBO_SIZE", 10**9)
    monkeypatch.setattr(lab, "LOAD_DOUBLE_CLICKS", 10**9)

    class _AlwaysCrit(random.Random):
        def random(self):
            return 0.0

        def choices(self, *a, **kw):
            return ["copper"]

    plain = cast("LaborClickOk", eco.labor.labor_click(U, T0, DAY, rng=_AlwaysCrit()))
    assert plain["crit"] is True
    other = open_repositories(eco.db.db_path, strict=True).for_guild(G)
    give(other, "relic_bone_s2", uid=2)  # crit ≈ +26.5%
    other.wallet.credit(2, 1_000, "テスト")
    buffed = cast("LaborClickOk", other.labor.labor_click(2, T0, DAY, rng=_AlwaysCrit()))
    assert buffed["crit"] is True and buffed["pay"] > plain["pay"]


def test_meteor_raises_relic_luck_without_changing_ore_or_wage():
    worker = [{"id": 1, "kind": "excavator", "expires_at": 9e9}]
    base = lab.settle_plan(worker, True, 0.0, 10 * H, 0, 0, random.Random(1))
    boosted = lab.settle_plan(worker, True, 0.0, 10 * H, 0, 0, random.Random(1), relic_luck_bonus=0.50)
    assert boosted["ores"] == base["ores"] and boosted["gain"] == base["gain"]
    rng = random.Random(7)
    a = sum(sum(lab.roll_relics("excavator", 24, 0.0, rng).values()) for _ in range(5000))
    b = sum(sum(lab.roll_relics("excavator", 24, 0.50, rng).values()) for _ in range(5000))
    assert b > a * 1.25


def test_vase_reduces_click_fatigue_gain(eco):
    from cogs.labor.embeds import click_gain

    eco.labor.labor_click(U, T0, DAY, rng=_NoCrit())
    other = open_repositories(eco.db.db_path, strict=True).for_guild(G)
    give(other, "relic_vase_s2", uid=2)  # fatigue_cut ≈ +19.2%
    other.wallet.credit(2, 1_000, "テスト")
    other.labor.labor_click(2, T0, DAY, rng=_NoCrit())
    st0 = eco.labor.labor_state(U, T0 + 1, DAY)
    st1 = other.labor.labor_state(2, T0 + 1, DAY)
    assert st1["fatigue"] < st0["fatigue"]
    assert click_gain(st1) < click_gain(st0)


def test_crown_raises_big_ore_value_and_not_daily_bonus(eco):
    import datetime

    d = datetime.date(2026, 11, 10)
    first = eco.wallet.claim_daily(U, d, 0)
    other = open_repositories(eco.db.db_path, strict=True).for_guild(G)
    give(other, "relic_crown", uid=2)
    got = other.wallet.claim_daily(2, d, 0)
    assert got.amount == first.amount  # 👑はデイリーを増やさない（#395）
    assert lab.ore_gain({"copper": 2, "gold": 1}, ore_big_bonus=0.50) == lab.ore_gain({"copper": 2, "gold": 1})
    assert lab.ore_gain({"diamond": 1, "vein": 1}, ore_big_bonus=0.50) == round(lab.ORE_VALUE["diamond"] * 1.5) + round(
        lab.ORE_VALUE["vein"] * 1.5
    )


def test_tear_adds_prize_buff_to_the_owners_prize(eco):
    give(eco, shop.HORSE_VOUCHER)
    ok, hid = eco.horses.horse_create(U, "ホース", "栗毛", "🟥")
    assert ok
    rid = eco.races.race_create_special(T0, 10, 10)
    assert eco.races.race_register(U, hid, rid, T0 + 1)[0]
    field = eco.races.race_close_entries(rid, random.Random(2))
    eco.races.race_set_odds(rid, horse_mod.make_all_odds(field["runners"]))
    give(eco, "relic_tear")
    bonus = relics.buffs_of({"relic_tear": 1})["prize"]
    before = eco.wallet.balance(U)
    result = eco.races.race_run(rid, 9.0, random.Random(3))
    prize = result["prizes"].get(U, 0)
    if prize:  # 入賞したとき: 賞金に prize バフが掛かる
        want = {
            round(round(round(p * horse_mod.prize_pool_scale(1, p)) * (1 + bonus)) * (1 - teiai.HORSE_PRIZE_SKIM_RATE))
            for p in horse_mod.PRIZES
        }
        assert prize in want
        assert eco.wallet.balance(U) >= before + prize - 1


def test_listed_relics_do_not_give_their_buff_and_the_buff_returns_after_cancelling(eco):
    give(eco, "relic_bone")
    one = round(relics.capped(0.01, 0.30), 6)
    assert eco.relics._relic_buffs(U) == {"crit": one}
    ok, lid = eco.p2p.p2p_list(U, "item", "relic_bone", 1, "fixed", shop.RELIC_VALUE["relic_bone"], None, T0)
    assert ok and eco.relics._relic_buffs(U) == {}  # 出品中は、持ち物にない
    assert eco.p2p.p2p_cancel(U, lid, T0 + 1)[0] and eco.relics._relic_buffs(U) == {"crit": one}
    assert p2p.tradable("relic_bone")


def test_all_six_buffs_can_be_held_together_and_stack_by_count(eco):
    for item_id in relics.BUFFS:
        give(eco, item_id, 3)
    assert eco.relics._relic_buffs(U) == {
        name: round(relics.capped(relics.BUFF_RATES[item_id] * 3, relics.BUFF_CAPS[name]), 6)
        for item_id, (name, _) in relics.BUFFS.items()
    }


def test_star_ids_buffs_and_values():
    assert relics.split_id("relic_fossil_s2") == ("relic_fossil", 2) and relics.split_id("relic_fossil") == (
        "relic_fossil",
        0,
    )
    assert relics.buffs_of({"relic_fossil_s1": 1, "relic_fossil": 3, "relic_bone_s2": 1}) == {
        "click": round(relics.capped(0.15 + 0.03, 0.30), 6),  # ★1 は素の効果 1% × 15
        "crit": round(relics.capped(2.25, 0.30), 6),  # ★2 は 1% × 15²。上限 30% の手前で止まる
    }
    assert shop.BY_ID["relic_fossil_s2"].name == "三葉虫の化石★★" and shop.RELIC_VALUE["relic_fossil_s2"] == 50_000
    assert f"+{relics.capped(0.15, 0.30):.1%}" in relics.buff_text("relic_fossil_s1")


def test_merge_ten_into_one_star_and_stack_further(eco):
    give(eco, "relic_fossil", 25)
    ok, new = eco.relics.relic_merge(U, "relic_fossil")
    assert ok and new == "relic_fossil_s1"
    assert eco.relics.relic_stock(U) == {"relic_fossil": 15, "relic_fossil_s1": 1}
    assert (
        eco.relics.relic_merge(U, "relic_fossil")[0] and eco.relics.relic_merge(U, "relic_fossil")[0] is False
    )  # 5個では足りない
    assert abs(eco.relics._relic_buffs(U)["click"] - relics.capped(0.35)) < 1e-6  # 残り5個 ×1% + ★1 が2個 ×15%
    give(eco, "relic_fossil_s1", 8)  # ★1 が10個になる
    assert eco.relics.relic_merge(U, "relic_fossil_s1") == (True, "relic_fossil_s2")


def test_max_star_and_non_relics_cannot_merge(eco):
    give(eco, "relic_tear_s3", 10)
    ok, reason = eco.relics.relic_merge(U, "relic_tear_s3")
    assert not ok and reason.code == "relic_max_star"
    assert not eco.relics.relic_merge(U, "carrot")[0]


def test_merging_raises_the_buff_but_it_never_passes_the_cap():
    """合体すると効果が上がる（合体したくなる）。どれだけ集めても上限を超えない（インフレの元にならない。#358）。"""
    ten = relics.buffs_of({"relic_fossil": 10})["click"]
    star = relics.buffs_of({"relic_fossil_s1": 1})["click"]
    assert star > ten
    assert relics.buffs_of({"relic_fossil_s3": 100, "relic_fossil": 999})["click"] <= relics.BUFF_CAP
    assert relics.capped(0.0) == 0.0 and relics.capped(0.001) == pytest.approx(0.001, rel=0.01)


def test_labor_panel_shows_the_actual_capped_effect():
    """画面には、上限で頭打ちにしたあとの実際の効果を出す（素の効果ではない）。"""
    from cogs.labor.embeds import relic_effect_text

    text = relic_effect_text({"relic_fossil": 10, "relic_bone_s3": 1})
    assert f"+{relics.capped(0.10, 0.30):.1%}" in text
    assert f"+{relics.capped(relics.raw_buff(3), 0.30):.1%}" in text
    assert "3375" not in text
    assert relic_effect_text({}) == ""
