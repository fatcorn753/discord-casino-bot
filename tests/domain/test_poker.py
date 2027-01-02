"""テキサスホールデム（domain/games/poker.py・cogs/casino/poker_engine.py）の単体テスト。"""

import asyncio
import random

from cogs.casino import poker_engine as engine
from cogs.casino.common import BeginFailure, CasinoDeps, begin_context
from domain.games import poker as rules
from tests.support import make_test_bot


def test_hand_evaluator_ranks_all_categories_and_wheel_straight():
    royal = [(14, 0), (13, 0), (12, 0), (11, 0), (10, 0)]
    st_flush = [(9, 1), (8, 1), (7, 1), (6, 1), (5, 1)]
    quads = [(10, 0), (10, 1), (10, 2), (10, 3), (14, 0)]
    full_house = [(13, 0), (13, 1), (13, 2), (2, 0), (2, 1)]
    flush = [(14, 2), (11, 2), (8, 2), (5, 2), (2, 2)]
    wheel = [(14, 0), (2, 1), (3, 2), (4, 3), (5, 0)]
    trips = [(9, 0), (9, 1), (9, 2), (14, 3), (2, 0)]
    two_pair = [(12, 0), (12, 1), (4, 2), (4, 3), (14, 0)]
    one_pair = [(11, 0), (11, 1), (14, 2), (9, 3), (2, 0)]
    high_card = [(14, 0), (12, 1), (9, 2), (6, 3), (2, 0)]

    ordered = [high_card, one_pair, two_pair, trips, wheel, flush, full_house, quads, st_flush, royal]
    scores = [rules.best_hand(h) for h in ordered]
    assert scores == sorted(scores) and len(set(scores)) == len(scores)
    assert rules.hand_name(scores[-1]) == "ロイヤルフラッシュ"
    assert rules.hand_name(scores[4]) == "ストレート"
    sc, five = rules.best_hand_with_cards(two_pair + [(2, 1), (3, 2)])
    assert sc == rules.best_hand(two_pair) and len(five) == 5 and five[0][0] == 12
    assert "ポケットペア" in rules.preflop_hint(((14, 0), (14, 1)))
    assert "スーテッド" in rules.preflop_hint(((14, 0), (9, 0)))


def test_full_hand_showdown_conserves_chips_minus_2pct_rake():
    rng = random.Random(42)
    hand = rules.start_hand([1, 2, 3], {1: "A", 2: "B", 3: "C"}, buyin=1_000, rng=rng)
    assert hand.sb == 50 and hand.bb == 100
    while not hand.finished:
        uid = hand.current_uid
        assert uid is not None
        assert hand.act(uid, "check_call") is None
    assert hand.summary is not None and hand.summary.showdown is True
    total_out = sum(hand.summary.payouts.values())
    assert total_out + hand.summary.rake == 3_000
    assert hand.summary.rake == int(hand.pot * rules.TABLE_RAKE)


def test_all_in_and_fold_conservation():
    rng = random.Random(7)
    hand = rules.start_hand([1, 2], {1: "A", 2: "B"}, buyin=1_000, rng=rng)
    first = hand.current_uid
    assert first is not None
    assert hand.act(first, "all_in") is None
    second = hand.current_uid
    assert second is not None
    assert hand.act(second, "fold") is None
    assert hand.finished and hand.summary is not None
    assert hand.summary.showdown is False
    # 超過オールイン分はコールされなかったため場代なし、ブラインド同士のマッチ分のみ 2% 場代
    assert sum(hand.summary.payouts.values()) + hand.summary.rake == 2_000
    assert hand.summary.winners == [first]


def test_dealer_ai_completes_heads_up_game():
    rng = random.Random(99)
    hand = rules.start_hand([1, rules.DEALER_UID], {1: "Player", rules.DEALER_UID: rules.DEALER_NAME}, 1_000, rng)
    steps = 0
    while not hand.finished and steps < 40:
        uid = hand.current_uid
        assert uid is not None
        if uid == rules.DEALER_UID:
            action, raise_to = rules.dealer_action(hand, rng)
            assert hand.act(uid, action, raise_to=raise_to) is None
        else:
            assert hand.act(uid, "check_call") is None
        steps += 1
    assert hand.finished and hand.summary is not None
    assert sum(hand.summary.payouts.values()) + hand.summary.rake == 2_000


