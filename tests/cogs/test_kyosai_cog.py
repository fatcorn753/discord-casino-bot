"""帝愛共済（/共済 状況・/共済 オファー のパネルと /共済 動議 の動議の投稿）: 投稿を覚え、締めたら結果に書き換えてボタンを外す。

入札・投票・購入は `/共済 状況` のパネル、オファー枠の追加・編集・削除は `/共済 オファー` のパネルから操作する（#191・#193）。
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
    assert "🔨 入札する" in labels and "🔄 更新" in labels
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
    assert "入札しました" in must(it2.response.sent[0]["embed"].title)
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
    ok, frame = cog._kyosai.create_offer_frame(G, A, units=100, unit_price=50, target=kyosai.user_target(B))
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
    assert "購入完了" in must(it2.response.sent[0]["embed"].title)
    assert cog._kyosai.status(G, B)["units"] == 40
    assert cog._kyosai.buyable_offers(G, B)[0]["effective_units"] == 60


def test_panel_switches_to_the_sell_side_and_sells_into_a_buy_offer(tmp_path, monkeypatch):
    monkeypatch.setattr("domain.approval.is_allowed", lambda *a: True)
    cog, ch, guild, bot = setup_cog(tmp_path)
    bot.repos.for_guild(G).wallet.balance(A)
    set_test_balance(bot.repos, A, 10_000, guild_id=G)
    ok, saved = cog._kyosai.create_offer_frame(
        G, A, units=20, unit_price=100, target=kyosai.PUBLIC_TARGET, side=kyosai.SIDE_BUY
    )
    assert ok and not isinstance(saved, kyosai.Failure) and saved.fills == ()
    # 口を持たない人には「売る」側への切替ボタンがない
    panel_none = KyosaiPanel(cog._kyosai, bot.repos.guild, B, G)
    assert not [b for b in buttons(panel_none) if "売る" in (b.label or "")]

    give(bot, B, 30)
    panel_b = KyosaiPanel(cog._kyosai, bot.repos.guild, B, G)
    switch = next(b for b in buttons(panel_b) if b.label == "📤 売る（買い枠の一覧）")
    it = interaction(B, guild, ch)
    asyncio.run(invoke(switch, as_interaction(it)))
    view = it.response.edited[0]["view"]
    assert view.side == kyosai.SIDE_SELL and view.offer_id == saved.frame.id
    labels = [b.label for b in buttons(view)]
    assert "📥 買う（売り枠の一覧）" in labels and "🏷️ 売却する" in labels and "🛒 購入する" not in labels

    sell_btn = next(b for b in buttons(view) if b.label == "🏷️ 売却する")
    it2 = interaction(B, guild, ch)
    asyncio.run(invoke(sell_btn, as_interaction(it2)))
    modal = it2.response.modals[-1]
    assert modal.max_units == 20
    modal.units._value = "5"
    it3 = interaction(B, guild, ch)
    asyncio.run(modal.on_submit(as_interaction(it3)))
    assert "売却完了" in must(it3.response.sent[0]["embed"].title)
    assert cog._kyosai.status(G, B)["units"] == 25 and cog._kyosai.status(G, A)["units"] == 5


def test_offer_command_opens_frame_panel_and_adds_root_and_child_frames(tmp_path):
    cog, ch, guild, bot = setup_cog(tmp_path)
    give(bot, A, 100)

    it_cmd = interaction(A, guild, ch)
    asyncio.run(invoke(cog.offer_frames, cog, as_interaction(it_cmd)))
    sent = it_cmd.response.sent[0]
    assert sent["ephemeral"] is True and isinstance(sent["view"], OfferFramePanel)
    panel = sent["view"]

    # ルート選択状態で「➕ 追加」→ 📤 売りオファー → 全員公開 → モーダル送信
    add_btn = next(b for b in buttons(panel) if b.label == "➕ 追加")
    it_add = interaction(A, guild, ch)
    asyncio.run(invoke(add_btn, as_interaction(it_add)))
    side_picker = it_add.response.sent[0]["view"]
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
    assert "オファー枠を追加しました" in must(it_sub.response.sent[0]["embed"].title)

    roots = cog._kyosai.offer_frames(G, A)
    assert len(roots) == 1 and roots[0].units == 100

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
    picker2 = it_add2.response.sent[0]["view"]
    picker2._user_select._values = [SimpleNamespace(id=B, bot=False)]
    it_user = interaction(A, guild, ch)
    asyncio.run(picker2._on_pick_user(as_interaction(it_user)))
    modal2 = it_user.response.modals[-1]
    modal2.units._value = ""
    modal2.unit_price._value = ""
    modal2.duration._value = "12時間"
    it_sub2 = interaction(A, guild, ch)
    asyncio.run(modal2.on_submit(as_interaction(it_sub2)))
    assert "オファー枠を追加しました" in must(it_sub2.response.sent[0]["embed"].title)
    roots_after = cog._kyosai.offer_frames(G, A)
    assert len(roots_after[0].children) == 1
    assert roots_after[0].children[0].target == kyosai.user_target(B)
    assert roots_after[0].children[0].unit_price == 50


def test_offer_panel_edits_and_deletes_frame_with_subtree(tmp_path):
    cog, ch, guild, bot = setup_cog(tmp_path)
    give(bot, A, 50)
    ok_p, parent = cog._kyosai.create_offer_frame(G, A, units=50, unit_price=100, target=kyosai.PRIVATE_TARGET)
    assert ok_p and not isinstance(parent, kyosai.Failure)
    parent = parent.frame
    ok_c, _ = cog._kyosai.create_offer_frame(G, A, parent_id=parent.id, units=10, unit_price=80)
    assert ok_c

    panel = OfferFramePanel(cog._kyosai, bot.repos.guild, A, G, selected_id=parent.id)
    edit_btn = next(b for b in buttons(panel) if b.label == "✏️ 編集")
    it_edit = interaction(A, guild, ch)
    asyncio.run(invoke(edit_btn, as_interaction(it_edit)))
    edit_view = it_edit.response.sent[0]["view"]
    pub_btn = next(b for b in buttons(edit_view) if b.label == "🌐 全員公開にして編集")
    it_pub = interaction(A, guild, ch)
    asyncio.run(invoke(pub_btn, as_interaction(it_pub)))
    modal = it_pub.response.modals[-1]
    modal.unit_price._value = "120"
    it_sub = interaction(A, guild, ch)
    asyncio.run(modal.on_submit(as_interaction(it_sub)))
    assert "オファー枠を更新しました" in must(it_sub.response.sent[0]["embed"].title)
    assert cog._kyosai.offer_frames(G, A)[0].unit_price == 120
    assert cog._kyosai.offer_frames(G, A)[0].target == kyosai.PUBLIC_TARGET

    del_btn = next(b for b in buttons(panel) if b.label == "🗑️ 削除")
    it_del = interaction(A, guild, ch)
    asyncio.run(invoke(del_btn, as_interaction(it_del)))
    assert "削除しました" in it_del.followup.sent[0][0][0]
    assert cog._kyosai.offer_frames(G, A) == []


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
    side_picker = it_add.response.sent[0]["view"]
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
    assert "競り" in must(it_sub.response.sent[0]["embed"].description)
    assert ch.sent and "競り開始" in must(ch.sent[-1].title)

    auc = cog._kyosai.offer_frames(G, A)[0]
    assert auc.auction is True

    # 入札 0 件の間は編集ピッカーを開いて「🏷️ 定価にする」で切り替えられる
    panel2 = OfferFramePanel(cog._kyosai, bot.repos.guild, A, G, selected_id=auc.id)
    edit_btn = next(b for b in buttons(panel2) if b.label == "✏️ 編集")
    it_edit = interaction(A, guild, ch)
    asyncio.run(invoke(edit_btn, as_interaction(it_edit)))
    edit_view = it_edit.response.sent[0]["view"]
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
        G, A, units=10, unit_price=100, target=kyosai.PUBLIC_TARGET, auction=True
    )
    assert ok_auc and not isinstance(auc, kyosai.Failure)
    auc = auc.frame
    ok_buyout, buyout = cog._kyosai.create_offer_frame(
        G, A, parent_id=auc.id, units=4, unit_price=500, target=kyosai.user_target(B), auction=False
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
    assert "オファー競りに入札しました" in must(it_sub.response.sent[0]["embed"].title)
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
