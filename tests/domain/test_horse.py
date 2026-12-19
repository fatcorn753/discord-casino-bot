"""競馬: ステータスの配分、シミュレーションとオッズ、馬の購入・出走・馬券・精算。"""

import datetime
import random
import time

import pytest

from domain import horse as h
from domain import shop, teiai
from domain.errors import Failure
from domain.types import INITIAL_BALANCE
from infra.db.race import race_slots
from infra.db.repositories import open_repositories
from tests.fakes import must
from tests.support import set_test_balance, set_test_debt

U, V, W = 1, 2, 3
NOW = 1_000_000.0


@pytest.fixture
def eco(tmp_path):
    return open_repositories(str(tmp_path / "t.db"))


def give(eco, uid, item, qty=1):
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO inventory (guild_id, user_id, item_id, qty) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(guild_id, user_id, item_id) DO UPDATE SET qty = qty + excluded.qty",
            (eco.horses.guild_id, uid, item, qty),
        )


def make_horse(eco, uid=U, name="テストホース"):
    eco.wallet.credit(uid, 50_000, "テスト")
    give(eco, uid, shop.HORSE_VOUCHER)
    ok, hid = eco.horses.horse_create(uid, name, "栗毛", "🟥")
    assert ok, hid
    return hid


# ----------------------------- ステータスと名前 ----------------------------- #
def test_stats_total_is_fixed_and_carrot_moves_points_within_limits():
    s = dict(h.DEFAULT_STATS)
    assert h.valid_stats(s) and sum(s.values()) == h.STAT_TOTAL
    ok, new = h.move_points(s, "speed", "guts")
    assert (
        ok
        and not isinstance(new, Failure)
        and new["speed"] == 45
        and new["guts"] == 55
        and sum(new.values()) == h.STAT_TOTAL
    )
    assert not h.move_points(s, "speed", "speed")[0]
    low = {"speed": 20, "stamina": 60, "power": 60, "guts": 60}
    res = h.move_points(low, "speed", "guts")
    assert not res[0] and isinstance(res[1], Failure) and res[1].code == "horse_stat_at_min"
    high = {"speed": 80, "stamina": 40, "power": 40, "guts": 40}
    res = h.move_points(high, "stamina", "speed")
    assert not res[0] and isinstance(res[1], Failure) and res[1].code == "horse_stat_at_max"


def test_random_stats_are_always_valid():
    rng = random.Random(1)
    assert all(h.valid_stats(h.random_stats(rng)) for _ in range(500))


def test_move_points_rejects_nonpositive_carrots():
    s = dict(h.DEFAULT_STATS)
    for carrots in (0, -1, -3):
        ok, res = h.move_points(s, "speed", "guts", carrots=carrots)
        assert (
            not ok and isinstance(res, Failure) and res.code == "horse_invalid_carrots"
        )  # 逆方向移動を通さない（#467）
    ok, new = h.move_points(s, "speed", "guts", carrots=2)
    assert ok and not isinstance(new, Failure) and new["speed"] == 40 and new["guts"] == 60  # 正の本数は従来どおり


def test_random_stats_rejects_unreachable_totals():
    rng = random.Random(1)
    n = len(h.STAT_KEYS)
    for total in (0, h.STAT_MIN * n - 1, h.STAT_MAX * n + 1, 10**6):
        with pytest.raises(ValueError):
            h.random_stats(rng, total=total)  # 範囲外では無限ループせず例外にする（#467）
    low = h.STAT_MIN * n
    stats = h.random_stats(rng, total=low)  # 下限ちょうどは全ステータス最低値で作れる
    assert sum(stats.values()) == low and all(v == h.STAT_MIN for v in stats.values())
    assert h.valid_stats(h.random_stats(rng))  # 既定値は従来どおり


@pytest.mark.parametrize("name", ["", "   ", "あ" * 13, "@everyone", "a<b", "http://x", "a`b", "a*b", "x\ny"])
def test_bad_horse_names_are_rejected(name):
    assert not h.check_name(name)[0]


def test_good_horse_names_are_trimmed():
    assert h.check_name("  ハヤテ ") == (True, "ハヤテ")


# ----------------------------- シミュレーションとオッズ ----------------------------- #
def field(rng, n=8):
    out = []
    for i in range(n):
        s = h.random_stats(rng)
        out.append(h.Runner(i + 1, f"h{i}", s["speed"], s["stamina"], s["power"], s["guts"], form=h.random_form(rng)))
    return out


def test_race_is_decided_by_the_seed_and_has_a_full_order():
    runners = field(random.Random(3))
    a = h.simulate(runners, h.Track(1800, "良"), random.Random(9), keep_frames=True)
    b = h.simulate(runners, h.Track(1800, "良"), random.Random(9))
    assert a["order"] == b["order"] and sorted(a["order"]) == list(range(8))
    assert all(x <= y for x, y in zip(a["times"], a["times"][1:], strict=False))  # 着順 = ゴールの時刻の順
    first, last = a["frames"][0], a["frames"][-1]
    assert first == [0.0] * 8 and all(p == 1.0 for p in last)


def test_the_stronger_build_wins_more_often_but_not_always():
    strong = h.Runner(1, "s", 62, 50, 44, 44)
    weak = h.Runner(2, "w", 38, 50, 56, 56)
    win, _ = h.estimate([strong, weak], h.Track(1200, "良"), sims=1500, seed=1)
    assert 0.55 < win[0] < 0.97  # 強い馬が有利だが、負けることもある


def _record_runner(lane, races, wins, places, form=0, **stats):
    s = {"speed": 50, "stamina": 50, "power": 50, "guts": 50, **stats}
    return h.Runner(lane, f"r{lane}", s["speed"], s["stamina"], s["power"], s["guts"], form, races, wins, places)


