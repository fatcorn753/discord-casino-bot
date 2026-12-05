"""/会社 の Cog と画面: 設立の告知・状況パネルのボタン・倒産の告知。"""

import asyncio
import datetime
from types import SimpleNamespace

import discord
import pytest

from cogs.company import cog as company_cog
from cogs.company import views
from domain import company as co
from domain.ports.clock import IClock
from services.company import CompanyService
from tests.fakes import as_bot, as_interaction, invoke, must
from tests.support import make_test_bot

U = 1
DAY = 86400
NOON = co.day_start("2026-11-17", 9.0) + DAY / 2


class _Resp:
    def __init__(self, owner):
        self.owner = owner

    async def send_message(self, *a, **kw):
        self.owner.sent.append({**kw, "content": a[0]} if a else kw)

    async def edit_message(self, **kw):
        self.owner.edited.append(kw)

    async def send_modal(self, modal):
        self.owner.modals.append(modal)


class _It:
    def __init__(self, uid, guild_id=0, values=None):
        self.user = SimpleNamespace(id=uid, mention=f"<@{uid}>")
        self.guild_id = guild_id
        self.guild = SimpleNamespace(id=guild_id)
        self.data = {"values": values or []}
        self.sent, self.edited, self.modals = [], [], []
        self.response = _Resp(self)


class Chan:
    def __init__(self):
        self.sent = []

    def permissions_for(self, _):
        return SimpleNamespace(view_channel=True, send_messages=True, embed_links=True)

    async def send(self, *a, **kw):
        self.sent.append(kw)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    bot = make_test_bot(str(tmp_path / "t.db"))
    chan = Chan()
    guild = SimpleNamespace(id=0, me=object(), system_channel=chan, get_channel=lambda cid: chan, name="g")
    bot.guilds = [guild]
    monkeypatch.setattr("domain.approval.is_allowed", lambda *a: True)
    now = [NOON]
    svc = CompanyService(bot.repos.company, _Clock(now))
    cog = company_cog.CompanyCog(as_bot(bot), bot.config, svc, bot.repos.guild)
    bot.repos.wallet.credit(U, 5_000_000, "テスト")
    return bot.repos, chan, guild, cog, now


class _Clock(IClock):
    """テストが進める時刻（now[0]）を返す。"""

    def __init__(self, now):
        self._now = now

    def now(self):
        return datetime.datetime.fromtimestamp(self._now[0], datetime.timezone(datetime.timedelta(hours=9)))

    def now_ts(self):
        return self._now[0]


def button(panel, label):
    return next(c for c in panel.children if getattr(c, "label", "") and label in c.label)


def test_found_command_creates_the_company_and_announces_it(setup):
    repos, chan, guild, cog, now = setup
    it = _It(U)
    asyncio.run(invoke(cog.found, cog, it, "帝愛商事", SimpleNamespace(value="farm")))
    assert "設立しました" in it.sent[0]["embed"].title and "帝愛商事" in it.sent[0]["embed"].description
    assert repos.company.company_get(U, now[0])["kind"] == "farm"
    again = _It(U)
    asyncio.run(invoke(cog.found, cog, again, "二社目", SimpleNamespace(value="mine")))
    assert "設立できません" in again.sent[0]["embed"].title and again.sent[0]["ephemeral"]


def test_status_shows_a_guide_without_buttons_when_there_is_no_company(setup):
    repos, chan, guild, cog, now = setup
    it = _It(U)
    asyncio.run(invoke(cog.status, cog, it))
    assert "設立" in it.sent[0]["embed"].description and it.sent[0]["view"].children == []


def test_panel_buttons_ship_invest_upgrade_and_change_kind(setup):
    repos, chan, guild, cog, now = setup
    repos.company.company_found(U, "帝愛商事", "mine", now[0])
    now[0] += DAY / 4
    panel = views.CompanyPanel(cog._company, U, 0)
    assert "帝愛商事" in must(panel.embed().title)

    it = _It(U)
    asyncio.run(button(panel, "出荷").callback(as_interaction(it)))
    assert "出荷しました" in it.edited[0]["embed"].description
    assert repos.company.company_get(U, now[0])["funds"] > 0

    it = _It(U)
    asyncio.run(button(panel, "出資").callback(as_interaction(it)))
    modal = it.modals[0]
    modal.amount._value = "1,000,000"
    it2 = _It(U)
    asyncio.run(modal.on_submit(it2))
    assert "出資しました" in it2.edited[0]["embed"].description
    modal.amount._value = "abc"
    it3 = _It(U)
    asyncio.run(modal.on_submit(it3))
    assert "金額が正しくありません" in it3.sent[0]["embed"].title

    it = _It(U)
    asyncio.run(button(panel, "増築").callback(as_interaction(it)))
    assert "Lv2" in it.edited[0]["embed"].description and repos.company.company_get(U, now[0])["level"] == 2

    it = _It(U)
    asyncio.run(button(panel, "種類を変える").callback(as_interaction(it)))
    kind_view = it.sent[0]["view"]
    it2 = _It(U, values=["farm"])
    asyncio.run(kind_view.children[0].callback(it2))
    assert "建て直しました" in it2.edited[0]["embed"].title
    assert repos.company.company_get(U, now[0])["kind"] == "farm"


