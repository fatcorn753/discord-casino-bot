"""財務 3 表（B/S・P/L・C/F）の画面と導線のテスト（#186）。

- `/ペリカ 残高`（自分の表示）の 📊財務3表 ボタンから ephemeral の財務 3 表が開く
- `/ペリカ 財務` から直接 ephemeral で開く
- B/S・P/L・C/F のタブ切替と、P/L・C/F の期間（今日/今週/通算）切替
- 他人の残高にはボタンを出さず、他人は View を操作できない（プライバシー）
"""

import asyncio
import datetime
import time
from types import SimpleNamespace

import discord
import pytest

from cogs.economy.cog import EconomyCog
from cogs.economy.financials import BalanceMenuView, FinancialStatementsView
from domain.types import INITIAL_BALANCE
from tests.fakes import as_interaction, as_member, buttons, invoke, must
from tests.support import insert_test_loan, make_economy_cog, make_test_bot

G, U, OTHER = 10, 1, 2  # G は interaction の guild_id。リポジトリは conftest の single_scope で guild 0 に束ねられる
DAY = 86400.0


@pytest.fixture
def bot(tmp_path):
    return make_test_bot(db_path=str(tmp_path / "t.db"))


def run(coro):
    return asyncio.run(coro)


class FakeInteraction:
    def __init__(self, uid=U):
        self.user = SimpleNamespace(
            id=uid, display_name="テスト", display_avatar=SimpleNamespace(url="https://x/y.png")
        )
        self.guild_id = G
        self.sent, self.edits = [], []
        self.response = SimpleNamespace(send_message=self._send, defer=self._defer)
        self.followup = SimpleNamespace(send=self._send)

    async def _send(self, *args, **kw):
        if args:
            kw["content"] = args[0]
        self.sent.append(kw)

    async def _defer(self, **kw):
        return None

    async def edit_original_response(self, **kw):
        self.edits.append(kw)


def member(uid, name):
    return as_member(SimpleNamespace(id=uid, display_name=name, display_avatar=SimpleNamespace(url="https://x/y.png")))


def setup_account(bot, uid=U, amount=6000 - INITIAL_BALANCE):
    """口座を作ってお金を足す（initial_grant + admin_credit の 2 行が台帳に残る）。現金は合計 6,000 になる。"""
    bot.repos.wallet.credit(uid, amount, "テスト")


def rewind_admin_rows(bot, uid, ts):
    """initial_grant / admin_credit の行の時刻をずらす（期間集計の検証用）。"""
    bot.repos.db.conn.execute(
        "UPDATE ledger SET ts=? WHERE guild_id=0 AND user_id=? AND kind IN ('initial_grant','admin_credit')",
        (ts, uid),
    )
    bot.repos.db.conn.commit()


def add_ledger(bot, uid, delta, kind, ts, reason="テスト"):
    """台帳に、時刻と kind を指定して 1 行足す（残高と実現損益明細も同じだけ動かす）。"""
    before = bot.repos.wallet.balance(uid)
    conn = bot.repos.db.conn
    lid = bot.repos.account.ledger(0, uid, delta, before + delta, reason, kind=kind)
    conn.execute("UPDATE ledger SET ts=? WHERE id=?", (ts, lid))
    conn.execute("UPDATE realized_pnl_entries SET ts=? WHERE ledger_id=?", (ts, lid))
    conn.execute("UPDATE accounts SET balance=? WHERE guild_id=0 AND user_id=?", (before + delta, uid))
    conn.commit()


def make_view(bot, uid=U):
    return FinancialStatementsView(bot.services.financials, bot.services.ranking, uid, G, "テスト")


# ----------------------------- 導線（ボタン・コマンド） ----------------------------- #


def test_balance_of_self_has_financials_button(bot):
    setup_account(bot)
    cog = make_economy_cog(bot)
    it = FakeInteraction()
    run(invoke(EconomyCog.balance, cog, as_interaction(it)))
    view = it.sent[-1]["view"]
    assert isinstance(view, BalanceMenuView)
    assert [b.label for b in buttons(view)] == ["財務3表"]
    assert view.owner_id == U


def test_balance_of_another_user_has_no_financials_button(bot):
    setup_account(bot)
    setup_account(bot, OTHER, 500)
    cog = make_economy_cog(bot)
    it = FakeInteraction()
    run(invoke(EconomyCog.balance, cog, as_interaction(it), member(OTHER, "他人")))
    assert it.sent[-1].get("view") is None  # 他人の残高からは個人の収支（P/L・C/F）が見える画面を開けない
    assert "他人" in it.sent[-1]["embed"].title


