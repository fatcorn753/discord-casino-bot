import random

from domain.games import blackjack, chinchiro, roulette, slot
from domain.games.chinchiro import ARASHI, HIFUMI, ME, MENASHI, PINZORO, SHIGORO, classify, compare


def test_chinchiro_classify():
    assert classify((1, 1, 1)).kind == PINZORO
    assert classify((3, 3, 3)) == chinchiro.Hand(ARASHI, 3)
    assert classify((6, 5, 4)).kind == SHIGORO
    assert classify((3, 2, 1)).kind == HIFUMI
    assert classify((2, 2, 5)) == chinchiro.Hand(ME, 5)
    assert classify((6, 4, 4)) == chinchiro.Hand(ME, 6)
    assert classify((1, 3, 5)).kind == MENASHI
    assert classify((2, 4, 6)).kind == MENASHI


def test_chinchiro_strength_order():
    order = [
        classify(d) for d in [(1, 2, 3), (1, 3, 5), (2, 2, 1), (2, 2, 6), (4, 5, 6), (2, 2, 2), (6, 6, 6), (1, 1, 1)]
    ]
    strengths = [h.strength for h in order]
    assert strengths == sorted(strengths) and len(set(strengths)) == len(strengths)


def test_chinchiro_compare_and_multipliers():
    pin, me5, me3 = classify((1, 1, 1)), classify((2, 2, 5)), classify((1, 1, 3))  # ピンゾロ・5の目・3の目
    assert compare(pin, me5) == chinchiro.Outcome("win", 5)
    assert compare(me5, me3) == chinchiro.Outcome("win", 1)
    assert compare(me3, me5) == chinchiro.Outcome("lose", 1)
    assert compare(me5, classify((5, 3, 3))).result == "draw"  # (3,3,5)も5の目
    assert compare(me5, classify((2, 5, 2))).result == "draw"  # 同じ目は引き分け
    assert compare(classify((3, 2, 1)), me3) == chinchiro.Outcome("lose", 2)  # ヒフミは2倍払い
    assert compare(me3, classify((1, 2, 3))) == chinchiro.Outcome("win", 2)  # 親のヒフミ
    hifumi, shigoro = classify((1, 2, 3)), classify((4, 5, 6))
    assert compare(shigoro, hifumi) == chinchiro.Outcome("win", 4)  # シゴロ対ヒフミは 2×2=4倍
    assert compare(hifumi, shigoro) == chinchiro.Outcome("lose", 4)
    assert compare(classify((2, 2, 2)), hifumi) == chinchiro.Outcome("win", 6)  # 嵐 3×2
    assert compare(classify((1, 1, 1)), hifumi) == chinchiro.Outcome("win", 10)  # ピンゾロ 5×2（最大）
    assert compare(classify((1, 3, 5)), hifumi) == chinchiro.Outcome("win", 2)  # 目なしでも2倍
    assert compare(hifumi, hifumi).result == "draw"
    assert compare(classify((4, 5, 6)), classify((2, 2, 2))).result == "lose"  # 嵐 > シゴロ
    assert compare(classify((1, 3, 5)), classify((2, 4, 6))) == chinchiro.Outcome("lose", 1)  # 目なし同士は親の勝ち


def test_chinchiro_payout():
    assert chinchiro.payout(100, chinchiro.Outcome("win", 3)) == (400, 0)  # 賭け金＋3倍
    assert chinchiro.payout(100, chinchiro.Outcome("draw", 0)) == (100, 0)
    assert chinchiro.payout(100, chinchiro.Outcome("lose", 1)) == (0, 0)
    assert chinchiro.payout(100, chinchiro.Outcome("lose", 5)) == (0, 400)  # 5倍払い: 賭け金のほか4倍を追加で払う


def test_chinchiro_play_hand_rolls_at_most_three_and_stops_on_a_hand():
    rng = random.Random(7)
    for _ in range(2000):
        rolls = chinchiro.play_hand(rng)
        assert 1 <= len(rolls) <= 3
        assert all(h.kind == MENASHI for _, h in rolls[:-1])  # 最後以外はすべて目なし
        if len(rolls) < 3:
            assert rolls[-1][1].kind != MENASHI


def test_chinchiro_house_has_small_edge():
    ev = chinchiro.expected_value(150_000, seed=3)
    assert -0.06 < ev < 0.0  # プレイヤーはわずかに不利（極端に有利・不利ではない）


