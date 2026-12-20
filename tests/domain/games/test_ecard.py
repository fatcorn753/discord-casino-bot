"""Eカード（domain/games/ecard.py）の単体テスト。"""

import random

import pytest

from domain.games.ecard import (
    CITIZEN,
    EMPEROR,
    EMPEROR_MULT,
    PVP_RAKE,
    SIDE_EMPEROR,
    SIDE_SLAVE,
    SLAVE,
    SLAVE_MULT,
    SLAVE_WATCH_MULT,
    TONEGAWA_UID,
    ECardMatch,
    ECardRound,
    ai_payout,
    pvp_payout,
    resolve_cards,
    tonegawa_pick,
)


class TestResolveCards:
    def test_emperor_beats_citizen(self):
        assert resolve_cards(EMPEROR, CITIZEN) == SIDE_EMPEROR

    def test_citizen_beats_slave(self):
        assert resolve_cards(CITIZEN, SLAVE) == SIDE_EMPEROR

    def test_slave_beats_emperor(self):
        assert resolve_cards(EMPEROR, SLAVE) == SIDE_SLAVE

    def test_citizen_vs_citizen_is_draw(self):
        assert resolve_cards(CITIZEN, CITIZEN) == "draw"


class TestECardRound:
    def test_five_turn_forced_slave_win_with_alternating_order(self):
        """4ターン連続市民引き分けのあと、5ターン目は必然的に皇帝 vs 奴隷で奴隷が勝つ。先攻・後攻は毎ターン交代。"""
        rnd = ECardRound(emperor_uid=1, slave_uid=2)
        for t in range(1, 5):
            first = 1 if t % 2 == 1 else 2
            second = 2 if t % 2 == 1 else 1
            assert rnd.first_uid == first
            assert rnd.second_uid == second
            assert rnd.expected_uid == first
            # 後攻が先に出そうとしても拒否される
            ok_early, _ = rnd.submit(second, CITIZEN)
            assert not ok_early

            ok1, res1 = rnd.submit(first, CITIZEN)
            assert ok1 and res1 is None
            assert rnd.expected_uid == second
            ok2, res2 = rnd.submit(second, CITIZEN)
            assert ok2 and res2 == (t, CITIZEN, CITIZEN, "draw")
            assert rnd.winner_side is None
            assert rnd.turn == t + 1
        assert rnd.emp_citizens == 0 and rnd.slv_citizens == 0
        assert rnd.first_uid == 1 and rnd.expected_uid == 1
        assert not rnd.can_play(1, CITIZEN)
        assert not rnd.can_play(2, CITIZEN)
        assert rnd.can_play(1, EMPEROR)
        assert not rnd.can_play(2, SLAVE)  # まだ皇帝（先攻）の番

        ok1, _ = rnd.submit(1, EMPEROR)
        assert rnd.can_play(2, SLAVE)
        ok2, res = rnd.submit(2, SLAVE)
        assert ok1 and ok2
        assert res == (5, EMPEROR, SLAVE, SIDE_SLAVE)
        assert rnd.winner_side == SIDE_SLAVE
        assert rnd.winner_uid == 2
        assert rnd.expected_uid is None

    def test_duplicate_pick_and_wrong_card_rejected(self):
        rnd = ECardRound(emperor_uid=1, slave_uid=2)
        assert not rnd.can_play(1, SLAVE)  # 皇帝側は奴隷を出せない
        assert not rnd.can_play(2, EMPEROR)  # 奴隷側は皇帝を出せない
        assert not rnd.can_play(2, CITIZEN)  # 1Tは皇帝（1）が先攻なので2はまだ出せない
        assert not rnd.can_play(999, CITIZEN)
        ok, _ = rnd.submit(1, CITIZEN)
        assert ok
        ok_dup, _ = rnd.submit(1, EMPEROR)
        assert not ok_dup


