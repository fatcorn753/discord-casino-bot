"""Issue #465 の回帰テスト: ポーカーの一括精算で、1席の失敗が残りの席を孤立させないこと。"""

import random

import pytest

from cogs.casino import poker_engine as engine
from cogs.casino.common import BeginFailure, begin_context
from domain.types import INITIAL_BALANCE
from tests.support import make_casino_deps, make_test_bot


@pytest.fixture
def bot(tmp_path):
    return make_test_bot(db_path=str(tmp_path / "t.db"))


def test_poker_settle_isolates_a_failing_seat(bot, monkeypatch):
    """1席の精算が失敗しても、残りの席のエスクローとセッションは解放される（#465）。"""
    deps = make_casino_deps(bot)
    ctxs = {}
    for uid in (1, 2, 3):
        bot.repos.wallet.credit(uid, 10_000, "テスト")
        ctx = begin_context(deps, 10, uid, f"P{uid}", 1_000, "ポーカー")
        assert not isinstance(ctx, BeginFailure)
        ctxs[uid] = ctx

    table = engine.PokerTable(deps, host_id=1, buyin=1_000, rng=random.Random(0))
    table.seats = dict(ctxs)
    table.stacks = {1: 1_000, 2: 2_000, 3: 500}

    real_settle = bot.repos.escrow.settle_with_penalty

    def flaky_settle(escrow_id: int, payout: int, game: str, penalty: int):
        if escrow_id == ctxs[1].escrow_id:  # 席1の精算だけが失敗する
            raise RuntimeError("escrow DB 障害")
        return real_settle(escrow_id, payout, game, penalty)

    monkeypatch.setattr(bot.repos.escrow, "settle_with_penalty", flaky_settle)
    table._settle_match_locked()

    assert table.phase == engine.FINISHED
    assert not ctxs[1].done and ctxs[2].done and ctxs[3].done  # 席2・3は精算済み
    assert not bot.sessions.is_active(1) and not bot.sessions.is_active(2) and not bot.sessions.is_active(3)
    assert 1 not in table.notices and 2 in table.notices and 3 in table.notices
    # 席2・3の預かり金は精算され、席1の分だけが再精算のために残る
    left = bot.repos.db.conn.execute("SELECT user_id FROM escrow").fetchall()
    assert [r[0] for r in left] == [1]
    assert bot.repos.wallet.balance(1) == INITIAL_BALANCE + 10_000 - 1_000  # 席1の預かり金はまだ残っている
    assert bot.repos.wallet.balance(2) == INITIAL_BALANCE + 10_000 - 1_000 + 2_000
    assert bot.repos.wallet.balance(3) == INITIAL_BALANCE + 10_000 - 1_000 + 500
