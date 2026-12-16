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

    # mine → fund へ事業変更（会社資金 30,000 + 解体 50,000 = 80,000 がファンド原資になる）
    ok3, _ = repos.company.company_change_kind(OWNER, fund_mod.FUND_KIND, clock.ts)
    assert ok3
    funds = svc.list_funds(G)
    assert len(funds) == 1 and funds[0]["aum"] >= 79_000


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
