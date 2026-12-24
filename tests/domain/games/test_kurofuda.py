"""黒札（domain/games/kurofuda.py）の単体テスト（2〜4人対応）。"""

import random

import pytest

from domain.games import kurofuda as rules


def _make_deck(
    *,
    comeback: int = 1,
    hands: list[int] | None = None,
    draws_from_top: list[int] | None = None,
    hand_a: int = 2,
    hand_b: int = 3,
) -> list[int]:
    """pop() 順（末尾から引かれる順）を厳密に制御した18枚デッキを作る。"""
    initial_hands = hands if hands is not None else [hand_a, hand_b]
    remaining: dict[int, int] = {r: rules.CARD_DEFS[r].count for r in rules.ALL_RANKS}
    top_sequence = [comeback, *initial_hands, *(draws_from_top or [])]
    for card in top_sequence:
        assert remaining[card] > 0, f"card {card} exceeded deck count"
        remaining[card] -= 1
    filler: list[int] = []
    for r in rules.ALL_RANKS:
        filler.extend([r] * remaining[r])
    return filler + list(reversed(top_sequence))


class TestDeckAndSetup:
    def test_build_deck_has_18_cards_exact_counts(self):
        deck = rules.build_deck(random.Random(42))
        assert len(deck) == 18
        for r in rules.ALL_RANKS:
            assert deck.count(r) == rules.CARD_DEFS[r].count

    def test_invalid_deck_or_player_count_raises(self):
        with pytest.raises(ValueError):
            rules.KurofudaGame([1, 2], deck=[1, 2, 3])
        with pytest.raises(ValueError):
            rules.KurofudaGame([1])
        with pytest.raises(ValueError):
            rules.KurofudaGame([1, 2, 3, 4, 5])

    def test_initial_deal_and_first_draw_2p_and_4p(self):
        deck = _make_deck(comeback=10, hands=[2, 3], draws_from_top=[4])
        g = rules.KurofudaGame([1, 2], deck=deck, first_uid=1)
        assert g.turn == 1 and g.active_uid == 1
        assert g.comeback == 10
        assert g.hands[1] == [2, 4] and g.hands[2] == [3]
        assert len(g.deck) == 14

        deck4 = _make_deck(comeback=10, hands=[2, 3, 4, 5], draws_from_top=[6])
        g4 = rules.KurofudaGame([1, 2, 3, 4], deck=deck4, first_uid=1)
        assert len(g4.alive_players()) == 4
        assert g4.hands[1] == [2, 6]
        assert len(g4.deck) == 12

    def test_split_pot_with_rake_and_remainder(self):
        assert rules.pvp_payout(1000) == int(2000 * (1.0 - rules.RAKE))
        payouts = rules.split_pot(1000, 3, [1, 2])
        assert payouts[1] + payouts[2] == int(3000 * (1.0 - rules.RAKE))


class TestRebelAndBodyguard:
    def test_rebel_cannot_be_played_by_owner(self):
        deck = _make_deck(comeback=1, hands=[10, 3], draws_from_top=[4])
        g = rules.KurofudaGame([1, 2], deck=deck, first_uid=1)
        assert not g.can_play_index(1, 0)
        res = g.play_card(1, 0)
        assert not res.ok and g.hands[1] == [10, 4]

    def test_bodyguard_blocks_attack_cards_until_next_turn(self):
        deck = _make_deck(comeback=1, hands=[4, 3], draws_from_top=[2, 2, 5])
        g = rules.KurofudaGame([1, 2], deck=deck, first_uid=1)
        res1 = g.play_card(1, 0)  # 用心棒
        assert res1.ok and g.protected[1]
        assert g.active_uid == 2
        res2 = g.play_card(2, 0)  # 密偵 -> 無効
        assert res2.ok and not res2.private_message
        assert "無効" in res2.message
        assert g.active_uid == 1 and not g.protected[1]


