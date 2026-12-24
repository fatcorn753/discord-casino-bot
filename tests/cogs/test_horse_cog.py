"""競馬の cog: 定時の確認（申し込み → 出馬表 → 発走）、アニメーション、画面の部品。"""

import asyncio
import random
from types import SimpleNamespace
from typing import cast

import pytest

from cogs.horse import cog as horse_cog
from cogs.horse import views as views
from cogs.horse.cog import HorseCog, anim_frames, comment, lane_text, laps_for, pick_frames
from domain import horse as h
from domain import shop
from domain.ports.contracts import RaceBetResult, RaceRow, RaceRunResult
from tests.fakes import as_interaction, freeze_time, invoke, must
from tests.support import make_horse_cog, make_shop_cog, make_test_bot, set_test_balance, set_test_debt

U, V = 1, 2


class Msg:
    def __init__(self, chan, kw):
        self.chan, self.kw, self.id = chan, kw, len(chan.sent) + 100

    async def edit(self, **kw):
        self.chan.edits.append(kw)


class Chan:
    id = 55

    def __init__(self):
        self.sent, self.edits, self.retired = [], [], []

    def get_partial_message(self, mid):
        chan = self

        class Partial:
            async def edit(self, **kw):
                chan.retired.append((mid, kw))

        return Partial()

    async def send(self, **kw):
        self.sent.append(kw)
        return Msg(self, kw)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    bot = make_test_bot(db_path=str(tmp_path / "t.db"))
    chan = Chan()
    guild = SimpleNamespace(id=0, me=object(), system_channel=chan, get_channel=lambda cid: chan, name="g")
    bot.guilds = [guild]
    bot.get_guild = lambda gid: guild if gid == 0 else None
    monkeypatch.setattr("domain.approval.is_allowed", lambda *a: True)
    monkeypatch.setattr("cogs.horse.cog.announce_channel", lambda g, e: chan)

    async def nap(_):
        return None

    monkeypatch.setattr(horse_cog.asyncio, "sleep", nap)
    monkeypatch.setattr(horse_cog.horse_mod, "ODDS_SIMS", 300)
    return bot.repos, chan, guild, bot, make_horse_cog(bot)


def test_pick_frames_keeps_first_and_last_and_the_count():
    frames = [[i / 99] * 3 for i in range(100)]
    picked = pick_frames(frames, 13)
    assert len(picked) == 13 and picked[0] == frames[0] and picked[-1] == frames[-1]
    short = pick_frames(frames[:5], 13)
    assert short[0] == frames[0] and short[-1] == frames[4] and len(short) <= 5


def test_lane_text_and_commentary():
    entries = [{"lane": 1, "silks": "🟥", "name": "アルファ"}, {"lane": 2, "silks": "🟦", "name": "ベータ"}]
    text = lane_text(entries, [0.0, 1.0])
    assert "1 🟥" in text and "2 🟦" in text and text.startswith("```") and "アルファ" in text
    assert "スタート" in comment(entries, [0.01, 0.0], None, False)[0]
    assert "ゴール" in comment(entries, [1.0, 0.9], 0, True)[0]
    assert "先頭に立った" in comment(entries, [0.3, 0.5], 0, False)[0]
    assert "最後の直線" in comment(entries, [0.7, 0.6], 0, False)[0]


