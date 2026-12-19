"""#466: 業務整合性・TOCTOU バグの回帰テスト。

貸付の貸し手上限・ファンド会社の社債素通り・通常転業時の社債引当流用・在庫の qty=0 行・
噂メモの旧価格購入・予約注文の二重約定/約定後キャンセル・スパチャの送金と記録の不整合・
相談の decide/hide 競合を、それぞれ再現していた手順で検証する。
"""

import asyncio
import datetime
import math
import random

import pytest

from domain import company as company_mod
from domain import fund as fund_mod
from domain import loans as loans_mod
from domain import market as market_mod
from domain import rumor as rumor_mod
from domain.errors import Failure
from domain.ports import get_catalogs
from domain.ports.clock import IClock
from domain.ports.issues import ClosedIssue, IIssueTracker, IssueRef
from infra.db.repositories import open_repositories
from services.consult import ConsultService
from services.market import MarketService
from services.stream import StreamService
from tests.support import set_test_games_played

pytestmark = pytest.mark.real_scope

G, U, V = 10, 1, 2
NOW = 1_800_000_000.0
DAY = 86400


class _Clock(IClock):
    def __init__(self, ts: float = NOW) -> None:
        self.ts = ts

    def now(self) -> datetime.datetime:
        return datetime.datetime.fromtimestamp(self.ts)

    def today(self) -> datetime.date:
        return self.now().date()

    def offset_hours(self) -> float:
        return 9.0


def _open(tmp_path, clock: _Clock | None = None):
    clock = clock or _Clock()
    return open_repositories(str(tmp_path / "t.db"), clock=clock, strict=True), clock


def _code(outcome) -> str:
    ok, reason = outcome
    assert not ok and isinstance(reason, Failure), outcome
    return reason.code


# ----------------------------- 貸付: loan_accept の貸し手上限 ----------------------------- #
def test_loan_accept_enforces_max_lender_active(tmp_path):
    repos, clock = _open(tmp_path)
    eco = repos.for_guild(G)
    lender = 100
    set_test_games_played(repos, lender, loans_mod.LENDER_MIN_GAMES, guild_id=G)
    eco.wallet.credit(lender, 10_000_000, "テスト")
    now = clock.ts

    def offer(borrower: int) -> int:
        ok, lid = eco.loans.loan_offer(lender, borrower, 100, 0, 10, 777, now)
        assert ok and not isinstance(lid, Failure), lid
        return lid

    # 上限（10件）より 1 件少ない 9 件を成立させておく
    for i in range(loans_mod.MAX_LENDER_ACTIVE - 1):
        lid = offer(200 + i)
        ok, reason = eco.loans.loan_accept(lid, 200 + i, now + 1)
        assert ok, reason
    # 上限に達する前に、残り枠より多くの提案を出しておく（提案時点では active 9 < 10 なので通る）
    pending = [(offer(300 + i), 300 + i) for i in range(3)]
    # 1 件目の承諾は上限ちょうどで通る
    ok, reason = eco.loans.loan_accept(pending[0][0], pending[0][1], now + 1)
    assert ok, reason
    # 2 件目以降は上限超過で拒否される（#466: loan_accept に count_lender_active の検査がなかった）
    for lid, borrower in pending[1:]:
        assert _code(eco.loans.loan_accept(lid, borrower, now + 1)) == "loan_max_lender_active"
    repos.close()


# ----------------------------- 会社: ファンドの社債素通りと転業時の引当流用 ----------------------------- #
def test_fund_company_cannot_offer_bonds(tmp_path):
    repos, clock = _open(tmp_path)
    eco = repos.for_guild(G)
    eco.wallet.credit(U, 5_000_000, "テスト")
    ok, view = eco.company.company_found(U, "テストファンド", fund_mod.FUND_KIND, clock.ts)
    assert ok, view
    # #466: ファンドは _settle()・倒産弁済が別経路なので、社債の募集自体を禁じる
    assert _code(eco.company.company_bond_offer(U, 10_000, 3, 0.0, 0.0, clock.ts)) == "company_bond_fund"
    repos.close()


