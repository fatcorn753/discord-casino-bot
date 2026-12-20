"""Issue #465 の回帰テスト: ブラックジャックの状態遷移ガード（終わったゲームを変更させない）。"""

import random

from domain.games import blackjack


def make_game(player, dealer, deck=(), finished=False):
    """任意の手札・山札・終了フラグを持つ Game を作る（__post_init__ の配り直しを上書きする）。"""
    g = blackjack.Game(random.Random(0))
    g.player = [(r, "♠") for r in player]
    g.dealer = [(r, "♠") for r in dealer]
    g.deck = [(r, "♠") for r in deck]
    g.finished = finished
    g.doubled = False
    return g


def test_hit_and_stand_and_double_do_not_mutate_a_finished_game():
    """ナチュラル確定後（finished）には、ヒット・スタンド・ダブルのいずれも状態を書き換えない。"""
    g = make_game(("A", "K"), ("10", "6"), deck=("5", "9", "3"), finished=True)
    before = (list(g.player), list(g.dealer), list(g.deck))
    g.hit()
    g.stand()  # ディーラーが 16 でも、終わったゲームでは引かない
    g.double()
    assert (g.player, g.dealer, g.deck) == before
    assert not g.doubled


def test_double_requires_exactly_two_cards():
    """ダブルは最初の2枚のときだけ。3枚になってからは無効（カードも引かれない）。"""
    g = make_game(("10", "9", "2"), ("10", "7"), deck=("5", "9"))
    g.double()
    assert len(g.player) == 3 and not g.doubled and not g.finished
    assert len(g.deck) == 2


def test_double_after_finish_is_ignored():
    g = make_game(("10", "9"), ("10", "7"), deck=("5",), finished=True)
    g.double()
    assert len(g.player) == 2 and not g.doubled and len(g.deck) == 1


def test_normal_hit_double_and_stand_still_work():
    """ガードを付けても、通常の進行（ヒット→バースト、ダブル、スタンド）は変わらない。"""
    for seed in range(50):
        g = blackjack.Game(random.Random(seed))
        if g.finished:
            continue
        g.double()
        assert g.doubled and len(g.player) == 3 and g.finished

    g = make_game(("10", "6"), ("10", "7"), deck=("K", "5", "9"))
    g.hit()  # 16 + K = 26 でバースト→自動でスタンド（ディーラーは引かない）
    assert g.finished and blackjack.value(g.player) > 21 and len(g.dealer) == 2

    g = make_game(("10", "9"), ("10", "6"), deck=("5", "9", "3"))
    g.stand()  # ディーラーが 17 以上になるまで引く
    assert g.finished and blackjack.value(g.dealer) >= 17
