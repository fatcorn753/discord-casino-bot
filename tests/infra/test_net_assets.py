"""貸借対照表（B/S）の純資産: 馬・持ち物・発掘品・競りの預かり・貸し借りまで数える。"""

import time

import pytest

from cogs.shared import ranking
from domain import horse as horse_mod
from domain import shop
from infra.db.repositories import open_repositories
from tests.fakes import invoke, must
from tests.support import insert_test_loan, make_ranking_repos, set_test_balance, set_test_debt

pytestmark = pytest.mark.real_scope

G = 10
A, B = 1, 2


@pytest.fixture
def eco(tmp_path):
    e = open_repositories(str(tmp_path / "t.db"), strict=True).for_guild(G)
    for uid in (A, B):
        e.wallet.balance(uid)
        set_test_balance(e, uid, 1000)
    e.db.conn.commit()
    return e


def give(eco, uid, item, qty=1):
    eco.db.conn.execute(
        "INSERT INTO inventory (guild_id, user_id, item_id, qty) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(guild_id, user_id, item_id) DO UPDATE SET qty = qty + excluded.qty",
        (eco.wallet._g(), uid, item, qty),
    )
    eco.db.conn.commit()


def parts(eco, uid):
    return next(p for u, _t, p in eco.assets.net_assets() if u == uid)


def test_items_count_at_price_and_relics_at_their_value(eco):
    card = next(i for i in shop.CATALOG if i.kind == shop.CARD_COLOR and not i.limited and i.price > 0)
    relic, value = next(iter(shop.RELIC_VALUE.items()))
    give(eco, A, card.id)
    give(eco, A, relic, 2)
    p = parts(eco, A)
    assert p["items"] == card.price and p["relics"] == value * 2 and p["cash"] == 1000
    assert parts(eco, B)["items"] == 0


def test_horse_is_worth_price_plus_retire_value_and_stays_while_listed(eco):
    cur = eco.db.conn.execute(
        "INSERT INTO horses (guild_id, status, name, coat, silks, speed, stamina, power, guts, races, wins, places, created) "
        "VALUES (?, 'owned', 'h', 'c', 's', 50, 50, 50, 50, 10, 2, 4, 0)",
        (G,),
    )
    hid = cur.lastrowid
    eco.db.conn.execute("INSERT INTO horse_ownership (horse_id, guild_id, owner_id) VALUES (?, ?, ?)", (hid, G, A))
    eco.db.conn.commit()
    want = max(0, eco.horses.HORSE_PRICE + horse_mod.retire_value(10, 2, 4))
    assert parts(eco, A)["horses"] == want
    eco.db.conn.execute("UPDATE horses SET status='escrow' WHERE id=?", (hid,))  # 出品中の預かり
    eco.db.conn.execute("DELETE FROM horse_ownership WHERE horse_id=?", (hid,))
    cur = eco.db.conn.execute(
        "INSERT INTO market_listings (guild_id, seller_id, kind, ref, qty, mode, price, created, end_at) "
        "VALUES (?, ?, 'horse', ?, 1, 'auction', 100, 0, 9)",
        (G, A, str(hid)),
    )
    eco.db.conn.execute(
        "INSERT INTO market_auction_bids (listing_id, bidder_id, amount) VALUES (?, ?, 300)", (cur.lastrowid, B)
    )
    eco.db.conn.commit()
    assert parts(eco, A)["horses"] == want  # 出品中も持ち主のもの
    assert parts(eco, B)["escrow"] == 300  # 入札中のお金は入札した人のもの


def test_loans_are_split_into_lent_asset_and_owed_liability(eco):
    insert_test_loan(eco, A, B, 1000, guild_id=G, term_days=7, accepted_at=time.time(), due=time.time() + 86400)
    eco.db.conn.commit()
    # 期間7日 > 3日なので固定資産（長期貸付金）／固定負債（長期借入金）側に集計される
    assert parts(eco, A)["loans_lent_long"] == 1000 and parts(eco, B)["loans_owed_long"] == -1000


