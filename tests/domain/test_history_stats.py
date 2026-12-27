"""履歴の1ゲーム1行表示、成績（勝率・損益）、売るの半分/全部、チンチロ・BJ の「もう一度」。"""

import asyncio
import datetime
from types import SimpleNamespace

import pytest

from cogs.economy.cog import EconomyCog
from cogs.market import orders
from cogs.shared.messages import format_history
from domain.types import DAILY_BASE, DAILY_STREAK_BONUS, INITIAL_BALANCE
from infra.db.repositories import open_repositories
from tests.fakes import as_interaction, invoke, must
from tests.support import make_economy_cog, make_market_cog, make_ranking_repos, make_test_bot

pytestmark = pytest.mark.real_scope

G, U = 10, 1


def run(coro):
    return asyncio.run(coro)


def row(delta, reason, bal, ts=1_000_000):
    return {"delta": delta, "reason": reason, "balance_after": bal, "ts": ts}


# ----------------------------- 履歴 ----------------------------- #
def test_one_game_is_one_line_with_net_and_final_balance():
    rows = [row(95 + 100, "払い戻し:コイン", 3195), row(-100, "賭け:コイン", 3000)]  # 新しい順
    lines = format_history(rows)
    assert len(lines) == 1 and "コイン 賭100" in lines[0] and "**+95**" in lines[0] and "3,195ペリカ" in lines[0]


def test_losing_game_without_payout_row_and_double_down_and_penalty():
    assert format_history([row(-100, "賭け:コイン", 2900)])[0].count("**-100**") == 1
    bj = [
        row(400, "払い戻し:ブラックジャック", 3400),
        row(-200, "追加の賭け:ブラックジャック", 3000),
        row(-200, "賭け:ブラックジャック", 3200),
    ]
    line = format_history(bj)[0]
    assert "賭400" in line and "**+0**" in line  # 賭け金は追加分も合計、損益は差し引き
    chin = [row(-300, "追加の支払い:チンチロ", 2400), row(-100, "賭け:チンチロ", 2700)]
    line = format_history(chin)[0]
    assert "賭100" in line and "**-400**" in line and len(format_history(chin)) == 1


def test_transfers_show_the_person_and_other_rows_are_kept():
    rows = [row(-1100, "送金（送）→42", 1900), row(500, "送金（受）←7", 3000), row(1000, "デイリーボーナス", 2500)]
    lines = format_history(rows)
    assert "送金 → <@42>" in lines[0] and "送金 ← <@7>" in lines[1] and "デイリーボーナス" in lines[2]


def test_margin_interest_is_one_line_a_day_and_does_not_split_a_game():
    memo = "帝愛の信用金利（空売り TEIO重工）担保から-"
    rows = [
        row(0, memo + "1,000", 3195, ts=1_090_000),  # 次の日
        row(195, "払い戻し:コイン", 3195, ts=1_003_000),
        row(0, memo + "10", 3000, ts=1_002_000),  # 賭けと払い戻しの間
        row(-100, "賭け:コイン", 3000, ts=1_001_000),
        row(0, memo + "10", 3100, ts=1_000_000),
    ]
    lines = format_history(rows)
    assert len(lines) == 3
    assert "担保から **-1,000**" in lines[0]
    assert "コイン 賭100" in lines[1] and "**+95**" in lines[1]
    assert "担保から **-20**" in lines[2] and "+0" not in "".join(lines)


def test_consecutive_games_do_not_merge_and_limit_applies():
    rows = []
    for i in range(20):
        rows += [row(100, "払い戻し:コイン", 1000 + i), row(-50, "賭け:コイン", 900 + i)]
    assert len(format_history(rows, 12)) == 12 and all(
        line.count("コイン 賭50") == 1 for line in format_history(rows, 12)
    )


