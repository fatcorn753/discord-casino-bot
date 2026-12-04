"""帝愛共済（/共済 状況・/共済 オファー のパネルと /共済 動議 の動議の投稿）: 投稿を覚え、締めたら結果に書き換えてボタンを外す。

入札・投票・購入は `/共済 状況` のパネル、オファー枠の追加・編集・削除は `/共済 オファー` のパネルから操作する（#191・#193）。
どちらのパネルも、操作が終わると元のパネルを描き直し、更新ボタンは持たない（#241）。
"""

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import discord
import pytest

from cogs.kyosai.cog import KyosaiCog, motion_embed
from cogs.kyosai.offer_panel import OfferFramePanel
from cogs.kyosai.panel import KyosaiPanel
from domain import kyosai
from infra.db.repositories import open_repositories
from tests.fakes import as_bot, as_guild, as_interaction, buttons, invoke, must
from tests.support import give_test_kyosai_units, make_test_bot, set_test_balance

G, A, B = 10, 1, 2
CH, MSG = 555, 4242

pytestmark = pytest.mark.real_scope


class Response:
    def __init__(self):
        self.sent, self.edited, self.modals, self.deferred = [], [], [], False

    async def send_message(self, *args, **kw):
        self.sent.append(kw)

    async def edit_message(self, **kw):
        self.edited.append(kw)

    async def defer(self, **kw):
        self.deferred = True

    async def send_modal(self, modal):
        self.modals.append(modal)


class Followup:
    def __init__(self):
        self.sent = []

    async def send(self, *args, **kw):
        self.sent.append((args, kw))


class Msg:
    def __init__(self):
        self.id, self.channel, self.edits, self.pins, self.unpins = MSG, SimpleNamespace(id=CH), [], 0, 0

    async def edit(self, **kw):
        self.edits.append(kw)

    async def pin(self):
        self.pins += 1

    async def unpin(self):
        self.unpins += 1


class Channel:
    def __init__(self):
        self.id, self.sent, self.msg = CH, [], Msg()

    def get_partial_message(self, mid):
        return self.msg if mid == MSG else None

    def permissions_for(self, _member):
        return SimpleNamespace(view_channel=True, send_messages=True, embed_links=True)

    async def send(self, content=None, **kw):
        self.sent.append(kw["embed"])


def setup_cog(tmp_path):
    ch = Channel()
    guild = SimpleNamespace(id=G, get_channel=lambda cid: ch if cid == CH else None, system_channel=None)
    bot = make_test_bot(repos=open_repositories(str(tmp_path / "t.db")), config={"allowed_guild_ids": [G]})
    bot.guilds = [guild]
    cog = KyosaiCog(as_bot(bot), bot.config, bot.services.kyosai, bot.repos.guild)
    return cog, ch, guild, bot


def interaction(uid, guild, ch):
    async def original_response():
        return ch.msg

    origin_edits = []

    async def edit_original_response(**kw):
        origin_edits.append(kw)

    return SimpleNamespace(
        guild_id=G,
        guild=guild,
        channel_id=CH,
        message=ch.msg,
        user=SimpleNamespace(id=uid, mention=f"<@{uid}>"),
        response=Response(),
        followup=Followup(),
        original_response=original_response,
        edit_original_response=edit_original_response,
        origin_edits=origin_edits,
    )


def give(bot, uid, n):
    """帝愛の持ち口から uid へ n 口移す（競りで落札したのと同じ状態）。"""
    eco = bot.repos.for_guild(G)
    eco.wallet.balance(uid)
    with eco.db.tx():
        give_test_kyosai_units(eco, uid, n, guild_id=G, now=0.0)


def close_now(bot, motion_id):
    with bot.repos.db.tx():
        bot.repos.db.conn.execute("UPDATE kyosai_motions SET closes=0 WHERE id=?", (motion_id,))


def propose(cog, ch, guild, uid=A):
    it = interaction(uid, guild, ch)
    asyncio.run(cog.propose.callback(cog, as_interaction(it), 0.5))
    assert it.response.sent and "view" in it.response.sent[0]
    return cog._kyosai.status(G, uid)["motions"][-1]["id"]


def test_propose_remembers_the_post_and_pins_it(tmp_path):
    cog, ch, guild, bot = setup_cog(tmp_path)
    give(bot, A, 5000)
    mid = propose(cog, ch, guild)
    m = must(cog._kyosai.motion(G, mid))
    assert (m["channel_id"], m["message_id"]) == (CH, MSG) and ch.msg.pins == 1


def test_tick_rewrites_the_post_with_the_result_removes_buttons_and_unpins(tmp_path, monkeypatch):
    monkeypatch.setattr("domain.approval.is_allowed", lambda *a: True)
    cog, ch, guild, bot = setup_cog(tmp_path)
    give(bot, A, 5000)
    mid = propose(cog, ch, guild)
    close_now(bot, mid)
    asyncio.run(cog._tick_guild(as_guild(guild)))
    edit = ch.msg.edits[-1]
    assert edit["view"] is None and "可決" in must(edit["embed"].description) and ch.msg.unpins == 1


def test_pin_failure_does_not_break_propose_or_tick(tmp_path, monkeypatch):
    monkeypatch.setattr("domain.approval.is_allowed", lambda *a: True)
    cog, ch, guild, bot = setup_cog(tmp_path)
    give(bot, A, 5000)

    async def fail_pin():
        raise discord.HTTPException(cast(Any, SimpleNamespace(status=403, reason="Forbidden")), "Missing Permissions")

    ch.msg.pin = fail_pin
    ch.msg.unpin = fail_pin
    mid = propose(cog, ch, guild)
    close_now(bot, mid)
    asyncio.run(cog._tick_guild(as_guild(guild)))
    assert ch.msg.edits[-1]["view"] is None


def test_button_on_a_closed_motion_shows_the_result_and_removes_the_buttons(tmp_path):
    cog, ch, guild, bot = setup_cog(tmp_path)
    give(bot, A, 5000)
    give(bot, B, 100)
    mid = propose(cog, ch, guild)
    it = interaction(B, guild, ch)
    asyncio.run(cog.handle_vote(as_interaction(it), False, mid))
    assert "view" not in it.response.edited[0] and "反対 **100口**" in must(it.response.edited[0]["embed"].description)
    close_now(bot, mid)
    cog._kyosai.tick(G)
    it = interaction(B, guild, ch)
    asyncio.run(cog.handle_vote(as_interaction(it), True, mid))
    assert it.response.edited[0]["view"] is None and "締め切りました" in must(
        it.response.edited[0]["embed"].description
    )
    assert ch.msg.unpins == 1 and "締め切られています" in it.followup.sent[0][0][0]