def test_loans_split_at_3_days_into_liquid_short_and_fixed_long_or_overdue(eco):
    """3日以下の正常な貸借は流動（短期貸付金／短期借入金）、3日超と延滞中は固定（長期・延滞）。運転資本は流動資産 − 流動負債。"""
    from domain.types import asset_groups

    now = time.time()
    insert_test_loan(eco, A, B, 1000, guild_id=G, term_days=3, accepted_at=now, due=now + 3 * 86400)  # 3日: 流動
    insert_test_loan(eco, A, B, 2000, guild_id=G, term_days=4, accepted_at=now, due=now + 4 * 86400)  # 3日超: 固定
    insert_test_loan(
        eco, A, B, 4000, guild_id=G, term_days=1, status="overdue", accepted_at=now, due=now + 86400
    )  # 延滞: 固定
    eco.db.conn.commit()
    p_a = parts(eco, A)
    assert p_a["loans_lent_short"] == 1000 and p_a["loans_lent_long"] == 2000 + 4000
    p_b = parts(eco, B)
    assert p_b["loans_owed_short"] == -1000 and p_b["loans_owed_long"] == -(2000 + 4000)
    g_a = asset_groups(p_a)
    assert g_a["liquid"] == 1000 + 1000  # 現金 1,000 + 短期貸付金 1,000
    assert g_a["fixed"] == 6000
    assert g_a["net"] == sum(p_a.values()) == g_a["liquid"] + g_a["fixed"] - g_a["liabilities"]
    g_b = asset_groups(p_b)
    assert g_b["current_liabilities"] == 1000 and g_b["fixed_liabilities"] == 6000
    assert g_b["liabilities"] == 7000
    assert g_b["liquid_net"] == g_b["liquid"] - 1000  # 固定負債（長期・延滞）は運転資本から引かない
    assert g_b["net"] == sum(p_b.values()) == g_b["liquid"] + g_b["fixed"] - g_b["liabilities"]


def test_net_ranking_and_bs_embeds(eco):
    from cogs.economy.financials import bs_embed

    relic = next(iter(shop.RELIC_VALUE))
    give(eco, B, relic, 3)
    assert eco.assets.net_top(2)[0][1] == B
    assert eco.assets.net_rank_of(A) == (2, 1000, 2)
    repos = make_ranking_repos(eco)
    text = must(ranking.build_embed(repos, None, "t", A).description)
    assert text.index(f"<@{B}>") < text.index(f"<@{A}>")
    d = bs_embed(repos, B, "b").description
    assert "発掘品" in must(d) and "総資産" in must(d)


def test_bs_embed_shows_company_funds_build_cost_and_stakes_only_when_staked(eco):
    """出資を受けた社長の「会社」の行には、内訳（会社資金＋建設費−出資）が付く。出資がなければ1つの数字のまま。"""
    from cogs.economy.financials import bs_embed

    owner, investor = A, B
    now = 1_700_000_000.0
    for uid in (owner, investor):
        eco.wallet.credit(uid, 1_000_000, "テスト")
    assert eco.company.company_found(owner, "テスト商事", "mine", now)[0]
    repos = make_ranking_repos(eco)
    plain = must(bs_embed(repos, owner, "o").description)
    assert "会社（会社資金＋事業所の建設費）" in plain and "└" not in plain
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO company_stakes (guild_id, owner_id, investor_id, amount) VALUES (?, ?, ?, ?)",
            (G, owner, investor, 50_000),
        )
        eco.db.conn.execute("UPDATE companies SET funds = funds + ? WHERE guild_id=? AND user_id=?", (50_000, G, owner))
    from domain import company as co

    text = must(bs_embed(repos, owner, "o").description)
    want_funds = co.INITIAL_CAPITAL + 50_000
    want_inv = co.invested(1)
    assert f"└ 会社資金 {want_funds:,}" in text and f"建設費 {want_inv:,}" in text and "出資の合計 50,000" in text
    assert "└ 他社への出資 50,000" in must(bs_embed(repos, investor, "i").description)


