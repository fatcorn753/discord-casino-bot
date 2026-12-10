"""資産の回収の補填（infra/db/schema/recall_relief.py と manage.py recall-relief）。"""

import sqlite3

import pytest

import manage
from infra.db.repositories import open_repositories
from infra.db.schema import recall_relief
from tests.support import set_test_balance

pytestmark = pytest.mark.real_scope

G = 10
VAIN, PLAIN, TOOLS = 1, 2, 3  # 装飾品を買った人・現金だけの人・道具など装飾品でない持ち物の人
CASH = 50_000


def _setup(path: str) -> None:
    repos = open_repositories(path, strict=True)
    try:
        for uid in (VAIN, PLAIN, TOOLS):
            repos.wallet.for_guild(G).balance(uid)
            set_test_balance(repos, uid, CASH, guild_id=G)
        repos.inventory.add(G, VAIN, "skin_numa", 3)  # 90,000 の装飾品
        repos.inventory.add(G, TOOLS, "gold_carrot", 2)  # 装飾品ではない（補填の対象外）
        repos.db.conn.commit()
    finally:
        repos.close()


@pytest.fixture
def recalled(tmp_path):
    """回収を流したあとの DB のパス（回収前のバックアップは recall_runs に記録される）。"""
    path = str(tmp_path / "t.db")
    _setup(path)
    assert manage.main(["recall", "--db", path, "--apply", "--tag", "t"]) == 0
    return path


def _balance(path: str, uid: int) -> int:
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT balance FROM accounts WHERE guild_id=? AND user_id=?", (G, uid)).fetchone()[0]
    finally:
        conn.close()


def _recall_row(path: str) -> tuple[float, str]:
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT applied_at, backup FROM recall_runs").fetchone()
    finally:
        conn.close()


def test_only_people_with_vanity_items_get_relief(recalled, tmp_path):
    applied_at, backup = _recall_row(recalled)
    work = tmp_path / "work"
    work.mkdir()
    amounts = recall_relief.relief_amounts(backup, applied_at, str(work))
    assert set(amounts) == {(G, VAIN)}  # 装飾品を持たない人・道具の人は対象外
    # 装飾品を外して計算し直すと、現金だけの人と同じ圧縮率になる
    assert _balance(recalled, VAIN) + amounts[(G, VAIN)] == _balance(recalled, PLAIN)


def test_apply_pays_once_and_records_it_in_the_ledger(recalled):
    before = {uid: _balance(recalled, uid) for uid in (VAIN, PLAIN, TOOLS)}
    assert manage.main(["recall-relief", "--db", recalled]) == 0  # プレビューは変えない
    assert _balance(recalled, VAIN) == before[VAIN]
    assert manage.main(["recall-relief", "--db", recalled, "--apply"]) == 0
    assert _balance(recalled, VAIN) == before[PLAIN]
    assert _balance(recalled, PLAIN) == before[PLAIN] and _balance(recalled, TOOLS) == before[TOOLS]
    conn = sqlite3.connect(recalled)
    try:
        assert recall_relief.already_applied(conn)
    finally:
        conn.close()
    assert manage.main(["recall-relief", "--db", recalled, "--apply"]) == 2  # 二度は払わない
    assert _balance(recalled, VAIN) == before[PLAIN]


def test_relief_needs_a_recall_first(tmp_path):
    path = str(tmp_path / "t.db")
    _setup(path)
    assert manage.main(["recall-relief", "--db", path]) == 2