def test_group_keeps_only_status_offer_and_propose():
    """個別の 入札・投票・受諾・取消 と旧 譲渡 コマンドはなく、/共済 は 状況・オファー・動議 に整理した（#191・#193）。"""
    assert {c.name for c in KyosaiCog.group.commands} == {"状況", "オファー", "動議"}


def test_status_command_sends_the_panel_with_the_action_buttons(tmp_path):
    cog, ch, guild, bot = setup_cog(tmp_path)
    give(bot, A, 5000)
    propose(cog, ch, guild)
    cog._kyosai.tick(G)  # 帝愛の持ち口から競りを出す
    it = interaction(A, guild, ch)
    asyncio.run(invoke(cog.status, cog, as_interaction(it)))
    sent = it.response.sent[0]
    assert sent["ephemeral"] is True and sent["view"] is not None
    labels = [b.label for b in buttons(sent["view"])]
    assert "🔨 入札する" in labels and "📥 買う板" in labels and "📤 売る板" in labels and "📊 気配板" in labels
    assert all(b.row == 0 for b in buttons(sent["view"]) if b.label in ("🔨 入札する", "📊 気配板"))
    assert "🔄 更新" not in labels  # 更新ボタンはなく、選んでいるタブをもう一度押すと描き直す（#241）
    assert "賛成" not in labels and "反対" not in labels  # 投票は、動議を選ぶと開く画面でする


def pick_motion(panel, uid, guild, ch, motion_id):
    """動議の選択肢を選び、開いた投票画面（View）と、そのときの interaction を返す。"""
    it = interaction(uid, guild, ch)
    it.data = {"values": [str(motion_id)]}
    asyncio.run(panel._on_pick_motion(as_interaction(it)))
    sent = it.followup.sent[0][1]
    return it, sent


def test_panel_motion_select_opens_the_vote_popup_without_touching_the_panel(tmp_path):
    """動議を選ぶと、その動議の詳細と賛成・反対ボタンつきの画面を本人だけに開く。パネル自体は書き換えない。"""
    cog, ch, guild, bot = setup_cog(tmp_path)
    give(bot, A, 5000)
    give(bot, B, 200)
    mid_a = propose(cog, ch, guild, uid=A)
    propose(cog, ch, guild, uid=B)
    panel = KyosaiPanel(cog._kyosai, bot.repos.guild, B, G)
    it, sent = pick_motion(panel, B, guild, ch, mid_a)
    assert it.response.deferred and not it.response.edited
    assert sent["ephemeral"] is True and f"#{mid_a}" in must(sent["embed"].title)
    assert [b.label for b in buttons(sent["view"])] == ["賛成", "反対"]


def test_vote_popup_updates_the_announcement_post_and_the_panel(tmp_path):
    """投票画面で投票すると、告知の投稿は最新の票数の Embed（ボタンは渡さない）に、元のパネルは最新の状況に直り、投票画面は閉じる。"""
    cog, ch, guild, bot = setup_cog(tmp_path)
    give(bot, A, 5000)
    give(bot, B, 100)
    mid = propose(cog, ch, guild)
    panel = KyosaiPanel(cog._kyosai, bot.repos.guild, B, G)
    origin, sent = pick_motion(panel, B, guild, ch, mid)
    no_btn = next(b for b in buttons(sent["view"]) if b.label == "反対")
    popup = interaction(B, guild, ch)
    asyncio.run(invoke(no_btn, as_interaction(popup)))
    edit = ch.msg.edits[-1]
    assert "view" not in edit  # 告知のボタンは残す
    assert "反対 **100口**" in must(edit["embed"].description)  # 最新の票数に書き換わる
    assert origin.origin_edits and origin.origin_edits[0].get("view") is not None  # 元のパネルを描き直す
    closed = popup.response.edited[0]
    assert closed["view"] is None and "反対" in closed["content"]  # 投票画面は閉じ、結果を知らせる


def test_vote_popup_reports_failure_without_redrawing_the_panel(tmp_path):
    """口を持たない人の投票は、理由を知らせるだけで、告知もパネルも変えない。"""
    cog, ch, guild, bot = setup_cog(tmp_path)
    give(bot, A, 5000)
    mid = propose(cog, ch, guild)
    panel = KyosaiPanel(cog._kyosai, bot.repos.guild, B, G)  # B は口を持っていない
    origin, sent = pick_motion(panel, B, guild, ch, mid)
    yes_btn = next(b for b in buttons(sent["view"]) if b.label == "賛成")
    edits_before = len(ch.msg.edits)
    popup = interaction(B, guild, ch)
    asyncio.run(invoke(yes_btn, as_interaction(popup)))
    assert popup.response.sent and not popup.response.edited
    assert len(ch.msg.edits) == edits_before and not origin.origin_edits


def test_panel_bid_button_opens_the_modal_and_escrows_the_amount(tmp_path):
    cog, ch, guild, bot = setup_cog(tmp_path)
    give(bot, A, 100)
    set_test_balance(bot.repos, A, 100_000, guild_id=G)
    cog._kyosai.tick(G)  # 競りを出す
    panel = KyosaiPanel(cog._kyosai, bot.repos.guild, A, G)
    bid_btn = next(b for b in buttons(panel) if b.label == "🔨 入札する")
    it = interaction(A, guild, ch)
    asyncio.run(invoke(bid_btn, as_interaction(it)))
    modal = it.response.modals[-1]
    modal.amount._value = "1000"
    it2 = interaction(A, guild, ch)
    asyncio.run(modal.on_submit(as_interaction(it2)))
    # 元のパネルを最新の最高値で描き直し、結果は本人だけに知らせる
    redrawn = it2.response.edited[0]
    assert isinstance(redrawn["view"], KyosaiPanel) and "1,000" in must(redrawn["embed"].description)
    notice = it2.followup.sent[0][1]
    assert notice["ephemeral"] is True and "入札しました" in must(notice["embed"].title)
    assert bot.repos.for_guild(G).wallet.balance(A) == 100_000 - 1000  # 入札額は預かり