def test_panel_rejects_other_users_and_reports_failures(setup):
    repos, chan, guild, cog, now = setup
    repos.company.company_found(U, "帝愛商事", "mine", now[0])
    panel = views.CompanyPanel(cog._company, U, 0)
    stranger = _It(2)
    assert asyncio.run(panel.interaction_check(as_interaction(stranger))) is False
    assert "他の人の会社" in stranger.sent[0]["content"]
    it = _It(U)
    asyncio.run(button(panel, "増築").callback(as_interaction(it)))  # 会社資金が無い
    assert "できません" in it.sent[0]["embed"].title and "会社資金が足りません" in it.sent[0]["embed"].description


def test_run_once_announces_a_bankruptcy(setup):
    repos, chan, guild, cog, now = setup
    repos.company.company_found(U, "帝愛商事", "mine", now[0])
    repos.company.company_withdraw(U, None, now[0])
    now[0] += co.BANKRUPT_DAYS * DAY
    asyncio.run(cog.run_once())
    assert "倒産" in chan.sent[0]["embed"].title and "帝愛商事" in chan.sent[0]["embed"].description
    assert repos.company.company_get(U, now[0]) is None
    asyncio.run(cog.run_once())
    assert len(chan.sent) == 1  # 同じ倒産を、二度は告知しない


def test_stake_dividend_and_holdings_commands(setup):
    """#71 新規出資は停止され、既存出資の配当率・持分表示は維持される。"""
    repos, chan, guild, cog, now = setup
    asyncio.run(cog.found.callback(cog, _It(U), "帝愛商事", SimpleNamespace(value="farm")))
    investor = 2
    repos.wallet.credit(investor, 500_000, "テスト")
    owner = SimpleNamespace(id=U, mention=f"<@{U}>")
    dep = _It(investor)
    asyncio.run(cog.stake.callback(cog, dep, owner, 50_000))
    assert "出資できません" in dep.sent[0]["embed"].title and "会社 融資" in dep.sent[0]["embed"].description
    with repos.db.tx():
        repos.db.conn.execute(
            "INSERT INTO company_stakes (guild_id, owner_id, investor_id, amount) VALUES (0, ?, ?, ?)",
            (U, investor, 50_000),
        )
        repos.db.conn.execute("UPDATE companies SET funds = funds + 50000 WHERE guild_id=0 AND user_id=?", (U,))
    rate = _It(U)
    asyncio.run(cog.dividend.callback(cog, rate, 30))
    assert "30%" in rate.sent[0]["embed"].description
    too_high = _It(U)
    asyncio.run(cog.dividend.callback(cog, too_high, 90))
    assert "配当率を変えられません" in too_high.sent[0]["embed"].title
    mine = _It(investor)
    asyncio.run(cog.holdings.callback(cog, mine))
    text = mine.sent[0]["embed"].description
    assert "帝愛商事" in text and "持分 100%" in text and "配当率 30%" in text
    nothing = _It(3)
    asyncio.run(cog.holdings.callback(cog, nothing))
    assert "まだどの会社にも出資していません" in nothing.sent[0]["embed"].description
    panel = views.CompanyPanel(cog._company, U, 0)
    fields = {f.name: f.value for f in panel.embed().fields}
    assert "🤝 出資（既存）" in fields and "出資者 1人" in must(fields["🤝 出資（既存）"])


