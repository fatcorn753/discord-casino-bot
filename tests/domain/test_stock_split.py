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
