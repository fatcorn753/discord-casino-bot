"""投資信託（ファンド運用会社）・汎用事業変更・PNGチャートのテスト。"""

import datetime
import io

import pytest
from PIL import Image

from cogs.market.fund_chart import render_fund_chart
from domain import company as company_mod
from domain import fund as fund_mod
from domain.errors import Failure
from domain.ports.clock import IClock
from infra.db.repositories import open_repositories
from services.fund import FundService

pytestmark = pytest.mark.real_scope

G, OWNER, INV1 = 111, 1001, 1002
NOW = 1_800_000_000.0


class _Clock(IClock):
    def __init__(self, ts: float = NOW) -> None:
        self.ts = ts

    def now(self) -> datetime.datetime:
        return datetime.datetime.fromtimestamp(self.ts)

    def today(self) -> datetime.date:
        return self.now().date()

    def offset_hours(self) -> float:
        return 9.0


@pytest.fixture
def env():
    clock = _Clock()
    repos = open_repositories(":memory:", clock=clock, strict=True)
    svc = FundService(funds=repos.fund, clock=clock)
    yield repos.for_guild(G), svc, clock
    repos.close()


def test_domain_weights_fees_and_rebalance():
    ok, res = fund_mod.parse_weight_percents({"cs": 30, "teio": 30, "numa": 20, "gold": 10, "cash": 10})
    assert ok and isinstance(res, dict) and pytest.approx(sum(res.values())) == 1.0
    ok_bad, err_bad = fund_mod.parse_weight_percents({"cs": 50, "teio": 60, "numa": 0, "gold": 0, "cash": 0})
    assert not ok_bad and isinstance(err_bad, Failure) and err_bad.code == "fund_weights_not_100"

    ok_f, fees = fund_mod.check_fees(0.15, 10.0)
    assert ok_f and fees == (0.0015, 0.10)
    assert not fund_mod.check_fees(0.50, 10.0)[0]
    assert not fund_mod.check_fees(0.10, 20.0)[0]

    prices = {"cs": 1000.0, "teio": 1200.0, "numa": 400.0, "gold": 3000.0}
    new_cash, new_h, cost = fund_mod.rebalance_plan(100_000.0, {}, prices, res)
    assert cost > 0
    assert pytest.approx(fund_mod.aum_of(new_cash, new_h, prices), rel=1e-4) == 100_000.0 - cost

    minted, new_hwm, fee_val = fund_mod.fee_mint_units(120_000.0, 100.0, 1000.0, 0.001, 0.10, 1.0)
    assert minted > 0 and fee_val > 0 and new_hwm > 1000.0