def test_scheduled_flow_announces_closes_with_odds_runs_animation_and_settles(setup, monkeypatch):
    eco, chan, guild, bot, cog = setup
    eco.wallet.credit(U, 100_000, "テスト")
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO inventory (guild_id, user_id, item_id, qty) VALUES (?, ?, ?, 1)",
            (eco.horses.guild_id, U, shop.HORSE_VOUCHER),
        )
    ok, hid = eco.horses.horse_create(U, "テストホース", "栗毛", "🟥")
    assert ok
    now = 1_700_039_600.0  # 水曜 18:13（日本時間）。20時のレースの申し込み中
    freeze_time(monkeypatch, bot.services.clock, now)
    asyncio.run(cog.run_once())  # 次の定時レースを作って、申し込み開始を知らせる
    race = eco.races.race_open()[0]
    assert race["status"] == "entry" and "申し込みが始まりました" in chan.sent[0]["content"]
    assert eco.races.race_register(U, hid, race["id"], now)[0]
    freeze_time(monkeypatch, bot.services.clock, race["entry_close"] + 1)
    asyncio.run(cog.run_once())  # 締切 → 出馬表とオッズ
    race = eco.races.race_get(race["id"])
    assert race["status"] == "betting" and "出馬表とオッズ" in chan.sent[-1]["content"]
    entries = eco.races.race_entries(race["id"])
    assert len(entries) == h.FIELD_SIZE and all(e["odds_win"] >= 1.0 for e in entries)
    assert (
        eco.races.race_bet(V, race["id"], "win", 1, 100, race["entry_close"] + 2)[1] != ""
    )  # V には残高があるので買える
    assert len(chan.retired) == 1 and "受付終了" in chan.retired[0][1]["embed"].title  # 申し込みの投稿を書き換えた
    assert chan.retired[0][1]["view"] is None and "R>" not in chan.retired[0][1]["embed"].description
    sent_before = len(chan.sent)
    freeze_time(monkeypatch, bot.services.clock, race["start_at"] + 1)
    asyncio.run(cog.run_once())  # 発走 → 精算 → アニメーション → 結果
    assert eco.races.race_get(race["id"])["status"] == "done"
    assert len(chan.retired) == 2 and "発売終了" in chan.retired[1][1]["embed"].title  # 出馬表の投稿も、書き換えた
    assert "R>" not in chan.retired[1][1]["embed"].description
    assert (
        len(chan.sent) == sent_before + 2
    )  # アニメーションのメッセージ・結果（次のレースの申し込みは、翌日の18時に始まる）
    assert "発走" in chan.sent[-2]["embed"].title
    assert len(chan.edits) >= 5 and "ゴール" in chan.edits[-1]["embed"].description
    assert "結果" in chan.sent[-1]["embed"].title and eco.horses.horse_get(hid)["races"] == 1
    asyncio.run(cog.run_once())  # もう一度確認しても、二重に走らない
    assert eco.horses.horse_get(hid)["races"] == 1


def test_special_race_command_path_creates_and_announces(setup, monkeypatch):
    eco, chan, guild, bot, cog = setup
    freeze_time(monkeypatch, bot.services.clock, 1_700_000_000.0)
    rid = asyncio.run(cog.start_special(guild, 3, 4))
    race = eco.races.race_get(rid)
    assert race["kind"] == "special" and race["entry_close"] == 1_700_000_000.0 + 180
    assert race["bet_close"] == race["entry_close"] + 240 and "申し込みが始まりました" in chan.sent[0]["content"]


def test_special_race_can_use_a_chosen_channel(setup, monkeypatch):
    eco, chan, guild, bot, cog = setup
    other = Chan()
    other.id = 77
    guild.get_channel = lambda cid: other if cid == 77 else chan
    freeze_time(monkeypatch, bot.services.clock, 1_700_000_000.0)
    rid = asyncio.run(cog.start_special(guild, 3, 4, other))
    assert eco.races.race_get(rid)["channel_id"] == 77 and not chan.sent
    assert "申し込みが始まりました" in other.sent[0]["content"]


