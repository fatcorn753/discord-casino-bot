"""トランザクション境界の回帰テスト（#463）。

- ネストした EcoDb.tx() が SAVEPOINT で内側だけを独立にロールバックできること
- DebtRepo.can_borrow_for_bet_for が利息計上の書き込みを tx() 外に漏らさないこと
- ConsultRepo の参照メソッドがロック保護のもとで正しく読めること
"""

import threading
import time
from collections.abc import Iterator

import pytest

from infra.db.base import EcoDb
from infra.db.repositories import open_repositories
from tests.support import set_test_debt

pytestmark = pytest.mark.real_scope

G, A = 10, 1
DAY = 86400.0


@pytest.fixture
def eco(tmp_path):
    return open_repositories(str(tmp_path / "t.db"), strict=True).for_guild(G)


@pytest.fixture
def db(tmp_path) -> Iterator[EcoDb]:
    db = EcoDb(str(tmp_path / "tx.db"))
    db.conn.execute("CREATE TABLE t (v INTEGER)")
    db.conn.commit()
    yield db
    db.close()


def values(db: EcoDb) -> list[int]:
    return [r[0] for r in db.conn.execute("SELECT v FROM t ORDER BY v").fetchall()]


# ----------------------------- EcoDb.tx() の SAVEPOINT ----------------------------- #
def test_nested_tx_rolls_back_only_inner_when_exception_is_caught(db):
    """内側 tx() の例外を外側で捕捉して続行しても、内側の書き込みだけが巻き戻り、外側はコミットされる。"""
    with db.tx():
        db.conn.execute("INSERT INTO t VALUES (1)")
        try:
            with db.tx():
                db.conn.execute("INSERT INTO t VALUES (2)")
                raise ValueError("内側の失敗")
        except ValueError:
            pass
        db.conn.execute("INSERT INTO t VALUES (3)")
    assert values(db) == [1, 3]
    assert db._tx_depth == 0
    assert not db.conn.in_transaction


def test_nested_tx_can_be_retried_after_rollback_to_savepoint(db):
    """ROLLBACK TO SAVEPOINT のあと同じ深さの tx() を張り直しても、SAVEPOINT 名が衝突しない。"""
    with db.tx():
        db.conn.execute("INSERT INTO t VALUES (1)")
        try:
            with db.tx():
                db.conn.execute("INSERT INTO t VALUES (2)")
                raise ValueError("内側の失敗")
        except ValueError:
            pass
        with db.tx():
            db.conn.execute("INSERT INTO t VALUES (3)")
    assert values(db) == [1, 3]


def test_outer_rollback_reverts_released_inner_savepoint(db):
    """内側 tx() が正常終了（RELEASE）したあとも、外側のロールバックですべて巻き戻る。"""
    try:
        with db.tx():
            db.conn.execute("INSERT INTO t VALUES (1)")
            with db.tx():
                db.conn.execute("INSERT INTO t VALUES (2)")
            db.conn.execute("INSERT INTO t VALUES (3)")
            raise ValueError("外側の失敗")
    except ValueError:
        pass
    assert values(db) == []
    assert db._tx_depth == 0
    assert not db.conn.in_transaction


def test_inner_write_is_not_committed_early_when_outer_has_no_writes_yet(db):
    """外側がまだ書き込みしていないうちに内側が書き込んでも、RELEASE で早期 COMMIT されない。"""
    try:
        with db.tx():
            with db.tx():
                db.conn.execute("INSERT INTO t VALUES (1)")
            raise ValueError("外側の失敗")
    except ValueError:
        pass
    assert values(db) == []


def test_deeply_nested_tx_rolls_back_only_the_failing_level(db):
    """3 段以上のネストでも、失敗した階層だけが巻き戻り、捕捉した階層より外側は生き残る。"""
    with db.tx():
        db.conn.execute("INSERT INTO t VALUES (1)")
        with db.tx():
            db.conn.execute("INSERT INTO t VALUES (2)")
            try:
                with db.tx():
                    db.conn.execute("INSERT INTO t VALUES (3)")
                    with db.tx():
                        db.conn.execute("INSERT INTO t VALUES (4)")
                        raise ValueError("最深部の失敗")
            except ValueError:
                pass
            db.conn.execute("INSERT INTO t VALUES (5)")
    assert values(db) == [1, 2, 5]
    assert db._tx_depth == 0
    assert not db.conn.in_transaction


def test_deeply_nested_exception_propagating_to_outer_rolls_back_everything(db):
    """最深部の例外を誰も捕捉しない場合、外側のロールバックですべて巻き戻る。"""
    try:
        with db.tx():
            db.conn.execute("INSERT INTO t VALUES (1)")
            with db.tx():
                db.conn.execute("INSERT INTO t VALUES (2)")
                with db.tx():
                    db.conn.execute("INSERT INTO t VALUES (3)")
                    raise ValueError("最深部の失敗")
    except ValueError:
        pass
    assert values(db) == []
    assert db._tx_depth == 0
    assert not db.conn.in_transaction


