"""台帳 kind の網羅性・旧行フォールバック・C/F 恒等式・P/L 振替除外のテスト（#185）。"""

import ast
import random
from pathlib import Path

import pytest

from domain import financials as fin
from domain import loans as loans_mod
from domain.types import INITIAL_BALANCE
from infra.db.repositories import open_repositories
from services.financials import FinancialsService
from tests.support import set_test_games_played

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def eco(tmp_path):
    return open_repositories(str(tmp_path / "t.db"))


def _service(eco) -> FinancialsService:
    return FinancialsService(wallet=eco.wallet, clock=eco.db.clock)


# ------------------------------------------------------------------ #
# kind 付与の網羅性（静的検査）                                        #
# ------------------------------------------------------------------ #


def test_all_ledger_write_call_sites_have_known_kind():
    """infra/ の全 apply()/ledger() 呼び出しが、語彙にある空でない kind を持つ。

    kind がリテラルでない（引数の受け渡し・三項演算）場合は呼び出し側でリテラルを渡す前提で、
    リテラルのときだけ語彙を検査する。台帳プリミティブ自身（account.py）は種別の受け渡しのみなので除く。
    """
    violations: list[str] = []
    for path in sorted((ROOT / "infra").rglob("*.py")):
        if "schema" in path.relative_to(ROOT / "infra").parts or path.name == "account.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else (func.id if isinstance(func, ast.Name) else "")
            if name not in ("apply", "ledger"):
                continue
            kind = None
            for kw in node.keywords:
                if kw.arg == "kind":
                    kind = kw.value.value if isinstance(kw.value, ast.Constant) else "<expr>"
            if kind is None or kind == "":
                violations.append(f"{path.relative_to(ROOT)}:{node.lineno} kind が空または未指定")
            elif kind != "<expr>" and kind not in fin.ALL_KINDS:
                violations.append(f"{path.relative_to(ROOT)}:{node.lineno} 未知の kind: {kind}")
    assert not violations, "\n".join(violations)


# ------------------------------------------------------------------ #
# 実abase フローで kind='' が残らないこと（動作検査）                    #
# ------------------------------------------------------------------ #


def test_typical_flows_never_write_empty_kind(eco):
    now = eco.db.clock.now_ts()
    eco.wallet.balance(1)
    eco.wallet.balance(2)
    eid = eco.escrow.place_bet(1, 100, "テスト")
    assert eid is not None
    eco.escrow.settle(eid, 300, "テスト")
    today = eco.db.clock.now().date()
    eco.wallet.claim_daily(1, today, today.toordinal())
    eco.wallet.transfer(1, 2, 50, 0.01, 10**12, now - 1, 0)
    set_test_games_played(eco, 1, loans_mod.LENDER_MIN_GAMES)
    ok, loan_id = eco.loans.loan_request(2, 100, 0, 7, 777, now)
    assert ok, loan_id
    assert eco.loans.loan_lend(loan_id, 1, now) == (True, "")
    assert eco.loans.loan_repay(loan_id, 2, 100, now)[0]
    eco.bank.bank_deposit(1, 200, now)
    eco.bank.bank_withdraw(1, 100, now)
    eco.raffle.raffle_open(1, 10, now + 3600, 888)
    eco.raffle.raffle_join(1, now)
    eco.raffle.raffle_join(2, now)
    eco.raffle.raffle_close(rng=random.Random(1))
    empty = eco.db.conn.execute("SELECT COUNT(*) FROM ledger WHERE kind=''").fetchone()[0]
    assert empty == 0
    kinds = {r[0] for r in eco.db.conn.execute("SELECT DISTINCT kind FROM ledger").fetchall()}
    assert kinds <= fin.ALL_KINDS
    assert {
        "initial_grant",
        "game_bet",
        "game_payout",
        "daily",
        "transfer_out",
        "transfer_in",
        "transfer_fee",
        "loan_lend",
        "loan_borrow",
        "loan_repay",
        "loan_collect",
        "trust_deposit",
        "trust_withdraw",
        "raffle_fee",
        "raffle_prize",
    } <= kinds


# ------------------------------------------------------------------ #
# C/F 恒等式                                                          #
# ------------------------------------------------------------------ #


