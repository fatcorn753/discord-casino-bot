"""イベント時の全参加者共通な連続二面擬似板（#441）のドメイン単体テスト・固定シード期待損益・感度分析。"""

import random

import pytest

from domain import earnings, market, rumor
from domain import event_book as eb
from domain import options as opt


def _earnings_spec(symbol: str = "teio", remaining_sec: float = 3600.0) -> eb.EventSignalSpec:
    return eb.earnings_spec(symbol, 10_000.0 + remaining_sec, 10_000.0)


def _rumor_spec(symbol: str = "cs") -> eb.EventSignalSpec:
    return eb.rumor_spec(symbol, 9_000.0, 10_000.0)


def _liq(e_global: float = 20_000.0, r_t: float = 0.003, r_eff: float = 0.003) -> eb.LiquidityContext:
    return eb.LiquidityContext(e_global=e_global, r_t=r_t, r_eff=r_eff)


def test_conditional_edges_match_event_distributions():
    """決算・噂の条件付き期待優位幅 δ が現行ジャンプ分布と整合する（決算 ≈ 5.18-5.21%, 噂 ≈ 1.29%）。"""
    e_edge = eb.earnings_conditional_edge()
    r_edge = eb.rumor_conditional_edge()
    assert 0.050 < e_edge < 0.054
    assert 0.011 < r_edge < 0.015


def test_zero_order_matches_spot_exactly():
    """注文がゼロかつ中立状態なら、約定価格・限界価格は基準価格に厳密一致する。"""
    spec = _earnings_spec()
    state = eb.BookState(log_odds=0.0, inventory=0.0, updated_at=1000.0)
    q = eb.execution_quote(1000.0, 0.0, state, spec, _liq(), 1000.0)
    assert q.exec_price == pytest.approx(1000.0, rel=1e-12)
    assert q.marginal_before == pytest.approx(1000.0, rel=1e-12)
    assert q.marginal_after == pytest.approx(1000.0, rel=1e-12)
    assert q.posterior_up_avg == pytest.approx(0.5, rel=1e-12)


def test_symmetry_continuity_and_monotonicity():
    """買い ask と売り bid は完全対称であり、注文量に対して連続かつ厳密単調に変化する。"""
    spec = _earnings_spec()
    state = eb.BookState(log_odds=0.0, inventory=0.0, updated_at=1000.0)
    liq = _liq()
    spot = 1000.0
    sizes = [100.0, 500.0, 2_000.0, 10_000.0, 50_000.0]

    prev_buy = spot
    prev_sell = spot
    for sz in sizes:
        qb = eb.execution_quote(spot, sz, state, spec, liq, 1000.0)
        qs = eb.execution_quote(spot, -sz, state, spec, liq, 1000.0)
        # 対称性: buy_mult + sell_mult == 2.0
        assert qb.avg_multiplier + qs.avg_multiplier == pytest.approx(2.0, rel=1e-12)
        assert qb.marginal_after / spot + qs.marginal_after / spot == pytest.approx(2.0, rel=1e-12)
        # 厳密単調性
        assert qb.exec_price > prev_buy
        assert qs.exec_price < prev_sell
        prev_buy = qb.exec_price
        prev_sell = qs.exec_price

    # 連続性: 微小変化で価格変化も微小
    q1 = eb.execution_quote(spot, 5000.0, state, spec, liq, 1000.0)
    q2 = eb.execution_quote(spot, 5000.1, state, spec, liq, 1000.0)
    assert abs(q2.exec_price - q1.exec_price) < 0.01


def test_split_and_lump_sum_orders_match_exactly():
    """同一時刻・同一市場状態では、一括注文と分割注文の数量加重平均約定価格が厳密に一致する。"""
    spec = _earnings_spec()
    state0 = eb.BookState(log_odds=0.0, inventory=0.0, updated_at=1000.0)
    liq = _liq(e_global=40_000.0)
    spot = 1200.0

    chunks = [1500.0, 3500.0, 7000.0, 8000.0]
    total_q = sum(chunks)

    lump = eb.execution_quote(spot, total_q, state0, spec, liq, 1000.0)

    cur = state0
    weighted_sum = 0.0
    for c in chunks:
        res = eb.execution_quote(spot, c, cur, spec, liq, 1000.0)
        weighted_sum += c * res.exec_price
        cur = res.next_state
    split_avg = weighted_sum / total_q

    assert split_avg == pytest.approx(lump.exec_price, rel=1e-10)
    assert cur.log_odds == pytest.approx(lump.next_state.log_odds, rel=1e-12)
    assert cur.inventory == pytest.approx(lump.next_state.inventory, rel=1e-12)