# ----------------------------- DebtRepo.can_borrow_for_bet_for ----------------------------- #
def debt_row(eco, user_id: int) -> int:
    row = eco.db.conn.execute("SELECT debt FROM teiai_debts WHERE guild_id=? AND user_id=?", (G, user_id)).fetchone()
    return int(row[0]) if row else 0


def test_can_borrow_for_bet_for_leaves_no_uncommitted_write_when_interest_is_due(eco):
    """利息が発生している状態で単体で呼んでも、未コミットのトランザクションが残らない（#463）。"""
    set_test_debt(eco, A, 1_000, principal=1_000, interest_at=time.time() - 3 * DAY, guild_id=G)
    eco.db.conn.commit()  # セットアップの書き込みを確定させ、クリーンな状態から始める
    before = debt_row(eco, A)
    ok, why = eco.debt.can_borrow_for_bet_for(G, A, 100)
    assert ok, why
    assert not eco.db.conn.in_transaction  # 利息計上という書き込みが tx() の外に漏れていない
    after = debt_row(eco, A)
    assert after > before  # 利息は確かに加算され、コミットまでされている


def test_can_borrow_for_bet_for_inside_outer_tx_shares_the_outer_transaction(eco):
    """外側の tx() 内で呼ばれた場合、利息計上も外側のトランザクションに含まれ、外側のロールバックで巻き戻る。"""
    set_test_debt(eco, A, 1_000, principal=1_000, interest_at=time.time() - 3 * DAY, guild_id=G)
    eco.db.conn.commit()
    before = debt_row(eco, A)
    try:
        with eco.db.tx():
            ok, _ = eco.debt.can_borrow_for_bet_for(G, A, 100)
            assert ok
            assert debt_row(eco, A) > before  # 外側の tx の中では利息が見えている
            raise ValueError("外側の失敗")
    except ValueError:
        pass
    assert debt_row(eco, A) == before  # 外側のロールバックで利息計上も巻き戻される
    assert not eco.db.conn.in_transaction


# ----------------------------- ConsultRepo のロック保護 ----------------------------- #
def create_ticket(eco, user_id: int = A) -> int:
    ok, ticket_id = eco.consults.consult_create(
        user_id, "bug", "タイトル", "本文", time.time(), status="open", daily_max=5, window=3600.0
    )
    assert ok
    assert isinstance(ticket_id, int)
    return ticket_id


def test_consult_read_methods_work(eco):
    ticket_id = create_ticket(eco)
    row = eco.consults.consult_find(ticket_id)
    assert row is not None and row["title"] == "タイトル" and row["status"] == "open"
    assert eco.consults.consult_find(999_999) is None
    assert [r["id"] for r in eco.consults.consult_recent(10)] == [ticket_id]
    assert eco.consults.consult_recent(10, status="closed") == []
    eco.consults.consult_set_issue(ticket_id, 42, "https://example.invalid/issues/42")
    assert [r["issue_number"] for r in eco.consults.consult_open_issues()] == [42]


class _RecordingLock:
    """取得回数を記録しつつ本物の RLock へ委譲するロック（with 文の取得を確かめるため）。"""

    def __init__(self, inner: threading.RLock) -> None:
        self._inner = inner
        self.entered = 0

    def __enter__(self) -> None:
        self.entered += 1
        self._inner.acquire()

    def __exit__(self, *exc: object) -> None:
        self._inner.release()


def test_consult_read_methods_acquire_the_lock(eco, monkeypatch):
    ticket_id = create_ticket(eco)
    rec = _RecordingLock(eco.db.lock)
    monkeypatch.setattr(eco.consults, "_lock", rec)
    eco.consults.consult_find(ticket_id)
    eco.consults.consult_recent(10)
    eco.consults.consult_open_issues()
    assert rec.entered == 3


def test_consult_find_blocks_while_the_lock_is_held(eco):
    """ロックを保持している間、別スレッドからの読み取りがブロックされる。"""
    ticket_id = create_ticket(eco)
    started = threading.Event()
    done = threading.Event()

    def read() -> None:
        started.set()
        eco.consults.consult_find(ticket_id)
        done.set()

    with eco.db.lock:
        reader = threading.Thread(target=read)
        reader.start()
        assert started.wait(timeout=5.0)
        assert not done.wait(timeout=0.5)  # ロック保持中は読み取りが進まない
    assert done.wait(timeout=5.0)
    reader.join(timeout=5.0)