class TestDebtorAndChairmanPurge:
    def test_first_debtor_no_effect_second_debtor_triggers_uprising(self):
        deck = _make_deck(comeback=6, hands=[1, 10], draws_from_top=[4, 1, 5, 3])
        g = rules.KurofudaGame([1, 2], deck=deck, first_uid=1)
        res1 = g.play_card(1, 0)
        assert res1.ok and g.phase == rules.PHASE_TURN and g.total_debtor_discards() == 1
        res2 = g.play_card(2, 1)
        assert res2.ok and g.phase == rules.PHASE_PURGE_PICK
        assert g.purge_cause == rules.CAUSE_DEBTOR
        assert g.pending_target_cards == [4, 5]
        res3 = g.pick_purge_target(2, 0)
        assert res3.ok and g.phase == rules.PHASE_TURN
        assert 4 in g.discards[1]

    def test_debtor_second_purge_rebel_revives(self):
        deck = _make_deck(comeback=8, hands=[1, 10], draws_from_top=[1, 3, 4, 2, 5])
        g = rules.KurofudaGame([1, 2], deck=deck, first_uid=1)
        assert g.play_card(1, 0).ok
        assert g.play_card(2, 1).ok
        assert g.play_card(1, 0).ok
        assert g.phase == rules.PHASE_PURGE_PICK and g.purge_cause == rules.CAUSE_DEBTOR
        rebel_idx = g.pending_target_cards.index(10)
        res = g.pick_purge_target(1, rebel_idx)
        assert res.ok and not g.is_finished()
        assert g.comeback is None
        assert g.active_uid == 2 and g.hands[2] == [8, 5]
        assert 10 in g.discards[2] and 2 in g.discards[2]

    def test_chairman_purge_kills_rebel_without_revive(self):
        deck = _make_deck(comeback=8, hands=[9, 10], draws_from_top=[2, 3, 4])
        g = rules.KurofudaGame([1, 2], deck=deck, first_uid=1)
        assert g.play_card(1, 0).ok
        assert g.phase == rules.PHASE_PURGE_PICK and g.purge_cause == rules.CAUSE_CHAIRMAN
        rebel_idx = g.pending_target_cards.index(10)
        res = g.pick_purge_target(1, rebel_idx)
        assert res.ok and g.is_finished()
        assert g.winner_uid == 1 and g.winner_uids == (1,)
        assert g.end_reason == rules.END_ELIMINATION
        assert g.comeback == 8