def test_financials_button_opens_ephemeral_statements_view(bot):
    setup_account(bot)
    cog = make_economy_cog(bot)
    it = FakeInteraction()
    run(invoke(EconomyCog.balance, cog, as_interaction(it)))
    menu = it.sent[-1]["view"]
    press = FakeInteraction()
    run(invoke(menu.open_financials, press))
    kw = press.sent[-1]
    assert kw["ephemeral"] is True  # 公開チャンネルのログを汚さない
    assert isinstance(kw["view"], FinancialStatementsView)
    assert kw["view"].user_id == U
    assert "貸借対照表" in kw["embed"].title
    assert "純資産" in must(kw["embed"].description)


def test_financials_command_opens_ephemeral_view_directly(bot):
    setup_account(bot)
    cog = make_economy_cog(bot)
    it = FakeInteraction()
    run(invoke(EconomyCog.financials, cog, as_interaction(it)))
    kw = it.sent[-1]
    assert kw["ephemeral"] is True
    assert isinstance(kw["view"], FinancialStatementsView)
    assert "貸借対照表" in kw["embed"].title


def test_financials_command_without_account_only_guides(bot):
    cog = make_economy_cog(bot)
    it = FakeInteraction()
    run(invoke(EconomyCog.financials, cog, as_interaction(it)))
    kw = it.sent[-1]
    assert kw["ephemeral"] is True
    assert kw.get("view") is None
    assert "まだ遊んでいません" in must(kw["embed"].description)


# ----------------------------- プライバシー ----------------------------- #


def test_statements_view_rejects_non_owner(bot):
    setup_account(bot)
    view = make_view(bot)
    other = FakeInteraction(uid=OTHER)
    assert run(view.interaction_check(as_interaction(other))) is False
    assert other.sent[-1]["ephemeral"] is True
    assert "他の人の財務 3 表" in other.sent[-1]["content"]


def test_balance_menu_rejects_non_owner(bot):
    setup_account(bot)
    cog = make_economy_cog(bot)
    it = FakeInteraction()
    run(invoke(EconomyCog.balance, cog, as_interaction(it)))
    menu = it.sent[-1]["view"]
    other = FakeInteraction(uid=OTHER)
    assert run(menu.interaction_check(as_interaction(other))) is False


# ----------------------------- タブ・期間切替 ----------------------------- #


def test_bs_tab_shows_balance_sheet_sections(bot):
    setup_account(bot)
    view = make_view(bot)
    e = view.embed()
    assert "貸借対照表" in must(e.title)
    desc = must(e.description)
    ordered = (
        "流動資産",
        "固定資産",
        "総資産",
        "流動負債",
        "固定負債",
        "**負債合計",
        "純資産",
        "運転資本",
    )
    positions = [desc.index(word) for word in ordered]
    assert positions == sorted(positions), f"unexpected B/S section order: {desc}"
    assert "**💧 流動資産: 6,000ペリカ**" in desc
    assert "純資産（総資産 − 負債）: 6,000ペリカ" in desc  # 現金のみ
    assert "運転資本（流動資産 − 流動負債）: 6,000ペリカ" in desc


def test_bs_tab_splits_loans_into_short_and_long(bot):
    setup_account(bot)
    bot.repos.wallet.balance(OTHER)  # 借り手の口座
    now = time.time()
    insert_test_loan(
        bot.repos, U, OTHER, 1000, term_days=3, accepted_at=now, due=now + 3 * DAY
    )  # 3日以下 → 短期（流動）
    insert_test_loan(bot.repos, U, OTHER, 5000, term_days=7, accepted_at=now, due=now + 7 * DAY)  # 3日超 → 長期（固定）
    bot.repos.db.conn.commit()
    e = make_view(bot).embed()
    desc = must(e.description)
    assert "短期貸付金" in desc and "長期貸付金" in desc
    assert "**💧 流動資産: 7,000ペリカ**" in desc
    assert "**🏛️ 固定資産: 5,000ペリカ**" in desc
    # 借り手側も短期（流動負債）／長期（固定負債）に分かれ、運転資本は流動負債のみ差し引く
    borrower_desc = must(make_view(bot, uid=OTHER).embed().description)
    assert "短期借入金" in borrower_desc and "長期借入金" in borrower_desc
    assert "**📉 流動負債: 1,000ペリカ**" in borrower_desc
    assert "**🧱 固定負債: 5,000ペリカ**" in borrower_desc
    assert (
        f"運転資本（流動資産 − 流動負債）: {INITIAL_BALANCE - 1000:,}ペリカ" in borrower_desc
    )  # 初期残高 - 短期借入 1,000


