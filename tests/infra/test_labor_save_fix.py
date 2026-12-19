"""#464 の回帰テスト（infra）: _labor_row（=_idle_settle）のあと早期リターンする経路でも、決算の行更新を保存する。

_idle_settle は、更新料の引き落とし・labor_workers の更新/削除・labor_finds を DB へ直接書く一方、
pot・ores・relics・idle_at はメモリ上の row だけを更新する（永続化は _labor_save に依存）。
早期リターンで _labor_save を呼ばないと、次回 古い idle_at から再決算されて 二重付与や消失が起きる。
"""

from types import SimpleNamespace

import pytest

from domain import labor as lab
from domain import teiai
from infra.db.repositories import open_repositories

U = 1
DAY = "2026-11-10"
T0 = 1_700_000_000.0
H = 3600.0
W = lab.CONTRACT_DAYS * 86400.0


@pytest.fixture
def eco(tmp_path, monkeypatch):
    monkeypatch.setattr(lab, "roll_ores", lambda *a, **k: {})
    monkeypatch.setattr(lab, "roll_relics", lambda *a, **k: {})
    monkeypatch.setitem(lab.WORKER_RATE, "miner", 1.0)
    monkeypatch.setattr(lab, "crit_chance", lambda *a, **k: 0.0)
    monkeypatch.setattr(teiai, "LABOR_SKIM_RATE", 0.0)
    e = open_repositories(str(tmp_path / "t.db"))
    e.wallet.set_balance(U, 0, "テスト")
    return e


def put_worker(eco, kind, expires, idle_at, last_click=None):
    """作業員と、前回の決算位置（idle_at）を、直接置く。"""
    gid = eco.labor.guild_id
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO labor_workers (guild_id, user_id, kind, expires_at) VALUES (?, ?, ?, ?)",
            (gid, U, kind, expires),
        )
        eco.db.conn.execute(
            "INSERT INTO labor_pot (guild_id, user_id, pot, pot_workers, idle_at) VALUES (?, ?, 0, 0, ?)",
            (gid, U, idle_at),
        )
        if last_click is not None:
            eco.db.conn.execute(
                "INSERT INTO labor_fatigue (guild_id, user_id, fatigue, fatigue_at, last_click) VALUES (?, ?, 0.0, ?, ?)",
                (gid, U, last_click, last_click),
            )


def pot_row(eco):
    return eco.db.conn.execute("SELECT pot, idle_at FROM labor_pot WHERE user_id=?", (U,)).fetchone()


def test_rapid_click_early_return_keeps_the_idle_settle(eco):
    """連打で弾かれる経路でも、決算（更新・稼ぎ）の行更新は保存される。"""
    now = T0 + 24 * H
    put_worker(eco, "miner", T0 + 20 * H, idle_at=T0, last_click=now - 0.5)
    eco.wallet.set_balance(U, 10_000, "テスト")
    r = eco.labor.labor_click(U, now, DAY)
    assert not r["ok"] and r["quiet"]  # 連打は弾かれる
    # 決算は動いている（更新料 380 は手元から引かれ、契約は いまから W に更新されている）
    w = eco.db.conn.execute("SELECT expires_at FROM labor_workers WHERE user_id=?", (U,)).fetchone()
    assert w["expires_at"] == now + W
    assert eco.wallet.balance(U) == 10_000 - 380
    # その決算の 行の更新（idle_at など）も、保存されていること
    row = pot_row(eco)
    assert row["idle_at"] == now and row["pot"] == 0  # 稼ぎ 20 − 更新料 20 = 0
    # 次に普通に押すと、前回の決算から 10 時間分だけ稼ぐ（古い idle_at からの二重取りをしない）
    later = now + 10 * H
    r2 = eco.labor.labor_click(U, later, DAY, rng=SimpleNamespace(random=lambda: 0.99))
    assert r2["ok"]
    assert pot_row(eco)["pot"] == 10 + r2["pay"]


def test_upgrade_insufficient_balance_early_return_keeps_the_idle_settle(eco, monkeypatch):
    """残高不足で強化に失敗する経路でも、決算の行更新は保存される。"""
    monkeypatch.setitem(lab.WORKER_RATE, "miner", 500.0)  # 切れるまでの 1 時間で、契約料が払える数字
    now = T0 + 24 * H
    put_worker(eco, "miner", T0 + H, idle_at=T0)
    ok, why = eco.labor.labor_upgrade(U, "pick", now, DAY)
    assert not ok and why.code == "labor_insufficient_balance"
    # 決算は動いている（稼ぎ 500 のうち 更新料 400 を払い、契約は更新されている）
    w = eco.db.conn.execute("SELECT expires_at FROM labor_workers WHERE user_id=?", (U,)).fetchone()
    assert w["expires_at"] == now + W
    row = pot_row(eco)
    assert row["idle_at"] == now and row["pot"] == 100  # 500 − 400 が、pot に残っている
    # その後に受け取ると、保存されていた 100 に、その後の 1 時間分 500 だけが足される（二重取りしない）
    assert eco.labor.labor_collect(U, now + H, DAY) == 100 + 500


def test_upgrade_max_level_early_return_keeps_the_idle_settle(eco, monkeypatch):
    """最大レベルで強化に失敗する経路でも、決算の行更新は保存される。"""
    monkeypatch.setitem(lab.WORKER_RATE, "miner", 500.0)
    now = T0 + 24 * H
    put_worker(eco, "miner", T0 + H, idle_at=T0)
    gid = eco.labor.guild_id
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO labor_upgrades (guild_id, user_id, pick, glove, dorm, renew) VALUES (?, ?, ?, 0, 0, 1)",
            (gid, U, lab.MAX_LEVEL),
        )
    ok, why = eco.labor.labor_upgrade(U, "pick", now, DAY)
    assert not ok and why.code == "labor_tool_max"
    row = pot_row(eco)
    assert row["idle_at"] == now and row["pot"] == 100