def test_odds_follow_the_record_keep_the_house_edge_and_round_down():
    runners = [
        _record_runner(i + 1, 10, w, p) for i, (w, p) in enumerate([(6, 9), (3, 6), (2, 5), (1, 4)] + [(0, 2)] * 4)
    ]
    odds = h.make_odds(runners)
    for ow, op in odds:
        assert ow == int(ow * 10) / 10 and 1.0 <= ow <= h.MAX_ODDS and 1.0 <= op <= h.MAX_ODDS
    wins = [o[0] for o in odds]
    assert wins == sorted(wins)  # 成績がよい順に、オッズが低い
    assert (
        sum((1 - h.TAKEOUT) / o for o in wins) <= 1.05
    )  # 控除ぶん、勝つ確率の見積もりの合計は 1 を超えない（切り捨ての余裕だけ）


def test_a_first_run_horse_pays_more_than_an_average_veteran():
    runners = [_record_runner(1, 0, 0, 0)] + [_record_runner(i, 8, 1, 3) for i in range(2, 9)]
    odds = h.make_all_odds(runners)
    assert odds["win"]["1"] > odds["win"]["2"] and odds["place"]["1"] > odds["place"]["2"]


def test_few_runs_pull_the_record_toward_the_average():
    lucky_once = [_record_runner(1, 1, 1, 1)] + [_record_runner(i, 10, 1, 3) for i in range(2, 9)]
    proven = [_record_runner(1, 10, 10, 10)] + [_record_runner(i, 10, 1, 3) for i in range(2, 9)]
    assert (
        h.make_all_odds(lucky_once)["win"]["1"] > h.make_all_odds(proven)["win"]["1"]
    )  # 1戦1勝より、10戦10勝のほうが低い


def test_form_moves_the_odds_but_stats_do_not():
    base = [_record_runner(i, 8, 1, 3) for i in range(1, 9)]
    good = [_record_runner(1, 8, 1, 3, form=1)] + base[1:]
    bad = [_record_runner(1, 8, 1, 3, form=-1)] + base[1:]
    strong = [_record_runner(1, 8, 1, 3, speed=80, stamina=40, power=40, guts=40)] + base[1:]
    flat = h.make_all_odds(base)["win"]["1"]
    assert h.make_all_odds(good)["win"]["1"] < flat < h.make_all_odds(bad)["win"]["1"]  # 好調ほど低い
    assert h.make_all_odds(strong)["win"]["1"] == flat  # ステータスは、オッズに入らない


def test_make_all_odds_guards_zero_denominators(monkeypatch):
    """少頭数や win[a] == 1.0 でも、1 - win[a] / 1 - win[a] - win[b] のゼロ除算で落ちない（#467）。"""
    one = [h.Runner(1, "a", 50, 50, 50, 50)]
    assert h.make_all_odds(one)["win"] == {"1": 1.0}  # 1頭立て
    two = [h.Runner(1, "a", 50, 50, 50, 50), h.Runner(2, "b", 50, 50, 50, 50)]
    assert set(h.make_all_odds(two)["quinella"]) == {"1-2"}  # 2頭立て
    monkeypatch.setattr(h, "_win_weights", lambda runners: [1.0, 0.0])  # win[a] == 1.0
    odds = h.make_all_odds(two)
    assert odds["quinella"]["1-2"] == h.MAX_COMBO_ODDS  # 起こり得ない組み合わせは上限倍率
    assert odds["exacta"]["1>2"] == h.MAX_COMBO_ODDS
    three = [h.Runner(i + 1, f"h{i}", 50, 50, 50, 50) for i in range(3)]
    monkeypatch.setattr(h, "_win_weights", lambda runners: [0.5, 0.5, 0.0])  # 1 - win[a] - win[b] == 0
    odds = h.make_all_odds(three)
    assert odds["trio"] and all(o == h.MAX_COMBO_ODDS for o in odds["trio"].values())


def test_odds_on_a_track_come_from_trial_runs_not_the_record(monkeypatch):
    monkeypatch.setattr(h, "ODDS_SIMS", 300)
    base = [_record_runner(i, 8, 1, 3) for i in range(1, 9)]
    strong = [_record_runner(1, 8, 1, 3, speed=80, stamina=40, power=40, guts=40)] + base[1:]
    proven = [_record_runner(1, 10, 10, 10, speed=80, stamina=40, power=40, guts=40)] + base[1:]
    track = h.Track(h.DISTANCES[0], h.GOINGS[0])
    by_record = h.make_all_odds(strong)
    trials = h.make_all_odds(strong, track)
    assert trials["win"]["1"] < by_record["win"]["1"]  # このコースで強い馬は、オッズが下がる
    assert set(trials) == set(by_record) and set(trials["trio"]) == set(by_record["trio"])  # 馬券の種類は同じ
    assert h.make_all_odds(proven, track) == trials  # 戦績は、オッズに入らない


def test_trial_odds_never_pay_more_than_the_counted_chance_allows(monkeypatch):
    monkeypatch.setattr(h, "ODDS_SIMS", 300)
    rng = random.Random(5)
    runners, track = field(rng), h.random_track(rng)
    probs = h.estimate_all(runners, track, 300)
    odds = h.make_all_odds(runners, track)
    for kind, table in odds.items():
        takeout = h.TAKEOUT if kind in ("win", "place") else h.COMBO_TAKEOUT
        for key, o in table.items():
            # 数えた確率で見ても、期待値は控除ぶん下回る（数え誤差の分は、さらに低く見積もる）
            assert o * probs[kind].get(key, 0.0) <= 1 - takeout + 1e-9
    never = [k for k in odds["trio"] if k not in probs["trio"]]
    assert never and all(odds["trio"][k] == h.MAX_COMBO_ODDS for k in never)  # 1回も出ない組み合わせは最高倍率
    monkeypatch.setattr(h, "ODDS_SAFETY_Z", 0.0)
    looser = h.make_all_odds(runners, track)
    assert all(looser["win"][k] >= odds["win"][k] for k in odds["win"])  # 寄せを外すと、オッズは下がらない


def test_npc_records_are_plausible():
    rng = random.Random(3)
    for _ in range(200):
        races, wins, places = h.npc_record(rng)
        assert 0 <= wins <= places <= races <= 12