def test_ranking_view_switches_through_the_4_tabs(eco):
    import asyncio
    from types import SimpleNamespace

    import discord

    from cogs.economy.cog import RankingView

    seen = []

    class Resp:
        async def defer(self):
            pass

    async def edit(**kw):
        seen.append(kw["embed"].title)

    it = SimpleNamespace(user=SimpleNamespace(id=A), response=Resp(), edit_original_response=edit)
    view = RankingView(make_ranking_repos(eco), A, G)

    async def go():
        await invoke(view.gross, it)
        await invoke(view.liquid, it)
        await invoke(view.liquid_net, it)
        await invoke(view.net, it)

    asyncio.run(go())
    assert "総資産" in seen[0] and "流動資産" in seen[1] and "運転資本" in seen[2] and "純資産" in seen[3]
    assert view.net.style == discord.ButtonStyle.primary  # 最後に押した純資産タブだけが primary
    assert view.gross.style == discord.ButtonStyle.secondary
    assert view.liquid.style == discord.ButtonStyle.secondary
    assert view.liquid_net.style == discord.ButtonStyle.secondary
    assert "純資産" in must(view.embed("net").title)  # 既定タブは純資産


def test_ranking_view_mine_button_opens_financial_statements_view(eco):
    """#276: ランキング画面の「自分の財務」ボタンは ephemeral で FinancialStatementsView（B/S）を開く。"""
    import asyncio
    from types import SimpleNamespace

    from cogs.economy.cog import RankingView
    from cogs.economy.financials import FinancialStatementsView
    from tests.support import make_test_bot

    bot = make_test_bot(repos=eco)
    sent = []

    class Resp:
        async def send_message(self, **kw):
            sent.append(kw)

    it = SimpleNamespace(user=SimpleNamespace(id=A, display_name="Aさん"), response=Resp())
    view = RankingView(bot.services.ranking, A, G, bot.services.financials)
    asyncio.run(invoke(view.mine, it))
    assert len(sent) == 1
    assert sent[0]["ephemeral"] is True
    assert isinstance(sent[0]["view"], FinancialStatementsView)
    assert "貸借対照表（B/S）" in sent[0]["embed"].title


def test_labor_tool_upgrades_count_toward_assets(eco):
    from domain import labor as lab

    eco.db.conn.execute(
        "INSERT INTO labor_upgrades (guild_id, user_id, pick, glove, dorm) VALUES (?, ?, 2, 1, 1) "
        "ON CONFLICT(guild_id, user_id) DO UPDATE SET pick=excluded.pick, glove=excluded.glove, dorm=excluded.dorm",
        (G, A),
    )
    eco.db.conn.commit()
    want = lab.upgrade_spent(2) + lab.upgrade_spent(1) + lab.dorm_spent(1)
    assert want > 0
    assert parts(eco, A)["tools"] == want
    assert parts(eco, B)["tools"] == 0


def test_debt_is_a_separate_liability_from_cash(eco):
    set_test_debt(eco, A, 300, guild_id=G)
    eco.db.conn.commit()
    p = parts(eco, A)
    assert p["cash"] == 1000 and p["debt"] == -300  # 現金は借金を引かず、借金は別の負債項目になる


def test_asset_groups_match_gross_minus_liabilities_equals_net(eco):
    from domain.types import asset_groups

    set_test_balance(eco, A, 1000, guild_id=G)
    set_test_debt(eco, A, 400, guild_id=G)
    insert_test_loan(eco, B, A, 500, guild_id=G, term_days=7, accepted_at=time.time(), due=time.time() + 86400)
    eco.db.conn.commit()
    p = parts(eco, A)
    g = asset_groups(p)
    assert g["gross"] - g["liabilities"] == g["net"]
    assert g["liabilities"] == 400 + 500  # 帝愛への借金 + 借りている貸付
    assert g["net"] == sum(p.values())


def test_gross_and_net_rankings_differ_by_liabilities(eco):
    # A は借金 900 で総資産 1,900・純資産 1,000、B は借金なしで 1,500。総資産では A、純資産では B が上
    set_test_balance(eco, A, 1900, guild_id=G)
    set_test_debt(eco, A, 900, guild_id=G)
    set_test_balance(eco, B, 1500, guild_id=G)
    eco.db.conn.commit()
    repos = make_ranking_repos(eco)
    assert [(u, t) for u, t, _g in repos.ranked_assets("gross")] == [(A, 1900), (B, 1500)]
    assert [(u, t) for u, t, _g in repos.ranked_assets("net")] == [(B, 1500), (A, 1000)]
    net = must(ranking.build_embed(repos, None, "t").description)
    gross = must(ranking.build_embed(repos, None, "t", measure="gross").description)
    assert net.index(f"<@{B}>") < net.index(f"<@{A}>") and gross.index(f"<@{A}>") < gross.index(f"<@{B}>")
    assert "**1,000ペリカ**（流動 1,900・負債 900）" in net  # 区分の小計が、内訳を開かずに見える
    assert (
        "**1,900ペリカ**" in gross and "1,900・負債" not in gross
    )  # 総資産には負債を出さない（流動と同額なので括弧ごと省く）