def test_poker_table_auto_falls_back_to_dealer_and_respects_cap(tmp_path):
    bot = make_test_bot(db_path=str(tmp_path / "poker.db"))
    eco = bot.repos.for_guild(10)
    eco.wallet.credit(1, 50_000, "テスト")
    deps = CasinoDeps(
        casino=bot.services.casino,
        teiai=bot.services.teiai,
        guild_repo=bot.repos.guild,
        config=bot.config,
    )

    async def _run() -> None:
        # 1) 1人スタートでバイイン <= 10,000・3局制 -> 1局目フォールドしても即終了せず持ちペリカを持ち越して2局目へ進める
        ctx = begin_context(deps, 10, 1, "Player1", 1_000, "ポーカー")
        assert not isinstance(ctx, BeginFailure)
        table = engine.PokerTable(
            deps, host_id=1, buyin=1_000, total_hands=3, rng=random.Random(3), dealer_delay=0.0, hand_gap_seconds=0.0
        )
        table.add_host(ctx, "Player1")
        await table.start()
        assert table.phase == engine.PLAYING and table.vs_dealer is True and table.hand_num == 1
        assert table.hand is not None and rules.DEALER_UID in table.hand.players
        # 3局すべてフォールドして完走（1局目で終わらず 2局目・3局目へ進むことを確認）
        seen_hands: set[int] = set()
        for _ in range(50):
            if table.phase == engine.FINISHED:
                break
            if table.phase == engine.BETWEEN_HANDS:
                await table.next_hand()
                continue
            if table.hand is not None and table.hand.current_uid == 1:
                seen_hands.add(table.hand_num)
                await table.act(1, "fold")
            else:
                await asyncio.sleep(0.01)
        assert table.phase == engine.FINISHED
        assert table.hand_num == 3 and seen_hands == {1, 2, 3}
        # 持ちペリカ＋ディーラースタック＋通算場代 == 初期合計 2,000 が厳密保存される
        assert table.stacks[1] + table.stacks[rules.DEALER_UID] + table.total_rake == 2_000

        # 2) 1人スタートでバイイン > 10,000 -> 返金してクローズ
        bal_before = eco.wallet.balance(1)
        ctx2 = begin_context(deps, 10, 1, "Player1", 20_000, "ポーカー")
        assert not isinstance(ctx2, BeginFailure)
        table2 = engine.PokerTable(deps, host_id=1, buyin=20_000, rng=random.Random(4), dealer_delay=0.0)
        table2.add_host(ctx2, "Player1")
        await table2.start()
        assert table2.phase == engine.FOLDED
        assert eco.wallet.balance(1) == bal_before

    asyncio.run(_run())


def _two_player_table(turn_seconds: float = 30.0) -> engine.PokerTable:
    bot = make_test_bot()
    deps = CasinoDeps(bot.services.casino, bot.services.teiai, bot.repos.guild, bot.config)
    table = engine.PokerTable(
        deps, host_id=1, buyin=1_000, total_hands=1, rng=random.Random(5), turn_seconds=turn_seconds
    )
    for uid in (1, 2):
        bot.repos.for_guild(10).wallet.credit(uid, 5_000, "テスト")
        ctx = begin_context(deps, 10, uid, f"P{uid}", 1_000, "ポーカー")
        assert not isinstance(ctx, BeginFailure)
        table.seats[uid], table.names[uid] = ctx, f"P{uid}"
    return table


def test_all_in_opens_the_board_street_by_street_without_the_result(monkeypatch):
    """プリフロップのオールインでも、場札を 0 → 3 → 4 枚と開いてから結果へ進む。途中のコマに、残りの札や勝者を出さない。"""
    from cogs.casino import poker_ui

    async def _run() -> None:
        table = _two_player_table()
        await table.start()
        assert table.hand is not None
        assert poker_ui.runout_embeds(table) == []  # 決着の前は、なにも出さない
        for _ in range(2):
            uid = table.hand.current_uid
            assert uid is not None
            assert await table.act(uid, "all_in" if table.hand.current_bet <= 100 else "check_call") is None
        assert table.phase == engine.FINISHED and table.hand.runout_from == 0
        texts = [e.description or "" for e in poker_ui.runout_embeds(table)]
        assert len(texts) == 3  # 札は絵に出す（5枚目を漏らさないことは test_luxury_visuals で確かめる）
        assert not any("👑" in t or "勝利" in t for t in texts)
        # 手札パネルの額は、勝ち分を足したあとの額
        drawn: list[int] = []
        monkeypatch.setattr(poker_ui, "render_poker_hand", lambda *_a, stack, **_k: drawn.append(stack) or b"")
        for uid in (1, 2):
            poker_ui.hand_embed_and_bytes(table, uid)
        assert drawn == [table.stacks[1], table.stacks[2]]

    asyncio.run(_run())


def test_the_deadline_on_screen_belongs_to_the_player_whose_turn_it_is():
    """画面を描く時点で、いまの手番の締切が決まっている（最初の手番に締切が出ない・前の人の締切が残る、を防ぐ）。"""

    async def _run() -> None:
        table = _two_player_table()
        seen: list[float | None] = []

        async def listener(t: engine.PokerTable) -> None:
            seen.append(t.turn_deadline)

        table.add_listener(listener)
        await table.start()
        first = seen[-1]
        assert first is not None
        await asyncio.sleep(0.02)
        assert table.hand is not None and table.hand.current_uid is not None
        await table.act(table.hand.current_uid, "check_call")
        assert seen[-1] is not None and seen[-1] > first
        table._cancel_turn()

    asyncio.run(_run())


def test_hand_label_tells_apart_the_same_hand():
    assert rules.hand_label(rules.best_hand([(13, 0), (13, 1), (9, 2), (4, 3), (2, 0)])) == "ワンペア・K"
    assert rules.hand_label(rules.best_hand([(13, 0), (13, 1), (3, 2), (3, 3), (2, 0)])) == "ツーペア・K と 3"