def test_favorite_and_longshot_spread_is_reasonable():
    rng = random.Random(7)
    tops, bottoms = [], []
    for k in range(12):
        win, _ = h.estimate(field(rng), h.random_track(rng), sims=800, seed=k)
        tops.append(max(win))
        bottoms.append(min(win))
    assert 0.2 < sum(tops) / len(tops) < 0.6 and sum(bottoms) / len(bottoms) < 0.05


def test_race_slots_are_once_a_day_at_20_on_weekdays_in_local_time():
    tz = 9.0
    # 2026-11-9は月曜（平日）: 20時の1回だけ
    base = datetime.datetime(2026, 11, 9, 11, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=tz))).timestamp()
    slots = race_slots(base, tz)
    local = [datetime.datetime.fromtimestamp(s, datetime.timezone(datetime.timedelta(hours=tz))) for s in slots[:2]]
    assert [(x.day, x.hour) for x in local] == [(9, 20), (10, 20)]
    day = [
        s
        for s in slots
        if datetime.datetime.fromtimestamp(s, datetime.timezone(datetime.timedelta(hours=tz))).day == 10
    ]
    assert len(day) == 1  # 2026-11-10も火曜（平日）


def test_race_slots_are_once_a_day_on_weekends():
    tz = 9.0
    # 2026-11-14は土曜（休日）: 20時の1回だけ
    base = datetime.datetime(2026, 11, 14, 0, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=tz))).timestamp()
    slots = race_slots(base, tz, days=0)
    hours = {datetime.datetime.fromtimestamp(s, datetime.timezone(datetime.timedelta(hours=tz))).hour for s in slots}
    assert hours == {20} and len(slots) == 1


# ----------------------------- 馬 ----------------------------- #
def test_horse_needs_a_voucher_and_is_limited_to_three(eco):
    ok, reason = eco.horses.horse_create(U, "なし", "栗毛", "🟥")
    assert not ok and reason.code == "horse_no_voucher"
    ids = [make_horse(eco, U, f"馬{i}") for i in range(3)]
    assert len(set(ids)) == 3
    give(eco, U, shop.HORSE_VOUCHER)
    ok, reason = eco.horses.horse_create(U, "4頭目", "栗毛", "🟥")
    assert (
        not ok and reason.code == "horse_max_owned" and eco.shop.inventory(U)[shop.HORSE_VOUCHER] == 1
    )  # 券は減らない
    assert not eco.horses.horse_create(V, "x", "ない毛色", "🟥")[0]


def test_carrot_moves_five_points_and_is_consumed(eco):
    hid = make_horse(eco)
    ok, reason = eco.horses.horse_carrot(U, hid, "speed", "guts")
    assert not ok and reason.code == "horse_no_carrot"
    give(eco, U, shop.CARROT, 2)
    ok, stats = eco.horses.horse_carrot(U, hid, "speed", "guts")
    assert ok and stats["speed"] == 45 and stats["guts"] == 55 and eco.shop.inventory(U)[shop.CARROT] == 1
    assert not eco.horses.horse_carrot(V, hid, "speed", "guts")[0]  # 他人の馬には使えない
    assert sum(eco.horses.horse_get(hid)[k] for k in h.STAT_KEYS) == h.STAT_TOTAL


def test_gold_carrot_adds_ten_points_in_two_picks(eco):
    hid = make_horse(eco)
    assert eco.horses.horse_gold_carrot(U, hid, "speed", "guts")[1].code == "horse_no_gold_carrot"  # 持っていない
    give(eco, U, shop.GOLD_CARROT, 3)
    assert not eco.horses.horse_gold_carrot(V, hid, "speed", "guts")[0]  # 他人の馬には使えない
    ok, stats = eco.horses.horse_gold_carrot(U, hid, "speed", "guts")
    assert ok and stats["speed"] == 55 and stats["guts"] == 55
    assert sum(stats.values()) == h.STAT_TOTAL + 10 and eco.horses.horse_get(hid)["bonus"] == 10
    other = make_horse(eco, U, "二頭目")
    ok, stats = eco.horses.horse_gold_carrot(U, other, "speed", "speed")  # 同じところに2回
    assert ok and stats["speed"] == 60 and eco.shop.inventory(U)[shop.GOLD_CARROT] == 1


def test_gold_carrot_is_limited_to_one_per_horse(eco):
    hid = make_horse(eco)
    give(eco, U, shop.GOLD_CARROT, 3)
    assert eco.horses.horse_gold_carrot(U, hid, "speed", "guts")[0]
    ok, why = eco.horses.horse_gold_carrot(U, hid, "power", "power")
    assert (
        not ok and why.code == "horse_gold_carrot_max" and eco.shop.inventory(U)[shop.GOLD_CARROT] == 2
    )  # 失敗では減らない
    assert eco.horses.horse_get(hid)["bonus"] == 10


def test_gold_carrot_cannot_push_one_stat_over_the_max(eco):
    hid = make_horse(eco)
    give(eco, U, shop.GOLD_CARROT, 1)
    with eco.db.tx():
        eco.db.conn.execute("UPDATE horses SET speed=75 WHERE id=?", (hid,))
    ok, why = eco.horses.horse_gold_carrot(U, hid, "speed", "guts")  # 75+5=80 は OK
    assert ok
    other = make_horse(eco, U, "二頭目")
    give(eco, U, shop.GOLD_CARROT, 1)
    with eco.db.tx():
        eco.db.conn.execute("UPDATE horses SET speed=75 WHERE id=?", (other,))
    ok, why = eco.horses.horse_gold_carrot(U, other, "speed", "speed")  # 75+10=85 は不可
    assert not ok and why.code == "horse_stat_at_max"


def test_retire_value_rewards_a_good_record_and_charges_for_a_bad_one():
    assert h.retire_value(0, 0, 0) == 0
    assert h.retire_value(10, 5, 8) > h.retire_value(10, 2, 4) > 0 > h.retire_value(10, 0, 1)
    assert h.retire_value(100, 100, 100) == h.RETIRE_MAX and h.retire_value(100, 0, 0) == -h.RETIRE_FEE_MAX


