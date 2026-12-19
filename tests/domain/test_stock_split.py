"""株式分割・株式併合（#311）: 発動条件・ヒステリシス・価格/保有/信用/オプションの一括調整。"""

import random

import pytest

from domain import market
from infra.db.repositories import open_repositories
from services.market import MarketService

pytestmark = pytest.mark.real_scope

G, U = 10, 1
NOW = 1_700_000_000.0


@pytest.fixture
def eco(tmp_path):
    e = open_repositories(str(tmp_path / "split.db"), strict=True)
    e.for_guild(G).wallet.credit(U, 500_000, "テスト")
    return e


def test_corporate_action_trigger_and_pin_guard():
    assert market.corporate_action_for("cs", 1_000.0, 0) is None
    assert market.corporate_action_for("cs", market.SPLIT_TRIGGER, 1) is None  # ストップ高張り付き中は発動しない
    assert market.corporate_action_for("cs", market.MERGE_TRIGGER, -1) is None  # ストップ安張り付き中は発動しない

    sp = market.corporate_action_for("cs", market.SPLIT_TRIGGER, 0)
    assert (
        sp is not None
        and sp.kind == "split"
        and sp.ratio == market.SPLIT_RATIO
        and sp.price_mult == 1.0 / market.SPLIT_RATIO
    )
    # 分割後の価格は閾値から十分離れており往復振動しない
    assert market.MERGE_TRIGGER < market.SPLIT_TRIGGER * sp.price_mult < market.SPLIT_TRIGGER

    mg = market.corporate_action_for("numa", market.MERGE_TRIGGER, 0)
    assert (
        mg is not None
        and mg.kind == "merge"
        and mg.ratio == market.SPLIT_RATIO
        and mg.price_mult == float(market.SPLIT_RATIO)
    )
    assert market.MERGE_TRIGGER < market.MERGE_TRIGGER * mg.price_mult < market.SPLIT_TRIGGER


def test_stock_split_scales_prices_holdings_margin_and_options_atomically(eco):
    g = eco.for_guild(G)
    eco.market.market_set(NOW - 3600, 19_000.0, 0, "cs")
    eco.market.market_set(NOW, 20_000.0, 0, "cs")
    eco.market.market_fair_set("cs", 20_000.0, 0, NOW)
    eco.market.market_set(NOW, 1_000.0, 0, "teio")
    eco.market.market_fair_set("teio", 1_000.0, 0, NOW)

    # 現物: 500口, cost 10,000
    assert g.crypto.crypto_buy(U, 10_000, 20_000.0, "cs").ok
    spot_before = {s: (u, c) for s, u, c in g.crypto.holdings(U)}["cs"]

    # 信用買い: 2,000 口 × 2倍
    assert g.margin.long_open(U, 2_000, 20_000.0, 2, "cs").ok
    margin_before = g.margin.long_position(U, "cs")
    assert margin_before is not None

    # コールオプション & ペア・ワラント (cs vs teio)
    ok_c, call_res = g.options.option_buy(U, "call", "cs", 2_000, NOW)
    assert ok_c
    ok_p, pair_res = g.options.option_buy(U, "pair", "cs", 2_000, NOW, symbol2="teio")
    assert ok_p
    call_before = next(r for r in g.options.option_list(U)["active"] if r["id"] == call_res["id"])
    pair_before = next(r for r in g.options.option_list(U)["active"] if r["id"] == pair_res["id"])

    # 1:10 分割を実行
    eco.market.apply_corporate_action("cs", "split", 10, 20_000.0)

    # 価格・履歴・理論価格が 1/10
    assert eco.market.latest_prices()["cs"] == pytest.approx(2_000.0)
    assert eco.market.market_fair_get("cs") == pytest.approx(2_000.0)
    hist = eco.market.market_history(NOW - 7200, "cs")
    assert hist[0][1] == pytest.approx(1_900.0) and hist[-1][1] == pytest.approx(2_000.0)

    # 現物: units × 10, cost 不変
    spot_after = {s: (u, c) for s, u, c in g.crypto.holdings(U)}["cs"]
    assert spot_after == (spot_before[0] * 10, spot_before[1])

    # 信用: units × 10, entry_value / margin 不変
    margin_after = g.margin.long_position(U, "cs")
    assert margin_after is not None
    assert margin_after[0] == margin_before[0] * 10
    assert margin_after[1] == pytest.approx(margin_before[1])
    assert margin_after[2] == margin_before[2]

    # コール: spot/strike ÷ 10, units × 10
    call_after = next(r for r in g.options.option_list(U)["active"] if r["id"] == call_res["id"])
    assert call_after["spot"] == pytest.approx(call_before["spot"] / 10)
    assert call_after["strike"] == pytest.approx(call_before["strike"] / 10)
    assert call_after["units"] == call_before["units"] * 10

    # ペア・ワラント: units 不変、cs 側 spot のみ ÷ 10（teio 側 spot2 は不変）
    pair_after = next(r for r in g.options.option_list(U)["active"] if r["id"] == pair_res["id"])
    assert pair_after["units"] == pair_before["units"]
    assert pair_after["spot"] == pytest.approx(pair_before["spot"] / 10)
    assert pair_after["spot2"] == pytest.approx(pair_before["spot2"])