def test_fund_lifecycle_trade_rebalance_and_chart(env):
    repos, svc, clock = env
    repos.wallet.credit(OWNER, 100_000, "テスト")
    repos.wallet.credit(INV1, 100_000, "テスト")

    # 1. ファンド運用会社を設立
    ok, view = repos.company.company_found(OWNER, "帝愛アセット", fund_mod.FUND_KIND, clock.ts)
    assert ok and not isinstance(view, Failure)
    assert view["kind"] == fund_mod.FUND_KIND

    funds = svc.list_funds(G)
    assert len(funds) == 1 and funds[0]["name"] == "帝愛アセット"

    # 2. 投資家が購入（現金がそのままファンド内に入る）
    ok_b, bought = svc.buy(G, OWNER, INV1, 10_000)
    assert ok_b and not isinstance(bought, Failure)
    assert bought["units"] > 0

    # 3. 社長がファンド現金から個別銘柄を金額指定で売買＋コメント更新＋報酬変更
    ok_tb, tb = svc.trade_asset(G, OWNER, "teio", "buy", 15_000)
    assert ok_tb and not isinstance(tb, Failure) and tb["weights"]["teio"] > 0.4
    ok_ts, ts = svc.trade_asset(G, OWNER, "teio", "sell", 5_000)
    assert ok_ts and not isinstance(ts, Failure) and ts["weights"]["cash"] > 0.5
    ok_short, err_short = svc.trade_asset(G, OWNER, "gold", "buy", 9_999_999)
    assert not ok_short and isinstance(err_short, Failure) and err_short.code == "fund_cash_short"
    ok_cm, cm = svc.set_comment(G, OWNER, "TEIO強気！")
    assert ok_cm and not isinstance(cm, Failure) and cm["comment"] == "TEIO強気！"

    ok_f, updated = svc.update_fees(G, OWNER, 0.20, 12.0)
    assert ok_f and not isinstance(updated, Failure)
    assert pytest.approx(updated["mgmt_fee"]) == 0.002 and pytest.approx(updated["perf_fee"]) == 0.12

    # 4. 時刻を進めて tick → スナップショット＆日次報酬精算
    clock.ts += 7200
    assert svc.tick_guild(G) == 1

    # 5. 詳細取得＆高解像度 PNG チャート生成
    detail = svc.detail(G, OWNER, INV1, "24h")
    assert detail is not None
    assert detail["viewer_units"] > 0 and detail["viewer_avg_cost"] > 0
    png_bytes = render_fund_chart(detail, owner_name="帝愛社長", period_key="24h")
    img = Image.open(io.BytesIO(png_bytes))
    assert img.size == (960, 540)

    # 6. 社長ロック確認（全解約しても最低ロック分は残る）
    ok_os, _ = svc.sell(G, OWNER, OWNER, 1.0)
    assert ok_os
    ok_os2, err_lock = svc.sell(G, OWNER, OWNER, 1.0)
    assert not ok_os2 and isinstance(err_lock, Failure) and err_lock.code == "fund_owner_locked"

    # 7. 外部投資家がいる間は事業変更不可 → 全解約後は製造業へ転換可能
    ok_ch1, err_ch1 = repos.company.company_change_kind(OWNER, "farm", clock.ts)
    assert not ok_ch1 and isinstance(err_ch1, Failure) and err_ch1.code == "fund_change_has_investors"

    ok_s, sold = svc.sell(G, OWNER, INV1, 1.0)
    assert ok_s and not isinstance(sold, Failure) and sold["amount"] > 0


def test_generic_change_kind_50pct_liquidation_refund_and_to_fund(env):
    repos, svc, clock = env
    repos.wallet.credit(OWNER, 500_000, "テスト")
    ok, _ = repos.company.company_found(OWNER, "テスト工業", "farm", clock.ts)
    assert ok
    # 初期会社資金 80,000 + 建設費 100,000 の 50% (50,000) = 130,000 → mine 建設費 100,000 を払って 30,000 残る
    ok2, _ = repos.company.company_change_kind(OWNER, "mine", clock.ts)
    assert ok2
    c = repos.company.company_get(OWNER, clock.ts)
    assert c is not None and c["kind"] == "mine"
    expected_funds = company_mod.INITIAL_CAPITAL + int(company_mod.BUILD_COSTS[0] * 0.50) - company_mod.BUILD_COSTS[0]
    assert c["funds"] == expected_funds

    # mine → fund へ事業変更（MIN_SEED を満たすよう会社資金を増資してから転業）
    assert repos.company.company_invest(OWNER, fund_mod.MIN_SEED, clock.ts)[0]
    ok3, _ = repos.company.company_change_kind(OWNER, fund_mod.FUND_KIND, clock.ts)
    assert ok3
    funds = svc.list_funds(G)
    assert len(funds) == 1 and funds[0]["aum"] >= fund_mod.MIN_SEED