def test_retire_pays_or_charges_and_removes_the_horse(eco):
    good = make_horse(eco, U, "良い馬")
    with eco.db.tx():
        eco.db.conn.execute("UPDATE horses SET races=10, wins=4, places=7 WHERE id=?", (good,))
    before = eco.wallet.balance(U)
    ok, value = eco.horses.horse_retire(U, good)
    assert ok and value == h.retire_value(10, 4, 7) > 0 and eco.wallet.balance(U) > before
    assert eco.horses.horse_list(U) == [] and not eco.horses.horse_retire(U, good)[0]  # もう持っていない
    bad = make_horse(eco, U, "弱い馬")
    with eco.db.tx():
        eco.db.conn.execute("UPDATE horses SET races=10, wins=0, places=1 WHERE id=?", (bad,))
    before = eco.wallet.balance(U)
    ok, value = eco.horses.horse_retire(U, bad)
    assert ok and value < 0 and eco.wallet.balance(U) == before + value  # 引退費用を払う


def test_retire_is_refused_for_other_owners_scheduled_horses_and_when_the_fee_cannot_be_paid(eco):
    hid = make_horse(eco, U)
    assert not eco.horses.horse_retire(V, hid)[0]
    rid = open_race(eco)
    assert eco.races.race_register(U, hid, rid, NOW + 1)[0]
    ok, why = eco.horses.horse_retire(U, hid)
    assert not ok and why.code == "horse_busy_no_retire"
    eco.races.race_withdraw(U, hid, rid, NOW + 2)
    with eco.db.tx():
        eco.db.conn.execute("UPDATE horses SET races=20, wins=0, places=0 WHERE id=?", (hid,))
        set_test_balance(eco, U, 100, guild_id=eco.horses.guild_id)
    ok, why = eco.horses.horse_retire(U, hid)
    assert not ok and why.code == "horse_retire_fee_short" and eco.horses.horse_get(hid)["owner_id"] == U


def test_closing_entries_copies_the_record_and_gives_npcs_one(eco):
    hid = make_horse(eco, U)
    with eco.db.tx():
        eco.db.conn.execute("UPDATE horses SET races=6, wins=2, places=4 WHERE id=?", (hid,))
    rid = open_race(eco)
    assert eco.races.race_register(U, hid, rid, NOW + 1)[0]
    eco.races.race_close_entries(rid, random.Random(2))
    rows = eco.races.race_entries(rid)
    mine = next(e for e in rows if e["horse_id"] == hid)
    assert (mine["races"], mine["wins"], mine["places"]) == (6, 2, 4)
    assert all(e["wins"] <= e["places"] <= e["races"] for e in rows)


# ----------------------------- レースの流れ ----------------------------- #
def open_race(eco, now=NOW):
    return eco.races.race_create_special(now, 10, 10)


def test_full_race_flow_pays_bettors_and_owners_and_is_settled_once(eco):
    hid = make_horse(eco, U)
    rid = open_race(eco)
    before = eco.wallet.balance(U)
    assert eco.races.race_register(U, hid, rid, NOW + 1) == (True, "")
    assert eco.wallet.balance(U) == before - h.ENTRY_FEE
    assert eco.races.race_register(U, hid, rid, NOW + 2)[1].code in ("race_one_horse_per_owner", "race_horse_busy")
    field_ = eco.races.race_close_entries(rid, random.Random(1))
    assert len(field_["runners"]) == h.FIELD_SIZE
    eco.races.race_set_odds(rid, h.make_odds(field_["runners"]))
    entries = eco.races.race_entries(rid)
    assert (
        sorted(e["lane"] for e in entries) == list(range(1, 9)) and sum(1 for e in entries if e["owner_id"] == U) == 1
    )
    eco.wallet.credit(V, 20_000, "テスト")
    # 全頭に単勝を買う → ちょうど1頭が当たる
    for lane in range(1, 9):
        assert eco.races.race_bet(V, rid, "win", lane, 100, NOW + 700)[0]
    result = eco.races.race_run(rid, 9.0, random.Random(5))
    assert result is not None and eco.races.race_run(rid, 9.0, random.Random(5)) is None  # 二重に精算しない
    winners = [b for b in result["bets"] if b["payout"]]
    assert len(winners) == 1 and winners[0]["lane"] == result["entries"][result["order"][0]]["lane"]
    assert eco.races.race_get(rid)["status"] == "done" and all(b["payout"] >= 0 for b in result["bets"])
    mine = next(e for e in result["entries"] if e["owner_id"] == U)
    gross = h.PRIZES[mine["finish"] - 1] if mine["finish"] <= 3 else 0
    scale = h.prize_pool_scale(1, gross)  # 人間の馬は1頭だけなので、出走料ぶんしか払えない
    prize = round(round(gross * scale) * (1 - teiai.HORSE_PRIZE_SKIM_RATE)) if gross else 0
    assert result["prizes"].get(U, 0) == prize
    stats = eco.horses.horse_get(hid)
    assert stats["races"] == 1 and stats["wins"] == (1 if mine["finish"] == 1 else 0) and stats["earnings"] == prize


def test_bet_rules(eco):
    rid = open_race(eco)
    eco.wallet.credit(V, 300_000, "テスト")
    assert (
        eco.races.race_bet(V, rid, "win", 1, 100, NOW + 1)[1].code == "race_bet_unavailable"
    )  # 締切前（発売前）は買えない
    field_ = eco.races.race_close_entries(rid, random.Random(2))
    eco.races.race_set_odds(rid, h.make_odds(field_["runners"]))
    assert eco.races.race_bet(V, rid, "win", 1, 100, NOW + 10_000)[1].code == "race_bet_closed"
    assert eco.races.race_bet(V, rid, "win", 1, 50, NOW + 700)[1].code == "race_stake_range"
    assert eco.races.race_bet(V, rid, "win", 1, h.MAX_STAKE + 1, NOW + 700)[1].code == "race_stake_range"
    assert eco.races.race_bet(V, rid, "bogus", 1, 100, NOW + 700)[1].code == "race_select_bet_kind"
    assert eco.races.race_bet(V, rid, "win", 9, 100, NOW + 700)[1].code == "race_lane_not_running"
    for _ in range(3):
        assert eco.races.race_bet(V, rid, "place", 1, h.MAX_STAKE, NOW + 700)[0]
    assert eco.races.race_bet(V, rid, "place", 1, 100, NOW + 700)[1].code == "race_max_stake"
    ok_w, why_w = eco.races.race_bet(W, rid, "win", 1, 100, NOW + 700)
    assert (not ok_w and why_w.code == "insufficient_balance") or eco.wallet.balance(W) >= 100