def test_opposite_order_and_time_resilience_recovery():
    """反対注文で板が回復し、無注文時間では在庫のみが決定論的に減衰し情報状態 L は減衰しない。"""
    spec = _earnings_spec()
    liq = _liq()
    spot = 1000.0
    s0 = eb.BookState(log_odds=0.0, inventory=0.0, updated_at=1000.0)

    q_buy = eb.execution_quote(spot, 10_000.0, s0, spec, liq, 1000.0)
    assert q_buy.next_state.log_odds > 0.0
    assert q_buy.next_state.inventory == pytest.approx(-10_000.0)

    # 反対売買（同額売り）で完全回復
    q_rev = eb.execution_quote(spot, -10_000.0, q_buy.next_state, spec, liq, 1000.0)
    assert q_rev.next_state.log_odds == pytest.approx(0.0, abs=1e-12)
    assert q_rev.next_state.inventory == pytest.approx(0.0, abs=1e-12)

    # 無注文時間（ちょうど半減期経過）で在庫のみ半減、log_odds は不変
    half_life_sec = eb.RESILIENCE_HALF_LIFE_MIN * 60.0
    decayed = eb.decay_inventory(q_buy.next_state, 1000.0 + half_life_sec)
    assert decayed.log_odds == pytest.approx(q_buy.next_state.log_odds, rel=1e-12)
    assert decayed.inventory == pytest.approx(q_buy.next_state.inventory * 0.5, rel=1e-12)

    # 同じ経過時間で再計算しても完全に決定論的
    decayed2 = eb.decay_inventory(q_buy.next_state, 1000.0 + half_life_sec)
    assert decayed == decayed2


def test_depth_responds_to_volatility_and_liquidity_stress():
    """高ボラ銘柄・流動性逼迫（r_eff > r_t）・小さい E_global ほど板が浅くなる（在庫インパクトが大きくなる）。"""
    spec_teio = _earnings_spec("teio")
    spec_numa = _earnings_spec("numa")
    liq_normal = _liq(e_global=20_000.0, r_t=0.003, r_eff=0.003)
    liq_stress = _liq(e_global=20_000.0, r_t=0.003, r_eff=0.030)
    liq_large = _liq(e_global=100_000.0, r_t=0.003, r_eff=0.003)

    # 流動性逼迫で在庫インパクト係数が上昇
    assert eb.inventory_slope(spec_teio, liq_stress) > eb.inventory_slope(spec_teio, liq_normal)
    # 経済規模 E_global が大きいほど板は深い（係数が小さい）
    assert eb.inventory_slope(spec_teio, liq_large) < eb.inventory_slope(spec_teio, liq_normal)
    assert eb.info_slope(spec_teio, liq_large) < eb.info_slope(spec_teio, liq_normal)
    # 高ボラ銘柄ほど在庫インパクトが大きい
    idx_t = [s.key for s in market.SYMBOLS].index("teio")
    idx_n = [s.key for s in market.SYMBOLS].index("numa")
    if market.COVARIANCE[idx_n][idx_n] > market.COVARIANCE[idx_t][idx_t]:
        assert eb.inventory_slope(spec_numa, liq_normal) > eb.inventory_slope(spec_teio, liq_normal)


