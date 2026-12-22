"""黒札（domain/games/kurofuda.py）の単体テスト。"""

import random

import pytest

from domain.games import kurofuda as rules


def _make_deck(
    *,
    comeback: int = 1,
    hand_a: int = 2,
    hand_b: int = 3,
    draws_from_top: list[int] | None = None,
) -> list[int]:
    """pop() 順（末尾から引かれる順）を厳密に制御した18枚デッキを作る。"""
    remaining: dict[int, int] = {r: rules.CARD_DEFS[r].count for r in rules.ALL_RANKS}
    top_sequence = [comeback, hand_a, hand_b, *(draws_from_top or [])]
    for card in top_sequence:
        assert remaining[card] > 0, f"card {card} exceeded deck count"
        remaining[card] -= 1
    filler: list[int] = []
    for r in rules.ALL_RANKS:
        filler.extend([r] * remaining[r])
    # pop() は末尾から取り出すため、top_sequence を逆順にして末尾に置く
    return filler + list(reversed(top_sequence))


class TestDeckAndSetup:
    def test_build_deck_has_18_cards_exact_counts(self):
        deck = rules.build_deck(random.Random(42))
        assert len(deck) == 18
        for r in rules.ALL_RANKS:
            assert deck.count(r) == rules.CARD_DEFS[r].count

    def test_invalid_deck_length_raises(self):
        with pytest.raises(ValueError):
            rules.KurofudaGame(1, 2, deck=[1, 2, 3])

    def test_initial_deal_and_first_draw(self):
        deck = _make_deck(comeback=10, hand_a=2, hand_b=3, draws_from_top=[4])
        g = rules.KurofudaGame(1, 2, deck=deck, first_uid=1)
        assert g.turn == 1
        assert g.active_uid == 1
        assert g.comeback == 10
        assert g.hands[1] == [2, 4]
        assert g.hands[2] == [3]
        assert len(g.deck) == 14

    def test_pvp_payout_takes_configured_rake(self):
        assert rules.pvp_payout(1000) == int(2000 * (1.0 - rules.RAKE))


class TestRebelAndBodyguard:
    def test_rebel_cannot_be_played_by_owner(self):
        deck = _make_deck(comeback=1, hand_a=10, hand_b=3, draws_from_top=[4])
        g = rules.KurofudaGame(1, 2, deck=deck, first_uid=1)
        assert not g.can_play_index(1, 0)
        res = g.play_card(1, 0)
        assert not res.ok
        assert g.hands[1] == [10, 4]

    def test_bodyguard_blocks_attack_cards_until_next_turn(self):
        deck = _make_deck(comeback=1, hand_a=4, hand_b=3, draws_from_top=[2, 2, 5])
        g = rules.KurofudaGame(1, 2, deck=deck, first_uid=1)
        res1 = g.play_card(1, 0)  # 用心棒
        assert res1.ok and g.protected[1]
        assert g.active_uid == 2
        res2 = g.play_card(2, 0)  # 密偵 -> 無効
        assert res2.ok and not res2.private_message
        assert "無効" in res2.message
        assert g.active_uid == 1 and not g.protected[1]