def test_card_embed_for_each_stage_and_bet_panel(setup):
    eco, chan, guild, bot, cog = setup
    eco.wallet.credit(V, 10_000, "テスト")
    rid = eco.races.race_create_special(1_700_000_000.0, 1, 1)
    race = eco.races.race_get(rid)
    assert "出走受付中" in must(views.card_embed(desk(eco), race).title)
    field = eco.races.race_close_entries(rid, random.Random(1))
    eco.races.race_set_odds(rid, h.make_odds(field["runners"]))
    race = must(eco.races.race_get(rid))
    card = views.card_embed(desk(eco), race)
    assert "発売中" in must(card.title) and must(card.description).count("単勝") >= h.FIELD_SIZE
    panel = views.BetPanel(make_test_bot(repos=eco).services.horse, V, cast("RaceRow", {**race, "guild_id": 0}))
    assert len(panel.children) == 3 and "馬券を買う" in must(panel.embed(desk(eco)).title)
    eco.races.race_run(rid, 9.0, random.Random(2))
    assert "結果" in must(views.card_embed(desk(eco), eco.races.race_get(rid)).title)


def test_stable_view_shows_horses_and_stats(setup):
    eco, chan, guild, bot, cog = setup
    eco.wallet.credit(U, 50_000, "テスト")
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO inventory (guild_id, user_id, item_id, qty) VALUES (?, ?, ?, 2)",
            (eco.horses.guild_id, U, shop.HORSE_VOUCHER),
        )
    eco.horses.horse_create(U, "ホースA", "鹿毛", "🟦")
    stable = views.Stable(bot.services.horse, U, 0)
    emb = stable.embed()
    assert "ホースA" in must(emb.fields[0].name) and "スピード" in must(emb.fields[0].value)
    assert any(isinstance(c, views.discord.ui.Select) for c in stable.children)
    assert "購入券 **1枚**" in must(emb.description)


def test_display_frames_end_when_the_winner_crosses_and_never_move_backward():
    rng = random.Random(3)
    rs = []
    for i in range(8):
        s = h.random_stats(rng)
        rs.append(h.Runner(i + 1, f"馬{i + 1}", s["speed"], s["stamina"], s["power"], s["guts"]))
    sim = h.simulate(rs, h.Track(1800, "良"), rng, keep_frames=True)
    winner = sim["order"][0]
    frames = horse_cog.display_frames(sim["frames"], winner)
    assert frames[-1][winner] == 1.0 and all(p <= 1.0 for row in frames for p in row)
    assert sum(1 for p in frames[-1] if p < 1.0) >= 4  # ゴールの瞬間に、全馬が並んでいない（差が見える）
    for a, b in zip(frames, frames[1:], strict=False):
        assert all(y >= x for x, y in zip(a, b, strict=True))
    entries = [{"lane": r.lane, "silks": "🟥", "name": r.name} for r in rs]
    text, leader = comment(entries, frames[-1], None, True, winner)
    assert entries[winner]["name"] in text and leader == winner


def test_bet_panel_builds_for_every_kind_and_shows_the_odds(setup):
    eco, chan, guild, bot, cog = setup
    rid = eco.races.race_create_special(1_700_000_000.0, 1, 1)
    field = eco.races.race_close_entries(rid, random.Random(1))
    eco.races.race_set_odds(rid, h.make_all_odds(field["runners"]))
    race = cast("RaceRow", {**must(eco.races.race_get(rid)), "guild_id": 0})
    panel = views.BetPanel(make_test_bot(repos=eco).services.horse, V, race)
    selects = {}
    for kind in h.BET_KINDS:
        panel.kind = kind
        panel._build(eco.races)
        selects[kind] = [c for c in panel.children if isinstance(c, views.discord.ui.Select)]
        embed = panel.embed(desk(eco))
        assert h.BET_KINDS[kind] in must(embed.description) and "オッズ" in must(embed.description)
    assert [len(v) for v in selects.values()] == [2, 2, 2, 2, 3, 2]  # 馬単だけ、1着と2着の2つ
    assert (selects["trio"][1].min_values, selects["trio"][1].max_values) == (3, 3)
    assert (selects["quinella"][1].min_values, selects["quinella"][1].max_values) == (2, 2)
    panel.kind = "win"
    assert panel.picked() == panel.lanes[:1]