def test_large_informed_order_bounded_and_profit_saturates():
    """大口情報取引の価格インパクトは条件付き公正価値近傍に収まり、条件付き期待利益が線形青天井にならない。"""
    spec = _earnings_spec()
    liq = _liq(e_global=20_000.0)
    spot = 1000.0
    s0 = eb.BookState(log_odds=0.0, inventory=0.0, updated_at=1000.0)
    fair_up = spot * (1.0 + spec.edge)

    # 注文サイズを 100 倍にしても平均約定価格は F_H+ + 在庫上限以内に収まる
    q_huge = eb.execution_quote(spot, 10_000_000.0, s0, spec, liq, 1000.0)
    max_allowed = spot * (1.0 + spec.edge + eb.inventory_cap(spec))
    assert fair_up < q_huge.exec_price <= max_allowed * 1.0001

    # 情報トレーダー（H=+1 を知っている）の条件付き期待利益 E[Q*(F_H+ - P_exec)/S_0] が
    # 小口では正でも、超大口では線形に増え続けず頭打ち・減少する
    def expected_profit(notional: float) -> float:
        qr = eb.execution_quote(spot, notional, s0, spec, liq, 1000.0)
        return notional * (fair_up - qr.exec_price) / spot

    p_small = expected_profit(2_000.0)
    p_mid = expected_profit(15_000.0)
    p_huge = expected_profit(500_000.0)
    assert p_small > 0.0
    assert p_mid > p_small
    # 超大口で線形青天井（p_small * 250）には絶対にならず、むしろ減少/負になる
    assert p_huge < p_mid


def test_fixed_seed_monte_carlo_informed_pnl_earnings_and_rumor():
    """既存イベント乱数を固定シードにした期待損益テスト（新しい乱数は追加しない）。"""
    rng = random.Random(20261221)
    liq = _liq(e_global=20_000.0)
    spot = 1000.0
    spread = rumor.trade_spread_rate(rumor.pin_of(rumor.EARNINGS_X))

    # 決算 400 試行: ヒントに従って大口（50,000 ペリカ）を張ったときの平均損益を比較
    n_trials = 400
    notional = 50_000.0
    pnl_no_book = 0.0
    pnl_with_book = 0.0
    for i in range(n_trials):
        ev = earnings.plan(1_700_000_000.0 + i * 7 * 86400, 9.0, rng)
        hint = int(ev["leak_hint"])
        realized = spot * earnings.factor(int(ev["direction"]), float(ev["size"]))
        # 板なし（スポット + スプレッドのみ）
        entry_no = spot * (1.0 + spread) if hint > 0 else spot * (1.0 - spread)
        pnl_no_book += hint * notional * (realized - entry_no) / spot
        # 連続擬似板あり
        spec = eb.earnings_spec(ev["symbol"], ev["release_at"], ev["announce_at"])
        qr = eb.execution_quote(
            spot, hint * notional, eb.BookState(0.0, 0.0, ev["announce_at"]), spec, liq, ev["announce_at"]
        )
        entry_with = qr.exec_price * (1.0 + spread) if hint > 0 else qr.exec_price * (1.0 - spread)
        pnl_with_book += hint * notional * (realized - entry_with) / spot

    avg_no_book = pnl_no_book / n_trials
    avg_with_book = pnl_with_book / n_trials
    # 板なしでは大きな正の期待利益が出るが、連続擬似板では大幅に圧縮されゼロ以下〜極小になる
    assert avg_no_book > 1000.0
    assert avg_with_book < avg_no_book * 0.2
    assert avg_with_book <= 200.0

    # 噂 400 試行でも同様に期待利益が抑制される
    rumor_pnl_no = 0.0
    rumor_pnl_with = 0.0
    r_spread = rumor.trade_spread_rate(rumor.pin_of(rumor.LEAK_X))
    for i in range(n_trials):
        rv = rumor.plan_rumor(1_700_000_000.0 + i * 86400, rng, ["cs"])
        hint = int(rv["hint"])
        realized = spot * (rumor.jump_factor(int(rv["direction"]), float(rv["size"])) if rv["real"] else 1.0)
        entry_no = spot * (1.0 + r_spread) if hint > 0 else spot * (1.0 - r_spread)
        rumor_pnl_no += hint * notional * (realized - entry_no) / spot
        spec = eb.rumor_spec("cs", rv["leak_ts"], rv["leak_ts"])
        qr = eb.execution_quote(spot, hint * notional, eb.BookState(0.0, 0.0, rv["leak_ts"]), spec, liq, rv["leak_ts"])
        entry_with = qr.exec_price * (1.0 + r_spread) if hint > 0 else qr.exec_price * (1.0 - r_spread)
        rumor_pnl_with += hint * notional * (realized - entry_with) / spot

    assert rumor_pnl_with / n_trials < rumor_pnl_no / n_trials


