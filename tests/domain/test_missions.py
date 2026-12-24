"""連勝・デイリーミッション・勝ちの演出。"""

import datetime

import pytest

from cogs.casino import texts as casino_texts
from domain import missions
from domain.types import INITIAL_BALANCE
from infra.db.repositories import open_repositories
from tests.support import fixed_mission

pytestmark = pytest.mark.real_scope

DAY = datetime.date(2026, 10, 30)
G, U = 10, 1


@pytest.fixture
def eco(tmp_path):
    return open_repositories(str(tmp_path / "t.db"), strict=True).for_guild(G)


@pytest.mark.real_missions
def test_missions_are_same_for_everyone_on_a_day_and_change_by_day():
    a = missions.today_missions(DAY)
    assert len(a) == missions.PER_DAY and len({m.id for m in a}) == missions.PER_DAY
    assert a == missions.today_missions(DAY)
    assert any(missions.today_missions(DAY + datetime.timedelta(days=i)) != a for i in range(1, 6))


def test_streak_counts_wins_resets_on_loss_and_ignores_draws(eco):
    for expect in (1, 2, 3):
        assert eco.records.record_play(U, "コイン", 100, 100, DAY)["streak"] == expect
    assert eco.records.record_play(U, "コイン", 100, 0, DAY)["streak"] == 3  # 引き分けは変えない
    ev = eco.records.record_play(U, "コイン", 100, -100, DAY)
    assert ev["streak"] == 0 and eco.records.win_streak(U) == (0, 3)  # 自己ベストは残る
    assert eco.records.record_play(U, "コイン", 100, 100, DAY)["new_best"] is False


def test_completing_missions_pays_once_and_all_three_give_a_bonus(eco, monkeypatch):
    fixed = [fixed_mission("play5"), fixed_mission("win3"), fixed_mission("wager5k")]
    monkeypatch.setattr(missions, "today_missions", lambda day: fixed)
    eco.wallet.balance(U)
    paid, bonus = 0, 0
    for _ in range(8):
        ev = eco.records.record_play(U, "スロット", 1_000, 500, DAY)
        paid += sum(r for _, r in ev["completed"])
        bonus += ev["bonus"]
    assert paid == sum(m.reward for m in fixed) and bonus == missions.COMPLETE_BONUS  # 報酬は1回ずつ、ボーナスも1回
    assert eco.wallet.balance(U) == INITIAL_BALANCE + paid + bonus
    assert all(done for _, _, done in eco.records.mission_status(U, DAY))
    ev = eco.records.record_play(U, "スロット", 1_000, 500, DAY)
    assert ev["completed"] == [] and ev["bonus"] == 0  # 達成後は増えない


def test_progress_is_per_server(eco):
    eco.records.record_play(U, "コイン", 100, 100, DAY)
    other = eco.for_guild(20)
    assert other.records.win_streak(U) == (0, 0) and all(p == 0 for _, p, _ in other.records.mission_status(U, DAY))


def test_status_does_not_create_an_account(eco):
    eco.records.mission_status(99, DAY)
    assert eco.wallet.peek_stats(99) is None


@pytest.mark.parametrize(
    "bet,net,has",
    [(100, 50, ""), (100, 300, "大勝ち"), (100, 1_000, "特大勝ち"), (100, 5_000, "ジャックポット"), (100, -100, "")],
)
def test_big_win_line_by_ratio(bet, net, has):
    line = casino_texts.big_win_line(bet, net)
    assert (has in line) if has else line == ""


def test_streak_line_starts_at_two_and_marks_new_best():
    assert casino_texts.streak_line(1, True) == ""
    assert "2連勝" in casino_texts.streak_line(2, True) and "自己ベスト" not in casino_texts.streak_line(2, True)
    assert "自己ベスト" in casino_texts.streak_line(3, True) and "自己ベスト" not in casino_texts.streak_line(3, False)


def test_jackpot_banner_only_from_50x_profit_and_is_a_code_block():
    assert not missions.is_jackpot(100, 4_999) and missions.is_jackpot(100, 5_000) and not missions.is_jackpot(0, 5_000)
    assert casino_texts.JACKPOT_ART.startswith("```") and casino_texts.JACKPOT_ART.endswith("```")
    assert max(len(line) for line in casino_texts.JACKPOT_ART.split("\n")) <= 30  # スマホでも折り返さない幅


def test_small_bets_do_not_count_for_missions(eco, monkeypatch):
    monkeypatch.setattr(
        missions,
        "today_missions",
        lambda day: [fixed_mission("play5"), fixed_mission("win3"), fixed_mission("wager5k")],
    )
    for _ in range(20):
        ev = eco.records.record_play(U, "コイン", missions.MIN_BET - 1, 5, DAY)
        assert ev["completed"] == []
    assert all(p == 0 for _, p, _ in eco.records.mission_status(U, DAY))
    assert eco.records.win_streak(U)[0] == 20  # 連勝の表示は数える