def test_company_bond_commands_flow(setup):
    """#273: /会社 募集・融資・社債一覧・募集停止の一連のフロー。"""
    repos, _chan, _guild, cog, now = setup
    asyncio.run(cog.found.callback(cog, _It(U), "帝愛商事", SimpleNamespace(value="mine")))
    lender = 2
    repos.wallet.credit(lender, 500_000, "テスト")
    with repos.db.tx():
        repos.db.conn.execute(
            "INSERT INTO user_play_stats (guild_id, user_id, games_played) VALUES (0, ?, 5)", (lender,)
        )
    offer_it = _It(U)
    asyncio.run(cog.bond_offer.callback(cog, offer_it, 50_000, 3, 2.0, 10.0))
    assert "募集を開始しました" in offer_it.sent[0]["embed"].title

    list_it = _It(lender)
    asyncio.run(cog.bond_list.callback(cog, list_it))
    assert any("帝愛商事" in (f.value or "") for f in list_it.sent[0]["embed"].fields)

    buy_it = _It(lender)
    owner = SimpleNamespace(id=U, mention=f"<@{U}>")
    asyncio.run(cog.bond_buy.callback(cog, buy_it, owner, 30_000))
    assert "引き受けました" in buy_it.sent[0]["embed"].title and "30,000" in buy_it.sent[0]["embed"].description

    panel = views.CompanyPanel(cog._company, U, 0)
    fields = {f.name: f.value for f in panel.embed().fields}
    assert "📜 会社債" in fields and "30,000" in must(fields["📜 会社債"])

    close_it = _It(U)
    asyncio.run(cog.bond_close.callback(cog, close_it))
    assert "締め切りました" in close_it.sent[0]["embed"].title


def test_company_ui_and_help_use_teiai_bussan_pool_wording(setup, monkeypatch):
    from cogs.help import texts as help_texts
    from cogs.shared.messages import format_failure
    from domain.errors import fail

    repos, _chan, _guild, cog, now = setup
    monkeypatch.setattr(co, "DAILY_GRANT", 0)
    repos.company.company_found(U, "帝愛商事", "mine", now[0])
    now[0] += DAY / 2
    repos.company.company_get(U, now[0])
    with repos.db.tx():
        repos.bank.house_pay_for(0, repos.bank.house_balance_for(0) - 100)
    panel = views.CompanyPanel(cog._company, U, 0)
    assert any(f.name == "📦 帝愛物産の買取予算" for f in panel.embed().fields)

    it = _It(U)
    asyncio.run(button(panel, "出荷").callback(as_interaction(it)))
    assert "帝愛物産の買取予算が足りず" in it.edited[0]["embed"].description
    assert "帝愛物産の買取予算（買取プールと、今日の買取枠）" in format_failure(fail("company_no_budget"))
    company_help = "\n".join(line for _, lines in help_texts.PAGES["company"].sections for line in lines)
    assert "帝愛物産の買取プール" in company_help and "胴元の口座" not in company_help


# ------------------------------ 会社からの発信（お知らせ IR・決算速報） ------------------------------ #
def _panel_with_ir_body(cog, body):
    panel = views.CompanyPanel(cog._company, U, 0, cog._broadcaster)
    it = _It(U)
    asyncio.run(button(panel, "お知らせ").callback(as_interaction(it)))
    modal = it.modals[0]
    modal.body._value = body
    return panel, modal


def _texts(embed):
    return " ".join([embed.title or "", embed.description or ""] + [f"{f.name} {f.value}" for f in embed.fields])


def kind_text(kind):
    return co.KIND_NAMES[kind]


def test_panel_ir_posts_to_the_announce_channel_and_charges_the_fee_once_a_day(setup):
    repos, chan, guild, cog, now = setup
    repos.company.company_found(U, "帝愛商事", "mine", now[0])
    funds = repos.company.company_get(U, now[0])["funds"]
    panel, modal = _panel_with_ir_body(cog, "  新製品を出します  ")
    it = _It(U)
    it.guild = guild
    asyncio.run(modal.on_submit(as_interaction(it)))
    assert "告知チャンネルに出しました" in it.edited[0]["embed"].description
    posted = chan.sent[-1]
    text = _texts(posted["embed"])
    assert "帝愛商事" in text and "新製品を出します" in text and "Lv1" in text and kind_text("mine") in text
    assert posted["allowed_mentions"].everyone is False and posted["allowed_mentions"].users is False
    assert repos.company.company_get(U, now[0])["funds"] == funds - co.IR_FEE
    ir_button = button(panel, "お知らせ")
    assert isinstance(ir_button, discord.ui.Button) and ir_button.disabled  # 今日はもう出した
    # 1日1回: 2回目は投稿もせず、資金も引かない
    _, modal2 = _panel_with_ir_body(cog, "二回目")
    it2 = _It(U)
    it2.guild = guild
    asyncio.run(modal2.on_submit(as_interaction(it2)))
    assert "1日1回" in it2.sent[0]["embed"].description and len(chan.sent) == 1
    assert repos.company.company_get(U, now[0])["funds"] == funds - co.IR_FEE