class TestBlacksuitCollectorForemanInformantStrategist:
    def test_blacksuit_hit_normal_eliminates_and_rebel_revives(self):
        deck = _make_deck(comeback=5, hands=[2, 10], draws_from_top=[4, 3])
        g = rules.KurofudaGame([1, 2], deck=deck, first_uid=1)
        assert g.play_card(1, 0).ok and g.phase == rules.PHASE_INTERROGATION
        assert g.guess_blacksuit(1, 3).ok and not g.is_finished()

        deck2 = _make_deck(comeback=5, hands=[2, 10], draws_from_top=[4, 3])
        g2 = rules.KurofudaGame([1, 2], names={1: "アリス", 2: "ボブ"}, deck=deck2, first_uid=1)
        assert g2.play_card(1, 0).ok
        res = g2.guess_blacksuit(1, 10)
        assert res.ok and not g2.is_finished() and g2.comeback is None and 5 in g2.hands[2]
        # 復活ログが二重にならない＋実行者・対象名が入る
        assert len(g2.logs) == 1
        assert "アリス → ボブ" in g2.logs[0] and "再起札で復活" in g2.logs[0]

        deck3 = _make_deck(comeback=5, hands=[2, 6], draws_from_top=[4, 3])
        g3 = rules.KurofudaGame([1, 2], deck=deck3, first_uid=1)
        assert g3.play_card(1, 0).ok
        res3 = g3.guess_blacksuit(1, 6)
        assert res3.ok and g3.is_finished() and g3.winner_uid == 1

    def test_collector_discards_rebel_and_revives_or_eliminates_without_comeback(self):
        deck = _make_deck(comeback=4, hands=[5, 10], draws_from_top=[2, 1, 3])
        g = rules.KurofudaGame([1, 2], deck=deck, first_uid=1)
        assert g.play_card(1, 0).ok and g.phase == rules.PHASE_COLLECT_PICK
        rebel_idx = g.pending_target_cards.index(10)
        res = g.pick_collector_target(1, rebel_idx)
        assert res.ok and not g.is_finished() and g.comeback is None
        assert g.active_uid == 2 and g.hands[2] == [4, 3]
        assert any("公開破棄" in line and "1:債務者" in line for line in g.logs)

        deck2 = _make_deck(comeback=4, hands=[5, 10], draws_from_top=[2, 1, 3])
        g2 = rules.KurofudaGame([1, 2], deck=deck2, first_uid=1)
        g2.comeback = None
        assert g2.play_card(1, 0).ok
        rebel_idx2 = g2.pending_target_cards.index(10)
        res2 = g2.pick_collector_target(1, rebel_idx2)
        assert res2.ok and g2.is_finished() and g2.winner_uid == 1

    def test_foreman_win_loss_and_tie_double_ko(self):
        g_win = rules.KurofudaGame([1, 2], deck=_make_deck(hands=[6, 3], draws_from_top=[8, 4]), first_uid=1)
        res = g_win.play_card(1, 0)
        assert res.ok and g_win.is_finished() and g_win.winner_uid == 1
        assert "サシ勝負" in res.private_message

        g_tie = rules.KurofudaGame([1, 2], deck=_make_deck(hands=[6, 4], draws_from_top=[4, 2]), first_uid=1)
        res_tie = g_tie.play_card(1, 0)
        assert res_tie.ok and g_tie.is_finished() and g_tie.winner_uid is None
        assert g_tie.winner_uids == ()
        assert g_tie.end_reason == rules.END_FOREMAN_TIE

    def test_informant_swaps_hands_and_records_private_notes(self):
        g = rules.KurofudaGame([1, 2], deck=_make_deck(hands=[8, 3], draws_from_top=[9, 4]), first_uid=1)
        res = g.play_card(1, 0)
        assert res.ok and not g.is_finished()
        assert g.hands[1] == [3] and 9 in g.hands[2]
        assert g.private_notes[1] and g.private_notes[2]

    def test_strategist_draws_three_and_returns_two_to_deck(self):
        g = rules.KurofudaGame(
            [1, 2],
            deck=_make_deck(hands=[7, 3], draws_from_top=[2, 4, 8, 9, 10]),
            first_uid=1,
            rng=random.Random(7),
        )
        assert g.play_card(1, 0).ok and g.strategist_pending[1]
        assert g.play_card(2, 1).ok and g.phase == rules.PHASE_STRATEGIST_PICK
        assert len(g.strategist_choices) == 3
        before_deck = len(g.deck)
        chosen = g.strategist_choices[1]
        res = g.pick_strategist_card(1, 1)
        assert res.ok and g.phase == rules.PHASE_TURN
        assert chosen in g.hands[1] and len(g.deck) == before_deck + 2

    def test_draw_card_effect_on_empty_deck_fizzles_and_showdowns(self):
        deck = _make_deck(hands=[9, 8], draws_from_top=[2])
        g = rules.KurofudaGame([1, 2], deck=deck, first_uid=1)
        g.deck.clear()
        res = g.play_card(1, 0)
        assert res.ok and g.is_finished()
        assert g.end_reason == rules.END_SHOWDOWN and g.winner_uid == 2