def test_auction_screen_lists_seized_horses_with_a_horse_select(setup):
    eco, chan, guild, bot, cog = setup
    from cogs.shop import cog as shop_cog

    eco.wallet.credit(U, 50_000, "テスト")
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO inventory (guild_id, user_id, item_id, qty) VALUES (?, ?, ?, 1)",
            (eco.horses.guild_id, U, shop.HORSE_VOUCHER),
        )
    eco.horses.horse_create(U, "競売の馬", "鹿毛", "🟦")
    with eco.db.tx():
        set_test_balance(eco, U, 0)
        set_test_debt(eco, U, 20000)
    assert eco.debt.bankrupt(U)[0]
    cog_shop = make_shop_cog(bot)
    view = shop_cog.ShopView(cog_shop, V, 0, screen="auction")
    embed = view.embed()
    assert any("競売の馬" in must(f.value) for f in embed.fields)
    assert any(getattr(c, "placeholder", "") == "競走馬を買う" for c in view.children)


def test_bet_is_announced_publicly_in_the_race_channel(setup):
    eco, chan, guild, bot, cog = setup
    rid = eco.races.race_create_special(1_700_000_000.0, 1, 1)
    race = must(eco.races.race_get(rid))
    panel = views.BetPanel(
        make_test_bot(repos=eco).services.horse, V, cast("RaceRow", {**race, "guild_id": 0}), cog.post_bet_announcement
    )
    interaction = SimpleNamespace(guild=guild, guild_id=0, user=SimpleNamespace(id=V))
    result = cast("RaceBetResult", {"kind": "win", "lanes": [3], "name": "アルファ", "stake": 500, "odds": 4.2})
    asyncio.run(panel.announce_bet(as_interaction(interaction), "3", result))
    text = chan.sent[-1]["content"]
    assert f"<@{V}>" in text and "単勝" in text and "アルファ" in text and "4.2" in text


def _open_race(eco):
    rid = eco.races.race_create_special(1_700_000_000.0, 1, 1)
    field = eco.races.race_close_entries(rid, random.Random(1))
    eco.races.race_set_odds(rid, h.make_all_odds(field["runners"]))
    race = must(eco.races.race_get(rid))
    return rid, race, race["bet_close"] - 10


def test_win_and_place_select_several_horses_at_once(setup):
    eco, chan, guild, bot, cog = setup
    rid, race, now = _open_race(eco)
    panel = views.BetPanel(make_test_bot(repos=eco).services.horse, V, cast("RaceRow", {**race, "guild_id": 0}))
    for kind in h.MULTI_KINDS:
        panel.kind = kind
        panel._build(eco.races)
        sel = [c for c in panel.children if isinstance(c, views.discord.ui.Select)][1]
        assert (sel.min_values, sel.max_values) == (1, len(eco.races.race_entries(rid)))  # 何頭でも選べる
    panel.multi = [5, 2, 7]
    assert panel.picked() == [2, 5, 7]
    text = panel.embed(desk(eco)).description
    assert "3頭" in must(text) and "2枠" in must(text) and "5枠" in must(text) and "7枠" in must(text)


def test_race_bet_many_buys_one_ticket_per_horse_with_the_same_stake_each(setup):
    eco, chan, guild, bot, cog = setup
    eco.wallet.credit(V, 10_000, "テスト")
    rid, race, now = _open_race(eco)
    before = eco.wallet.balance(V)
    ok, bought = eco.races.race_bet_many(V, rid, "place", [2, 5, 7, 5], 500, now)  # 重複した枠は1回だけ
    assert ok and [b["lane"] for b in bought] == [2, 5, 7] and all(b["stake"] == 500 for b in bought)
    assert eco.wallet.balance(V) == before - 1_500 and len(eco.races.race_bets(V, rid)) == 3
    assert {b["kind"] for b in eco.races.race_bets(V, rid)} == {"place"}
    assert eco.races.race_bet_many(V, rid, "quinella", [1, 2], 500, now)[0] is False  # まとめ買いは、単勝・複勝だけ
    assert eco.races.race_bet_many(V, rid, "place", [], 500, now)[0] is False