def test_panel_ir_refuses_without_channel_short_funds_or_long_body_and_keeps_funds(setup):
    repos, chan, guild, cog, now = setup
    repos.company.company_found(U, "帝愛商事", "mine", now[0])
    funds = repos.company.company_get(U, now[0])["funds"]
    no_channel = SimpleNamespace(id=0, me=object(), system_channel=None, get_channel=lambda cid: None, name="g")
    _, modal = _panel_with_ir_body(cog, "お知らせ")
    it = _It(U)
    it.guild = no_channel
    asyncio.run(modal.on_submit(as_interaction(it)))
    assert "告知チャンネルが未設定" in it.sent[0]["embed"].description
    ok, too_long = asyncio.run(cog._broadcaster.publish_ir(guild, 0, U, "あ" * (co.IR_BODY_MAX + 1)))
    assert not ok and too_long.code == "company_ir_body_too_long"
    assert chan.sent == [] and repos.company.company_get(U, now[0])["funds"] == funds
    repos.company.company_withdraw(U, None, now[0])
    ok, short = asyncio.run(cog._broadcaster.publish_ir(guild, 0, U, "お知らせ"))
    assert not ok and short.code == "company_funds_short" and chan.sent == []


def test_panel_flash_toggle_and_daily_closing_flash_without_private_numbers(setup):
    repos, chan, guild, cog, now = setup
    repos.company.company_found(U, "帝愛商事", "mine", now[0])
    panel = views.CompanyPanel(cog._company, U, 0, cog._broadcaster)
    fields = {f.name: f.value for f in panel.embed().fields}
    assert "決算速報: **オフ**" in must(fields["📣 会社からの発信"])
    stranger = _It(2)
    assert asyncio.run(panel.interaction_check(as_interaction(stranger))) is False  # 本人以外は押せない
    assert repos.company.company_get(U, now[0])["flash_on"] == 0

    it = _It(U)
    asyncio.run(button(panel, "決算速報をオンにする").callback(as_interaction(it)))
    assert "オンにしました" in it.edited[0]["embed"].description
    assert repos.company.company_get(U, now[0])["flash_on"] == 1
    assert button(panel, "決算速報をオフにする")
    fields = {f.name: f.value for f in it.edited[0]["embed"].fields}
    assert "決算速報: **オン**" in must(fields["📣 会社からの発信"])

    now[0] += DAY / 4
    repos.company.company_ship(U, now[0])
    now[0] += DAY
    asyncio.run(cog.run_once())
    flashes = [s for s in chan.sent if "決算速報" in (s["embed"].title or "")]
    assert len(flashes) == 1
    embed = flashes[0]["embed"]
    names = {f.name for f in embed.fields}
    assert names == {"売上", "純益", "配当率"} and "帝愛商事" in must(embed.description)
    c = repos.company.company_get(U, now[0])
    text = _texts(embed)
    assert "会社資金" not in text and "在庫" not in text and f"{c['funds']:,}" not in text
    assert flashes[0]["allowed_mentions"].users is False
    asyncio.run(cog.run_once())
    assert len([s for s in chan.sent if "決算速報" in (s["embed"].title or "")]) == 1  # 二重投稿しない

    # 増築の速報もオンのときだけ
    with repos.db.tx():
        repos.db.conn.execute("UPDATE companies SET funds = funds + 1000000 WHERE guild_id=0 AND user_id=?", (U,))
    it = _It(U)
    it.guild = guild
    asyncio.run(button(panel, "増築").callback(as_interaction(it)))
    assert "増築速報" in chan.sent[-1]["embed"].title
    sent = len(chan.sent)
    it = _It(U)
    asyncio.run(button(panel, "決算速報をオフにする").callback(as_interaction(it)))
    assert repos.company.company_get(U, now[0])["flash_on"] == 0
    it = _It(U)
    it.guild = guild
    asyncio.run(button(panel, "増築").callback(as_interaction(it)))
    now[0] += DAY
    asyncio.run(cog.run_once())
    assert len(chan.sent) == sent  # オフなら、増築も決算も出さない


def test_dividend_flash_only_when_on(setup):
    repos, chan, guild, cog, now = setup
    repos.company.company_found(U, "帝愛商事", "mine", now[0])
    it = _It(U)
    it.guild = guild
    asyncio.run(cog.dividend.callback(cog, it, 20))
    assert chan.sent == []
    cog._company.set_flash(0, U, True)
    it = _It(U)
    it.guild = guild
    asyncio.run(cog.dividend.callback(cog, it, 30))
    assert "配当率変更" in chan.sent[-1]["embed"].title and "30%" in chan.sent[-1]["embed"].description