def test_bet_locks_in_the_odds_and_place_pays_for_top_three(eco):
    rid = open_race(eco)
    eco.wallet.credit(V, 100_000, "テスト")
    field_ = eco.races.race_close_entries(rid, random.Random(2))
    eco.races.race_set_odds(rid, [(5.0, 2.0)] * h.FIELD_SIZE)
    ok, bet = eco.races.race_bet(V, rid, "place", 3, 1000, NOW + 700)
    assert ok and bet["odds"] == 2.0 and eco.wallet.balance(V) == INITIAL_BALANCE + 100_000 - 1000
    eco.races.race_set_odds(rid, [(9.0, 9.0)] * h.FIELD_SIZE)  # あとでオッズが変わっても、買った時点のオッズ
    result = eco.races.race_run(rid, 9.0, random.Random(3))
    mine = next(b for b in result["bets"] if b["user_id"] == V)
    in_top3 = any(result["entries"][i]["lane"] == 3 for i in result["order"][:3])
    assert mine["payout"] == (2000 if in_top3 else 0)
    assert eco.wallet.balance(V) == INITIAL_BALANCE + 100_000 - 1000 + mine["payout"]
    assert field_["track"].distance in h.DISTANCES


def test_registration_rules_withdraw_and_close(eco):
    a, b = make_horse(eco, U, "ア"), make_horse(eco, V, "イ")
    rid = open_race(eco)
    assert not eco.races.race_register(V, a, rid, NOW + 1)[0]  # 他人の馬は出せない
    assert eco.races.race_register(U, a, rid, NOW + 1)[0] and eco.races.race_register(V, b, rid, NOW + 1)[0]
    bal = eco.wallet.balance(U)
    assert eco.races.race_withdraw(U, a, rid, NOW + 2) == (True, "") and eco.wallet.balance(U) == bal + h.ENTRY_FEE
    assert not eco.races.race_withdraw(U, a, rid, NOW + 2)[0]
    assert eco.races.race_register(U, a, rid, NOW + 700)[1].code == "race_entry_closed"
    field_ = eco.races.race_close_entries(rid, random.Random(1))
    assert len(field_["runners"]) == h.FIELD_SIZE and eco.races.race_close_entries(rid) is None  # 締切は1回だけ
    names = [e["name"] for e in eco.races.race_entries(rid)]
    assert "イ" in names and "ア" not in names and len(set(names)) == h.FIELD_SIZE
    assert not eco.races.race_register(U, a, rid, NOW + 3)[0]


def test_scheduled_race_opens_two_hours_before_the_start_and_is_created_once_per_slot(eco):
    start = race_slots(NOW, 9.0)[0]
    assert (
        eco.races.race_ensure_scheduled(start - h.ENTRY_OPEN_MIN * 60 - 1, 9.0) is None
    )  # まだ、申し込みを始める時刻ではない
    first = eco.races.race_ensure_scheduled(start - h.ENTRY_OPEN_MIN * 60, 9.0)
    assert first is not None and eco.races.race_ensure_scheduled(NOW, 9.0) is None
    race = eco.races.race_get(first)
    assert race["kind"] == "regular" and race["entry_close"] == race["start_at"] - h.ENTRY_LEAD_MIN * 60
    assert race["bet_close"] == race["start_at"] - h.BET_LEAD_SEC


# ----------------------------- 第2段階: 組み合わせの馬券 ----------------------------- #
def test_combo_keys_and_hits():
    assert h.combo_key("quinella", [5, 2]) == "2-5" and h.combo_key("trio", [7, 1, 4]) == "1-4-7"
    assert h.combo_key("exacta", [5, 2]) == "5>2" and h.combo_key("wide", [8, 3]) == "3-8"
    order = [4, 1, 6, 2, 3, 5, 7, 8]  # 枠番の着順
    assert h.combo_hit("quinella", [1, 4], order) and not h.combo_hit("quinella", [1, 6], order)
    assert h.combo_hit("exacta", [4, 1], order) and not h.combo_hit("exacta", [1, 4], order)
    assert (
        h.combo_hit("wide", [6, 4], order)
        and h.combo_hit("wide", [1, 6], order)
        and not h.combo_hit("wide", [4, 2], order)
    )
    assert h.combo_hit("trio", [6, 4, 1], order) and not h.combo_hit("trio", [4, 1, 2], order)


def test_all_odds_cover_every_combination_and_never_exceed_the_cap():
    rng = random.Random(11)
    runners = field(rng)
    odds = h.make_all_odds(runners)
    assert {k: len(v) for k, v in odds.items()} == {
        "win": 8,
        "place": 8,
        "quinella": 28,
        "wide": 28,
        "exacta": 56,
        "trio": 56,
    }
    for kind in h.COMBO_SIZE:
        assert all(1.0 <= o <= h.MAX_COMBO_ODDS for o in odds[kind].values())
    # 3着以内の2頭（ワイド）は、1・2着の2頭（馬連）より、当たりやすいので、オッズが低い
    assert sum(odds["wide"].values()) < sum(odds["quinella"].values())


def test_combo_odds_are_consistent_with_the_single_win_odds():
    runners = [_record_runner(i + 1, 10, w, w + 2) for i, w in enumerate([5, 3, 2, 1, 1, 0, 0, 0])]
    odds = h.make_all_odds(runners)
    # 強い馬が絡む組み合わせほど、オッズが低い（馬連 1-2 は、馬連 7-8 より低い）
    assert odds["quinella"]["1-2"] < odds["quinella"]["7-8"]
    assert odds["exacta"]["1>2"] < odds["exacta"]["2>1"]  # 強い馬が先着のほうが、起こりやすい


