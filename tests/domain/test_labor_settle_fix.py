"""#464 の回帰テスト（domain）: 期限切れ作業員の、無契約期間の二重取りを防ぐ決算（settle_plan）。

契約が切れた人は、更新されても退職しても、切れるまで（expires_at まで）の分だけ稼ぐ。
切れてから いま（now）までの無契約の隙間は、稼ぎにも 更新原資（avail_pot）にも数えない。
"""

import pytest

from domain import labor as lab

T0 = 1_700_000_000.0
H = 3600.0
W = lab.CONTRACT_DAYS * 86400.0
FEE = lab.CONTRACT_FEE


def worker(i, kind, expires):
    return {"id": i, "kind": kind, "expires_at": expires}


@pytest.fixture(autouse=True)
def fixed_rates(monkeypatch):
    """鉱石・発掘品は掘らず、時給だけを固定する（計算の仕組みだけを確かめる）。"""
    monkeypatch.setattr(lab, "roll_ores", lambda *a, **k: {})
    monkeypatch.setattr(lab, "roll_relics", lambda *a, **k: {})
    monkeypatch.setitem(lab.WORKER_RATE, "miner", 1.0)


def test_expired_renewed_worker_earns_only_until_expiry(monkeypatch):
    """最後の決算から1時間で切れる作業員を、24時間後に自動更新オンで精算すると、稼ぎは1時間分だけ。"""
    dug_ores, dug_relics = [], []
    monkeypatch.setattr(lab, "roll_ores", lambda kind, h, luck, rng: dug_ores.append(h) or {})
    monkeypatch.setattr(lab, "roll_relics", lambda kind, h, luck, rng: dug_relics.append(h) or {})
    now = T0 + 24 * H
    plan = lab.settle_plan([worker(1, "miner", T0 + H)], True, T0, now, 0, 10_000)
    assert plan["renewed"] == [(1, now + W)]  # 新しい契約は、いまから始まる
    assert plan["gain"] == 1  # 切れるまでの 1 時間分だけ（24 時間分ではない）
    assert dug_ores == [1.0] and dug_relics == [1.0]  # 鉱石・発掘品の抽選も、1 時間分だけ


def test_pre_expiry_wages_fund_auto_renewal():
    """切れるまでの稼ぎは、自動更新の原資（avail_pot）に数える。"""
    now = T0 + 5 * H
    w = [worker(1, "miner", T0 + H)]  # 1時間だけ働いて、切れた
    # 切れるまでの稼ぎ 1 が原資に入るので、手元 399 と合わせて ちょうど契約料 400 を払える
    plan = lab.settle_plan(w, True, T0, now, 0, FEE["miner"] - 1)
    assert plan["renewed"] == [(1, now + W)]
    assert plan["pot_spent"] == 1 and plan["balance_spent"] == FEE["miner"] - 1
    # 原資に入らなければ（手元が 1 ペリカ足りなければ）、退職する
    broke = lab.settle_plan(w, True, T0, now, 0, FEE["miner"] - 2)
    assert broke["renewed"] == [] and broke["removed"] == [1]


def test_late_visit_still_pays_the_hours_worked_under_the_contract():
    """何日も来なくても、契約のあいだに働いた分（最初の STOCK_HOURS まで）は受け取れる。直近だけを数えると、契約料だけ取られて稼ぎが 0 になる。"""
    now = T0 + 100 * H
    plan = lab.settle_plan([worker(1, "miner", T0 + 24 * H)], True, T0, now, 0, 10_000)
    assert plan["gain"] == 24 and all(at <= T0 + 24 * H for at, *_ in plan["finds"])
    assert plan["renewed"] == [(1, now + W)]


def test_workers_expiring_at_different_times_are_paid_per_contract():
    """切れる時刻がばらばらの作業員は、それぞれの契約の分だけ稼ぐ。"""
    now = T0 + 24 * H
    plan = lab.settle_plan(
        [worker(1, "miner", T0 + H), worker(2, "miner", T0 + 3 * H), worker(3, "miner", T0 + 100 * H)],
        True,
        T0,
        now,
        0,
        10_000,
    )
    assert plan["renewed"] == [(1, now + W), (2, now + W)]
    assert plan["removed"] == []
    assert plan["gain"] == 1 + 3 + 24  # 切れた2人は切れるまで、契約が続く1人は まるごと 24 時間


def test_expired_worker_without_renewal_earns_only_until_expiry():
    """自動更新オフで退職する人も、切れるまでの分だけ稼ぐ（無契約の隙間は稼がない）。"""
    now = T0 + 24 * H
    plan = lab.settle_plan([worker(1, "miner", T0 + H)], False, T0, now, 9_999, 9_999)
    assert plan["removed"] == [1] and plan["renewed"] == []
    assert plan["gain"] == 1 and plan["pot_spent"] == 0 and plan["balance_spent"] == 0


def test_worker_expiring_exactly_now_earns_the_full_gap():
    """いま ちょうど切れる人は、いままでの全期間が契約内なので、まるごと稼ぐ。"""
    now = T0 + 5 * H
    plan = lab.settle_plan([worker(1, "miner", now)], True, T0, now, 0, 10_000)
    assert plan["gain"] == 5 and plan["renewed"] == [(1, now + W)]


def test_active_worker_earns_the_full_gap():
    """契約が続く人は、これまでどおり 間の全時間を稼ぐ。"""
    now = T0 + 5 * H
    plan = lab.settle_plan([worker(1, "miner", T0 + 100 * H)], True, T0, now, 0, 0)
    assert plan["gain"] == 5 and plan["renewed"] == [] and plan["removed"] == []