def _grid(*rows: str) -> tuple[str, ...]:
    """「🍒🍋🍇」のような 3 行から、3×3 の盤面を作る（絵文字の区切りはスペース）。"""
    return tuple(cell for row in rows for cell in row.split())


def test_slot_rtp_is_reasonable():
    assert 0.95 <= slot.rtp() <= 0.98


def test_slot_pays_every_line_of_three_and_adds_them_up():
    # 横・中段の 🔔 だけ
    g = _grid("🍒 🍋 🍇", "🔔 🔔 🔔", "🍋 🍇 🍒")
    assert [h.name for h in slot.hits(g)] == ["横・中段"] and slot.multiplier(g) == 6
    # 縦・左列と斜め ↘ の 🍒 が同時（合算）
    g = _grid("🍒 🍇 🔔", "🍒 🍒 🔔", "🍒 🔔 🍒")
    assert [h.name for h in slot.hits(g)] == ["縦・左列", "斜め ↘"]
    assert slot.multiplier(g) == 2.4 and "2ライン同時" in slot.label(g)
    # 斜め ↗ は左下 → 中央 → 右上
    g = _grid("🍋 🍇 💎", "🍒 💎 🔔", "💎 🔔 🍒")
    assert [h.name for h in slot.hits(g)] == ["斜め ↗"] and slot.multiplier(g) == 20
    # 9 マス全部 7️⃣ は 8 ライン × 100 倍
    assert slot.multiplier(("7️⃣",) * 9) == 800 and "大当たり" in slot.label(("7️⃣",) * 9)
    # ハズレ
    g = _grid("🍒 🍋 🍇", "🍋 🍒 🔔", "🔔 🍇 🍋")
    assert slot.multiplier(g) == 0 and slot.label(g) == "ハズレ" and slot.hit_lines(g) == []


def test_slot_spin_fills_nine_cells_from_the_symbols():
    import random

    g = slot.spin(random.Random(3))
    assert len(g) == 9 and set(g) <= set(slot.SYMBOLS)


def test_roulette_payouts():
    assert roulette.payout("red", 100, 1) == 200 and roulette.payout("red", 100, 2) == 0
    assert roulette.payout("even", 100, 0) == 0  # 0 は偶数でもハズレ
    assert roulette.payout("number", 100, 17, 17) == 3600 and roulette.payout("number", 100, 0, 0) == 3600
    assert roulette.payout("dozen2", 100, 13) == 300 and roulette.payout("high", 100, 19) == 200
    for kind in roulette.BETS:
        assert abs(roulette.rtp(kind) - 36 / 37) < 0.05 + 0.03  # 約97%


def test_blackjack_values_and_results():
    c = lambda *ranks: [(r, "♠") for r in ranks]  # noqa: E731
    assert blackjack.value(c("A", "K")) == 21 and blackjack.is_blackjack(c("A", "K"))
    assert blackjack.value(c("A", "A", "9")) == 21  # Aは必要なら1として数える
    assert blackjack.value(c("K", "Q", "5")) == 25
    g = blackjack.Game(random.Random(1))
    g.player, g.dealer, g.finished = c("10", "9"), c("10", "8"), True
    assert g.result() == "win"
    g.dealer = c("10", "9")
    assert g.result() == "push"
    g.player = c("K", "Q", "5")
    assert g.result() == "bust"
    g.player, g.dealer = c("A", "K"), c("A", "9")
    assert g.result() == "blackjack"
    g.dealer = c("A", "K")
    assert g.result() == "push"


def test_blackjack_payout_and_dealer_rule():
    assert blackjack.payout("blackjack", 100) == 250 and blackjack.payout("win", 100) == 200
    assert (
        blackjack.payout("push", 100) == 100
        and blackjack.payout("lose", 100) == 0
        and blackjack.payout("bust", 100) == 0
    )
    for seed in range(200):
        g = blackjack.Game(random.Random(seed))
        if g.finished:
            continue
        g.stand()
        assert blackjack.value(g.dealer) >= 17 or blackjack.value(g.player) > 21


def test_blackjack_double_takes_one_card_and_finishes():
    for seed in range(50):
        g = blackjack.Game(random.Random(seed))
        if g.finished:
            continue
        n = len(g.player)
        g.double()
        assert g.doubled and len(g.player) == n + 1 and g.finished