def test_fund_daily_sip_nisa_auto_buy_and_cancel(env):
    """毎日自動積立（NISA枠・スプレッド無料）の設定・自動実行・同日二重防止・残高不足スキップ・解除。"""
    repos, svc, clock = env
    repos.wallet.credit(OWNER, 100_000, "テスト")
    repos.wallet.credit(INV1, 5_000, "テスト")
    assert repos.company.company_found(OWNER, "NISA投信", fund_mod.FUND_KIND, clock.ts)[0]

    # 範囲外エラー
    ok_bad, err_bad = svc.set_sip(G, OWNER, INV1, 500)
    assert not ok_bad and isinstance(err_bad, Failure) and err_bad.code == "fund_sip_range"

    # 毎日 2,000P の積立設定
    ok_set, amt = svc.set_sip(G, OWNER, INV1, 2_000)
    assert ok_set and amt == 2_000
    d0 = svc.detail(G, OWNER, INV1, "24h")
    assert d0 is not None and d0["viewer_sip_amount"] == 2_000

    # 1回目の tick → スプレッド無料で 2,000P 自動購入
    bal_before = repos.wallet.balance(INV1)
    svc.tick_guild(G)
    assert repos.wallet.balance(INV1) == bal_before - 2_000
    d1 = svc.detail(G, OWNER, INV1, "24h")
    assert d1 is not None and d1["viewer_units"] > 0 and d1["viewer_value"] == pytest.approx(2_000, abs=5)

    # 同日の再 tick では二重購入しない
    clock.ts += 600
    svc.tick_guild(G)
    assert repos.wallet.balance(INV1) == bal_before - 2_000

    # 翌日の tick → もう1回 2,000P 自動購入
    clock.ts += 86400
    svc.tick_guild(G)
    assert repos.wallet.balance(INV1) == bal_before - 4_000

    # 翌々日は残高不足（残り 500P < 2,000P にする）なら安全にスキップ
    with repos.db.tx():
        repos.account.apply(G, INV1, -(repos.wallet.balance(INV1) - 500), "残高調整", kind="admin_adjust")
    clock.ts += 86400
    svc.tick_guild(G)
    assert repos.wallet.balance(INV1) == 500

    # 0 指定で解除
    ok_off, amt_off = svc.set_sip(G, OWNER, INV1, 0)
    assert ok_off and amt_off == 0
    d_off = svc.detail(G, OWNER, INV1, "24h")
    assert d_off is not None and d_off["viewer_sip_amount"] == 0


def test_market_png_charts_render_cleanly():
    from cogs.market.market_chart import render_market_chart, render_market_summary_chart

    hist = [(NOW - 3600 + i * 600, 1000.0 + i * 15.0, 0) for i in range(7)]
    single_png = render_market_chart("cs", "24h", hist)
    assert single_png is not None
    assert Image.open(io.BytesIO(single_png)).size == (960, 480)

    hist_24h: dict[str, list[tuple[float, float, int]]] = dict.fromkeys(("cs", "teio", "numa", "gold"), hist)
    latest = {"cs": 1090.0, "teio": 1200.0, "numa": 420.0, "gold": 3100.0}
    sum_png = render_market_summary_chart(hist_24h, latest)
    assert sum_png is not None
    assert Image.open(io.BytesIO(sum_png)).size == (960, 440)


def _force_fund_state(repos, cash: float, total_units: float, positions: list[tuple[int, float, float]]) -> None:
    """テスト用にファンドの現金・総口数・ポジションを直接書き換える（NAV<1.0 の状態を再現する）。"""
    with repos.db.tx() as conn:
        conn.execute(
            "UPDATE funds SET cash=?, total_units=?, owner_locked_units=0 WHERE guild_id=? AND owner_id=?",
            (cash, total_units, G, OWNER),
        )
        conn.execute("DELETE FROM fund_positions WHERE guild_id=? AND owner_id=?", (G, OWNER))
        conn.execute("DELETE FROM fund_holdings WHERE guild_id=? AND owner_id=?", (G, OWNER))
        for investor_id, units, cost_basis in positions:
            conn.execute(
                "INSERT INTO fund_positions (guild_id, owner_id, investor_id, units, cost_basis) "
                "VALUES (?, ?, ?, ?, ?)",
                (G, OWNER, investor_id, units, cost_basis),
            )