class TestTonegawaAIAndPayouts:
    def test_ai_payout_values(self):
        assert ai_payout(1000, SIDE_SLAVE, True) == int(round(1000 * SLAVE_MULT))
        assert ai_payout(1000, SIDE_SLAVE, True, used_watch=True) == int(round(1000 * SLAVE_WATCH_MULT))
        assert ai_payout(1000, SIDE_EMPEROR, True) == int(round(1000 * EMPEROR_MULT))
        assert ai_payout(1000, SIDE_SLAVE, False) == 0
        assert ai_payout(1000, SIDE_EMPEROR, False) == 0

    def test_tonegawa_watch_rules_and_ev_near_096(self):
        """利根川の時計は1T/3Tの奴隷後攻時のみ1回使え、最適に使うと勝率40%・期待値0.96前後に収束する。"""
        rnd = ECardRound(emperor_uid=1, slave_uid=2)
        # 皇帝がまだ伏せていない間は使えない
        assert not rnd.can_use_watch(2)
        assert rnd.use_watch(2) is None
        rnd.submit(1, EMPEROR)
        # 皇帝側は使えない
        assert not rnd.can_use_watch(1)
        # 奴隷側は使える
        assert rnd.can_use_watch(2)
        assert rnd.use_watch(2) == EMPEROR
        # 2回目は使えない
        assert not rnd.can_use_watch(2)
        assert rnd.use_watch(2) is None

        # モンテカルロ検証: 1T目に時計を使い、皇帝なら奴隷で即勝利・市民なら市民で回避して以降ランダム
        rng = random.Random(123)
        trials = 10_000
        bet = 100
        wins = 0
        total_return = 0
        for _ in range(trials):
            r = ECardRound(emperor_uid=TONEGAWA_UID, slave_uid=1)
            while r.winner_side is None:
                if r.expected_uid == TONEGAWA_UID:
                    a_card = tonegawa_pick(SIDE_EMPEROR, r.citizens_left(TONEGAWA_UID), r.has_trump(TONEGAWA_UID), rng)
                    r.submit(TONEGAWA_UID, a_card)
                else:
                    if r.turn == 1 and r.can_use_watch(1):
                        peeked = r.use_watch(1)
                        p_card = SLAVE if peeked == EMPEROR else CITIZEN
                    else:
                        p_card = tonegawa_pick(SIDE_SLAVE, r.citizens_left(1), r.has_trump(1), rng)
                    r.submit(1, p_card)
            if r.winner_uid == 1:
                wins += 1
            total_return += ai_payout(bet, SIDE_SLAVE, r.winner_uid == 1, used_watch=r.watch_used)
        assert 0.37 <= wins / trials <= 0.43
        assert 0.90 <= total_return / (trials * bet) <= 1.02

    def test_pvp_payout_has_two_percent_rake(self):
        assert pvp_payout(10_000) == int(20_000 * (1.0 - PVP_RAKE))
        assert pvp_payout(10_000) == 19_600

    @pytest.mark.parametrize("player_side", [SIDE_SLAVE, SIDE_EMPEROR])
    def test_nash_equilibrium_ev_near_096(self, player_side: str):
        """利根川 AI（ナッシュ均衡）に対してどんな固定ターン戦略でも期待値が 0.96 前後に収束する。"""
        rng = random.Random(42)
        trials = 10_000
        bet = 100
        total_return = 0
        ai_side = SIDE_EMPEROR if player_side == SIDE_SLAVE else SIDE_SLAVE
        for i in range(trials):
            # プレイヤーは「kターン目に切り札を出す」戦略を均等に混ぜる（どの固定kでも理論EVは同一の0.96）
            target_turn = (i % 5) + 1
            emp_uid, slv_uid = (1, TONEGAWA_UID) if player_side == SIDE_EMPEROR else (TONEGAWA_UID, 1)
            rnd = ECardRound(emperor_uid=emp_uid, slave_uid=slv_uid)
            while rnd.winner_side is None:
                p_card = rnd.trump_of(1) if rnd.turn == target_turn else CITIZEN
                a_card = tonegawa_pick(ai_side, rnd.citizens_left(TONEGAWA_UID), rnd.has_trump(TONEGAWA_UID), rng)
                if rnd.expected_uid == 1:
                    rnd.submit(1, p_card)
                    rnd.submit(TONEGAWA_UID, a_card)
                else:
                    rnd.submit(TONEGAWA_UID, a_card)
                    rnd.submit(1, p_card)
            total_return += ai_payout(bet, player_side, rnd.winner_uid == 1)
        ev = total_return / (trials * bet)
        assert 0.92 <= ev <= 1.00


class TestECardMatch:
    def test_pvp_two_round_sweep(self):
        match = ECardMatch(host_uid=10, guest_uid=20, vs_ai=False)
        assert match.total_rounds == 2
        assert match.current.emperor_uid == 10 and match.current.slave_uid == 20
        # 第1戦: 10(皇帝) が 20(市民) に勝利
        match.current.submit(10, EMPEROR)
        match.current.submit(20, CITIZEN)
        match.advance_after_round("R1")
        assert not match.finished
        assert match.round_num == 2
        assert match.current.emperor_uid == 20 and match.current.slave_uid == 10
        # 第2戦: 10(奴隷) が 20(皇帝) に下剋上勝利
        match.current.submit(20, EMPEROR)
        match.current.submit(10, SLAVE)
        match.advance_after_round("R2")
        assert match.finished
        assert match.winner_uid == 10
        assert match.scores == {10: 2, 20: 0}

    def test_pvp_one_all_draw(self):
        match = ECardMatch(host_uid=10, guest_uid=20, vs_ai=False)
        # 第1戦: 10(皇帝) 勝利
        match.current.submit(10, EMPEROR)
        match.current.submit(20, CITIZEN)
        match.advance_after_round("R1")
        # 第2戦: 20(皇帝) 勝利
        match.current.submit(20, EMPEROR)
        match.current.submit(10, CITIZEN)
        match.advance_after_round("R2")
        assert match.finished
        assert match.winner_uid is None
        assert match.scores == {10: 1, 20: 1}