def test_reverse_split_merges_and_settles_fractional_units_in_cash(eco):
    g = eco.for_guild(G)
    eco.market.market_set(NOW, 50.0, 0, "numa")
    eco.market.market_fair_set("numa", 50.0, 0, NOW)
    # 1,005 口を直接保有させる（10:1 併合で 100口残り + 端数5口が現金精算）
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO crypto (guild_id, user_id, symbol, units, cost) VALUES (?, ?, 'numa', 1005, 50250)",
            (G, U),
        )
    # 端数が 100 口以上になるケース（50.0 * 500 / 1000 = 25 P 精算）も検証
    with eco.db.tx():
        eco.db.conn.execute(
            "UPDATE crypto SET units = 1505 WHERE guild_id = ? AND user_id = ? AND symbol = 'numa'",
            (G, U),
        )
    bal_before = g.wallet.balance(U)
    eco.market.apply_corporate_action("numa", "merge", 10, 50.0)

    assert eco.market.latest_prices()["numa"] == pytest.approx(500.0)
    assert eco.market.market_fair_get("numa") == pytest.approx(500.0)
    spot_after = {s: (u, c) for s, u, c in g.crypto.holdings(U)}["numa"]
    assert spot_after[0] == 150  # 1505 // 10
    # 端数 5 口 → round(50 * 5 / 1000) = 0、なので 505 口端数で現金精算されることも確認
    assert g.wallet.balance(U) == bal_before

    # step_prices 経由の自動発動も検証
    svc = MarketService(
        eco.market, eco.market_events, eco.earnings, eco.crypto, eco.margin, eco.bonds, eco.options, eco.db.clock
    )
    for sym in market.SYMBOLS:
        eco.market.market_set(NOW + 10, sym.start, 0, sym.key)
        eco.market.market_fair_set(sym.key, sym.start, 0, NOW + 10)
    eco.market.market_set(NOW + 10, 20_500.0, 0, "cs")
    eco.market.market_fair_set("cs", 20_500.0, 0, NOW + 10)
    new_prices, _ = svc.step_prices([], random.Random(1))
    assert 1_000.0 < new_prices["cs"] < 4_000.0


# ----------------------------- #467: 株式併合の未払い金利・オプション想定元本 ----------------------------- #
def test_reverse_split_settles_unpaid_interest_when_margin_position_is_eliminated(eco):
    """new_units == 0 で建玉が消えるとき、未払い金利が帳消しにならない（#467）。"""
    g = eco.for_guild(G)
    eco.market.market_set(NOW, 2_000.0, 0, "cs")
    eco.market.market_fair_set("cs", 2_000.0, 0, NOW)
    assert g.margin.long_open(U, 5, 2_000.0, 1, "cs").ok  # 5口（10:1 併合で全端数）・担保 10
    with eco.db.tx():
        eco.db.conn.execute(
            "UPDATE margin_positions SET unpaid_fee = 40 "
            "WHERE guild_id = ? AND user_id = ? AND symbol = 'cs' AND side = 'long'",
            (G, U),
        )
    bal_before = g.wallet.balance(U)
    eco.market.apply_corporate_action("cs", "merge", 10, 2_000.0)
    assert g.margin.long_position(U, "cs") == (0, 0.0, 0)  # 建玉は消滅
    assert g.margin.margin_unpaid_fees(U) == {}
    # 担保 10 では金利 40 を払いきれないが、帳消しにはせず、不足 30 を手元現金から取り立てる
    assert g.wallet.balance(U) == bal_before - 30
    assert g.debt.debt(U) == 0