def test_race_bet_many_checks_the_total_before_buying_anything(setup):
    eco, chan, guild, bot, cog = setup
    eco.wallet.set_balance(V, 1_000, "テスト")
    rid, race, now = _open_race(eco)
    ok, why = eco.races.race_bet_many(V, rid, "place", [1, 2, 3], 500, now)  # 合計 1,500 で足りない
    assert (
        not ok
        and why.code == "race_insufficient_balance_many"
        and eco.wallet.balance(V) == 1_000
        and eco.races.race_bets(V, rid) == []
    )
    eco.wallet.set_balance(V, 100_000, "テスト")
    ok, why = eco.races.race_bet_many(
        V, rid, "place", list(range(1, 9)), h.MAX_STAKE, now
    )  # 合計が1レースの上限を超える
    assert not ok and why.code == "race_max_stake_many" and eco.races.race_bets(V, rid) == []


@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_stake_modal_buys_every_selected_horse_and_announces_once(setup, monkeypatch):
    eco, chan, guild, bot, cog = setup
    eco.wallet.credit(V, 10_000, "テスト")
    before = eco.wallet.balance(V)
    rid, race, now = _open_race(eco)
    panel = views.BetPanel(
        make_test_bot(repos=eco).services.horse, V, cast("RaceRow", {**race, "guild_id": 0}), cog.post_bet_announcement
    )
    panel.kind, panel.multi = "place", [3, 6]
    modal = views.StakeModal(panel)
    assert "1頭あたり" in must(modal.stake.to_component_dict()["label"])
    modal.stake._value = "400"
    sent = []

    class Resp:
        async def send_message(self, **kw):
            sent.append(kw)

    it = SimpleNamespace(guild=guild, guild_id=0, user=SimpleNamespace(id=V), response=Resp())
    freeze_time(monkeypatch, panel.desk_for(0).clock, now)
    asyncio.run(modal.on_submit(as_interaction(it)))
    assert len(eco.races.race_bets(V, rid)) == 2 and eco.wallet.balance(V) == before - 800
    assert "合計" in sent[-1]["embed"].description
    posts = [m["content"] for m in chan.sent if "content" in m and "🎫" in m["content"]]
    assert len(posts) == 1 and "複勝" in posts[0] and "3枠" in posts[0] and "6枠" in posts[0]


def test_entry_card_in_the_channel_is_redrawn_when_registrations_change(setup):
    eco, chan, guild, bot, cog = setup
    eco.wallet.credit(U, 100_000, "テスト")
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO inventory (guild_id, user_id, item_id, qty) VALUES (?, ?, ?, 1)",
            (eco.horses.guild_id, U, shop.HORSE_VOUCHER),
        )
    ok, hid = eco.horses.horse_create(U, "ライブホース", "栗毛", "🟥")
    assert ok
    rid = eco.races.race_create_special(1_700_000_000.0, 5, 5, chan.id)
    eco.races.race_set_message(rid, chan.id, 777)
    assert eco.races.race_register(U, hid, rid, 1_700_000_001.0)[0]
    interaction = SimpleNamespace(guild=guild, guild_id=0, user=SimpleNamespace(id=U))
    asyncio.run(views.refresh_entry_card(as_interaction(interaction), desk(eco), rid))
    mid, kw = chan.retired[-1]
    assert mid == 777 and "ライブホース" in kw["embed"].description
    assert eco.races.race_withdraw(U, hid, rid, 1_700_000_002.0)[0]
    asyncio.run(views.refresh_entry_card(as_interaction(interaction), desk(eco), rid))
    assert "ライブホース" not in chan.retired[-1][1]["embed"].description


def test_longer_races_get_more_animation_frames():
    counts = [anim_frames(d) for d in h.DISTANCES]
    assert counts == sorted(counts) and counts[0] >= 13 and counts[-1] >= 40
    assert anim_frames(1800) == horse_cog.ANIM_FRAMES