def test_history_command_shows_merged_lines(tmp_path):
    eco = open_repositories(str(tmp_path / "t.db"), strict=True)
    a = eco.for_guild(G)
    esc = a.escrow.place_bet(U, 100, "コイン")
    a.escrow.settle(must(esc), 195, "コイン")
    bot = make_test_bot(repos=eco)
    cog = make_economy_cog(bot)
    sent = []

    class It:
        user = SimpleNamespace(id=U)
        guild = SimpleNamespace(id=G)
        response = SimpleNamespace(send_message=None)

    it = It()

    async def send(*a, **kw):
        sent.append(kw)

    it.response = SimpleNamespace(send_message=send)
    run(invoke(EconomyCog.history, cog, it))
    text = sent[0]["embed"].description
    assert "コイン 賭100" in text and "**+95**" in text and "賭け:" not in text


# ----------------------------- 成績 ----------------------------- #
def test_play_summary_counts_plays_wins_net_and_best_streak(tmp_path):
    a = open_repositories(str(tmp_path / "t.db"), strict=True).for_guild(G)
    day = datetime.date(2026, 10, 30)
    for net in (100, 100, -100, 0, 50):
        a.records.record_play(U, "コイン", 100, net, day)
    s = a.records.play_summary(U)
    assert s == {"plays": 5, "wins": 3, "net_total": 150, "best_streak": 2}
    assert a.records.play_summary(999) == {"plays": 0, "wins": 0, "net_total": 0, "best_streak": 0}


def test_balance_card_shows_win_rate_profit_and_best_streak(tmp_path):
    eco = open_repositories(str(tmp_path / "t.db"), strict=True)
    a = eco.for_guild(G)
    day = datetime.date(2026, 10, 30)
    a.wallet.balance(U)
    for net in (100, 100, -100, 100):
        a.records.record_play(U, "コイン", 100, net, day)
    bot = make_test_bot(repos=eco)
    cog = make_economy_cog(bot)
    sent = []

    async def send(*args, **kw):
        sent.append(kw)

    member = SimpleNamespace(
        id=U, display_name="テスト", display_avatar=SimpleNamespace(url="https://example.com/a.png")
    )
    it = SimpleNamespace(user=member, guild=SimpleNamespace(id=G), response=SimpleNamespace(send_message=send))
    run(invoke(EconomyCog.balance, cog, it, None))
    fields = {f.name: f.value for f in sent[0]["embed"].fields}
    assert fields["勝率"] == "75%（4戦）" and fields["ゲームの損益"] == "+200ペリカ" and fields["最大連勝"] == "2連勝"
    assert fields["連続ログイン"] == "まだ受け取っていません"


# ----------------------------- 売る: 半分/全部 ----------------------------- #
class It:
    def __init__(self):
        self.user = SimpleNamespace(id=U, display_name="テスト")
        self.guild = SimpleNamespace(id=G)
        self.guild_id = G
        self.sent = []
        self.response = SimpleNamespace(send_message=self._send, defer=self._defer)
        self.followup = SimpleNamespace(send=self._send)

    async def _send(self, *a, **kw):
        self.sent.append(kw)

    async def _defer(self, **kw):
        return None


@pytest.fixture
def cog(tmp_path):
    bot = make_test_bot(str(tmp_path / "t.db"), strict=True)
    c = make_market_cog(bot)
    c._market_svc.latest_price()
    return c


def test_sell_half_then_all(cog):
    run(orders.buy_spot(cog, as_interaction(It()), "cs", 2_000))
    have = cog.bot.repos.for_guild(G).crypto.crypto_holding(U)[0]
    run(orders.sell_spot(cog, as_interaction(It()), "cs", 50))
    assert cog.bot.repos.for_guild(G).crypto.crypto_holding(U)[0] == have - have // 2
    run(orders.sell_spot(cog, as_interaction(It()), "cs", 100))
    assert cog.bot.repos.for_guild(G).crypto.crypto_holding(U) == (0, 0)