def test_distances_and_goings_have_more_variety_and_stay_balanced():
    assert len(h.DISTANCES) >= 7 and h.GOINGS[-1] == "不良"
    assert h.speed_coef(1000) > h.speed_coef(1800) > h.speed_coef(3000)
    rng = random.Random(1)
    seen = {h.random_track(rng) for _ in range(600)}
    assert {t.distance for t in seen} == set(h.DISTANCES) and {t.going for t in seen} == set(h.GOINGS)
    tops = []
    for k, d in enumerate((1000, 3000)):
        win, _ = h.estimate(field(rng), h.Track(d, "不良"), sims=600, seed=k)
        tops.append(max(win))
    assert all(0.15 < t < 0.9 for t in tops)


def _race_with_odds(eco, now=NOW):
    rid = eco.races.race_create_special(now, 10, 10)
    field_ = eco.races.race_close_entries(rid, random.Random(4))
    eco.races.race_set_odds(rid, h.make_all_odds(field_["runners"]))
    return rid


def test_combo_bets_validate_picks_and_lock_in_the_odds(eco):
    rid = _race_with_odds(eco)
    eco.wallet.credit(V, 100_000, "テスト")
    at = NOW + 700
    assert eco.races.race_bet(V, rid, "quinella", [1], 100, at)[1].code == "race_select_distinct_horses"
    assert eco.races.race_bet(V, rid, "quinella", [3, 3], 100, at)[1].code == "race_select_distinct_horses"
    assert eco.races.race_bet(V, rid, "trio", [1, 2], 100, at)[1].code == "race_select_distinct_horses"
    assert eco.races.race_bet(V, rid, "wide", [1, 9], 100, at)[1].code == "race_lane_not_running"
    ok, bet = eco.races.race_bet(V, rid, "exacta", [5, 2], 200, at)
    assert ok and bet["lanes"] == [5, 2] and bet["odds"] == eco.races.race_odds(rid, "exacta", [5, 2])
    assert eco.races.race_odds(rid, "exacta", [2, 5]) is not None  # 順番が違えば、別の馬券
    ok, bet = eco.races.race_bet(V, rid, "quinella", [6, 1], 300, at)
    assert ok and eco.races.race_odds(rid, "quinella", [1, 6]) == bet["odds"]  # 順不同は、小さい順にそろえる


def test_combo_bets_are_settled_by_the_real_finishing_order(eco):
    rid = _race_with_odds(eco)
    eco.wallet.credit(V, 200_000, "テスト")
    at = NOW + 700
    kinds = {"quinella": 2, "wide": 2, "exacta": 2, "trio": 3}
    placed = []
    import itertools

    for kind, n in kinds.items():
        combos = itertools.permutations(range(1, 9), n) if kind == "exacta" else itertools.combinations(range(1, 9), n)
        for lanes in list(combos)[:40]:
            ok, bet = eco.races.race_bet(V, rid, kind, list(lanes), 100, at)
            if ok:
                placed.append((kind, list(lanes), bet["odds"]))
    result = eco.races.race_run(rid, 9.0, random.Random(8))
    order_lanes = [result["entries"][i]["lane"] for i in result["order"]]
    by_pick = {(b["kind"], b["picks"]): b for b in result["bets"]}
    assert placed and len(result["bets"]) == len(placed)
    for kind, lanes, _ in placed:
        b = by_pick[(kind, h.combo_key(kind, lanes))]
        expected = int(100 * b["odds"]) if h.combo_hit(kind, lanes, order_lanes) else 0
        assert b["payout"] == expected


# ----------------------------- 第2段階: 破産で馬を差し押さえて競売へ ----------------------------- #
def test_bankruptcy_seizes_horses_and_lists_them_at_the_auction(eco):
    hid = make_horse(eco, U, "差押馬")
    rid = open_race(eco)
    assert eco.races.race_register(U, hid, rid, NOW + 1)[0]
    with eco.db.tx():
        set_test_balance(eco, U, 0)
        set_test_debt(eco, U, 20000)
    ok, result = eco.debt.bankrupt(U)
    assert ok and result["shop_value"] >= int(eco.horses.HORSE_PRICE * 0.5)  # 馬は、購入券の値段の50%で換金
    horse = eco.horses.horse_get(hid)
    assert horse["owner_id"] == -1 and horse["listed_at"] is not None and eco.horses.horse_list(U) == []
    assert eco.races.race_entries(rid, registered_only=True) == []  # 申し込みは取り下げられる
    listed = eco.horses.auction_horses(time.time())
    assert [x["name"] for x in listed] == ["差押馬"] and listed[0]["price"] == round(eco.horses.HORSE_PRICE * 0.9)


def test_a_horse_already_in_the_field_is_replaced_by_a_house_horse(eco):
    hid = make_horse(eco, U, "出走中")
    rid = open_race(eco)
    assert eco.races.race_register(U, hid, rid, NOW + 1)[0]
    eco.races.race_close_entries(rid, random.Random(1))
    assert any(e["owner_id"] == U for e in eco.races.race_entries(rid))
    with eco.db.tx():
        set_test_balance(eco, U, 0)
        set_test_debt(eco, U, 20000)
    assert eco.debt.bankrupt(U)[0]
    assert not any(e["owner_id"] == U for e in eco.races.race_entries(rid))  # 賞金は、破産した馬主には入らない