def test_change_kind_is_blocked_while_bonds_are_outstanding(tmp_path):
    repos, clock = _open(tmp_path)
    eco = repos.for_guild(G)
    eco.wallet.credit(U, 5_000_000, "テスト")
    eco.wallet.credit(V, 5_000_000, "テスト")
    set_test_games_played(repos, V, company_mod.BOND_LENDER_MIN_GAMES, guild_id=G)
    ok, view = eco.company.company_found(U, "テスト商事", "mine", clock.ts)
    assert ok, view
    ok, offer = eco.company.company_bond_offer(U, 10_000, 3, 0.0, 0.0, clock.ts)
    assert ok, offer
    ok, bought = eco.company.company_bond_buy(V, U, 10_000, clock.ts)
    assert ok, bought
    # #466: 通常業種どうしの転業でも、未償還社債がある間は拒否する（引当資金の建設費への流用を防ぐ）
    assert _code(eco.company.company_change_kind(U, "farm", clock.ts)) == "company_change_has_bonds"
    repos.close()


# ----------------------------- 在庫: holders_of の qty=0 行 ----------------------------- #
def test_holders_of_ignores_consumed_rows(tmp_path):
    repos, _ = _open(tmp_path)
    inv = repos.inventory
    inv.add(G, U, "item_a", 2)
    inv.add(G, V, "item_a", 1)
    assert sorted(inv.holders_of(G, "item_a")) == [U, V]
    assert inv.consume(G, U, "item_a", 2)  # consume は qty=0 の行を残す
    # #466: qty=0 の行を保有者に数えない
    assert inv.holders_of(G, "item_a") == [V]
    repos.close()


# ----------------------------- 噂メモ: tx 内で再計算した価格で課金 ----------------------------- #
def _force_rumor(repos, now: float, rng: random.Random) -> dict:
    """噂を1つ発生させ、leak を1分前・発動を7時間後に正規化して返す（tests/domain/test_rumor.py と同じ手順）。"""
    for s in market_mod.SYMBOLS:
        repos.market.market_set(now, s.start, 0, s.key)
    for i in range(3000):
        r = repos.market_events.rumor_step(now + i * 60, rng)
        if r is not None:
            break
    else:
        raise AssertionError("rumor never started")
    with repos.db.tx():
        repos.db.conn.execute(
            "UPDATE market_rumors SET leak_ts=?, jump_at=? WHERE symbol=? AND leak_ts=?",
            (now - 60, now + 7 * 3600, r["symbol"], r["leak_ts"]),
        )
    return {**r, "leak_ts": now - 60, "jump_at": now + 7 * 3600}


def test_rumor_buy_charges_the_price_recomputed_in_tx(tmp_path):
    repos, clock = _open(tmp_path)
    eco = repos.for_guild(G)
    now = clock.ts
    _force_rumor(repos, now, random.Random(44))
    t = now  # leak_ts = now-60 <= t < jump_at = now+7h
    capacity = 1_000_000.0
    eco.wallet.credit(U, 10_000_000, "テスト")
    eco.wallet.credit(V, 10_000_000, "テスト")

    p1 = eco.earnings.rumor_price(t, capacity)
    assert p1 is not None
    before1 = eco.wallet.balance(U)
    ok, memo = eco.earnings.rumor_buy(U, t, capacity, random.Random(1))
    assert ok, memo
    assert eco.wallet.balance(U) == before1 - p1

    p2 = eco.earnings.rumor_price(t, capacity)
    assert p2 is not None and p2 > p1  # 在庫が減って逓増している
    before2 = eco.wallet.balance(V)
    ok, memo = eco.earnings.rumor_buy(V, t, capacity, random.Random(2))
    assert ok, memo
    # #466: 2 人目は確認画面の旧価格 p1 ではなく、tx 内で再計算したいまの価格 p2 で課金される
    assert eco.wallet.balance(V) == before2 - p2
    assert p2 == max(1, round(capacity * rumor_mod.SHOP_BASE_PCT * (1 + rumor_mod.SHOP_STEP_PCT) ** 1))
    repos.close()


# ----------------------------- 予約注文: 排他クレーム ----------------------------- #
def _create_due_order(repos, clock: _Clock, user: int = U) -> int:
    ok, row = repos.market.scheduled_order_create(G, user, 999, "buy_spot", "cs", 1_000, 1, clock.ts - 1, clock.ts)
    assert ok and not isinstance(row, Failure), row
    return row["id"]