class TestDebtorAndChairmanPurge:
    def test_first_debtor_no_effect_second_debtor_triggers_uprising(self):
        deck = _make_deck(
            comeback=6,
            hand_a=1,
            hand_b=10,
            draws_from_top=[4, 1, 5, 3],
        )
        g = rules.KurofudaGame(1, 2, deck=deck, first_uid=1)
        # T1: A plays Debtor (1st) -> no effect
        res1 = g.play_card(1, 0)
        assert res1.ok and g.phase == rules.PHASE_TURN and g.total_debtor_discards() == 1
        # T2: B plays draw(1) = Debtor (2nd) -> Uprising purge against A(4)
        res2 = g.play_card(2, 1)
        assert res2.ok and g.phase == rules.PHASE_PURGE_PICK
        assert g.purge_cause == rules.CAUSE_DEBTOR
        assert g.pending_target_cards == [4, 5]
        res3 = g.pick_purge_target(2, 0)
        assert res3.ok and g.phase == rules.PHASE_TURN
        assert 4 in g.discards[1]

    def test_debtor_second_purge_rebel_revives(self):
        deck = _make_deck(
            comeback=8,
            hand_a=1,
            hand_b=10,
            draws_from_top=[1, 3, 4, 2, 5],
        )
        g = rules.KurofudaGame(1, 2, deck=deck, first_uid=1)
        # T1: A plays 1 (1st debtor)
        assert g.play_card(1, 0).ok
        # T2: B plays 3 (spy)
        assert g.play_card(2, 1).ok
        # T3: A plays 1 (2nd debtor -> uprising against B holding [10, 5])
        assert g.play_card(1, 0).ok
        assert g.phase == rules.PHASE_PURGE_PICK
        assert g.purge_cause == rules.CAUSE_DEBTOR
        rebel_idx = g.pending_target_cards.index(10)
        res = g.pick_purge_target(1, rebel_idx)
        assert res.ok and not g.is_finished()
        assert g.comeback is None
        # 反逆者＋残り手札(2)を捨てて再起札(8)で復活し、直後の T4 で 5 を引く
        assert g.active_uid == 2
        assert g.hands[2] == [8, 5]
        assert 10 in g.discards[2]
        assert 2 in g.discards[2]

    def test_chairman_purge_kills_rebel_without_revive(self):
        deck = _make_deck(
            comeback=8,
            hand_a=9,
            hand_b=10,
            draws_from_top=[2, 3, 4],
        )
        g = rules.KurofudaGame(1, 2, deck=deck, first_uid=1)
        assert g.play_card(1, 0).ok  # 会長
        assert g.phase == rules.PHASE_PURGE_PICK
        assert g.purge_cause == rules.CAUSE_CHAIRMAN
        rebel_idx = g.pending_target_cards.index(10)
        res = g.pick_purge_target(1, rebel_idx)
        assert res.ok and g.is_finished()
        assert g.winner_uid == 1
        assert g.end_reason == rules.END_ELIMINATION
        assert g.comeback == 8  # 再起札は使われず残る