def test_mission_streak_does_not_carry_over_from_yesterday(eco, monkeypatch):
    monkeypatch.setattr(
        missions,
        "today_missions",
        lambda day: [fixed_mission("streak3"), fixed_mission("play5"), fixed_mission("win3")],
    )
    yesterday = DAY - datetime.timedelta(days=1)
    for _ in range(3):
        eco.records.record_play(U, "コイン", 100, 100, yesterday)
    ev = eco.records.record_play(U, "コイン", 100, 0, DAY)  # 引き分けで、前日の連勝から報酬が出ない
    assert not any(m.id == "streak3" for m, _ in ev["completed"])
    for _ in range(2):
        eco.records.record_play(U, "コイン", 100, 100, DAY)
    assert not any(m.id == "streak3" and done for m, _, done in eco.records.mission_status(U, DAY))
    ev = eco.records.record_play(U, "コイン", 100, 100, DAY)  # 今日3連勝して初めて達成
    assert any(m.id == "streak3" for m, _ in ev["completed"])


# ----------------------------- 1日の構成 ----------------------------- #
@pytest.mark.real_missions
def test_every_day_has_two_per_tier_totaling_2000_with_at_most_one_human_only_game():
    for i in range(400):
        day = datetime.date(2026, 1, 1) + datetime.timedelta(days=i)
        ms = missions.today_missions(day)
        assert len({m.id for m in ms}) == missions.PER_DAY == 6
        assert sorted(m.reward for m in ms) == [150, 150, 250, 250, 400, 400]
        assert sum(m.reward for m in ms) + missions.COMPLETE_BONUS == 2000
        games = [m.game for m in ms if m.game]
        assert len(games) == len(set(games)) == 3
        assert len(missions.HUMAN_ONLY.intersection(games)) <= 1, day


@pytest.mark.real_missions
def test_stopped_game_is_swapped_within_the_same_tier_only():
    base = missions.today_missions(DAY)
    stopped = next(m.game for m in base if m.game)
    swapped = missions.replace_stopped(base, DAY, {stopped})
    assert [m.reward for m in swapped] == [m.reward for m in base]
    assert stopped not in {m.game for m in swapped}
    assert sum(a != b for a, b in zip(base, swapped, strict=True)) == 1


@pytest.mark.real_missions
def test_bonus_waits_for_todays_six_even_if_older_missions_were_done(eco):
    eco.wallet.balance(U)
    for old in ("play5", "win3", "wager5k"):
        eco.records._conn.execute(
            "INSERT INTO missions (guild_id, user_id, day, mission_id, progress, done) VALUES (?, ?, ?, ?, 1, 1)",
            (G, U, DAY.isoformat(), old),
        )
    ev = eco.records.record_play(U, "コイン", 1_000_000, 5_000_000, DAY)
    assert ev["completed"] and ev["bonus"] == 0


def test_game_win_and_tag_missions_progress(eco, monkeypatch):
    fixed = [fixed_mission("gwin_スロット"), fixed_mission("bj_double"), fixed_mission("bj_natural")]
    monkeypatch.setattr(missions, "today_missions", lambda day: fixed)
    ev = eco.records.record_play(U, "コイン", 100, 100, DAY)  # 別のゲームの勝ちは数えない
    assert ev["completed"] == []
    eco.records.record_play(U, "スロット", 100, 100, DAY)
    ev = eco.records.record_play(U, "スロット", 100, -100, DAY)  # 負けは数えない
    assert not any(m.id == "gwin_スロット" for m, _ in ev["completed"])
    ev = eco.records.record_play(U, "スロット", 100, 100, DAY)
    assert any(m.id == "gwin_スロット" for m, _ in ev["completed"])
    ev = eco.records.record_play(U, "ブラックジャック", 100, 100, DAY)  # 印がなければ進まない
    assert ev["completed"] == []
    ev = eco.records.record_play(U, "ブラックジャック", 100, 200, DAY, tags={"double_win"})
    assert [m.id for m, _ in ev["completed"]] == ["bj_double"]
    ev = eco.records.record_play(U, "ブラックジャック", 100, 150, DAY, tags={"natural"})
    assert [m.id for m, _ in ev["completed"]] == ["bj_natural"] and ev["bonus"] == missions.COMPLETE_BONUS
    assert "hint" not in ev  # 別のゲームへの案内は出さない


@pytest.mark.parametrize(
    "tag,game",
    [("slot_bell", "スロット"), ("sniped", "黒服狙撃"), ("interrogation_hit", "黒札"), ("poker_flush", "ポーカー")],
)
def test_tag_mission_needs_both_the_tag_and_its_game(tag, game):
    m = next(x for x in missions.TIERS[2] if x.tag == tag)
    assert missions.progress_after(m, 0, game, 100, 100, 1, [tag]) == 1
    assert missions.progress_after(m, 0, game, 100, 100, 1, []) == 0
    assert missions.progress_after(m, 0, "コイン", 100, 100, 1, [tag]) == 0