def test_tabs_switch_bs_pl_cf(bot):
    setup_account(bot)
    view = make_view(bot)
    it = FakeInteraction()
    run(invoke(view.pl_tab, it))
    assert "損益計算書" in it.edits[-1]["embed"].title
    assert view.pl_tab.style == discord.ButtonStyle.primary
    assert view.bs_tab.style == discord.ButtonStyle.secondary
    run(invoke(view.cf_tab, it))
    assert "キャッシュフロー計算書" in it.edits[-1]["embed"].title
    run(invoke(view.bs_tab, it))
    assert "貸借対照表" in it.edits[-1]["embed"].title
    assert view.bs_tab.style == discord.ButtonStyle.primary


def test_period_buttons_are_disabled_on_bs_tab(bot):
    setup_account(bot)
    view = make_view(bot)
    it = FakeInteraction()
    run(invoke(view.bs_tab, it))
    assert view.period_today.disabled and view.period_week.disabled and view.period_all.disabled
    run(invoke(view.pl_tab, it))
    assert not view.period_today.disabled
    assert view.period_all.style == discord.ButtonStyle.primary  # 既定は通算


def _seed_period_rows(bot):
    """今日・昨日・2日前の台帳行を用意する。残高は 6,250（initial 3,000 + admin 3,000 + 昨日 +200 − 送金 50 + 今日 +100）。"""
    setup_account(bot)
    now = bot.services.clock.now()
    today_start = datetime.datetime.combine(now.date(), datetime.time(), tzinfo=now.tzinfo).timestamp()
    rewind_admin_rows(bot, U, today_start - 2 * DAY)
    add_ledger(bot, U, 200, "daily", today_start - DAY, "昨日のデイリー")
    add_ledger(bot, U, -50, "transfer_out", now.timestamp(), "送金")
    add_ledger(bot, U, 100, "daily", now.timestamp(), "今日のデイリー")
    return now, today_start


def test_pl_period_switch_filters_rows_and_excludes_transfers(bot):
    _seed_period_rows(bot)
    view = make_view(bot)
    it = FakeInteraction()
    run(invoke(view.pl_tab, it))
    run(invoke(view.period_today, it))
    e = it.edits[-1]["embed"]
    assert "今日" in e.title
    desc = must(e.description)
    assert "収益: 100ペリカ" in desc  # 今日のデイリーだけ
    assert "当期純損益（収益 − 費用）: +100ペリカ" in desc  # 送金（振替）は P/L に含めない
    assert "デイリーボーナス" in desc  # 細目の表示名
    run(invoke(view.period_week, it))
    assert "今週" in it.edits[-1]["embed"].title
    run(invoke(view.period_all, it))
    e = it.edits[-1]["embed"]
    assert "通算" in e.title
    desc = must(e.description)
    assert "収益: 300ペリカ" in desc  # 昨日 +200 と今日 +100
    assert "当期純損益（収益 − 費用）: +300ペリカ" in desc


def test_cf_period_shows_sections_and_balance_identity(bot):
    _seed_period_rows(bot)
    view = make_view(bot)
    it = FakeInteraction()
    run(invoke(view.cf_tab, it))
    run(invoke(view.period_today, it))
    desc = must(it.edits[-1]["embed"].description)
    assert "営業キャッシュフロー: +100ペリカ" in desc  # daily は営業 CF
    assert "財務キャッシュフロー: -50ペリカ" in desc  # 送金は財務 CF
    assert "純増減: +50ペリカ" in desc
    # 期首残高 6,200 → 期末残高 6,250 と一致する（C/F の恒等式）
    assert "期首残高 6,200ペリカ → 期末残高 6,250ペリカ" in desc
    run(invoke(view.period_all, it))
    desc = must(it.edits[-1]["embed"].description)
    assert "財務キャッシュフロー: +5,950ペリカ" in desc  # initial 3,000 + admin 3,000 − 送金 50
    assert "純増減: +6,250ペリカ" in desc