def test_panel_bid_is_announced_in_the_channel_without_pinging(tmp_path, monkeypatch):
    """パネルは本人にしか見えないので、入札は告知チャンネルに新しい投稿で知らせる（メンションは鳴らさない）。"""
    import cogs.kyosai.panel as panel_mod

    cog, ch, guild, bot = setup_cog(tmp_path)
    monkeypatch.setattr(panel_mod, "announce_channel", lambda g, repo: ch)
    set_test_balance(bot.repos, A, 100_000, guild_id=G)
    cog._kyosai.tick(G)  # 競りを出す
    panel = KyosaiPanel(cog._kyosai, bot.repos.guild, A, G)
    asyncio.run(panel.do_bid(as_interaction(interaction(A, guild, ch)), 1000))
    post = ch.sent[-1]  # この偽チャンネルは Embed だけを覚える
    assert "入札" in must(post.title) and f"<@{A}>" in must(post.description) and "1,000" in must(post.description)
    before = len(ch.sent)
    asyncio.run(panel.do_bid(as_interaction(interaction(A, guild, ch)), 10))  # 足りない入札は、告知しない
    assert len(ch.sent) == before


def test_panel_buys_offer_frame_partially_without_typing_ids(tmp_path):
    cog, ch, guild, bot = setup_cog(tmp_path)
    give(bot, A, 100)
    bot.repos.for_guild(G).wallet.balance(B)  # 口座を作ってから残高を設定する
    set_test_balance(bot.repos, B, 100_000, guild_id=G)
    ok, frame = cog._kyosai.create_offer_frame(G, A, min_delta=-100, unit_price=50, target=kyosai.user_target(B))
    assert ok and not isinstance(frame, kyosai.Failure)
    frame = frame.frame
    panel_b = KyosaiPanel(cog._kyosai, bot.repos.guild, B, G)
    assert panel_b.offer_id == frame.id
    buy_btn = next(b for b in buttons(panel_b) if b.label == "🛒 購入する")
    it = interaction(B, guild, ch)
    asyncio.run(invoke(buy_btn, as_interaction(it)))
    modal = it.response.modals[-1]
    modal.units._value = "40"
    it2 = interaction(B, guild, ch)
    asyncio.run(modal.on_submit(as_interaction(it2)))
    redrawn = it2.response.edited[0]  # 元のパネルを、買ったあとの口数と残りで描き直す
    assert "40口" in must(redrawn["embed"].description) and "最大 **60口**" in must(redrawn["embed"].description)
    assert redrawn["view"]._offers_by_id[frame.id]["effective_units"] == 60
    assert "購入完了" in must(it2.followup.sent[0][1]["embed"].title)
    assert cog._kyosai.status(G, B)["units"] == 40
    assert cog._kyosai.buyable_offers(G, B)[0]["effective_units"] == 60


def test_panel_switches_to_the_sell_side_and_sells_into_a_buy_offer(tmp_path, monkeypatch):
    monkeypatch.setattr("domain.approval.is_allowed", lambda *a: True)
    cog, ch, guild, bot = setup_cog(tmp_path)
    bot.repos.for_guild(G).wallet.balance(A)
    set_test_balance(bot.repos, A, 10_000, guild_id=G)
    ok, saved = cog._kyosai.create_offer_frame(
        G, A, max_delta=20, unit_price=100, target=kyosai.PUBLIC_TARGET, side=kyosai.SIDE_BUY
    )
    assert ok and not isinstance(saved, kyosai.Failure) and saved.fills == ()
    # 口を持たない人には「売る板」のタブがない（「買う板」のタブは、押すと描き直す用に残す。気配板は口がなくても見られる）
    panel_none = KyosaiPanel(cog._kyosai, bot.repos.guild, B, G)
    assert [b.label for b in buttons(panel_none) if "板" in (b.label or "")] == ["📥 買う板", "📊 気配板"]

    give(bot, B, 30)
    panel_b = KyosaiPanel(cog._kyosai, bot.repos.guild, B, G)
    tab = next(b for b in buttons(panel_b) if b.label == "📤 売る板")
    assert tab.style == discord.ButtonStyle.secondary  # 選んでいないタブ
    it = interaction(B, guild, ch)
    asyncio.run(invoke(tab, as_interaction(it)))
    view = it.response.edited[0]["view"]
    assert view.side == kyosai.SIDE_SELL and view.offer_id == saved.frame.id
    labels = [b.label for b in buttons(view)]
    assert "📥 買う板" in labels and "🏷️ 売却する" in labels and "🛒 購入する" not in labels
    assert next(b for b in buttons(view) if b.label == "📤 売る板").style == discord.ButtonStyle.primary

    sell_btn = next(b for b in buttons(view) if b.label == "🏷️ 売却する")
    it2 = interaction(B, guild, ch)
    asyncio.run(invoke(sell_btn, as_interaction(it2)))
    modal = it2.response.modals[-1]
    assert modal.max_units == 20
    modal.units._value = "5"
    it3 = interaction(B, guild, ch)
    asyncio.run(modal.on_submit(as_interaction(it3)))
    redrawn = it3.response.edited[0]  # 売る板のまま、売ったあとの状況で描き直す
    assert redrawn["view"].side == kyosai.SIDE_SELL and "25口" in must(redrawn["embed"].description)
    assert "売却完了" in must(it3.followup.sent[0][1]["embed"].title)
    assert cog._kyosai.status(G, B)["units"] == 25 and cog._kyosai.status(G, A)["units"] == 5


def test_pressing_the_selected_tab_again_redraws_with_the_latest_offers(tmp_path):
    """更新ボタンの代わりに、選んでいるタブをもう一度押すと、ほかの人のあとからの出品も取り込んで描き直す（#241）。"""
    cog, ch, guild, bot = setup_cog(tmp_path)
    give(bot, A, 100)
    panel_b = KyosaiPanel(cog._kyosai, bot.repos.guild, B, G)  # 開いた時点では、オファーはない
    assert panel_b.offer_id is None
    ok, saved = cog._kyosai.create_offer_frame(G, A, min_delta=-10, unit_price=50, target=kyosai.PUBLIC_TARGET)
    assert ok and not isinstance(saved, kyosai.Failure)
    tab = next(b for b in buttons(panel_b) if b.label == "📥 買う板")
    assert tab.style == discord.ButtonStyle.primary  # 選んでいるタブ
    it = interaction(B, guild, ch)
    asyncio.run(invoke(tab, as_interaction(it)))
    redrawn = it.response.edited[0]
    assert redrawn["view"].side == kyosai.SIDE_BUY and redrawn["view"].offer_id == saved.frame.id
    assert f"#{saved.frame.id}" in must(redrawn["embed"].description)


