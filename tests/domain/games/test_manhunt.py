"""黒服狙撃（domain/games/manhunt.py）の純粋ルール単体テスト。"""

import random

from domain.games import manhunt as rules


def _force_all_stay_or_burst_setup(game: rules.ManhuntGame, hider_room: str, cap: int, reward: int = 3) -> None:
    """テスト用に現在の部屋パラメータを明示設定する。"""
    for rid in rules.ROOM_IDS:
        game.rooms[rid] = rules.RoomState(rid, reward, cap if rid == hider_room else 4)


def test_ring_adjacency_and_destination():
    assert rules.adjacent_rooms("room_1") == ("room_1", "room_4", "room_2")
    assert rules.adjacent_rooms("room_4") == ("room_4", "room_3", "room_1")
    assert rules.destination_for("room_1", rules.MOVE_STAY) == "room_1"
    assert rules.destination_for("room_1", rules.MOVE_LEFT) == "room_4"
    assert rules.destination_for("room_4", rules.MOVE_RIGHT) == "room_1"


def test_initial_state_and_room_generation():
    rng = random.Random(42)
    game = rules.ManhuntGame(rng)
    assert game.turn == 1
    assert game.phase == rules.PHASE_MOVE
    assert game.bet_rate == 1
    assert game.bullets == rules.BULLETS == 2
    assert game.guard_clock == float(rules.GUARD_CLOCK_SECONDS) == 180.0
    assert rules.UNIT_IDS == ("α", "β", "γ", "δ", "ε", "ζ", "η", "θ")
    assert game.hider_unit in rules.UNIT_IDS
    assert len(game.alive) == rules.UNIT_COUNT == 8
    counts = {rid: sum(1 for u in rules.UNIT_IDS if game.positions[u] == rid) for rid in rules.ROOM_IDS}
    assert all(c == 2 for c in counts.values())
    assert len({r.reward for r in game.rooms.values()}) >= 2
    assert all(rules.REWARD_MIN <= r.reward <= rules.REWARD_MAX for r in game.rooms.values())
    assert all(rules.CAPACITY_MIN <= r.capacity <= rules.CAPACITY_MAX for r in game.rooms.values())


def test_generate_rooms_applies_and_clamps_capacity_mod():
    rooms_plus = {r.room_id: r for r in rules.generate_rooms(random.Random(7), ("room_2", 1))}
    assert rooms_plus["room_2"].capacity_mod == 1
    assert rules.CAPACITY_MOD_MIN <= rooms_plus["room_2"].capacity <= rules.CAPACITY_MOD_MAX

    rooms_minus = {r.room_id: r for r in rules.generate_rooms(random.Random(7), ("room_3", -1))}
    assert rooms_minus["room_3"].capacity_mod == -1
    assert rules.CAPACITY_MOD_MIN <= rooms_minus["room_3"].capacity <= rules.CAPACITY_MOD_MAX


def test_npc_prefers_high_ev_safe_room_with_jitter():
    rooms = {
        "room_1": rules.RoomState("room_1", reward=1, capacity=2),
        "room_2": rules.RoomState("room_2", reward=5, capacity=4),
        "room_3": rules.RoomState("room_3", reward=1, capacity=2),
        "room_4": rules.RoomState("room_4", reward=1, capacity=2),
    }
    positions = dict(
        zip(
            rules.UNIT_IDS,
            ["room_1", "room_3", "room_3", "room_4", "room_4", "room_4", "room_1", "room_3"],
            strict=True,
        )
    )
    probs = rules.npc_move_probs(rules.UNIT_IDS[0], positions, frozenset(rules.UNIT_IDS), rooms)
    assert set(probs) == {"room_1", "room_4", "room_2"}
    assert sum(probs.values()) == 1.0 or abs(sum(probs.values()) - 1.0) < 1e-9
    # 高報酬かつ高定員の room_2 が主力を占め、全候補に非ゼロの揺らぎがある
    assert probs["room_2"] > 0.5 > max(probs["room_1"], probs["room_4"])
    assert all(0.0 < p < 1.0 for p in probs.values())

    # 狭定員・低報酬の部屋は過密リスクで避けられる
    tight_rooms = {
        "room_1": rules.RoomState("room_1", reward=2, capacity=3),
        "room_2": rules.RoomState("room_2", reward=2, capacity=4),
        "room_3": rules.RoomState("room_3", reward=2, capacity=3),
        "room_4": rules.RoomState("room_4", reward=1, capacity=1),
    }
    probs2 = rules.npc_move_probs(rules.UNIT_IDS[0], positions, frozenset(rules.UNIT_IDS), tight_rooms)
    assert probs2["room_2"] > probs2["room_4"]