def _status_of(repos, order_id: int) -> str:
    row = repos.db.conn.execute("SELECT status FROM scheduled_orders WHERE id=?", (order_id,)).fetchone()
    return row["status"]


def test_scheduled_orders_are_claimed_exclusively(tmp_path):
    repos, clock = _open(tmp_path)
    market = repos.market
    oid = _create_due_order(repos, clock)

    # 1 回目の due でクレームされる
    assert [r["id"] for r in market.scheduled_orders_due(clock.ts)] == [oid]
    # #466: クレーム中は二重に返さない（別 tick の二重約定を防ぐ）
    assert market.scheduled_orders_due(clock.ts) == []
    # #466: クレーム中の取消は拒否される（約定後の 'cancelled' を防ぐ）
    assert market.scheduled_order_cancel(G, U, oid) is False
    # 完了更新はクレームした実行だけができる
    market.scheduled_order_finish(oid, "executed", "約定しました")
    assert _status_of(repos, oid) == "executed"
    assert market.scheduled_orders_due(clock.ts) == []
    assert market.scheduled_order_cancel(G, U, oid) is False
    repos.close()


def test_scheduled_order_stale_claim_is_recovered(tmp_path):
    repos, clock = _open(tmp_path)
    market = repos.market
    oid = _create_due_order(repos, clock)
    assert [r["id"] for r in market.scheduled_orders_due(clock.ts)] == [oid]
    # 実行中にプロセスが落ちてクレームマーカーだけが残ったことにする（リース 300 秒を経過）
    with repos.db.tx():
        repos.db.conn.execute("UPDATE scheduled_orders SET result_msg=? WHERE id=?", (f"claim:{clock.ts - 301}", oid))
    # リース切れの取り残しは再クレームされてやり直せる
    assert [r["id"] for r in market.scheduled_orders_due(clock.ts)] == [oid]
    market.scheduled_order_finish(oid, "failed", "やり直し")
    assert _status_of(repos, oid) == "failed"
    repos.close()


def test_execute_due_scheduled_orders_finishes_even_when_execution_raises(tmp_path, monkeypatch):
    clock = _Clock()
    repos = open_repositories(str(tmp_path / "t.db"), clock=clock, strict=True)
    svc = MarketService(
        market_data=repos.market,
        market_events_repo=repos.market_events,
        earnings_repo=repos.earnings,
        crypto=repos.crypto,
        margin=repos.margin,
        bonds_repo=repos.bonds,
        options_repo=repos.options,
        bank=repos.bank,
        clock=clock,
    )
    ok, row = svc.schedule_order(G, U, 999, "buy_spot", "cs", 1_000, 1, "+30m")
    assert ok and not isinstance(row, Failure), row

    def boom(order, prices):
        raise RuntimeError("約定処理の例外")

    monkeypatch.setattr(svc, "_run_one_scheduled", boom)
    clock.ts += 1805
    results = svc.execute_due_scheduled_orders(clock.ts, {})
    assert len(results) == 1 and results[0][1] is False
    # #466: 例外でも完了更新されるので、次回 tick で二重約定しない
    assert svc.execute_due_scheduled_orders(clock.ts, {}) == []
    assert _status_of(repos, row["id"]) == "failed"
    repos.close()


# ----------------------------- スパチャ: 配信終了をまたぐ送金の補償 ----------------------------- #
def test_tip_is_refunded_when_the_stream_ends_mid_tip(tmp_path, monkeypatch):
    clock = _Clock()
    repos = open_repositories(str(tmp_path / "t.db"), clock=clock, strict=True)
    eco = repos.for_guild(G)
    host, tipper = 11, 12
    eco.wallet.credit(host, 100_000, "テスト")
    eco.wallet.credit(tipper, 100_000, "テスト")
    set_test_games_played(repos, tipper, 100, guild_id=G)
    ok, sid = eco.streams.stream_start(host, "ランク戦", "", 555, clock.ts)
    assert ok and not isinstance(sid, Failure), sid
    svc = StreamService(streams=repos.streams, wallet=repos.wallet, clock=clock)

    real_get = svc.get
    calls = {"n": 0}

    def get_then_end(guild_id: int, stream_id: int):
        calls["n"] += 1
        if calls["n"] == 2:
            # 送金と Tip 記録の間に配信が終わったことにする
            ended = eco.streams.stream_end(host, stream_id, clock.ts)
            assert ended[0], ended
        return real_get(guild_id, stream_id)

    monkeypatch.setattr(svc, "get", get_then_end)
    before_tipper = eco.wallet.balance(tipper)
    before_host = eco.wallet.balance(host)
    res, view = svc.tip(G, tipper, sid, 1_000)
    # #466: 送金後に配信が終わっていたので、Tip は成立せず送金は戻る
    assert not res.ok and isinstance(res.reason, Failure) and res.reason.code == "stream_ended"
    assert eco.wallet.balance(host) == before_host  # 配信者には残らない（逆送金で戻った）
    fee_rate = get_catalogs().economy().transfer.fee_rate
    expected_fee = math.ceil(round(1_000 * fee_rate, 6)) if fee_rate else 0
    assert eco.wallet.balance(tipper) == before_tipper - expected_fee  # 失うのは送金手数料だけ
    assert view is not None and view["tips"] == 0  # Tip 合計にも記録されない
    repos.close()