def test_depth_tab_shows_public_fixed_quotes_to_a_holder_of_no_units_and_reloads_on_press(tmp_path):
    """気配板（#252）: 口が 0 の人も見られ、操作の選択肢は出さない。片側だけ・両側なしでも崩れず、再押しで最新に描き直す。"""
    cog, ch, guild, bot = setup_cog(tmp_path)
    bot.repos.for_guild(G).wallet.balance(B)
    panel_b = KyosaiPanel(cog._kyosai, bot.repos.guild, B, G)
    tab = next(b for b in buttons(panel_b) if b.label == "📊 気配板")
    assert tab.row == 0 and tab.style == discord.ButtonStyle.secondary
    it = interaction(B, guild, ch)
    asyncio.run(invoke(tab, as_interaction(it)))
    view, desc = it.response.edited[0]["view"], must(it.response.edited[0]["embed"].description)
    assert view.side == "depth" and view.offer_id is None and not [c for c in view.children if c.row == 3]
    assert next(b for b in buttons(view) if b.label == "📊 気配板").style == discord.ButtonStyle.primary
    assert "全員公開・定価のオファーがありません" in desc and "```" not in desc

    give(bot, A, 100)
    for units, price, target in ((30, 1_100, kyosai.PUBLIC_TARGET), (20, 1_050, kyosai.PUBLIC_TARGET)):
        ok, saved = cog._kyosai.create_offer_frame(G, A, min_delta=-units, unit_price=price, target=target)
        assert ok and not isinstance(saved, kyosai.Failure)
    ok, _ = cog._kyosai.create_offer_frame(G, A, min_delta=-10, unit_price=10, target=kyosai.user_target(B))
    assert ok
    tab = next(b for b in buttons(view) if b.label == "📊 気配板")
    it2 = interaction(B, guild, ch)
    asyncio.run(invoke(tab, as_interaction(it2)))  # 選んでいるタブの再押しで、あとからの出品も取り込む
    view2, desc2 = it2.response.edited[0]["view"], must(it2.response.edited[0]["embed"].description)
    assert view2.side == "depth"
    assert "     30 |    @1,100  |" in desc2 and "     20 |    @1,050  |" in desc2
    assert desc2.index("@1,100") < desc2.index("@1,050") < desc2.index("（買い気配なし）")  # 最良売りが区切り線の直上
    assert "@10 " not in desc2  # 特定ユーザー宛ての枠は載せない
    assert "最良売り" not in desc2  # 片側だけなら差は出さない

    set_test_balance(bot.repos, B, 100_000, guild_id=G)
    ok, _ = cog._kyosai.create_offer_frame(
        G, B, max_delta=15, unit_price=950, target=kyosai.PUBLIC_TARGET, side=kyosai.SIDE_BUY
    )
    assert ok
    it3 = interaction(B, guild, ch)
    asyncio.run(invoke(next(b for b in buttons(view2) if b.label == "📊 気配板"), as_interaction(it3)))
    desc3 = must(it3.response.edited[0]["embed"].description)
    assert "        |      @950* |      15" in desc3  # 自分の枠を含む単価に * を付ける
    assert "最良売り @1,050 ／ 最良買い @950 ／ 差 100" in desc3


def test_offer_command_opens_frame_panel_and_adds_root_and_child_frames(tmp_path):
    cog, ch, guild, bot = setup_cog(tmp_path)
    give(bot, A, 100)

    it_cmd = interaction(A, guild, ch)
    asyncio.run(invoke(cog.offer_frames, cog, as_interaction(it_cmd)))
    sent = it_cmd.response.sent[0]
    assert sent["ephemeral"] is True and isinstance(sent["view"], OfferFramePanel)
    panel = sent["view"]

    # 更新ボタンはなく、Row 1 は ➕追加 ✏️編集 🗑️削除 の3つ（#241）
    assert [b.label for b in buttons(panel)] == ["➕ 追加", "✏️ 編集", "🗑️ 削除"]

    # ルート選択状態で「➕ 追加」→ 📤 売りオファー → 全員公開 → モーダル送信
    add_btn = next(b for b in buttons(panel) if b.label == "➕ 追加")
    it_add = interaction(A, guild, ch)
    asyncio.run(invoke(add_btn, as_interaction(it_add)))
    assert it_add.response.deferred and not it_add.origin_edits  # パネルはまだ変えない
    side_picker = it_add.followup.sent[0][1]["view"]
    sell_btn = next(b for b in buttons(side_picker) if (b.label or "").startswith("📤 売りオファー"))
    it_side = interaction(A, guild, ch)
    asyncio.run(invoke(sell_btn, as_interaction(it_side)))
    picker = it_side.response.edited[0]["view"]
    assert "いま出ている買いオファー" in must(it_side.response.edited[0]["embed"].description)
    pub_btn = next(b for b in buttons(picker) if b.label == "🌐 全員公開")
    it_pub = interaction(A, guild, ch)
    asyncio.run(invoke(pub_btn, as_interaction(it_pub)))
    modal = it_pub.response.modals[-1]
    modal.units._value = "100"
    modal.unit_price._value = "50"
    modal.duration._value = ""
    it_sub = interaction(A, guild, ch)
    asyncio.run(modal.on_submit(as_interaction(it_sub)))
    closed = it_sub.response.edited[0]  # ピッカーの画面は、結果の知らせに置き換えて閉じる
    assert closed["view"] is None and "オファー枠を追加しました" in must(closed["embed"].title)

    roots = cog._kyosai.offer_frames(G, A)
    assert len(roots) == 1 and roots[0].min_delta == -100 and roots[0].max_delta == 0 and roots[0].net_delta == 0
    # 「➕ 追加」を押したときの操作（origin）から、元の管理パネルを描き直す。選択はルートのまま
    redrawn = it_add.origin_edits[0]
    assert isinstance(redrawn["view"], OfferFramePanel) and redrawn["view"].selected_id is None
    assert f"#{roots[0].id}" in must(redrawn["embed"].description)

    # 作成したルート枠を選択して UserSelect で B 宛ての子枠（口数・単価省略で継承）を追加
    panel2 = OfferFramePanel(cog._kyosai, bot.repos.guild, A, G)
    it_pick = interaction(A, guild, ch)
    it_pick.data = {"values": [str(roots[0].id)]}
    asyncio.run(panel2._on_pick_frame(as_interaction(it_pick)))
    panel3 = it_pick.response.edited[0]["view"]
    assert panel3.selected_id == roots[0].id

    add_btn2 = next(b for b in buttons(panel3) if b.label == "➕ 追加")
    it_add2 = interaction(A, guild, ch)
    asyncio.run(invoke(add_btn2, as_interaction(it_add2)))
    # 子枠追加もまず向きピッカー（売り/買い/バンドの3択）から入り、売りを選んで対象ピッカーへ進む
    side_picker2 = it_add2.followup.sent[0][1]["view"]
    sell_side_btn = next(b for b in buttons(side_picker2) if (b.label or "").startswith("📤 売りオファー"))
    it_side2 = interaction(A, guild, ch)
    asyncio.run(invoke(sell_side_btn, as_interaction(it_side2)))
    picker2 = it_side2.response.edited[0]["view"]
    assert "子枠" in must(it_side2.response.edited[0]["embed"].description)
    picker2._user_select._values = [SimpleNamespace(id=B, bot=False)]
    it_user = interaction(A, guild, ch)
    asyncio.run(picker2._on_pick_user(as_interaction(it_user)))
    modal2 = it_user.response.modals[-1]
    modal2.units._value = ""
    modal2.unit_price._value = ""
    modal2.duration._value = "12時間"
    it_sub2 = interaction(A, guild, ch)
    asyncio.run(modal2.on_submit(as_interaction(it_sub2)))
    assert "オファー枠を追加しました" in must(it_sub2.response.edited[0]["embed"].title)
    roots_after = cog._kyosai.offer_frames(G, A)
    assert len(roots_after[0].children) == 1
    child_id = roots_after[0].children[0].id
    redrawn2 = it_add2.origin_edits[0]  # 親枠を選んだまま、子枠の増えたツリーで描き直す
    assert redrawn2["view"].selected_id == roots[0].id and f"#{child_id}" in must(redrawn2["embed"].description)
    assert roots_after[0].children[0].target == kyosai.user_target(B)
    assert (
        roots_after[0].children[0].unit_price == 50 and roots_after[0].children[0].min_delta is None
    )  # 口数省略は親委譲