def test_cash_flow_identity_end_to_end(eco):
    """営業+投資+財務 == 期末残高 - 期首残高（実フローで成り立つ）。"""
    now = eco.db.clock.now_ts()
    svc = _service(eco)
    eco.wallet.balance(1)
    eco.wallet.balance(2)
    eid = eco.escrow.place_bet(1, 100, "テスト")
    eco.escrow.settle(eid, 300, "テスト")
    eco.wallet.transfer(1, 2, 50, 0.01, 10**12, now - 1, 0)
    eco.bank.bank_deposit(1, 200, now)
    eco.bank.bank_withdraw(1, 100, now)

    report = svc.cash_flow_period(1, 1, fin.PERIOD_ALL)
    assert report.cash_start is None  # 期間より前に台帳がない（口座開始時点）
    assert report.cash_end == eco.wallet.balance(1)
    assert report.statement.net == (report.cash_end or 0) - 0
    assert report.statement.net == (
        report.statement.operating.total + report.statement.investing.total + report.statement.financing.total
    )
    # 具体的な区分: 営業にゲーム純益+200、投資に預金-200+引出100、財務に初期支給+送金手数料-1
    assert report.statement.operating.by_kind["game_bet"] == -100
    assert report.statement.operating.by_kind["game_payout"] == 300
    assert report.statement.investing.by_kind["trust_deposit"] == -200
    assert report.statement.investing.by_kind["trust_withdraw"] == 100
    assert report.statement.financing.by_kind["initial_grant"] == INITIAL_BALANCE
    assert report.statement.financing.by_kind["transfer_out"] == -50
    assert report.statement.operating.by_kind["transfer_fee"] == -1

    # 任意期間 [since, until) でも恒等式が成り立つ
    rows = eco.wallet.ledger_rows_between(1, 0.0, now + 1.0)
    mid_ts = rows[len(rows) // 2]["ts"]
    part = svc.cash_flow(1, 1, mid_ts, now + 1.0)
    assert part.cash_start is not None and part.cash_end is not None
    assert part.statement.net == part.cash_end - part.cash_start


# ------------------------------------------------------------------ #
# P/L（振替除外）                                                     #
# ------------------------------------------------------------------ #


def test_profit_loss_excludes_transfers_end_to_end(eco):
    """信託の預入/引出は P/L に影響せず、ゲーム純勝敗だけが P/L に計上される。"""
    now = eco.db.clock.now_ts()
    svc = _service(eco)
    eco.wallet.balance(1)
    before = svc.profit_loss_period(1, 1, fin.PERIOD_ALL).statement
    assert before.net == 0  # 初期支給は資本（振替扱い）で P/L には乗らない

    eco.bank.bank_deposit(1, 200, now)
    eco.bank.bank_withdraw(1, 100, now)
    after_deposit = svc.profit_loss_period(1, 1, fin.PERIOD_ALL).statement
    assert after_deposit.net == before.net

    eid = eco.escrow.place_bet(1, 100, "テスト")
    eco.escrow.settle(eid, 300, "テスト")
    after_game = svc.profit_loss_period(1, 1, fin.PERIOD_ALL).statement
    assert after_game.net == 200  # 払戻 300 - 賭け 100
    assert after_game.revenue.by_kind["game_payout"] == 300
    assert after_game.expense.by_kind["game_bet"] == 100

    eco.wallet.transfer(1, 2, 50, 0.01, 10**12, now - 1, 0)
    after_transfer = svc.profit_loss_period(1, 1, fin.PERIOD_ALL).statement
    assert after_transfer.net == 199  # 送金本体は振替で不変、手数料 1 だけが費用に乗る
    assert after_transfer.expense.by_kind["transfer_fee"] == 1


# ------------------------------------------------------------------ #
# 旧行（kind=''）のフォールバック                                     #
# ------------------------------------------------------------------ #


def _legacy_row(eco, user_id: int, delta: int, reason: str, ts: float) -> None:
    """旧バージョン相当の台帳行（kind=''）を直接挿入する。残高も合わせて動かす。"""
    with eco.db.tx():
        bal = eco.account.raw_balance(0, user_id)
        after = max(0, bal + delta)
        eco.db.conn.execute("UPDATE accounts SET balance=? WHERE guild_id=0 AND user_id=?", (after, user_id))
        cur = eco.db.conn.execute(
            "INSERT INTO ledger (guild_id, user_id, delta, balance_after, reason, ts, kind) "
            "VALUES (0, ?, ?, ?, ?, ?, '')",
            (user_id, after - bal, after, reason, ts),
        )
        assert cur.lastrowid is not None


def test_legacy_empty_kind_rows_are_classified_by_reason(eco):
    """kind='' の旧行も reason フォールバックで C/F・P/L が破綻なく集計できる。"""
    now = eco.db.clock.now_ts()
    eco.wallet.balance(1)  # initial_grant は kind 付きで入る
    base = eco.wallet.balance(1)
    _legacy_row(eco, 1, -100, "賭け:ルーレット", now + 1)
    _legacy_row(eco, 1, 250, "払い戻し:ルーレット", now + 2)
    _legacy_row(eco, 1, -500, "帝愛への預金", now + 3)
    _legacy_row(eco, 1, -10, "送金手数料", now + 4)
    assert eco.wallet.balance(1) == base - 360

    svc = _service(eco)
    cf = svc.cash_flow(1, 1, 0.0, now + 100.0)
    # 恒等式: 3区分の和 == 期末残高 - 期首残高（旧行を含む全行で成り立つ。期首に台帳がなければ 0）
    assert cf.cash_start is None
    assert cf.cash_end == eco.wallet.balance(1)
    assert cf.statement.net == (cf.cash_end or 0) - 0
    assert cf.statement.investing.by_kind["trust_deposit"] == -500
    assert cf.statement.operating.by_kind["game_bet"] == -100
    assert cf.statement.operating.by_kind["game_payout"] == 250
    assert cf.statement.operating.by_kind["transfer_fee"] == -10

    pl = svc.profit_loss(1, 1, 0.0, now + 100.0)
    # 預金（振替）は除外され、ゲーム純益 150 と手数料 10 だけが P/L に乗る
    assert pl.statement.net == 250 - 100 - 10
    assert pl.statement.revenue.by_kind["game_payout"] == 250
    assert pl.statement.expense.by_kind["game_bet"] == 100
    assert pl.statement.expense.by_kind["transfer_fee"] == 10
    assert "trust_deposit" not in pl.statement.revenue.by_kind
    assert "trust_deposit" not in pl.statement.expense.by_kind


def test_gains_tax_is_recorded_as_actual_expense_and_operating_cf(eco):
    """#281 / #280: 現物売却・信用決済の週次キャピタルゲイン税が P/L 費用・営業 CF に実額で計上され、C/F 恒等式が成り立つ。"""
    from domain import market, weekly

    now = eco.db.clock.now_ts()
    eco.wallet.credit(1, 1_000_000, "テスト")
    assert eco.crypto.crypto_buy(1, 200_000, 1000.0, "cs").ok
    sell = eco.crypto.crypto_sell(1, None, 1300.0, "cs")
    assert sell.ok and sell.profit > 0 and sell.tax == 0

    assert eco.margin.long_open(1, 400_000, 1000.0, 5, "cs").ok
    close = eco.margin.long_close(1, None, 1300.0, "cs")
    assert close.ok and close.profit > 0 and close.tax == 0

    week = weekly.week_id(eco.db.clock.today())
    settled = eco.bank.settle_weekly_gains_tax(week, now + 10.0)
    total_tax = market.capital_gains_tax(sell.profit + close.profit)
    assert settled == {"total_tax": total_tax, "taxpayers": 1}
    assert total_tax > 0

    svc = _service(eco)
    pl = svc.profit_loss(0, 1, 0.0, now + 100.0)
    cf = svc.cash_flow(0, 1, 0.0, now + 100.0)
    assert pl.statement.expense.by_kind["gains_tax"] == total_tax
    assert cf.statement.operating.by_kind["gains_tax"] == -total_tax
    assert cf.statement.investing.by_kind["crypto_sell"] == sell.money
    assert cf.statement.net == (cf.cash_end or 0)


def test_pinhane_on_daily_and_labor_is_recorded_as_actual_expense_and_operating_cf(eco):
    """#281: デイリー・地下作業のピンハネが総額入金＋費用支出行（pinhane）として P/L・営業 CF に実額計上される。"""
    now = eco.db.clock.now_ts()
    eco.wallet.balance(1)
    with eco.db.tx():
        eco.debt.owe_for(0, 1, 5_000, "テスト")
    today = eco.db.clock.now().date()
    daily = eco.wallet.claim_daily(1, today, today.toordinal())
    assert daily.ok and daily.skimmed > 0

    # 地下作業の稼ぎ（#396: 都度ピンハネ廃止により skimmed == 0、全額 labor_earn）
    eco.db.conn.execute(
        "INSERT INTO labor_pot (guild_id, user_id, pot) VALUES (0, 1, 1000) "
        "ON CONFLICT(guild_id, user_id) DO UPDATE SET pot=1000"
    )
    eco.db.conn.commit()
    flushed = eco.labor.labor_collect(1, now + 1, str(today), detail=True)
    assert isinstance(flushed, dict) and flushed["skimmed"] == 0

    total_skim = daily.skimmed
    svc = _service(eco)
    pl = svc.profit_loss(0, 1, 0.0, now + 100.0)
    cf = svc.cash_flow(0, 1, 0.0, now + 100.0)
    assert pl.statement.expense.by_kind["pinhane"] == total_skim
    assert cf.statement.operating.by_kind["pinhane"] == -total_skim
    assert pl.statement.revenue.by_kind["daily"] == daily.amount
    assert pl.statement.revenue.by_kind["labor_earn"] == 1000
    assert cf.statement.net == (cf.cash_end or 0)