class TestMultiplayerRules:
    def test_3p_target_pick_elimination_continues_game(self):
        deck = _make_deck(comeback=1, hands=[3, 5, 8], draws_from_top=[2, 4, 6])
        g = rules.KurofudaGame([1, 2, 3], deck=deck, first_uid=1)
        # P1 plays 3 (密偵) -> 2 valid targets (P2, P3) -> PHASE_TARGET_PICK
        res = g.play_card(1, 0)
        assert res.ok and g.phase == rules.PHASE_TARGET_PICK
        assert g.valid_targets_for(1) == [2, 3]
        res2 = g.pick_target(1, 3)
        assert res2.ok and g.private_notes[1]
        assert g.active_uid == 2

    def test_3p_elimination_skips_dead_player_and_auto_targets_remaining(self):
        deck = _make_deck(comeback=1, hands=[2, 5, 8], draws_from_top=[4, 3, 6])
        g = rules.KurofudaGame([1, 2, 3], deck=deck, first_uid=1)
        # P1 plays 2 (黒服) targeting P2 (holding 5)
        assert g.play_card(1, 0).ok and g.phase == rules.PHASE_TARGET_PICK
        assert g.pick_target(1, 2).ok and g.phase == rules.PHASE_INTERROGATION
        res = g.guess_blacksuit(1, 5)
        assert res.ok and not g.is_finished()
        assert not g.alive[2] and g.alive[1] and g.alive[3]
        assert g.active_uid == 3  # P2 はスキップされる

    def test_3p_foreman_tie_leaves_third_player_winner(self):
        deck = _make_deck(comeback=1, hands=[6, 4, 2], draws_from_top=[4, 8, 9])
        g = rules.KurofudaGame([1, 2, 3], deck=deck, first_uid=1)
        assert g.play_card(1, 0).ok and g.phase == rules.PHASE_TARGET_PICK
        res = g.pick_target(1, 2)  # P1(4) vs P2(4) -> 両者脱落 -> P3 の単独勝利
        assert res.ok and g.is_finished()
        assert g.winner_uids == (3,) and g.winner_uid == 3

    def test_3p_showdown_tie_splits_pot_between_two_winners(self):
        deck = _make_deck(comeback=1, hands=[8, 8, 3], draws_from_top=[4])
        g = rules.KurofudaGame([1, 2, 3], deck=deck, first_uid=1)
        g.deck.clear()
        res = g.play_card(1, 1)  # P1 plays 4 (用心棒) -> empty deck showdown: P1(8)=P2(8)>P3(3)
        assert res.ok and g.is_finished()
        assert g.winner_uids == (1, 2) and g.winner_uid is None
        payouts = rules.split_pot(1000, 3, g.winner_uids)
        assert payouts[1] + payouts[2] == int(3000 * (1.0 - rules.RAKE))

    def test_3p_forfeit_continues_until_one_remains(self):
        deck = _make_deck(comeback=1, hands=[2, 3, 4], draws_from_top=[5, 6, 7])
        g = rules.KurofudaGame([1, 2, 3], deck=deck, first_uid=1)
        g.forfeit(1)
        assert not g.is_finished() and not g.alive[1] and g.active_uid == 2
        g.forfeit(2)
        assert g.is_finished() and g.winner_uids == (3,)


@pytest.mark.parametrize(
    "card",
    [rules.RANK_BLACKSUIT, rules.RANK_COLLECTOR, rules.RANK_CHAIRMAN],
)
def test_target_forfeit_while_pending_passes_the_turn(card):
    """選択待ちの間に狙った相手が降参しても、効果を取り消して次の手番へ進む。"""
    games = (rules.KurofudaGame([1, 2, 3], rng=random.Random(s), first_uid=1) for s in range(3000))
    game = next(g for g in games if card in g.hands[1] and g.can_play_index(1, g.hands[1].index(card)))
    game.play_card(1, game.hands[1].index(card))
    game.pick_target(1, 2)
    assert game.phase != rules.PHASE_TURN
    game.forfeit(2)
    assert (game.phase, game.active_uid, game.target_uid) == (rules.PHASE_TURN, 3, None)