def test_burst_quota_announces_once_and_continues_until_turn_6():
    rng = random.Random(10)
    game = rules.ManhuntGame(rng)
    announced_turns: list[int] = []
    for t in range(1, rules.MAX_TURNS + 1):
        assert game.turn == t
        # 1・2 ターン目は定員 0 に設定して潜伏者の滞在部屋で確実にバーストさせる
        if t <= 2:
            for rid in rules.ROOM_IDS:
                game.rooms[rid] = rules.RoomState(rid, reward=3, capacity=0)
            rec = game.resolve_moves(rules.MOVE_STAY, rng)
            if t == 1:
                assert rec.hider_burst_this_turn is True
                assert rec.quota_announced is False
                assert game.hider_bursts == 1
                assert game.quota_achieved is False
            if t == 2:
                assert rec.hider_burst_this_turn is True
                assert rec.quota_announced is True
                assert game.hider_bursts == 2
                assert game.quota_achieved is True
                assert not game.finished  # ノルマ達成しても最終ターンまで続行
        else:
            for rid in rules.ROOM_IDS:
                game.rooms[rid] = rules.RoomState(rid, reward=3, capacity=5)
            rec = game.resolve_moves(rules.MOVE_STAY, rng)
            assert rec.quota_announced is False
        if rec.quota_announced:
            announced_turns.append(t)
        res = game.end_guard_turn(rng)
        assert res.ok
    assert announced_turns == [2]
    assert game.finished
    assert game.winner == rules.ROLE_HIDER
    assert game.end_reason == rules.END_SURVIVED_QUOTA


def test_turn_6_ends_with_guard_victory_if_quota_unmet():
    rng = random.Random(3)
    game = rules.ManhuntGame(rng)
    for _ in range(rules.MAX_TURNS):
        for rid in rules.ROOM_IDS:
            game.rooms[rid] = rules.RoomState(rid, reward=3, capacity=8)  # 絶対にバーストしない
        game.resolve_moves(rules.MOVE_LEFT, rng)
        assert game.end_guard_turn(rng).ok
    assert game.finished
    assert game.hider_bursts == 0
    assert game.winner == rules.ROLE_GUARD
    assert game.end_reason == rules.END_QUOTA_FAILED


def test_shoot_unit_miss_hit_eliminated_and_empty_bullets():
    rng = random.Random(9)
    game = rules.ManhuntGame(rng)
    npcs = [u for u in rules.UNIT_IDS if u != game.hider_unit]
    game.resolve_moves(rules.MOVE_STAY, rng)

    # 1 発目: NPC を外す
    miss = game.shoot_unit(npcs[0])
    assert miss.ok and not miss.hit and miss.remaining_bullets == 1
    assert npcs[0] not in game.alive
    assert not game.finished

    # 同じユニットおよび同一ターンの 2 発目は撃てない
    assert not game.shoot_unit(npcs[0]).ok
    same_turn_2nd = game.shoot_unit(game.hider_unit)
    assert not same_turn_2nd.ok and "1ターンに狙撃できるのは" in same_turn_2nd.reason

    # 2 ターン目に進めて潜伏者を撃ち抜く -> 即座に黒服勝利
    assert game.end_guard_turn(rng).ok
    game.resolve_moves(rules.MOVE_STAY, rng)
    hit = game.shoot_unit(game.hider_unit)
    assert hit.ok and hit.hit and hit.remaining_bullets == 0
    assert game.finished
    assert game.winner == rules.ROLE_GUARD
    assert game.end_reason == rules.END_SNIPED

    # 別試合で Turn 1 と Turn 2 に 1 発ずつ外したら残弾切れで即座に潜伏者勝利
    rng2 = random.Random(9)
    game2 = rules.ManhuntGame(rng2)
    npcs2 = [u for u in rules.UNIT_IDS if u != game2.hider_unit]
    game2.resolve_moves(rules.MOVE_STAY, rng2)
    assert game2.shoot_unit(npcs2[0]).ok
    assert not game2.finished
    assert game2.end_guard_turn(rng2).ok
    game2.resolve_moves(rules.MOVE_STAY, rng2)
    shot2 = game2.shoot_unit(npcs2[1])
    assert shot2.ok and game2.bullets == 0
    assert game2.finished
    assert game2.winner == rules.ROLE_HIDER
    assert game2.end_reason == rules.END_OUT_OF_AMMO
    empty = game2.shoot_unit(npcs2[2])
    assert not empty.ok