def test_fund_nav_below_one_full_redemption_never_exceeds_aum(env):
    """issue #461 回帰: NAV<1.0 でも解約払戻しが実資産（aum）を超え、ペリカが無から生成されない。"""
    repos, svc, clock = env
    repos.wallet.credit(OWNER, 100_000, "テスト")
    repos.wallet.credit(INV1, 100_000, "テスト")
    assert repos.company.company_found(OWNER, "割れファンド", fund_mod.FUND_KIND, clock.ts)[0]

    # aum=500 / total_units=1000 → 真の NAV=0.5 の状態を直接再現する
    _force_fund_state(repos, cash=500.0, total_units=1000.0, positions=[(INV1, 1000.0, 1000.0)])

    detail = svc.detail(G, OWNER, INV1, "24h")
    assert detail is not None and detail["summary"]["nav"] == pytest.approx(0.5)
    assert detail["viewer_value"] == 500

    # 全口解約: 払戻しは aum=500 をちょうど上限とし、それを超えない
    bal_before = repos.wallet.balance(INV1)
    ok_s, sold = svc.sell(G, OWNER, INV1, 1.0)
    assert ok_s and not isinstance(sold, Failure)
    assert sold["amount"] == 500
    assert repos.wallet.balance(INV1) == bal_before + 500

    # ファンド側も現金・口数とも 0 になり、負の資産や口数の残留がない
    with repos.db.tx() as conn:
        row = conn.execute("SELECT cash, total_units FROM funds WHERE guild_id=? AND owner_id=?", (G, OWNER)).fetchone()
    assert row is not None
    assert row["cash"] == pytest.approx(0.0) and row["total_units"] == pytest.approx(0.0)


def test_fund_buy_at_nav_below_one_charges_true_nav(env):
    """NAV<1.0 の購入は真の NAV で口数が付与され、購入の前後で NAV が変わらない。"""
    repos, svc, clock = env
    repos.wallet.credit(OWNER, 100_000, "テスト")
    repos.wallet.credit(INV1, 100_000, "テスト")
    assert repos.company.company_found(OWNER, "割れファンド", fund_mod.FUND_KIND, clock.ts)[0]
    _force_fund_state(repos, cash=500.0, total_units=1000.0, positions=[(INV1, 1000.0, 1000.0)])

    bal_before = repos.wallet.balance(INV1)
    ok_b, bought = svc.buy(G, OWNER, INV1, 1_000)
    assert ok_b and not isinstance(bought, Failure)
    assert bought["nav"] == pytest.approx(0.5)
    assert bought["units"] == pytest.approx(2000.0)
    assert repos.wallet.balance(INV1) == bal_before - 1_000

    # 購入後も NAV は 0.5 のまま（(500+1000) / (1000+2000) = 0.5）
    detail = svc.detail(G, OWNER, INV1, "24h")
    assert detail is not None and detail["summary"]["nav"] == pytest.approx(0.5)


def test_fund_nav_zero_buy_sell_sip_collect_are_safe(env):
    """aum=0（NAV=0）でも購入・積立・解約・B/S 集計がクラッシュせず、資産を水増ししない。"""
    repos, svc, clock = env
    repos.wallet.credit(OWNER, 100_000, "テスト")
    repos.wallet.credit(INV1, 100_000, "テスト")
    assert repos.company.company_found(OWNER, "空ファンド", fund_mod.FUND_KIND, clock.ts)[0]
    _force_fund_state(repos, cash=0.0, total_units=1000.0, positions=[(INV1, 1000.0, 1000.0)])

    detail = svc.detail(G, OWNER, INV1, "24h")
    assert detail is not None and detail["summary"]["nav"] == 0.0

    # 購入は fund_nav_zero で拒否され、ZeroDivisionError にならず課金もされない
    bal_before = repos.wallet.balance(INV1)
    ok_b, err_b = svc.buy(G, OWNER, INV1, 1_000)
    assert not ok_b and isinstance(err_b, Failure) and err_b.code == "fund_nav_zero"
    assert repos.wallet.balance(INV1) == bal_before

    # B/S 集計: NAV=0 なので資産計上されない（水増しなし・クラッシュなし）
    added: list[tuple[int, str, int]] = []
    repos.fund.collect_fund_assets(G, lambda uid, kind, val: added.append((uid, kind, val)))
    assert added == []

    # 毎日積立（SIP）: NAV=0 では課金せず安全にスキップされる
    ok_set, _amt = svc.set_sip(G, OWNER, INV1, 1_000)
    assert ok_set
    clock.ts += 86400
    svc.tick_guild(G)
    assert repos.wallet.balance(INV1) == bal_before

    # 解約: 払戻し 0 でクラッシュしない
    ok_s, sold = svc.sell(G, OWNER, INV1, 1.0)
    assert ok_s and not isinstance(sold, Failure) and sold["amount"] == 0
    assert repos.wallet.balance(INV1) == bal_before