def test_offer_panel_adds_band_and_buy_root_frames_through_the_side_picker(tmp_path):
    """ルート追加で向きピッカーから ⇄ バンド と 📥 買い を選べ、バンドは符号付き L/U の2欄モーダルで作る。"""
    cog, ch, guild, bot = setup_cog(tmp_path)
    give(bot, A, 100)
    bot.repos.for_guild(G).wallet.balance(A)
    set_test_balance(bot.repos, A, 100_000, guild_id=G)

    it_cmd = interaction(A, guild, ch)
    asyncio.run(invoke(cog.offer_frames, cog, as_interaction(it_cmd)))
    panel = it_cmd.response.sent[0]["view"]

    # ⇄ バンドのルート枠: 下限 -20 / 上限 +20（符号付き整数）のモーダルで作成される
    it_add = interaction(A, guild, ch)
    asyncio.run(invoke(next(b for b in buttons(panel) if b.label == "➕ 追加"), as_interaction(it_add)))
    side_picker = it_add.followup.sent[0][1]["view"]
    band_btn = next(b for b in buttons(side_picker) if (b.label or "").startswith("⇄ バンド"))
    it_band = interaction(A, guild, ch)
    asyncio.run(invoke(band_btn, as_interaction(it_band)))
    picker = it_band.response.edited[0]["view"]
    assert "バンド" in must(it_band.response.edited[0]["embed"].description)
    assert not [b for b in buttons(picker) if b.label in ("🏷️ 定価", "🔨 競り")]  # バンドは方式ボタンを出さない
    it_pub = interaction(A, guild, ch)
    asyncio.run(invoke(next(b for b in buttons(picker) if b.label == "🌐 全員公開"), as_interaction(it_pub)))
    modal = it_pub.response.modals[-1]
    modal.lower._value = "-20"
    modal.upper._value = "+20"
    modal.duration._value = ""
    it_sub = interaction(A, guild, ch)
    asyncio.run(modal.on_submit(as_interaction(it_sub)))
    assert "オファー枠を追加しました" in must(it_sub.response.edited[0]["embed"].title)
    band = cog._kyosai.offer_frames(G, A)[0]
    assert band.side == kyosai.SIDE_BAND and band.min_delta == -20 and band.max_delta == 20 and band.unit_price is None
    assert "[-20..+20]" in must(it_add.origin_edits[0]["embed"].description)  # ツリーに設定バンドが表示される

    # 📥 買いのルート枠: 買い口数を入れると max_delta が設定され、方式ボタンは出ない
    it_add2 = interaction(A, guild, ch)
    asyncio.run(invoke(next(b for b in buttons(panel) if b.label == "➕ 追加"), as_interaction(it_add2)))
    side_picker2 = it_add2.followup.sent[0][1]["view"]
    buy_btn = next(b for b in buttons(side_picker2) if (b.label or "").startswith("📥 買いオファー"))
    it_buy = interaction(A, guild, ch)
    asyncio.run(invoke(buy_btn, as_interaction(it_buy)))
    picker2 = it_buy.response.edited[0]["view"]
    assert not [b for b in buttons(picker2) if b.label in ("🏷️ 定価", "🔨 競り")]  # 買いは定価だけ
    it_pub2 = interaction(A, guild, ch)
    asyncio.run(invoke(next(b for b in buttons(picker2) if b.label == "🌐 全員公開"), as_interaction(it_pub2)))
    modal2 = it_pub2.response.modals[-1]
    modal2.units._value = "30"
    modal2.unit_price._value = "80"
    modal2.duration._value = ""
    it_sub2 = interaction(A, guild, ch)
    asyncio.run(modal2.on_submit(as_interaction(it_sub2)))
    assert "オファー枠を追加しました" in must(it_sub2.response.edited[0]["embed"].title)
    buy_root = next(r for r in cog._kyosai.offer_frames(G, A) if r.side == kyosai.SIDE_BUY)
    assert (
        buy_root.min_delta == 0 and buy_root.max_delta == 30 and buy_root.unit_price == 80 and buy_root.auction is False
    )