class TestBlacksuitCollectorForemanInformantStrategist:
    def test_blacksuit_hit_normal_eliminates_and_rebel_revives(self):
        deck = _make_deck(comeback=5, hand_a=2, hand_b=10, draws_from_top=[4, 3])
        g = rules.KurofudaGame(1, 2, deck=deck, first_uid=1)
        assert g.play_card(1, 0).ok
        assert g.phase == rules.PHASE_INTERROGATION
        # Miss
        assert g.guess_blacksuit(1, 3).ok and not g.is_finished()

        deck2 = _make_deck(comeback=5, hand_a=2, hand_b=10, draws_from_top=[4, 3])
        g2 = rules.KurofudaGame(1, 2, deck=deck2, first_uid=1)
        assert g2.play_card(1, 0).ok
        res = g2.guess_blacksuit(1, 10)
        assert res.ok and not g2.is_finished()
        assert g2.comeback is None
        assert 5 in g2.hands[2]

        deck3 = _make_deck(comeback=5, hand_a=2, hand_b=6, draws_from_top=[4, 3])
        g3 = rules.KurofudaGame(1, 2, deck=deck3, first_uid=1)
        assert g3.play_card(1, 0).ok
        res3 = g3.guess_blacksuit(1, 6)
        assert res3.ok and g3.is_finished() and g3.winner_uid == 1

    def test_collector_discards_rebel_and_revives_or_eliminates_without_comeback(self):
        # 再起札あり: 反逆者と残り手札が捨てられ、再起札で復活
        deck = _make_deck(comeback=4, hand_a=5, hand_b=10, draws_from_top=[2, 1, 3])
        g = rules.KurofudaGame(1, 2, deck=deck, first_uid=1)
        assert g.play_card(1, 0).ok
        assert g.phase == rules.PHASE_COLLECT_PICK
        rebel_idx = g.pending_target_cards.index(10)
        res = g.pick_collector_target(1, rebel_idx)
        assert res.ok and not g.is_finished()
        assert g.comeback is None
        # 反逆者＋残り手札(1)を捨てて再起札(4)で復活し、直後の T2 で 3 を引く
        assert g.active_uid == 2
        assert g.hands[2] == [4, 3]
        assert 10 in g.discards[2] and 1 in g.discards[2]

        # 再起札なし: 反逆者を捨てさせられると即脱落
        deck2 = _make_deck(comeback=4, hand_a=5, hand_b=10, draws_from_top=[2, 1, 3])
        g2 = rules.KurofudaGame(1, 2, deck=deck2, first_uid=1)
        g2.comeback = None
        assert g2.play_card(1, 0).ok
        assert g2.phase == rules.PHASE_COLLECT_PICK
        rebel_idx2 = g2.pending_target_cards.index(10)
        res2 = g2.pick_collector_target(1, rebel_idx2)
        assert res2.ok and g2.is_finished() and g2.winner_uid == 1

    def test_foreman_win_loss_and_tie_double_ko(self):
        # Win
        g_win = rules.KurofudaGame(1, 2, deck=_make_deck(hand_a=6, hand_b=3, draws_from_top=[8, 4]), first_uid=1)
        res = g_win.play_card(1, 0)
        assert res.ok and g_win.is_finished() and g_win.winner_uid == 1
        assert "サシ勝負" in res.private_message
        # Tie -> draw
        g_tie = rules.KurofudaGame(1, 2, deck=_make_deck(hand_a=6, hand_b=4, draws_from_top=[4, 2]), first_uid=1)
        res_tie = g_tie.play_card(1, 0)
        assert res_tie.ok and g_tie.is_finished()
        assert g_tie.winner_uid is None
        assert g_tie.end_reason == rules.END_FOREMAN_TIE

    def test_informant_swaps_hands_and_records_private_notes(self):
        g = rules.KurofudaGame(1, 2, deck=_make_deck(hand_a=8, hand_b=3, draws_from_top=[9, 4]), first_uid=1)
        res = g.play_card(1, 0)
        assert res.ok and not g.is_finished()
        assert g.hands[1] == [3]
        assert 9 in g.hands[2]
        assert g.private_notes[1] and g.private_notes[2]

    def test_strategist_draws_three_and_returns_two_to_deck(self):
        g = rules.KurofudaGame(
            1,
            2,
            deck=_make_deck(hand_a=7, hand_b=3, draws_from_top=[2, 4, 8, 9, 10]),
            first_uid=1,
            rng=random.Random(7),
        )
        assert g.play_card(1, 0).ok  # A plays strategist
        assert g.strategist_pending[1]
        assert g.play_card(2, 1).ok  # B plays 4 (bodyguard)
        assert g.phase == rules.PHASE_STRATEGIST_PICK
        assert len(g.strategist_choices) == 3
        before_deck = len(g.deck)
        chosen = g.strategist_choices[1]
        res = g.pick_strategist_card(1, 1)
        assert res.ok and g.phase == rules.PHASE_TURN
        assert chosen in g.hands[1]
        assert len(g.deck) == before_deck + 2

    def test_draw_card_effect_on_empty_deck_fizzles_and_showdowns(self):
        deck = _make_deck(hand_a=9, hand_b=8, draws_from_top=[2])
        g = rules.KurofudaGame(1, 2, deck=deck, first_uid=1)
        g.deck.clear()  # 山札0枚にする
        res = g.play_card(1, 0)  # 会長
        assert res.ok and g.is_finished()
        assert g.end_reason == rules.END_SHOWDOWN
        assert g.winner_uid == 2  # B(8) > A(2)