def test_modify_capacity_limits_and_next_turn_effect():
    rng = random.Random(5)
    game = rules.ManhuntGame(rng)
    assert len(game.next_rooms) == rules.ROOM_COUNT
    game.resolve_moves(rules.MOVE_STAY, rng)
    assert not game.modify_capacity("room_1", 2).ok
    assert not game.modify_capacity("room_9", 1).ok
    base_next = game.next_rooms["room_2"]
    assert game.modify_capacity("room_2", -1).ok
    modified_next = game.next_rooms["room_2"]
    assert modified_next.capacity_mod == -1
    assert modified_next.capacity == max(rules.CAPACITY_MOD_MIN, base_next.capacity - 1)
    assert not game.modify_capacity("room_3", 1).ok  # 1ターン1回まで
    assert game.end_guard_turn(rng).ok
    assert game.rooms["room_2"] == modified_next
    assert game.capacity_mod_used_this_turn is False

    # 最終ターンは次ターン予告がなく定員操作も禁止
    for _ in range(rules.MAX_TURNS - 1):
        game.resolve_moves(rules.MOVE_STAY, rng)
        if game.turn < rules.MAX_TURNS:
            game.end_guard_turn(rng)
    assert game.turn == rules.MAX_TURNS
    assert game.next_rooms == {}
    assert not game.modify_capacity("room_1", 1).ok


def test_guard_clock_expiry_gives_hider_win():
    rng = random.Random(11)
    game = rules.ManhuntGame(rng)
    assert not game.consume_guard_clock(40.0)
    assert game.guard_clock == float(rules.GUARD_CLOCK_SECONDS) - 40.0
    assert not game.finished
    assert game.consume_guard_clock(float(rules.GUARD_CLOCK_SECONDS) - 40.0)
    assert game.guard_clock == 0.0
    assert game.finished
    assert game.winner == rules.ROLE_HIDER
    assert game.end_reason == rules.END_CLOCK_EXPIRED


def test_reserved_double_bet_single_mutual_fold_and_cap():
    rng = random.Random(12)
    game = rules.ManhuntGame(rng)
    # 予約がなければ Turn 2 へそのまま移動フェーズに入る
    game.resolve_moves(rules.MOVE_STAY, rng)
    assert game.end_guard_turn(rng).ok
    assert game.turn == 2 and game.phase == rules.PHASE_MOVE

    # 片側予約: Turn 2 中に黒服が予約 -> Turn 3 開始で応答フェーズに入りコールで 2 倍
    assert game.reserve_double_bet(rules.ROLE_GUARD).ok
    assert not game.reserve_double_bet(rules.ROLE_GUARD).ok  # 二重予約不可
    game.resolve_moves(rules.MOVE_STAY, rng)
    assert game.end_guard_turn(rng).ok
    assert game.turn == 3 and game.phase == rules.PHASE_RAISE_RESPONSE
    assert not game.respond_raise(rules.ROLE_GUARD, True).ok
    assert game.respond_raise(rules.ROLE_HIDER, True).ok
    assert game.bet_rate == 2
    assert game.phase == rules.PHASE_MOVE

    # 双方同時予約（相打ち）: 交渉なしで即 4 倍・移動フェーズへ
    assert game.reserve_double_bet(rules.ROLE_GUARD).ok
    assert game.reserve_double_bet(rules.ROLE_HIDER).ok
    game.resolve_moves(rules.MOVE_STAY, rng)
    assert game.end_guard_turn(rng).ok
    assert game.turn == 4 and game.bet_rate == 4 and game.mutual_raise_this_turn is True
    assert game.phase == rules.PHASE_MOVE

    # 上限 16 倍（Turn 4->5 で 8 倍、Turn 5->6 で 16 倍）& Turn 6 では次ターン予約不可
    assert game.reserve_double_bet(rules.ROLE_GUARD).ok and game.reserve_double_bet(rules.ROLE_HIDER).ok
    game.resolve_moves(rules.MOVE_STAY, rng)
    assert game.end_guard_turn(rng).ok
    assert game.turn == 5 and game.bet_rate == 8
    assert game.reserve_double_bet(rules.ROLE_GUARD).ok and game.reserve_double_bet(rules.ROLE_HIDER).ok
    game.resolve_moves(rules.MOVE_STAY, rng)
    assert game.end_guard_turn(rng).ok
    assert game.turn == 6 and game.bet_rate == rules.MAX_BET_RATE == 16
    assert not game.reserve_double_bet(rules.ROLE_GUARD).ok

    # 片側予約 + フォールド決着
    game2 = rules.ManhuntGame(random.Random(12))
    assert game2.reserve_double_bet(rules.ROLE_HIDER).ok
    game2.resolve_moves(rules.MOVE_STAY, random.Random(12))
    assert game2.end_guard_turn(random.Random(12)).ok
    assert game2.respond_raise(rules.ROLE_GUARD, False).ok
    assert game2.finished
    assert game2.winner == rules.ROLE_HIDER
    assert game2.end_reason == rules.END_FOLDED
    assert game2.bet_rate == 1