def test_option_conditional_pricing_prevents_bypass():
    """買いフロー集中時にコールの条件付き公正価値が上がりプットが下がること、OTM でも等価フローが非ゼロであること。"""
    spec = _earnings_spec("teio")
    spot = 1000.0
    strike_call = 1030.0
    strike_put = 970.0
    seconds = opt.OPTION_HOURS * 3600
    events = [{"symbol": "teio", "jump_at": 1000.0 + 3600.0, "jump_var": spec.jump_var}]

    call_neutral = opt.ask_per_unit_event(
        opt.CALL,
        "teio",
        spot,
        strike_call,
        seconds,
        1000.0,
        events,
        p_hint_up=0.5,
        truth=spec.truth,
        real_prob=spec.real_prob,
        mean_tanh=spec.mean_tanh,
        jump_var=spec.jump_var,
    )
    call_bull = opt.ask_per_unit_event(
        opt.CALL,
        "teio",
        spot,
        strike_call,
        seconds,
        1000.0,
        events,
        p_hint_up=0.95,
        truth=spec.truth,
        real_prob=spec.real_prob,
        mean_tanh=spec.mean_tanh,
        jump_var=spec.jump_var,
    )
    put_neutral = opt.ask_per_unit_event(
        opt.PUT,
        "teio",
        spot,
        strike_put,
        seconds,
        1000.0,
        events,
        p_hint_up=0.5,
        truth=spec.truth,
        real_prob=spec.real_prob,
        mean_tanh=spec.mean_tanh,
        jump_var=spec.jump_var,
    )
    put_bull = opt.ask_per_unit_event(
        opt.PUT,
        "teio",
        spot,
        strike_put,
        seconds,
        1000.0,
        events,
        p_hint_up=0.95,
        truth=spec.truth,
        real_prob=spec.real_prob,
        mean_tanh=spec.mean_tanh,
        jump_var=spec.jump_var,
    )
    assert call_bull > call_neutral * 1.15
    assert put_bull < put_neutral

    # ディープ OTM コールでも option_min_delta により等価フローがゼロにならない
    q_otm = eb.equivalent_option_notional(opt.CALL, "buy", spot, spot, 1800.0, 10_000, 0.01)
    assert q_otm >= eb.OPTION_MIN_DELTA * (10_000 * spot / market.UNIT) - 1e-9


@pytest.mark.parametrize("c_n", [0.10, 0.25, 0.50])
@pytest.mark.parametrize("rho_e", [0.25, 0.50, 1.00])
def test_parameter_sensitivity_preserves_core_invariants(c_n: float, rho_e: float):
    """保守的なパラメータ範囲全体で、対称性・単調性・有界性・大口期待利益の頭打ちが保たれる。"""
    params = eb.BookParams(normal_flow_ratio=c_n, risk_capacity_ratio=rho_e)
    spec = _earnings_spec()
    liq = _liq(e_global=20_000.0)
    spot = 1000.0
    s0 = eb.BookState(0.0, 0.0, 1000.0)

    q1 = eb.execution_quote(spot, 5_000.0, s0, spec, liq, 1000.0, params)
    q2 = eb.execution_quote(spot, 50_000.0, s0, spec, liq, 1000.0, params)
    q_sell = eb.execution_quote(spot, -5_000.0, s0, spec, liq, 1000.0, params)
    q_huge = eb.execution_quote(spot, 2_000_000.0, s0, spec, liq, 1000.0, params)

    assert q1.avg_multiplier + q_sell.avg_multiplier == pytest.approx(2.0, rel=1e-12)
    assert spot < q1.exec_price < q2.exec_price < q_huge.exec_price
    assert q_huge.exec_price <= spot * (1.0 + spec.edge + eb.inventory_cap(spec, params)) * 1.0001
    # 大口で期待利益が線形青天井にならない
    fair_up = spot * (1.0 + spec.edge)
    assert (fair_up - q_huge.exec_price) <= 0.0