def test_auction_horse_price_falls_and_only_katagi_with_room_can_buy(eco):
    hid = make_horse(eco, U, "競売馬")
    with eco.db.tx():
        set_test_balance(eco, U, 0)
        set_test_debt(eco, U, 20000)
    assert eco.debt.bankrupt(U)[0]
    listed_at = eco.horses.horse_get(hid)["listed_at"]
    day = 86400
    assert eco.horses.horse_auction_price(listed_at, listed_at + 5 * day) == round(
        eco.horses.HORSE_PRICE * teiai.AUCTION_FLOOR
    )  # 下限（70%）
    eco.wallet.credit(V, 100_000, "テスト")
    assert not eco.horses.auction_buy_horse(U, hid, time.time()).ok  # 破産者は買えない
    res = eco.horses.auction_buy_horse(V, hid, listed_at)
    assert res.ok and eco.horses.horse_get(hid)["owner_id"] == V and eco.horses.horse_get(hid)["name"] == "競売馬"
    assert eco.horses.auction_buy_horse(V, hid, time.time()).reason.code == "auction_horse_sold"  # もう売れた
    for i in range(2):
        make_horse(eco, V, f"馬{i}")
    other = make_horse(eco, W, "別の馬")
    with eco.db.tx():
        set_test_balance(eco, W, 0)
        set_test_debt(eco, W, 20000)
    assert eco.debt.bankrupt(W)[0]
    assert eco.horses.auction_buy_horse(V, other, time.time()).reason.code == "horse_max_owned"  # すでに3頭


# ----------------------------- 臨時レースは、出走予定の馬も出せる ----------------------------- #
def _regular_race(eco):
    """申し込みを始める時刻（発走の2時間前）の定時レースを作って、(レース番号, その時刻) を返す。"""
    opens = race_slots(NOW, 9.0)[0] - h.ENTRY_OPEN_MIN * 60
    race = eco.races.race_ensure_scheduled(opens, 9.0)
    assert race is not None
    return race, opens


def test_a_horse_scheduled_for_a_regular_race_can_still_enter_a_special_race(eco):
    hid = make_horse(eco, U)
    regular, opens = _regular_race(eco)
    special = eco.races.race_create_special(opens, 10, 10)
    assert eco.races.race_register(U, hid, regular, opens + 1) == (True, "")  # 定時に出走予定
    assert eco.races.race_register(U, hid, special, opens + 2) == (True, "")  # 臨時にも出せる
    assert eco.races.race_withdraw(U, hid, special, opens + 3)[0]  # 臨時だけを取り下げても、定時はそのまま
    assert [e["race_id"] for e in eco.races.race_entries(regular, registered_only=True)] == [regular]


def test_a_horse_in_a_special_race_can_enter_a_regular_race_but_two_regular_races_stay_exclusive(eco):
    hid = make_horse(eco, U)
    regular, opens = _regular_race(eco)
    special = eco.races.race_create_special(opens, 10, 10)
    assert eco.races.race_register(U, hid, special, opens + 1)[0]
    assert eco.races.race_register(U, hid, regular, opens + 2)[0]  # 臨時に出ていても、定時に出せる
    second_special = eco.races.race_create_special(opens + 3, 10, 10)
    assert eco.races.race_register(U, hid, second_special, opens + 4)[0]  # 臨時どうしも、重ねて出せる
    start = eco.races.race_get(regular)["start_at"]
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO horse_races (guild_id, kind, start_at, entry_close, bet_close, status, created) "
            "VALUES (?, 'regular', ?, ?, ?, 'entry', ?)",
            (eco.horses.guild_id, start + 43200, start + 43000, start + 43100, opens),
        )
    other_regular = eco.db.conn.execute("SELECT MAX(id) FROM horse_races").fetchone()[0]
    ok, why = eco.races.race_register(U, hid, other_regular, opens + 5)
    assert not ok and why.code == "race_horse_busy"  # 定時どうしは、これまでどおり、重ねて出せない


def test_npc_silks_never_overlap_other_horses_but_player_silks_may(tmp_path):
    eco = open_repositories(str(tmp_path / "s.db"))
    for seed in range(30):
        rid = eco.races.race_create_special(1_700_000_000.0 + seed, 1, 1)
        eco.races.race_close_entries(rid, random.Random(seed))
        rows = eco.races.race_entries(rid)
        silks = [e["silks"] for e in rows]
        assert len(rows) == h.FIELD_SIZE and len(set(silks)) == len(silks)  # 全員 NPC なら、全員ちがう色


def test_npc_silks_avoid_the_colors_players_already_use(tmp_path):
    eco = open_repositories(str(tmp_path / "p.db"))
    for uid, silks in ((11, "🟥"), (12, "🟥"), (13, "🟦")):  # プレイヤー同士の色被りは、そのまま
        eco.wallet.credit(uid, 100_000, "テスト")
        with eco.db.tx():
            eco.db.conn.execute(
                "INSERT INTO inventory (guild_id, user_id, item_id, qty) VALUES (?, ?, ?, 1)",
                (eco.horses.guild_id, uid, shop.HORSE_VOUCHER),
            )
        ok, hid = eco.horses.horse_create(uid, f"馬{uid}", "栗毛", silks)
        assert ok
    rid = eco.races.race_create_special(1_700_000_000.0, 1, 1)
    for hid in [x["id"] for u in (11, 12, 13) for x in eco.horses.horse_list(u)]:
        assert eco.races.race_register(
            next(must(x)["owner_id"] for x in [eco.horses.horse_get(hid)]), hid, rid, 1_700_000_001.0
        )[0]
    eco.races.race_close_entries(rid, random.Random(3))
    rows = eco.races.race_entries(rid)
    npc = [e["silks"] for e in rows if e["owner_id"] == 0]
    assert len(npc) == 5 and len(set(npc)) == 5 and not ({"🟥", "🟦"} & set(npc))