# ----------------------------- 相談: decide と hide の直列化 ----------------------------- #
class _BlockingTracker(IIssueTracker):
    """create の途中で待たせられる偽の issue トラッカー。"""

    def __init__(self) -> None:
        self.created: list[tuple[str, str, list[str]]] = []
        self.hidden: list[tuple[int, str, str]] = []
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    def enabled(self) -> bool:
        return True

    async def create(self, title: str, body: str, labels: list[str]) -> IssueRef | None:
        self.started.set()
        await self.release.wait()
        self.created.append((title, body, labels))
        return IssueRef(number=len(self.created), url=f"https://example.invalid/issues/{len(self.created)}")

    async def closed_since(self, since: float, label: str) -> list[ClosedIssue] | None:
        return []

    async def hide(self, number: int, title: str, body: str) -> bool:
        self.hidden.append((number, title, body))
        return True


def test_decide_and_hide_are_serialized_per_ticket(tmp_path):
    async def scenario() -> None:
        clock = _Clock()
        repos = open_repositories(str(tmp_path / "t.db"), clock=clock, strict=True)
        tracker = _BlockingTracker()
        svc = ConsultService(consults=repos.consults, tracker=tracker, clock=clock, secret="s3cret")
        ok, row = svc.submit(G, U, "bug", "ボタンが効かない", "押しても何も起きません。何度も試しました。")
        assert ok and not isinstance(row, Failure), row
        tid = row["id"]

        decide_task = asyncio.create_task(svc.decide(tid, "publish"))
        await tracker.started.wait()  # decide が issue 作成の待明に入った（ロックを保持したまま）
        hide_task = asyncio.create_task(svc.hide(tid))
        await asyncio.sleep(0.05)
        # #466: hide は decide の issue 作成待ちの間、ロックで待たされる
        assert not hide_task.done()
        tracker.release.set()
        ok_d, _ = await decide_task
        assert ok_d
        ok_h, _ = await hide_task
        assert ok_h

        final = svc.find(tid)
        assert final is not None
        # 最終状態は一貫している: hidden で、紐付いた issue も運営により非表示にされている
        assert final["status"] == "hidden"
        assert final["issue_number"] is not None
        assert [n for n, _, _ in tracker.hidden] == [final["issue_number"]]
        repos.close()

    asyncio.run(scenario())


def test_hide_checks_the_transition_result(tmp_path):
    async def scenario() -> None:
        clock = _Clock()
        repos = open_repositories(str(tmp_path / "t.db"), clock=clock, strict=True)
        tracker = _BlockingTracker()
        tracker.release.set()
        svc = ConsultService(consults=repos.consults, tracker=tracker, clock=clock, secret="s3cret")
        ok, row = svc.submit(G, U, "bug", "ボタンが効かない", "押しても何も起きません。何度も試しました。")
        assert ok and not isinstance(row, Failure), row
        tid = row["id"]
        ok1, _ = await svc.hide(tid)
        assert ok1
        # #466: 2 回目の hide は consult_transition の戻り値を見て consult_already を返す
        ok2, reason = await svc.hide(tid)
        assert not ok2 and isinstance(reason, Failure) and reason.code == "consult_already"
        repos.close()

    asyncio.run(scenario())