def test_long_races_run_several_laps_and_show_the_lap():
    assert [laps_for(d) for d in h.DISTANCES] == [1, 1, 1, 1, 2, 2, 3]
    entries = [{"lane": 1, "silks": "🟥", "name": "アルファ"}, {"lane": 2, "silks": "🟦", "name": "ベータ"}]
    text = lane_text(entries, [0.5, 0.2], laps=2)
    assert "先頭は 2周目 / 全2周" in text and "2周目" in text and "1周目" in text
    assert "周目" not in lane_text(entries, [0.5, 0.2])  # 1周のレースは、これまでどおり
    done = lane_text(entries, [1.0, 0.9], laps=2)
    assert "全2周" in done


def test_result_embed_lists_every_winner_even_when_the_net_is_a_loss(setup):
    eco, chan, guild, bot, cog = setup
    rid = eco.races.race_create_special(1_700_000_000.0, 1, 1)
    race = eco.races.race_get(rid)
    bets = [
        {"user_id": U, "stake": 1000, "payout": 0},
        {"user_id": U, "stake": 1000, "payout": 1500},  # 当たったが、合計は赤字
        {"user_id": V, "stake": 500, "payout": 0},
    ]
    embed = horse_cog.result_embed(desk(eco), cast("RaceRunResult", {"race": race, "bets": bets, "prizes": {}}))
    text = next(f.value for f in embed.fields if f.name == "払い戻し")
    assert (
        f"<@{U}>" in must(text) and "1,500" in must(text) and "収支" not in must(text) and f"<@{V}>" not in must(text)
    )


def test_when_drops_the_relative_time_once_it_has_passed():
    assert ":R>" in views.when(1100.0, 1000.0)
    assert ":R>" not in views.when(900.0, 1000.0) and "<t:900:t>" in views.when(900.0, 1000.0)


def test_bet_close_rewrites_the_post_once_before_the_start(setup, monkeypatch):
    eco, chan, guild, bot, cog = setup
    rid, race, _ = _open_race(eco)
    eco.races.race_set_message(rid, chan.id, 321)
    freeze_time(monkeypatch, bot.services.clock, race["bet_close"] + 1)
    asyncio.run(cog.run_once())
    asyncio.run(cog.run_once())  # 2回目は、もう書き換えない
    closed = [kw for mid, kw in chan.retired if mid == 321 and "締め切りました" in kw["embed"].description]
    assert len(closed) == 1 and closed[0]["view"] is None


def test_card_posts_from_the_command_are_rewritten_when_betting_closes(setup, monkeypatch):
    eco, chan, guild, bot, cog = setup
    rid, race, _ = _open_race(eco)

    async def send_message(**kw):
        return None

    async def original_response():
        return SimpleNamespace(id=900, channel=chan)

    interaction = SimpleNamespace(
        guild_id=0,
        response=SimpleNamespace(send_message=send_message),
        original_response=original_response,
    )
    asyncio.run(invoke(HorseCog.card, cog, interaction))
    assert cog._posts[rid] == [(chan.id, 900)]
    freeze_time(monkeypatch, bot.services.clock, race["bet_close"] + 1)
    asyncio.run(cog.run_once())
    assert any(mid == 900 and "締め切りました" in kw["embed"].description for mid, kw in chan.retired)
    assert rid not in cog._posts


class _It:
    def __init__(self, uid, values=None):
        self.user = SimpleNamespace(id=uid)
        self.guild_id = 0
        self.data = {"values": values or []}
        self.sent, self.edited = [], []
        self.response = SimpleNamespace(send_message=self._send, edit_message=self._edit)

    async def _send(self, *a, **kw):
        self.sent.append(kw)

    async def _edit(self, **kw):
        self.edited.append(kw)