def test_offer_panel_adds_absolute_band_root_frame_and_shows_holdings_in_tree(tmp_path):
    """向きピッカーから 📍 絶対バンド を選ぶと H_min/H_max の2欄モーダルで作れ、ツリーは「H口 / [H_min..H_max]（実効 [-s..+b]）」。"""
    cog, ch, guild, bot = setup_cog(tmp_path)
    give(bot, A, 250)
    bot.repos.for_guild(G).wallet.balance(A)
    set_test_balance(bot.repos, A, 100_000, guild_id=G)

    it_cmd = interaction(A, guild, ch)
    asyncio.run(invoke(cog.offer_frames, cog, as_interaction(it_cmd)))
    panel = it_cmd.response.sent[0]["view"]

    it_add = interaction(A, guild, ch)
    asyncio.run(invoke(next(b for b in buttons(panel) if b.label == "➕ 追加"), as_interaction(it_add)))
    side_picker = it_add.followup.sent[0][1]["view"]
    # 向きピッカーは 売り/買い/バンド/絶対バンド の4択
    labels = [b.label for b in buttons(side_picker)]
    assert any((label or "").startswith("📍 絶対バンド") for label in labels) and len(labels) == 4
    abs_btn = next(b for b in buttons(side_picker) if (b.label or "").startswith("📍 絶対バンド"))
    it_abs = interaction(A, guild, ch)
    asyncio.run(invoke(abs_btn, as_interaction(it_abs)))
    picker = it_abs.response.edited[0]["view"]
    assert "絶対バンド" in must(it_abs.response.edited[0]["embed"].description)
    assert not [b for b in buttons(picker) if b.label in ("🏷️ 定価", "🔨 競り")]  # 絶対バンドは方式ボタンを出さない
    it_pub = interaction(A, guild, ch)
    asyncio.run(invoke(next(b for b in buttons(picker) if b.label == "🌐 全員公開"), as_interaction(it_pub)))
    modal = it_pub.response.modals[-1]
    assert "H_min" in modal.lower.label and "H_max" in modal.upper.label and not hasattr(modal, "unit_price")
    modal.lower._value = "100"
    modal.upper._value = "300"
    modal.duration._value = ""
    it_sub = interaction(A, guild, ch)
    asyncio.run(modal.on_submit(as_interaction(it_sub)))
    assert "オファー枠を追加しました" in must(it_sub.response.edited[0]["embed"].title)
    abs_root = cog._kyosai.offer_frames(G, A)[0]
    assert (
        abs_root.side == kyosai.SIDE_BAND_ABS
        and abs_root.min_delta == 100
        and abs_root.max_delta == 300
        and abs_root.unit_price is None
        and abs_root.net_delta == 0
    )
    # ツリー表示は「現在保有 H / 設定 [H_min..H_max]（実効 [-150..+50]）」(H=250, H-H_min=150, H_max-H=50)
    tree = must(it_add.origin_edits[0]["embed"].description)
    assert "📍 絶対バンド" in tree and "250口 / [100..300]" in tree and "実効 [-150..+50]" in tree

    # 範囲外（負数・H_min>H_max・総口数超え）はモーダルから拒否される
    it_add2 = interaction(A, guild, ch)
    asyncio.run(invoke(next(b for b in buttons(panel) if b.label == "➕ 追加"), as_interaction(it_add2)))
    side_picker2 = it_add2.followup.sent[0][1]["view"]
    abs_btn2 = next(b for b in buttons(side_picker2) if (b.label or "").startswith("📍 絶対バンド"))
    it_abs2 = interaction(A, guild, ch)
    asyncio.run(invoke(abs_btn2, as_interaction(it_abs2)))
    picker2 = it_abs2.response.edited[0]["view"]
    it_pub2 = interaction(A, guild, ch)
    asyncio.run(invoke(next(b for b in buttons(picker2) if b.label == "🌐 全員公開"), as_interaction(it_pub2)))
    modal2 = it_pub2.response.modals[-1]
    modal2.lower._value = "300"
    modal2.upper._value = "100"
    modal2.duration._value = ""
    it_sub2 = interaction(A, guild, ch)
    asyncio.run(modal2.on_submit(as_interaction(it_sub2)))
    assert "追加できません" in must(it_sub2.response.sent[0]["embed"].title)
    assert len(cog._kyosai.offer_frames(G, A)) == 1


def test_offer_panel_absolute_band_point_spec_shows_zero_effective_highlight(tmp_path):
    """点指定 [300..300] で H=300 ならツリーに「300口 / [300..300]（⚪ **実効 [0..0]**）」とハイライトされる。"""
    cog, ch, guild, bot = setup_cog(tmp_path)
    give(bot, A, 300)
    bot.repos.for_guild(G).wallet.balance(A)
    set_test_balance(bot.repos, A, 100_000, guild_id=G)
    ok, point = cog._kyosai.create_offer_frame(G, A, min_delta=300, max_delta=300, side=kyosai.SIDE_BAND_ABS)
    assert ok and not isinstance(point, kyosai.Failure)
    # 売り子を足しても H=300 ちょうどなら実効売り 0
    ok_s, sell_child = cog._kyosai.create_offer_frame(
        G, A, parent_id=point.frame.id, min_delta=-50, unit_price=100, side=kyosai.SIDE_SELL
    )
    assert ok_s
    it_cmd = interaction(A, guild, ch)
    asyncio.run(invoke(cog.offer_frames, cog, as_interaction(it_cmd)))
    tree = must(it_cmd.response.sent[0]["embed"].description)
    assert "300口 / [300..300]" in tree and "⚪ **実効 [0..0]**" in tree
    assert "実効 0口" in tree  # 売り子も実効 0

    # 編集モーダルは H_min/H_max の初期値つきで開き、範囲を変えられる
    panel = it_cmd.response.sent[0]["view"]
    it_pick = interaction(A, guild, ch)
    it_pick.data = {"values": [str(point.frame.id)]}
    asyncio.run(panel._on_pick_frame(as_interaction(it_pick)))
    panel2 = it_pick.response.edited[0]["view"]
    it_edit = interaction(A, guild, ch)
    asyncio.run(invoke(next(b for b in buttons(panel2) if b.label == "✏️ 編集"), as_interaction(it_edit)))
    edit_view = it_edit.followup.sent[0][1]["view"]
    it_keep = interaction(A, guild, ch)
    asyncio.run(invoke(next(b for b in buttons(edit_view) if b.label == "✏️ 対象そのまま編集"), as_interaction(it_keep)))
    modal = it_keep.response.modals[-1]
    assert "H_min" in modal.lower.label and modal.lower._value == "300" and modal.upper._value == "300"
    modal.lower._value = "200"
    modal.upper._value = "400"
    modal.duration._value = ""
    it_sub = interaction(A, guild, ch)
    asyncio.run(modal.on_submit(as_interaction(it_sub)))
    assert "オファー枠を更新しました" in must(it_sub.response.edited[0]["embed"].title)
    updated = next(f for f in cog._kyosai.offer_frames(G, A) if f.id == point.frame.id)
    assert updated.min_delta == 200 and updated.max_delta == 400 and updated.side == kyosai.SIDE_BAND_ABS
    tree2 = must(it_edit.origin_edits[0]["embed"].description)
    assert "300口 / [200..400]" in tree2 and "実効 [-100..+100]" in tree2