def test_horse_at_max_races_cannot_enter_and_auto_retires_on_the_final_race(eco):
    hid = make_horse(eco, U)
    with eco.db.tx():
        eco.db.conn.execute("UPDATE horses SET races=? WHERE id=?", (h.MAX_RACES, hid))
    rid = open_race(eco)
    assert eco.races.race_register(U, hid, rid, NOW + 1)[1].code == "horse_retired_by_age"

    with eco.db.tx():
        eco.db.conn.execute("UPDATE horses SET races=? WHERE id=?", (h.MAX_RACES - 1, hid))
    rid2 = open_race(eco)
    assert eco.races.race_register(U, hid, rid2, NOW + 1) == (True, "")
    field_ = eco.races.race_close_entries(rid2, random.Random(1))
    eco.races.race_set_odds(rid2, h.make_odds(field_["runners"]))
    result = eco.races.race_run(rid2, 9.0, random.Random(5))
    retired = [r for r in result["retired"] if r["id"] == hid]
    assert len(retired) == 1
    assert eco.horses.horse_get(hid)["owner_id"] == -2  # 持ち馬から消える
    rid3 = open_race(eco)
    assert (
        eco.races.race_register(U, hid, rid3, NOW + 1)[1].code == "horse_select_own"
    )  # もう自分の馬ではない（引退済み）


# ----------------------------- 賞金の原資（新しいペリカを生まない） ----------------------------- #
def test_prize_pool_scale_caps_at_the_entry_fees_collected():
    assert h.prize_pool_scale(0, 0) == 1.0
    assert h.prize_pool_scale(5, 0) == 1.0  # 誰も入賞しなければ、削る必要がない
    assert h.prize_pool_scale(1, h.PRIZES[0]) == h.ENTRY_FEE / h.PRIZES[0]
    assert h.prize_pool_scale(100, h.PRIZES[0]) == 1.0  # 出走料が十分あれば、そのまま


# ----------------------------- 脚質・展開・重賞（#39） ----------------------------- #
def test_style_of_follows_the_highest_stat():
    assert h.style_of({"speed": 80, "stamina": 20, "power": 50, "guts": 50}) == "nige"
    assert h.style_of({"speed": 50, "stamina": 50, "power": 80, "guts": 20}) == "senko"
    assert h.style_of({"speed": 20, "stamina": 80, "power": 20, "guts": 50}) == "sashi"
    assert h.style_of({"speed": 20, "stamina": 20, "power": 20, "guts": 140}) == "oikomi"
    assert h.style_of(h.DEFAULT_STATS) == h.STYLE_BY_STAT["speed"]  # 全部同値なら speed 優先


def test_pace_shift_favors_closers_when_the_field_is_front_heavy():
    slow = h.style_curve("oikomi", 0.9, pace_shift=0.0)
    fast_pace = h.style_curve("oikomi", 0.9, pace_shift=0.05)
    assert fast_pace > slow  # ハイペースだと、追込がより伸びる
    nige_slow = h.style_curve("nige", 0.1, pace_shift=0.0)
    nige_fast = h.style_curve("nige", 0.1, pace_shift=0.05)
    assert nige_fast < nige_slow  # ハイペースだと、逃げは序盤から苦しくなる


def test_major_race_at_20_doubles_prizes_and_tops_up_from_house_cash(eco):
    eco.bank.bank_sync_for(eco.horses.guild_id, NOW)
    eco.bank.bank_set_for(eco.horses.guild_id, 1_000_000, 0)  # 重賞の原資
    hid = make_horse(eco, U)
    # 20時になる発走時刻の、臨時レースではなく定時レース相当を作る（race_create_special は kind='special' なので、直接 regular を作る）
    start = NOW - (NOW % 86400) + 20 * 3600  # 適当な日の20時（まだ先）
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO horse_races (guild_id, kind, start_at, entry_close, bet_close, status, created) "
            "VALUES (?, 'regular', ?, ?, ?, 'entry', ?)",
            (eco.horses.guild_id, start, start - 3600, start - 60, NOW),
        )
    rid = eco.db.conn.execute("SELECT id FROM horse_races WHERE start_at=?", (start,)).fetchone()["id"]
    assert eco.races.race_register(U, hid, rid, NOW + 1) == (True, "")
    field_ = eco.races.race_close_entries(rid, random.Random(1))
    eco.races.race_set_odds(rid, h.make_odds(field_["runners"]))
    result = eco.races.race_run(rid, 0.0, random.Random(5))
    assert result["is_major"]
    mine = next(e for e in result["entries"] if e["owner_id"] == U)
    if mine["finish"] <= 3:
        assert result["prizes"].get(U, 0) > 0  # 原資が少なくても、手元現金から補われて出る


def test_style_change_after_entries_close_does_not_affect_the_already_closed_race(eco):
    hid = make_horse(eco, U)
    assert eco.horses.horse_set_style(U, hid, "nige")[0]
    rid = eco.races.race_create_special(NOW, 10, 10)
    assert eco.races.race_register(U, hid, rid, NOW + 1)[0]
    field_ = eco.races.race_close_entries(rid, random.Random(1))
    mine = next(r for r in field_["runners"] if r.name == "テストホース")
    assert mine.style == "nige"  # 締切時点の脚質がランナーにもコピーされている
    assert eco.horses.horse_set_style(U, hid, "oikomi")[0]  # 締切後に脚質を変える
    eco.races.race_set_odds(rid, h.make_odds(field_["runners"]))
    result = eco.races.race_run(rid, 9.0, random.Random(2))
    mine_lane = next(e for e in result["entries"] if e["owner_id"] == U)["lane"]
    assert result["styles"][mine_lane] == "nige"  # 締切後の変更に引っぱられず、締切時点の脚質で走る


def test_horse_set_style_overrides_the_automatic_one(eco):
    hid = make_horse(eco, U)
    ok, reason = eco.horses.horse_set_style(U, hid, "oikomi")
    assert ok and eco.horses.horse_get(hid)["style"] == "oikomi"
    assert eco.horses.horse_set_style(U, hid, None) == (True, "")  # 自動に戻せる
    assert eco.horses.horse_get(hid)["style"] is None
    assert not eco.horses.horse_set_style(U, hid, "bogus")[0]


def test_ability_prior_tilts_odds_for_shallow_records():
    strong = h.Runner(1, "s", 80, 80, 80, 80)
    weak = h.Runner(2, "w", 20, 20, 20, 20)
    win = h._win_weights([strong, weak])
    assert win[0] > win[1]  # どちらも初出走なら、ステータスの強い方が有利に見積もられる
