"""デイリーくじ（#359）: 倍率テーブル・期待値・ハズレ時の2倍券温存/台帳記録/連続維持・表示。"""

import datetime
import random

import pytest

from cogs.economy.embeds import daily_embed
from domain import shop
from domain import types as eco_types
from infra.db.repositories import open_repositories

pytestmark = pytest.mark.real_daily_lottery


class _FixedRng(random.Random):
    def __init__(self, val: float) -> None:
        super().__init__(0)
        self._val = val

    def random(self) -> float:
        return self._val


@pytest.fixture
def eco(tmp_path):
    return open_repositories(str(tmp_path / "daily-lottery.db"))


def test_daily_lottery_expected_multiplier_and_double_ticket_non_profitability():
    total_w = sum(w for _, w, _ in eco_types.DAILY_LOTTERY)
    ev_mult = sum(m * w for m, w, _ in eco_types.DAILY_LOTTERY) / total_w
    assert ev_mult == pytest.approx(0.96, abs=0.05)

    # ハズレで 2 倍券を消費しない前提の条件付き期待倍率でも、最大基準額での追加期待値は券定価未満
    hit_w = sum(w for m, w, _ in eco_types.DAILY_LOTTERY if m > 0)
    cond_ev = sum(m * w for m, w, _ in eco_types.DAILY_LOTTERY if m > 0) / hit_w
    max_base = eco_types.DAILY_BASE + eco_types.DAILY_STREAK_BONUS * eco_types.DAILY_STREAK_CAP
    assert max_base * cond_ev < shop.BY_ID[shop.DAILY_DOUBLE].price


def test_daily_lottery_miss_keeps_boost_increments_streak_and_logs_ledger(eco):
    eco.wallet.credit(1, 1_000, "テスト")
    assert eco.shop.purchase(1, shop.DAILY_DOUBLE, "デイリー2倍券", shop.BY_ID[shop.DAILY_DOUBLE].price, False, 1).ok
    assert eco.shop.arm(1, shop.DAILY_DOUBLE)

    d1 = datetime.date(2026, 12, 1)
    # 先頭ティア（×0 ハズレ）を引く
    r1 = eco.wallet.claim_daily(1, d1, rng=_FixedRng(0.0))
    assert r1.ok and r1.amount == 0 and r1.multiplier == 0.0 and r1.lottery_label == "ハズレ"
    assert r1.streak == 1 and r1.boosted is False
    # 2倍券は消費されずに残っている
    assert eco.shop.get_profile(1, raw=True)["daily_boost"] == 1
    # ハズレでも台帳に kind="daily" が記録される
    kinds = [row["kind"] for row in eco.db.conn.execute("SELECT kind FROM ledger WHERE user_id=1").fetchall()]
    assert "daily" in kinds

    # 翌日、大当たり（×10）を引くと 2 倍券が発動して 2 倍になる
    d2 = datetime.date(2026, 12, 2)
    r2 = eco.wallet.claim_daily(1, d2, rng=_FixedRng(0.999))
    assert r2.ok and r2.streak == 2 and r2.multiplier == 10.0 and r2.lottery_label == "大当たり"
    assert r2.boosted is True
    assert r2.amount == round(r2.base_amount * 10.0) * 2
    assert eco.shop.get_profile(1, raw=True)["daily_boost"] == 0


def test_daily_embed_displays_lottery_and_max_payout(eco):
    d1 = datetime.date(2026, 12, 1)
    r_miss = eco.wallet.claim_daily(1, d1, rng=_FixedRng(0.0))
    e_miss = daily_embed(r_miss, "06:00", 1_800_000_000)
    assert "✅" not in (e_miss.title or "")
    assert "ハズレ（×0）" in (e_miss.description or "") and "最大 ×10" in (e_miss.description or "")

    r_hit = eco.wallet.claim_daily(2, d1, rng=_FixedRng(0.999))
    e_hit = daily_embed(r_hit, "06:00", 1_800_000_000)
    assert "大当たり（×10）" in (e_hit.description or "") and "最大 1,000ペリカ" in (e_hit.description or "")