def test_offer_panel_edits_and_deletes_frame_with_subtree(tmp_path):
    cog, ch, guild, bot = setup_cog(tmp_path)
    give(bot, A, 50)
    ok_p, parent = cog._kyosai.create_offer_frame(G, A, min_delta=-50, unit_price=100, target=kyosai.user_target(B))
    assert ok_p and not isinstance(parent, kyosai.Failure)
    parent = parent.frame
    ok_c, _ = cog._kyosai.create_offer_frame(G, A, parent_id=parent.id, min_delta=-10, unit_price=80)
    assert ok_c

    panel = OfferFramePanel(cog._kyosai, bot.repos.guild, A, G, selected_id=parent.id)
    edit_btn = next(b for b in buttons(panel) if b.label == "✏️ 編集")
    it_edit = interaction(A, guild, ch)
    asyncio.run(invoke(edit_btn, as_interaction(it_edit)))
    assert it_edit.response.deferred and not it_edit.origin_edits
    edit_view = it_edit.followup.sent[0][1]["view"]
    pub_btn = next(b for b in buttons(edit_view) if b.label == "🌐 全員公開にして編集")
    it_pub = interaction(A, guild, ch)
    asyncio.run(invoke(pub_btn, as_interaction(it_pub)))
    modal = it_pub.response.modals[-1]
    modal.unit_price._value = "120"
    it_sub = interaction(A, guild, ch)
    asyncio.run(modal.on_submit(as_interaction(it_sub)))
    closed = it_sub.response.edited[0]
    assert closed["view"] is None and "オファー枠を更新しました" in must(closed["embed"].title)
    assert cog._kyosai.offer_frames(G, A)[0].unit_price == 120
    assert cog._kyosai.offer_frames(G, A)[0].target == kyosai.PUBLIC_TARGET
    redrawn = it_edit.origin_edits[
        0
    ]  # 直した枠を選んだまま、元の管理パネルを描き直す（全員公開は表記を省略し枠番号のみ）
    assert redrawn["view"].selected_id == parent.id and f"#{parent.id}" in must(redrawn["embed"].description)

    del_btn = next(b for b in buttons(panel) if b.label == "🗑️ 削除")
    it_del = interaction(A, guild, ch)
    asyncio.run(invoke(del_btn, as_interaction(it_del)))
    assert "削除しました" in it_del.followup.sent[0][0][0]
    assert cog._kyosai.offer_frames(G, A) == []
    after_del = it_del.response.edited[0]  # 削除のあとは、ルートを選んだ状態で描き直す
    assert after_del["view"].selected_id is None and "まだオファー枠はありません" in must(
        after_del["embed"].description
    )


def test_offer_panel_survives_when_the_origin_panel_can_no_longer_be_edited(tmp_path):
    """パネルを開いてから時間が経って元のパネルを直せなくても、枠の追加は済み、結果は知らせる。"""
    cog, ch, guild, bot = setup_cog(tmp_path)
    give(bot, A, 100)
    panel = OfferFramePanel(cog._kyosai, bot.repos.guild, A, G)
    it_add = interaction(A, guild, ch)

    async def expired(**kw):
        raise discord.HTTPException(
            cast(Any, SimpleNamespace(status=401, reason="Unauthorized")), "Invalid Webhook Token"
        )

    it_add.edit_original_response = expired
    asyncio.run(invoke(next(b for b in buttons(panel) if b.label == "➕ 追加"), as_interaction(it_add)))
    side_picker = it_add.followup.sent[0][1]["view"]
    it_side = interaction(A, guild, ch)
    sell_btn = next(b for b in buttons(side_picker) if (b.label or "").startswith("📤 売りオファー"))
    asyncio.run(invoke(sell_btn, as_interaction(it_side)))
    picker = it_side.response.edited[0]["view"]
    it_pub = interaction(A, guild, ch)
    asyncio.run(invoke(next(b for b in buttons(picker) if b.label == "🌐 全員公開"), as_interaction(it_pub)))
    modal = it_pub.response.modals[-1]
    modal.units._value, modal.unit_price._value, modal.duration._value = "10", "50", ""
    it_sub = interaction(A, guild, ch)
    asyncio.run(modal.on_submit(as_interaction(it_sub)))
    assert "オファー枠を追加しました" in must(it_sub.response.edited[0]["embed"].title)
    assert len(cog._kyosai.offer_frames(G, A)) == 1


def test_embed_of_an_open_motion_still_shows_the_deadline():
    m = {"id": 1, "proposer": A, "premium": 0.005, "closes": 100, "status": "open", "yes": 1, "no": 0}
    assert "締切 <t:100:R>" in must(motion_embed(m).description)