# ----------------------------- 総資産ランキング ----------------------------- #
def test_ranking_counts_crypto_value_so_buying_does_not_drop_the_rank(tmp_path):
    eco = open_repositories(str(tmp_path / "t.db"), strict=True)
    a = eco.for_guild(G)
    eco.market.market_set(1.0, 1000.0, 0)
    a.wallet.credit(1, 10_000 - INITIAL_BALANCE, "テスト")  # 現金 10,000
    a.wallet.credit(2, 8_000 - INITIAL_BALANCE, "テスト")  # 現金 8,000
    assert [u for _, u, _ in a.wallet.top(10)] == [1, 2]
    a.crypto.crypto_buy(1, 9_000, 1000.0)  # 1番の人が、ほぼ全額をトークンに替える
    assert [(r, u) for r, u, _ in a.wallet.top(10)] == [(1, 1), (2, 2)]  # 順位は変わらない
    assert (
        a.wallet.top(10)[0][2] == 10_000 and must(a.wallet.rank_of(1))[1] == 10_000
    )  # 総資産は売買前と同じ（手数料なし）
    eco.market.market_set(2.0, 1500.0, 0)  # 価格が上がれば、総資産も増える
    assert a.wallet.top(10)[0][2] > 10_000
    eco.market.market_set(3.0, 100.0, 0)  # 暴落すれば、順位も下がる
    assert [u for _, u, _ in a.wallet.top(10)] == [2, 1]


def test_ranking_embed_shows_total_and_bs_groups(tmp_path):
    from cogs.shared import ranking
    from tests.support import set_test_debt

    eco = open_repositories(str(tmp_path / "t.db"), strict=True)
    a = eco.for_guild(G)
    eco.market.market_set(1.0, 1000.0, 0)
    a.wallet.credit(1, 3_000 - INITIAL_BALANCE, "テスト")  # 現金 3,000
    a.crypto.crypto_buy(1, 2_000, 1000.0)
    text = ranking.build_embed(make_ranking_repos(a), None, "t").description
    assert "3,000ペリカ**" in must(text)  # 株式の時価を含めた純資産が主数値に出る
    assert "（流動 3,000）" not in must(text)  # 主数値と同額の小計は重複なので括弧に出さない
    set_test_debt(a, 1, 500, guild_id=G)
    a.db.conn.commit()
    text = ranking.build_embed(make_ranking_repos(a), None, "t").description
    assert "2,500ペリカ**（流動 3,000・負債 500）" in must(text)  # 借金があると主数値が下がり、区分の小計が括弧に出る


def test_daily_every_6_hours_and_next_time_is_stated(tmp_path, monkeypatch):
    import datetime as dt

    from cogs.economy import cog as economy_cog

    assert DAILY_BASE == 100 and economy_cog.DAILY_SLOT_HOURS == 6
    bot = make_test_bot(str(tmp_path / "t.db"), strict=True)
    clock = {"now": dt.datetime(2026, 10, 30, 7, 30, tzinfo=dt.timezone(dt.timedelta(hours=9)))}
    monkeypatch.setattr(bot.services.clock, "now", lambda: clock["now"])
    cog = make_economy_cog(bot)
    sent = []

    async def send(*a, **kw):
        sent.append(kw)

    it = SimpleNamespace(
        user=SimpleNamespace(id=U), guild=SimpleNamespace(id=G), response=SimpleNamespace(send_message=send)
    )
    run(invoke(EconomyCog.daily, cog, it))  # 7:30（6時〜の時間帯）
    first = sent[-1]["embed"].description
    assert f"+{DAILY_BASE:,}ペリカ" in first and "12:00（日本時間）" in first
    run(invoke(EconomyCog.daily, cog, it))  # 同じ時間帯は受け取れない
    assert "まだ受け取れません" in sent[-1]["embed"].title and "12:00（日本時間）" in sent[-1]["embed"].description
    clock["now"] = clock["now"].replace(hour=12, minute=0)
    run(invoke(EconomyCog.daily, cog, it))  # 12:00になれば、また受け取れる
    assert (
        f"+{DAILY_BASE:,}ペリカ" in sent[-1]["embed"].description
        and "18:00（日本時間）" in sent[-1]["embed"].description
    )
    clock["now"] = clock["now"].replace(hour=18, minute=59)
    run(invoke(EconomyCog.daily, cog, it))
    assert "0:00（日本時間）" in sent[-1]["embed"].description  # 18時の次は、翌日の0:00


