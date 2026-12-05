"""ビンゴの規則と、抽選の自動開催の時刻。"""

import datetime
import random

from domain import bingo
from domain.raffle import BINGO, LOTTERY, scheduled_kind, scheduled_slot

JST = datetime.timezone(datetime.timedelta(hours=9))


def ts(y, mo, d, h, mi=0):
    return datetime.datetime(y, mo, d, h, mi, tzinfo=JST).timestamp()


def test_card_has_five_from_each_column_range_and_a_free_center():
    for seed in range(50):
        card = bingo.new_card(random.Random(seed))
        assert bingo.is_valid_card(card)
        assert card[12] == bingo.FREE
    assert not bingo.is_valid_card([1] * 25)


def test_ball_labels():
    assert [bingo.ball_label(n) for n in (1, 15, 16, 46, 75)] == ["B-1", "B-15", "I-16", "G-46", "O-75"]


def test_play_stops_at_the_first_line_and_reach_comes_first():
    a = [1, 16, 31, 46, 61, 2, 17, 32, 47, 62, 3, 18, 0, 48, 63, 4, 19, 34, 49, 64, 5, 20, 35, 50, 65]
    b = [6, 21, 36, 51, 66, 7, 22, 37, 52, 67, 8, 23, 0, 53, 68, 9, 24, 39, 54, 69, 10, 25, 40, 55, 70]
    # a の 3 行目（中央 FREE を含む）は 3・18・48・63 で揃う
    steps = bingo.play({1: a, 2: b}, [3, 18, 48, 6, 63, 75])
    assert [s.ball for s in steps] == [3, 18, 48, 6, 63]  # 揃った球で止まる
    assert steps[2].reach == (1,) and steps[-1].bingo == (1,) and 1 not in steps[-1].reach


def test_remaining_counts_the_closest_line():
    card = [1, 16, 31, 46, 61, 2, 17, 32, 47, 62, 3, 18, 0, 48, 63, 4, 19, 34, 49, 64, 5, 20, 35, 50, 65]
    assert bingo.remaining(card, set()) == 4  # 中央 FREE を含む線は、最初から 4 つ
    assert bingo.remaining(card, {3, 18}) == 2
    assert bingo.remaining(card, {3, 18, 48}) == 1 and bingo.is_reach(card, {3, 18, 48})
    assert bingo.remaining(card, {3, 18, 48, 63}) == 0


def test_same_ball_bingo_is_shared_and_the_prize_split_favours_earlier_joiners():
    card = [1, 16, 31, 46, 61, 2, 17, 32, 47, 62, 3, 18, 0, 48, 63, 4, 19, 34, 49, 64, 5, 20, 35, 50, 65]
    steps = bingo.play({7: card, 8: list(card)}, [3, 18, 48, 63])
    assert steps[-1].bingo == (7, 8)
    assert bingo.split_prize(1001, [7, 8]) == {7: 501, 8: 500}
    assert bingo.split_prize(100, []) == {}


def test_every_shuffle_ends_with_a_bingo():
    rng = random.Random(1)
    cards = {u: bingo.new_card(rng) for u in range(5)}
    for _ in range(30):
        order = list(range(1, 76))
        rng.shuffle(order)
        steps = bingo.play(cards, order)
        assert steps[-1].bingo and all(not s.bingo for s in steps[:-1])


def test_schedule_window_is_9_to_21_local_time():
    assert scheduled_slot(ts(2026, 12, 2, 8, 59), 9, 9, 21) is None
    assert scheduled_slot(ts(2026, 12, 2, 9), 9, 9, 21) == (ts(2026, 12, 2, 9), ts(2026, 12, 2, 21))
    assert scheduled_slot(ts(2026, 12, 2, 20, 59), 9, 9, 21) == (ts(2026, 12, 2, 9), ts(2026, 12, 2, 21))
    assert scheduled_slot(ts(2026, 12, 2, 21), 9, 9, 21) is None


def test_schedule_alternates_lottery_and_bingo_by_day():
    kinds = [scheduled_kind(ts(2026, 12, d, 21), 9) for d in (1, 2, 3, 4)]
    assert set(kinds) == {LOTTERY, BINGO} and kinds[0] == kinds[2] != kinds[1] == kinds[3]