def test_unit_burst_counts_public_history():
    rng = random.Random(21)
    game = rules.ManhuntGame(rng)
    for rid in rules.ROOM_IDS:
        game.rooms[rid] = rules.RoomState(rid, reward=3, capacity=0)
    game.resolve_moves(rules.MOVE_STAY, rng)
    counts = rules.unit_burst_counts(game.history)
    assert all(counts[u] == 1 for u in rules.UNIT_IDS)


def test_pvp_payouts_rake_and_loot_slide_zero_sum():
    win, lose = rules.pvp_payouts(1_000)
    assert win == 1_960 and lose == 0
    assert win + lose == 1_960

    # 潜伏者勝利（6T生存）: 戦利品30%満額で +96% / 未達分は黒服へ防衛返還
    assert rules.pvp_payouts(
        1_000, winner=rules.ROLE_HIDER, end_reason=rules.END_SURVIVED_QUOTA, hider_reward_score=0.0
    ) == (1_660, 300)
    assert rules.pvp_payouts(
        1_000, winner=rules.ROLE_HIDER, end_reason=rules.END_SURVIVED_QUOTA, hider_reward_score=5.0
    ) == (1_810, 150)
    assert rules.pvp_payouts(
        1_000, winner=rules.ROLE_HIDER, end_reason=rules.END_SURVIVED_QUOTA, hider_reward_score=12.0
    ) == (1_960, 0)

    # 黒服勝利（狙撃 / ノルマ阻止）: 潜伏者が稼いだ戦利品分だけ差し引き
    assert rules.pvp_payouts(1_000, winner=rules.ROLE_GUARD, end_reason=rules.END_SNIPED, hider_reward_score=0.0) == (
        1_960,
        0,
    )
    assert rules.pvp_payouts(1_000, winner=rules.ROLE_GUARD, end_reason=rules.END_SNIPED, hider_reward_score=5.0) == (
        1_810,
        150,
    )
    assert rules.pvp_payouts(
        1_000, winner=rules.ROLE_GUARD, end_reason=rules.END_QUOTA_FAILED, hider_reward_score=10.0
    ) == (1_660, 300)

    # 途中決着（時間切れ・残弾切れ・フォールド）は報酬スコアに関わらず満額
    for reason in (rules.END_CLOCK_EXPIRED, rules.END_OUT_OF_AMMO, rules.END_FOLDED):
        assert rules.pvp_payouts(1_000, winner=rules.ROLE_HIDER, end_reason=reason, hider_reward_score=10.0) == (
            1_960,
            0,
        )

    # 全パターンで合計支払が常に 1.96 * stake に一致（場代は総ポット合計の 2%・錬金不可）
    for reason in (rules.END_SNIPED, rules.END_QUOTA_FAILED, rules.END_SURVIVED_QUOTA, rules.END_FOLDED):
        for role in (rules.ROLE_GUARD, rules.ROLE_HIDER):
            for score in (0.0, 2.5, 5.0, 10.0, 15.0):
                win_pay, lose_pay = rules.pvp_payouts(1_000, winner=role, end_reason=reason, hider_reward_score=score)
                assert win_pay + lose_pay == 1_960


def test_hider_reward_score_tracks_only_non_burst_turns():
    rng = random.Random(31)
    game = rules.ManhuntGame(rng)
    for rid in rules.ROOM_IDS:
        game.rooms[rid] = rules.RoomState(rid, reward=4, capacity=0)
    game.resolve_moves(rules.MOVE_STAY, rng)
    assert game.hider_reward_score == 0.0

    assert game.end_guard_turn(rng, allow_raise=False).ok
    for rid in rules.ROOM_IDS:
        game.rooms[rid] = rules.RoomState(rid, reward=4, capacity=8)
    rec = game.resolve_moves(rules.MOVE_STAY, rng)
    h_summary = next(s for s in rec.summaries if s.room_id == game.hider_room())
    assert game.hider_reward_score > 0.0
    assert abs(game.hider_reward_score - h_summary.reward_per_unit) < 1e-9