def test_daily_slots_in_economy_keep_streak_by_day(tmp_path):
    import datetime as dt

    a = open_repositories(str(tmp_path / "t.db"), strict=True).for_guild(G)
    day = dt.date(2026, 10, 30)
    r1 = a.wallet.claim_daily(U, day, day.toordinal() * 4 + 1)
    r2 = a.wallet.claim_daily(U, day, day.toordinal() * 4 + 2)
    assert r1.ok and r2.ok and r1.streak == r2.streak == 1 and r2.amount == DAILY_BASE  # 同じ日は連続日数が増えない
    assert not a.wallet.claim_daily(U, day, day.toordinal() * 4 + 2).ok  # 同じ時間帯は2回目不可
    assert not a.wallet.claim_daily(U, day, day.toordinal() * 4 + 1).ok  # 古い時間帯にも戻れない
    nxt = day + dt.timedelta(days=1)
    r3 = a.wallet.claim_daily(U, nxt, nxt.toordinal() * 4)
    assert r3.ok and r3.streak == 2 and r3.amount == DAILY_BASE + DAILY_STREAK_BONUS
    far = nxt + dt.timedelta(days=3)
    assert a.wallet.claim_daily(U, far, far.toordinal() * 4).streak == 1  # 日が空けば連続は途切れる


def test_users_table_without_last_slot_is_upgraded_and_old_claim_counts_as_that_day(tmp_path):
    import datetime as dt

    path = str(tmp_path / "t.db")
    e = open_repositories(path, strict=True)
    a = e.for_guild(G)
    day = dt.date(2026, 10, 30)
    a.wallet.claim_daily(U, day)  # 旧方式（1日1回）で受け取る
    e.db.conn.execute("UPDATE user_daily SET last_slot=NULL")  # 時間帯を記録する前の状態にする
    e.db.conn.commit()
    again = open_repositories(path, strict=True).for_guild(G)
    assert not again.wallet.claim_daily(U, day).ok  # 旧方式のままなら、同じ日は不可
    assert again.wallet.claim_daily(U, day, day.toordinal() * 4 + 3).ok  # 時間帯方式では、その日の2回目として受け取れる


def test_history_shows_the_date_and_names_the_other_party_of_a_loan():
    """12件は数日分になるので日付も出す。貸付の相手は、IDの数字ではなく名前（メンション）で出す。"""
    uid = 123456789012345678
    line = format_history([row(500, f"借入←{uid}（#3）", 1500)])[0]
    assert "<t:1000000:d>" in line and f"借入←<@{uid}>（#3）" in line


def test_standings_give_no_medal_to_someone_who_lost():
    from cogs.shared.messages import format_standings_lines

    lines = format_standings_lines([(1, 300, 5), (2, -50, 4)], {1: "🥇", 2: "🥈"})
    assert "🥇" in lines[0] and "🥈" not in lines[1]


def test_statement_details_always_add_up_to_the_total():
    from cogs.economy.financials import _kind_lines, _period_range_text

    text = _kind_lines({f"k{i}": 10 * (i + 1) for i in range(8)})
    assert "その他（3件） +60ペリカ" in text  # 10 + 20 + 30
    assert "<t:" not in _period_range_text(1.0, 1_700_000_000.0)  # フッターでは、時刻の記法が変換されない