def test_balance_card_shows_bs_groups_and_net_rank(tmp_path):
    import asyncio
    from types import SimpleNamespace

    from cogs.economy.cog import EconomyCog
    from tests.support import make_economy_cog, make_test_bot

    repos = open_repositories(str(tmp_path / "t.db"), strict=True)
    a = repos.for_guild(G)
    for uid, bal, debt in ((A, 1900, 900), (B, 1600, 0)):
        a.wallet.balance(uid)
        set_test_balance(a, uid, bal, guild_id=G)
        set_test_debt(a, uid, debt, guild_id=G)
    relic = next(iter(shop.RELIC_VALUE))
    give(a, A, relic)
    a.db.conn.commit()
    cog = make_economy_cog(make_test_bot(repos=repos))
    sent = []

    async def send(*args, **kw):
        sent.append(kw)

    member = SimpleNamespace(id=A, display_name="a", display_avatar=SimpleNamespace(url="https://example.com/a.png"))
    it = SimpleNamespace(user=member, guild=SimpleNamespace(id=G), response=SimpleNamespace(send_message=send))
    asyncio.run(invoke(EconomyCog.balance, cog, it, None))
    fields = {f.name: f.value for f in sent[0]["embed"].fields}
    bs = fields["🧾 資産（貸借対照表）"]
    worth = shop.RELIC_VALUE[relic]
    assert f"固定資産 {worth:,}ペリカ" in bs and f"負債 {900:,}ペリカ" in bs
    assert f"純資産 {1000 + worth:,}ペリカ" in bs
    want_rank = 1 if 1000 + worth > 1600 else 2
    assert fields["このサーバーでの順位（純資産）"] == f"{want_rank}位 / 2人"


def test_net_ranking_counts_unbooked_debt_interest(eco):
    from domain import teiai

    two_days_ago = time.time() - 2 * 86400 - 60
    set_test_debt(eco, A, 1000, interest_at=two_days_ago, guild_id=G)
    eco.db.conn.commit()
    want = 1000 + teiai.compound_debt_interest(1000, 1000, 2)  # 2日分の日次複利トイチが、負債に入ってから並ぶ
    (_uid, _net, g) = next(t for t in make_ranking_repos(eco).ranked_assets("net") if t[0] == A)
    assert g["liabilities"] == want


def test_liquid_ranking_leaves_out_fixed_assets(eco):
    # B は発掘品（固定資産）で純資産が上、流動資産（現金）だけなら同額で、ユーザーID順に A が上
    relic = next(iter(shop.RELIC_VALUE))
    give(eco, B, relic)
    repos = make_ranking_repos(eco)
    assert [u for u, _t, _g in repos.ranked_assets("net")] == [B, A]
    assert [(u, t) for u, t, _g in repos.ranked_assets("liquid_net")] == [(A, 1000), (B, 1000)]
    text = must(ranking.build_embed(repos, None, "t", measure="liquid_net").description)
    assert text.index(f"<@{A}>") < text.index(f"<@{B}>") and "**1,000ペリカ**" in text


def test_wealthy_follows_the_balance_sheet_net_assets(eco):
    """富豪の判定は B/S の純資産と同じ。持ち物は数え、個人からの借入は引く。"""
    from domain import teiai

    card = next(i for i in shop.CATALOG if i.kind == shop.CARD_COLOR and not i.limited and i.price > 0)
    set_test_balance(eco, A, teiai.WEALTHY_ASSETS - card.price + 1)
    eco.db.conn.commit()
    assert A not in eco.wallet.wealthy_ids()  # 現金だけでは 1 ペリカ足りない
    give(eco, A, card.id)  # 持ち物の買値ぶんが純資産に入り、富豪になる
    assert A in eco.wallet.wealthy_ids()
    net = next(t for u, t, _p in eco.assets.net_assets() if u == A)
    assert net >= teiai.WEALTHY_ASSETS