def test_offer_panel_auction_mode_toggle_announcement_and_bid_lock_ui(tmp_path, monkeypatch):
    monkeypatch.setattr("domain.approval.is_allowed", lambda *a: True)
    cog, ch, guild, bot = setup_cog(tmp_path)
    guild.system_channel = ch
    guild.me = SimpleNamespace()
    give(bot, A, 50)
    bot.repos.for_guild(G).wallet.balance(B)
    set_test_balance(bot.repos, B, 100_000, guild_id=G)

    # /共済 オファー の「➕ 追加」→「🔨 競り」トグル →「🌐 全員公開」→ モーダル送信で競り枠作成 & 告知投稿
    panel = OfferFramePanel(cog._kyosai, bot.repos.guild, A, G)
    add_btn = next(b for b in buttons(panel) if b.label == "➕ 追加")
    it_add = interaction(A, guild, ch)
    asyncio.run(invoke(add_btn, as_interaction(it_add)))
    side_picker = it_add.followup.sent[0][1]["view"]
    sell_btn = next(b for b in buttons(side_picker) if (b.label or "").startswith("📤 売りオファー"))
    it_side = interaction(A, guild, ch)
    asyncio.run(invoke(sell_btn, as_interaction(it_side)))
    picker = it_side.response.edited[0]["view"]
    auc_btn = next(b for b in buttons(picker) if b.label == "🔨 競り")
    it_mode = interaction(A, guild, ch)
    asyncio.run(invoke(auc_btn, as_interaction(it_mode)))
    assert picker.auction_mode is True and it_mode.response.edited

    pub_btn = next(b for b in buttons(picker) if b.label == "🌐 全員公開")
    it_pub = interaction(A, guild, ch)
    asyncio.run(invoke(pub_btn, as_interaction(it_pub)))
    modal = it_pub.response.modals[-1]
    modal.units._value = "10"
    modal.unit_price._value = "200"
    modal.duration._value = "2時間"
    it_sub = interaction(A, guild, ch)
    asyncio.run(modal.on_submit(as_interaction(it_sub)))
    assert "競り" in must(it_sub.response.edited[0]["embed"].description)
    assert ch.sent and "競り開始" in must(ch.sent[-1].title)

    auc = cog._kyosai.offer_frames(G, A)[0]
    assert auc.auction is True

    # 入札 0 件の間は編集ピッカーを開いて「🏷️ 定価にする」で切り替えられる
    panel2 = OfferFramePanel(cog._kyosai, bot.repos.guild, A, G, selected_id=auc.id)
    edit_btn = next(b for b in buttons(panel2) if b.label == "✏️ 編集")
    it_edit = interaction(A, guild, ch)
    asyncio.run(invoke(edit_btn, as_interaction(it_edit)))
    edit_view = it_edit.followup.sent[0][1]["view"]
    to_fixed_btn = next(b for b in buttons(edit_view) if b.label == "🏷️ 定価にする")
    it_toggle = interaction(A, guild, ch)
    asyncio.run(invoke(to_fixed_btn, as_interaction(it_toggle)))
    assert edit_view.auction_mode is False

    # 1 件入札が付くと編集・削除ボタンがブロックされる
    assert cog._kyosai.bid_offer(G, B, auc.id, 250, 4)[0]
    panel3 = OfferFramePanel(cog._kyosai, bot.repos.guild, A, G, selected_id=auc.id)
    it_edit_blocked = interaction(A, guild, ch)
    asyncio.run(invoke(next(b for b in buttons(panel3) if b.label == "✏️ 編集"), as_interaction(it_edit_blocked)))
    assert "編集できません" in must(it_edit_blocked.response.sent[0]["embed"].title)
    it_del_blocked = interaction(A, guild, ch)
    asyncio.run(invoke(next(b for b in buttons(panel3) if b.label == "🗑️ 削除"), as_interaction(it_del_blocked)))
    assert "削除できません" in must(it_del_blocked.response.sent[0]["embed"].title)


def test_status_panel_offer_auction_bid_modal_and_tick_settlement_announcement(tmp_path, monkeypatch):
    monkeypatch.setattr("domain.approval.is_allowed", lambda *a: True)
    cog, ch, guild, bot = setup_cog(tmp_path)
    guild.system_channel = ch
    guild.me = SimpleNamespace()
    give(bot, A, 20)
    bot.repos.for_guild(G).wallet.balance(B)
    set_test_balance(bot.repos, B, 100_000, guild_id=G)

    ok_auc, auc = cog._kyosai.create_offer_frame(
        G, A, min_delta=-10, unit_price=100, target=kyosai.PUBLIC_TARGET, auction=True
    )
    assert ok_auc and not isinstance(auc, kyosai.Failure)
    auc = auc.frame
    ok_buyout, buyout = cog._kyosai.create_offer_frame(
        G, A, parent_id=auc.id, min_delta=-4, unit_price=500, target=kyosai.user_target(B), auction=False
    )
    assert ok_buyout and not isinstance(buyout, kyosai.Failure)
    buyout = buyout.frame

    panel_b = KyosaiPanel(cog._kyosai, bot.repos.guild, B, G)
    buy_btn = next(b for b in buttons(panel_b) if b.label == "🛒 購入する")
    bid_btn = next(b for b in buttons(panel_b) if b.label == "🔨 競りに入札")
    # 既定選択が個人バイアウト子枠(定価) -> 購入有効・競り入札無効
    assert buy_btn.disabled is False and bid_btn.disabled is True

    # 選択肢を親競り枠へ切り替えるとボタン状態が反転する
    it_pick = interaction(B, guild, ch)
    it_pick.data = {"values": [str(auc.id)]}
    asyncio.run(panel_b._on_pick_offer(as_interaction(it_pick)))
    assert buy_btn.disabled is True and bid_btn.disabled is False

    # 「🔨 競りに入札」→ BidOfferModal 送信で預かり金が確保される
    it_bid = interaction(B, guild, ch)
    asyncio.run(invoke(bid_btn, as_interaction(it_bid)))
    modal = it_bid.response.modals[-1]
    modal.unit_price._value = "200"
    modal.units._value = "5"
    it_sub = interaction(B, guild, ch)
    asyncio.run(modal.on_submit(as_interaction(it_sub)))
    assert "オファー競りに入札しました" in must(it_sub.followup.sent[0][1]["embed"].title)
    redrawn = it_sub.response.edited[0]["view"]  # 元のパネルを、入札が載った状態で描き直す
    assert "最高@200" in next(o.label for o in must(redrawn._offer_select).options if o.value == str(auc.id))
    assert bot.repos.for_guild(G).wallet.balance(B) == 100_000 - 1_000
    # 全員公開の競りへの入札は、告知チャンネルにも出る（パネルは本人にしか見えないため）
    bid_post = ch.sent[-1]
    assert "入札がありました" in must(bid_post.title) and f"<@{B}>" in must(bid_post.description)

    # 締切到達後 _tick_guild で精算され、告知チャンネルへ結果が投稿される
    with bot.repos.db.tx():
        bot.repos.db.conn.execute("UPDATE kyosai_offer_frames SET expiration=0 WHERE id=?", (auc.id,))
    asyncio.run(cog._tick_guild(as_guild(guild)))
    assert cog._kyosai.status(G, B)["units"] == 5
    assert any("共済オファー競りの結果" in must(e.title) for e in ch.sent)