def _stable_with_horse(setup):
    eco, chan, guild, bot, cog = setup
    eco.wallet.credit(U, 100_000, "テスト")
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO inventory (guild_id, user_id, item_id, qty) VALUES (?, ?, ?, 1)",
            (eco.horses.guild_id, U, shop.HORSE_VOUCHER),
        )
    ok, hid = eco.horses.horse_create(U, "ホースA", "鹿毛", "🟦")
    assert ok
    return eco, bot, views.Stable(bot.services.horse, U, 0), hid


def test_name_modal_then_appearance_view_creates_a_horse_and_consumes_a_voucher(setup):
    eco, chan, guild, bot, cog = setup
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO inventory (guild_id, user_id, item_id, qty) VALUES (?, ?, ?, 1)",
            (eco.horses.guild_id, U, shop.HORSE_VOUCHER),
        )
    stable = views.Stable(bot.services.horse, U, 0)
    name_modal = views.NameModal(stable)
    name_modal.name._value = "新しい馬"
    it = _It(U)
    asyncio.run(name_modal.on_submit(as_interaction(it)))
    appearance = next(kw["view"] for kw in it.sent if "view" in kw)
    assert isinstance(appearance, views.AppearanceView)
    it2 = _It(U)
    asyncio.run(appearance._on_go(as_interaction(it2)))
    assert "迎えました" in it2.edited[0]["embed"].title
    horses = eco.horses.horse_list(U)
    assert len(horses) == 1 and horses[0]["name"] == "新しい馬"
    assert eco.shop.inventory(U).get(shop.HORSE_VOUCHER, 0) == 0  # 購入券を1枚使った


def test_gold_carrot_view_applies_only_when_use_is_pressed(setup):
    eco, bot, stable, hid = _stable_with_horse(setup)
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO inventory (guild_id, user_id, item_id, qty) VALUES (?, ?, ?, 1)",
            (eco.horses.guild_id, U, shop.GOLD_CARROT),
        )
    view = views.GoldCarrotView(stable, U)
    asyncio.run(view._make_pick("first")(as_interaction(_It(U, ["power"]))))
    asyncio.run(view._make_pick("second")(as_interaction(_It(U, ["guts"]))))
    assert eco.horses.horse_get(hid)["power"] == 50  # 選んだだけでは、反映しない
    it = _It(U)
    asyncio.run(view._on_use(as_interaction(it)))
    horse = eco.horses.horse_get(hid)
    assert (
        horse["power"] == 55
        and horse["guts"] == 55
        and horse["bonus"] == 10
        and "使いました" in it.edited[0]["embed"].title
    )


def test_retire_view_charges_or_pays_and_updates_the_stable(setup):
    eco, bot, stable, hid = _stable_with_horse(setup)
    with eco.db.tx():
        eco.db.conn.execute("UPDATE horses SET races=10, wins=3, places=5 WHERE id=?", (hid,))
    horse = eco.horses.horse_get(hid)
    value = h.retire_value(10, 3, 5)
    view = views.RetireView(stable, U, horse, value)
    assert "引退金" in must(view.embed().description)
    before = eco.wallet.balance(U)
    it = _It(U)
    asyncio.run(view._on_ok(as_interaction(it)))
    assert eco.wallet.balance(U) == before + value and "引退しました" in it.edited[0]["embed"].title
    remaining = eco.horses.horse_list(U)
    assert remaining == []  # 持ち馬はもういない
    assert stable.horse_id is None


def desk(eco, guild_id=0):
    return make_test_bot(repos=eco).services.horse.desk(guild_id)


def test_no_new_race_is_scheduled_while_horse_racing_is_off(setup, monkeypatch):
    eco, chan, guild, bot, cog = setup
    bot.repos.guild.set_feature(guild.id, "horse", False)
    freeze_time(monkeypatch, bot.services.clock, 1_700_043_200.0)  # 21時のレースの申し込み中
    asyncio.run(cog.run_once())
    assert eco.races.race_open() == [] and not chan.sent
    bot.repos.guild.set_feature(guild.id, "horse", True)
    asyncio.run(cog.run_once())
    assert len(eco.races.race_open()) == 1