def test_liquid_net_ranking_puts_debtors_below_and_hides_duplicates(eco):
    # A は現金 1,900・借金 900（グロス流動 1,900）、B は借金なしで現金 1,500。運転資本では B が上
    set_test_balance(eco, A, 1900, guild_id=G)
    set_test_debt(eco, A, 900, guild_id=G)
    set_test_balance(eco, B, 1500, guild_id=G)
    eco.db.conn.commit()
    repos = make_ranking_repos(eco)
    assert [(u, t) for u, t, _g in repos.ranked_assets("liquid_net")] == [(B, 1500), (A, 1000)]
    text = must(ranking.build_embed(repos, None, "t", measure="liquid_net").description)
    assert text.index(f"<@{B}>") < text.index(f"<@{A}>")
    assert "**1,000ペリカ**（流動 1,900・流動負債 900）" in text  # 主数値は運転資本。括弧は流動・流動負債のみ
    assert "固定" not in text
    assert (
        "**1,500ペリカ**\n" in text + "\n" and "**1,500ペリカ**（" not in text
    )  # 負債なしは主数値と重複するので括弧なし


def test_liquid_net_can_be_negative_when_debt_exceeds_liquid(eco):
    set_test_balance(eco, A, 100, guild_id=G)
    set_test_debt(eco, A, 400, guild_id=G)
    eco.db.conn.commit()
    ranked = make_ranking_repos(eco).ranked_assets("liquid_net")
    assert ranked[-1][0] == A and ranked[-1][1] == -300


def test_liquid_tab_ranks_by_liquid_and_hides_the_liquid_subtotal(eco):
    # A は現金 1,900・借金 900・発掘品（固定資産）あり、B は現金 1,500 のみ。流動資産タブでは A が上
    relic, value = next(iter(shop.RELIC_VALUE.items()))
    give(eco, A, relic)
    set_test_balance(eco, A, 1900, guild_id=G)
    set_test_debt(eco, A, 900, guild_id=G)
    set_test_balance(eco, B, 1500, guild_id=G)
    eco.db.conn.commit()
    repos = make_ranking_repos(eco)
    assert [(u, t) for u, t, _g in repos.ranked_assets("liquid")] == [(A, 1900), (B, 1500)]
    text = must(ranking.build_embed(repos, None, "t", measure="liquid").description)
    assert text.index(f"<@{A}>") < text.index(f"<@{B}>")
    assert f"**1,900ペリカ**（固定 {value:,}・負債 900）" in text  # 流動は主数値と重複するので括弧に出さない
    assert "流動" not in text
    assert "**1,500ペリカ**\n" in text + "\n"  # B は固定も負債もないので括弧ごと出ない


def test_groups_text_suppresses_subtotals_that_duplicate_the_main_value():
    from cogs.shared.ranking import _groups_text

    g = {
        "liquid": 1900,
        "fixed": 0,
        "gross": 1900,
        "current_liabilities": 900,
        "fixed_liabilities": 0,
        "liabilities": 900,
        "liquid_net": 1000,
        "net": 1000,
    }
    assert _groups_text(g, "net") == "（流動 1,900・負債 900）"
    assert _groups_text(g, "gross") == ""  # 流動だけで総資産と同額なので重複
    assert _groups_text(g, "liquid") == "（負債 900）"  # 流動は主数値なので出さず、固定・負債だけ出す
    assert _groups_text(g, "liquid_net") == "（流動 1,900・流動負債 900）"
    only_liquid = {
        "liquid": 1500,
        "fixed": 0,
        "gross": 1500,
        "current_liabilities": 0,
        "fixed_liabilities": 0,
        "liabilities": 0,
        "liquid_net": 1500,
        "net": 1500,
    }
    assert _groups_text(only_liquid, "net") == ""  # 流動だけで純資産と同額なので重複
    assert _groups_text(only_liquid, "gross") == ""
    assert _groups_text(only_liquid, "liquid") == ""
    assert _groups_text(only_liquid, "liquid_net") == ""