def test_reverse_split_settles_fractional_unpaid_interest_and_keeps_the_rest(eco):
    """端数分の未払い金利は精算し、残った建玉には残りの割合だけを残す（#467）。"""
    g = eco.for_guild(G)
    eco.market.market_set(NOW, 2_000.0, 0, "cs")
    eco.market.market_fair_set("cs", 2_000.0, 0, NOW)
    assert g.margin.long_open(U, 25, 2_000.0, 1, "cs").ok  # 25口・担保 50
    with eco.db.tx():
        eco.db.conn.execute(
            "UPDATE margin_positions SET unpaid_fee = 8 "
            "WHERE guild_id = ? AND user_id = ? AND symbol = 'cs' AND side = 'long'",
            (G, U),
        )
    bal_before = g.wallet.balance(U)
    eco.market.apply_corporate_action("cs", "merge", 10, 2_000.0)
    units, _entry, margin = g.margin.long_position(U, "cs")
    assert units == 2 and margin == 40  # 25口 → 2口、担保 50 → 40（端数 5口分 = 10 を精算）
    assert g.margin.margin_unpaid_fees(U)[("long", "cs")] == pytest.approx(6.4)  # 8 − 端数分の 1.6
    assert g.wallet.balance(U) == bal_before + 8  # 端数の精算: 担保 10 − 金利 2 = 8
    assert g.debt.debt(U) == 0


def _insert_option(eco, side, units, strike, spot, margin=0):
    """テスト用のオプション建玉を直接積む（通常の購入では端数だけの建玉を作れないため）。"""
    with eco.db.tx():
        cur = eco.db.conn.execute(
            "INSERT INTO options (guild_id, user_id, kind, symbol, strike, units, premium, expiry, spot, ts, side) "
            "VALUES (?, ?, 'call', 'numa', ?, ?, 100, ?, ?, ?, ?)",
            (G, U, strike, units, NOW + 3_600, spot, NOW, side),
        )
        oid = cur.lastrowid
        assert oid is not None
        if side == "short":
            eco.db.conn.execute("INSERT INTO option_short_margins (option_id, margin) VALUES (?, ?)", (oid, margin))
    return oid


def test_reverse_split_cancels_sub_ratio_long_option_at_intrinsic(eco):
    """units < ratio の買いは、units = 1 のまま残さずイントリンシック価値で精算・消却する（#467）。"""
    g = eco.for_guild(G)
    eco.market.market_set(NOW, 500.0, 0, "numa")
    eco.market.market_fair_set("numa", 500.0, 0, NOW)
    oid = _insert_option(eco, "long", 5, 10.0, 500.0)
    bal_before = g.wallet.balance(U)
    eco.market.apply_corporate_action("numa", "merge", 10, 500.0)
    assert g.options.option_list(U)["active"] == []  # 想定元本が膨張した建玉を残さない
    done = {r["id"]: r for r in g.options.option_list(U)["done"]}
    assert done[oid]["status"] == "exercised" and done[oid]["paid"] == 2  # (500−10)×5/1000 = 2.45 → 2
    assert g.wallet.balance(U) == bal_before + 2


def test_reverse_split_buys_back_sub_ratio_short_option_from_margin(eco):
    """units < ratio の売りは、証拠金からイントリンシック価値を精算して消却する（#467）。"""
    g = eco.for_guild(G)
    eco.market.market_set(NOW, 500.0, 0, "numa")
    eco.market.market_fair_set("numa", 500.0, 0, NOW)
    oid = _insert_option(eco, "short", 5, 10.0, 500.0, margin=100)
    bal_before = g.wallet.balance(U)
    eco.market.apply_corporate_action("numa", "merge", 10, 500.0)
    assert g.options.option_list(U)["active"] == []
    done = {r["id"]: r for r in g.options.option_list(U)["done"]}
    assert done[oid]["status"] == "exercised" and done[oid]["paid"] == 98  # 証拠金 100 − 買い戻し 2
    assert g.wallet.balance(U) == bal_before + 98
    assert g.debt.debt(U) == 0


def test_reverse_split_scales_surviving_option_and_settles_remainder(eco):
    """units >= ratio の建玉は、従来どおり縮小し端数だけを現金精算する。"""
    g = eco.for_guild(G)
    eco.market.market_set(NOW, 500.0, 0, "numa")
    eco.market.market_fair_set("numa", 500.0, 0, NOW)
    oid = _insert_option(eco, "long", 25, 10.0, 500.0)
    bal_before = g.wallet.balance(U)
    eco.market.apply_corporate_action("numa", "merge", 10, 500.0)
    row = next(r for r in g.options.option_list(U)["active"] if r["id"] == oid)
    assert row["units"] == 2 and row["strike"] == pytest.approx(100.0) and row["spot"] == pytest.approx(5_000.0)
    assert g.wallet.balance(U) == bal_before + 2  # 端数 5口のイントリンシック精算
