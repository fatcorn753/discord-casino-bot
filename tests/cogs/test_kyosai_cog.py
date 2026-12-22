"""帝愛共済（/共済 状況・/共済 板・/共済 オファー のパネルと /共済 動議 の動議の投稿）: 投稿を覚え、締めたら結果に書き換えてボタンを外す。

帝愛の競りへの入札・動議への投票は `/共済 状況` のパネル、P2P 売買・気配板・待機入札の取消は `/共済 板` のパネル、
オファー枠の追加・編集・削除は `/共済 オファー` のパネルから操作する（#191・#193・#253）。
どのパネルも、操作が終わると元のパネルを描き直し、更新ボタンは持たない（#241）。
"""

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import discord
import pytest

from cogs.kyosai.board_panel import AskOfferModal, BidOfferModal, BoardPanel, BuyOfferModal, SellOfferModal, board_embed
from cogs.kyosai.cog import KyosaiCog, motion_embed
from cogs.kyosai.house_auction import BidModal
from cogs.kyosai.offer_panel import OfferFramePanel
from cogs.kyosai.panel import KyosaiPanel, offer_auction_post, panel_embed
from domain import kyosai
from infra.db.repositories import open_repositories
from tests.fakes import as_bot, as_guild, as_interaction, buttons, invoke, must, selects
from tests.support import give_test_kyosai_units, make_test_bot, set_test_balance, set_test_debt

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


def test_group_keeps_only_status_board_offer_and_propose():
    """個別の 入札・投票・受諾・取消 と旧 譲渡 コマンドはなく、/共済 は 状況・板・オファー・動議 に整理した（#191・#193・#253）。"""
    assert {c.name for c in KyosaiCog.group.commands} == {"状況", "板", "オファー", "動議"}


def test_status_command_sends_the_governance_panel_without_the_board(tmp_path):
    """`/共済 状況` は口座・ガバナンス専用。入札ボタンと動議 Select だけで、板のタブや売買の選択肢は出さない（#253）。"""
    cog, ch, guild, bot = setup_cog(tmp_path)
    give(bot, A, 5000)
    propose(cog, ch, guild)
    cog._kyosai.tick(G)  # 帝愛の持ち口から競りを出す
    it = interaction(A, guild, ch)
    asyncio.run(invoke(cog.status, cog, as_interaction(it)))
    sent = it.response.sent[0]
    assert sent["ephemeral"] is True and sent["view"] is not None
    assert isinstance(sent["view"], KyosaiPanel)
    labels = [b.label for b in buttons(sent["view"])]
    assert "🔨 入札する" in labels
    assert not [b for b in buttons(sent["view"]) if "板" in (b.label or "")]  # 板のタブは /共済 板 側
    assert not has_offer_select(sent["view"])  # 売買の選択肢も /共済 板 側
    assert "🔄 更新" not in labels  # 更新ボタンはない
    assert "賛成" not in labels and "反対" not in labels  # 投票は、動議を選ぶと開く画面でする
    desc = must(sent["embed"].description)
    assert "最良気配" in desc and "`/共済 板`" in desc  # 最良気配サマリと板への案内


def test_board_command_sends_the_market_panel_with_tabs_and_guidance_back(tmp_path):
    """`/共済 板` は P2P 市場パネル。気配板+半板タブを出し、状況へ戻る導線（Embed の案内）もある（#253）。"""
    cog, ch, guild, bot = setup_cog(tmp_path)
    give(bot, A, 5000)
    it = interaction(A, guild, ch)
    asyncio.run(invoke(cog.board, cog, as_interaction(it)))
    sent = it.response.sent[0]
    assert sent["ephemeral"] is True and isinstance(sent["view"], BoardPanel)
    labels = [b.label for b in buttons(sent["view"])]
    assert "📥 買う板" in labels and "📤 売る板" in labels  # 保有があるので両タブ
    assert "🔨 入札する" not in labels  # 帝愛の競りへの入札は /共済 状況 側
    desc = must(sent["embed"].description)
    assert "📊 気配板" in desc and "📥 買う板" in desc  # 気配板と選択中の半板を併置
    assert "共済 状況" in must(sent["embed"].footer.text)  # 口・配当・競り・動議への案内


def test_status_embed_shows_best_price_summary_and_standby_count_with_board_guidance(tmp_path):
    """`/共済 状況` の Embed に最良売り・最良買い・差の 1 行サマリと、待機入札件数（取消は `/共済 板`）が出る（#253・#255）。"""
    cog, ch, guild, bot = setup_cog(tmp_path)
    give(bot, A, 100)
    bot.repos.for_guild(G).wallet.balance(B)
    set_test_balance(bot.repos, B, 100_000, guild_id=G)
    ok, saved = cog._kyosai.create_offer_frame(G, A, min_delta=-30, unit_price=1_100, target=kyosai.PUBLIC_TARGET)
    assert ok
    ok, _ = cog._kyosai.create_offer_frame(G, A, min_delta=-20, unit_price=1_050, target=kyosai.PUBLIC_TARGET)
    assert ok
    ok, _ = cog._kyosai.create_offer_frame(
        G, B, max_delta=15, unit_price=950, target=kyosai.PUBLIC_TARGET, side=kyosai.SIDE_BUY
    )
    assert ok
    desc = must(panel_embed(cog._kyosai, G, A).description)
    assert "最良気配: 最良売り @1,050 ／ 最良買い @950 ／ 差 100" in desc
    assert "`/共済 板`" in desc
    assert "待機中の競り入札" not in desc  # 待機入札がなければ件数行は出さない

    # standby があれば件数だけ出し、取消は /共済 板 へ案内する
    C = 3
    bot.repos.for_guild(G).wallet.balance(C)
    set_test_balance(bot.repos, C, 100_000, guild_id=G)
    ok, auc = cog._kyosai.create_offer_frame(
        G, A, min_delta=-10, unit_price=100, target=kyosai.PUBLIC_TARGET, auction=True
    )
    assert ok and not isinstance(auc, kyosai.Failure)
    auc = auc.frame
    assert cog._kyosai.bid_offer(G, B, auc.id, 200, 10)[0]
    ok_c, res_c = cog._kyosai.bid_offer(G, C, auc.id, 250, 10)
    assert ok_c and not isinstance(res_c, kyosai.Failure) and res_c["pruned_count"] == 1
    desc_b = must(panel_embed(cog._kyosai, G, B).description)
    assert "待機中の競り入札（返金済み）: **1件**" in desc_b and "`/共済 板`" in desc_b
    assert f"盤 #{auc.id}" not in desc_b  # 一覧は /共済 板 側。状況には件数だけ


def pick_motion(panel, uid, guild, ch, motion_id):
    """動議の選択肢を選び、開いた投票画面（View）と、そのときの interaction を返す。"""
    it = interaction(uid, guild, ch)
    it.data = {"values": [str(motion_id)]}
    asyncio.run(panel._on_pick_motion(as_interaction(it)))
    sent = it.followup.sent[0][1]
    return it, sent


def offer_select(view):
    """半板（row 3）のオファー選択肢を返す。気配板など選択肢がないタブでは出てこない。"""
    return next(c for c in view.children if isinstance(c, discord.ui.Select) and c.row == 3)


def has_offer_select(view):
    return any(isinstance(c, discord.ui.Select) and c.row == 3 for c in view.children)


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
    import cogs.kyosai.house_auction as panel_mod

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


def _open_house_auction(cog, bot, uid=A, balance=100_000):
    """帝愛の持ち口から競りを出し、uid に入札できる残高を持たせる（競りの出品は tick）。"""
    give(bot, B, 100)
    bot.repos.for_guild(G).wallet.balance(uid)  # 口座を作ってから残高を設定する
    set_test_balance(bot.repos, uid, balance, guild_id=G)
    cog._kyosai.tick(G)
    assert cog._kyosai.status(G, uid)["auction"] is not None


def test_board_embed_shows_the_house_auction_section_only_while_it_runs(tmp_path):
    """競りが出ていれば「🔨 帝愛の競り」を別枠で出し、P2P との違いを書く。なければ出さない（#325）。"""
    cog, ch, guild, bot = setup_cog(tmp_path)
    bot.repos.for_guild(G).wallet.balance(A)
    assert "帝愛の競り" not in must(board_embed(cog._kyosai, G, A).description)
    _open_house_auction(cog, bot)
    a = must(cog._kyosai.status(G, A)["auction"])
    desc = must(board_embed(cog._kyosai, G, A).description)
    assert "🔨 帝愛の競り" in desc and f"**{a['units']:,}口**" in desc and "まだ入札なし" in desc
    assert f"<t:{int(a['ends'])}:R>" in desc and f"{cog._kyosai.status(G, A)['house']:,}口" in desc
    for note in (
        "総額入札",
        "手数料 5% はありません",
        "借金があると入札できません",
        "競りは止まりません",
        "混ざりません",
    ):
        assert note in desc
    assert desc.index("📊 気配板") < desc.index("🔨 帝愛の競り") < desc.index("📥 買う板")
    ok, _ = cog._kyosai.bid(G, A, 1000)
    assert ok
    desc2 = must(board_embed(cog._kyosai, G, A).description)
    assert f"<@{A}>" in desc2 and "1,000" in desc2 and "まだ入札なし" not in desc2


def test_board_panel_has_the_house_bid_button_only_while_the_auction_runs(tmp_path):
    cog, ch, guild, bot = setup_cog(tmp_path)
    bot.repos.for_guild(G).wallet.balance(A)
    before = BoardPanel(cog._kyosai, bot.repos.guild, A, G)
    assert "🔨 帝愛の競りに入札" not in [b.label for b in buttons(before)]
    _open_house_auction(cog, bot)
    panel = BoardPanel(cog._kyosai, bot.repos.guild, A, G)
    bid = next(b for b in buttons(panel) if b.label == "🔨 帝愛の競りに入札")
    assert bid.row == 1  # 行 0 のタブ・行 2 の待機取消・行 3 の半板と衝突しない
    assert all(c.row != 1 for c in panel.children if c is not bid)


def test_board_bid_button_opens_the_modal_escrows_redraws_the_board_and_announces(tmp_path, monkeypatch):
    """板の入札ボタン → モーダル → 預かり金 → 板の描き直し（view は BoardPanel）→ 告知。/共済 状況 と同じ処理（#325）。"""
    import cogs.kyosai.house_auction as house_mod

    cog, ch, guild, bot = setup_cog(tmp_path)
    monkeypatch.setattr(house_mod, "announce_channel", lambda g, repo: ch)
    _open_house_auction(cog, bot)
    panel = BoardPanel(cog._kyosai, bot.repos.guild, A, G)
    bid_btn = next(b for b in buttons(panel) if b.label == "🔨 帝愛の競りに入札")
    it = interaction(A, guild, ch)
    asyncio.run(invoke(bid_btn, as_interaction(it)))
    modal = it.response.modals[-1]
    assert isinstance(modal, BidModal)
    modal.amount._value = "1000"
    it2 = interaction(A, guild, ch)
    asyncio.run(modal.on_submit(as_interaction(it2)))
    redrawn = it2.response.edited[0]
    assert isinstance(redrawn["view"], BoardPanel) and "1,000" in must(redrawn["embed"].description)
    assert "📊 気配板" in must(redrawn["embed"].description)  # /共済 状況 ではなく板が描き直される
    notice = it2.followup.sent[0][1]
    assert notice["ephemeral"] is True and "入札しました" in must(notice["embed"].title)
    assert bot.repos.for_guild(G).wallet.balance(A) == 100_000 - 1000  # 入札額は預かり
    post = ch.sent[-1]
    assert "入札" in must(post.title) and f"<@{A}>" in must(post.description) and "1,000" in must(post.description)
    assert "/共済 板" in must(post.description)


def test_board_bid_is_refunded_when_outbid_and_rejected_for_a_debtor(tmp_path, monkeypatch):
    """上回られた入札は返金され、借金がある人は板からも入札できない（検証は既存の bid のまま。#325）。"""
    import cogs.kyosai.house_auction as house_mod

    cog, ch, guild, bot = setup_cog(tmp_path)
    monkeypatch.setattr(house_mod, "announce_channel", lambda g, repo: ch)
    _open_house_auction(cog, bot)
    set_test_balance(bot.repos, B, 100_000, guild_id=G)  # B は give で口座あり
    panel_a = BoardPanel(cog._kyosai, bot.repos.guild, A, G)
    asyncio.run(panel_a.do_bid_house_auction(as_interaction(interaction(A, guild, ch)), 1000))
    panel_b = BoardPanel(cog._kyosai, bot.repos.guild, B, G)
    asyncio.run(panel_b.do_bid_house_auction(as_interaction(interaction(B, guild, ch)), 5000))
    assert bot.repos.for_guild(G).wallet.balance(A) == 100_000  # 上回られたので戻る
    assert bot.repos.for_guild(G).wallet.balance(B) == 100_000 - 5000
    sent_before = len(ch.sent)
    # 借金がある人は入札できない: エラーを返すだけで、画面は変わらず・告知もしない
    uid = 3
    bot.repos.for_guild(G).wallet.balance(uid)
    set_test_balance(bot.repos, uid, 100_000, guild_id=G)
    set_test_debt(bot.repos, uid, 500, guild_id=G)
    panel_c = BoardPanel(cog._kyosai, bot.repos.guild, uid, G)
    it = interaction(uid, guild, ch)
    asyncio.run(panel_c.do_bid_house_auction(as_interaction(it), 10_000))
    assert it.response.sent and not it.response.edited and len(ch.sent) == sent_before
    assert bot.repos.for_guild(G).wallet.balance(uid) == 100_000


def test_status_and_board_bid_buttons_both_work_and_status_keeps_its_own_redraw(tmp_path):
    """/共済 状況 の入札ボタンは残り、押すと従来どおり KyosaiPanel を描き直す。板側のボタンとは独立に動く（#325）。"""
    cog, ch, guild, bot = setup_cog(tmp_path)
    _open_house_auction(cog, bot)
    status_panel = KyosaiPanel(cog._kyosai, bot.repos.guild, A, G)
    assert "🔨 入札する" in [b.label for b in buttons(status_panel)]
    it = interaction(A, guild, ch)
    asyncio.run(status_panel.do_bid(as_interaction(it), 1000))
    assert isinstance(it.response.edited[0]["view"], KyosaiPanel)
    assert "`/共済 板` から" in must(panel_embed(cog._kyosai, G, A).description)  # 板からも入札できる旨


def test_panel_buys_offer_frame_partially_without_typing_ids(tmp_path):
    """オファーの選択肢を選んだ瞬間に購入モーダルが開く 1 ステップ方式（#237）。実行ボタン（row 4）はない。"""
    cog, ch, guild, bot = setup_cog(tmp_path)
    give(bot, A, 100)
    bot.repos.for_guild(G).wallet.balance(B)  # 口座を作ってから残高を設定する
    set_test_balance(bot.repos, B, 100_000, guild_id=G)
    ok, frame = cog._kyosai.create_offer_frame(G, A, min_delta=-100, unit_price=50, target=kyosai.user_target(B))
    assert ok and not isinstance(frame, kyosai.Failure)
    frame = frame.frame
    panel_b = BoardPanel(cog._kyosai, bot.repos.guild, B, G)
    sel = offer_select(panel_b)
    assert not [b for b in buttons(panel_b) if b.row == 4]  # 「購入する」等の実行ボタンは廃止
    assert all(not o.default for o in sel.options)  # 選択状態は持たない（モーダルキャンセル後はタブ再押しで描き直す）
    assert sel.options[0].label.startswith("🎯") and "🌐" not in sel.options[0].label  # 自分宛てにだけ 🎯（#237）
    # 枠を選んだ瞬間に種別に応じたモーダルが開く（ここでは定価枠なので購入モーダル）
    it = interaction(B, guild, ch)
    it.data = {"values": [str(frame.id)]}
    asyncio.run(panel_b._on_pick_buy_offer(as_interaction(it)))
    modal = it.response.modals[-1]
    assert isinstance(modal, BuyOfferModal)
    modal.units._value = "40"
    it2 = interaction(B, guild, ch)
    asyncio.run(modal.on_submit(as_interaction(it2)))
    redrawn = it2.response.edited[0]  # 元の板パネルを、買ったあとの残りで描き直す
    assert "最大 **60口**" in must(redrawn["embed"].description)
    assert "🌐 全員公開" not in must(redrawn["embed"].description)  # 公開枠の 🌐 表記は省略（#237）
    assert "🎯 あなた宛て" in must(redrawn["embed"].description)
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
    # 口を持たない人には「売る板」のタブがない（「買う板」のタブは、押すと描き直す用に残す。気配板はいつも見られる）
    panel_none = BoardPanel(cog._kyosai, bot.repos.guild, B, G)
    assert [b.label for b in buttons(panel_none) if "板" in (b.label or "")] == ["📥 買う板"]

    give(bot, B, 30)
    panel_b = BoardPanel(cog._kyosai, bot.repos.guild, B, G)
    tab = next(b for b in buttons(panel_b) if b.label == "📤 売る板")
    assert tab.style == discord.ButtonStyle.secondary  # 選んでいないタブ
    it = interaction(B, guild, ch)
    asyncio.run(invoke(tab, as_interaction(it)))
    view = it.response.edited[0]["view"]
    assert view.side == kyosai.SIDE_SELL
    labels = [b.label for b in buttons(view)]
    assert "📥 買う板" in labels and "🏷️ 売却する" not in labels and "🛒 購入する" not in labels
    assert not [b for b in buttons(view) if b.row == 4]  # 「売却する」等の実行ボタンは廃止（#237）
    assert next(b for b in buttons(view) if b.label == "📤 売る板").style == discord.ButtonStyle.primary
    sel = offer_select(view)
    assert all(not o.default for o in sel.options) and "🌐" not in sel.options[0].label  # 公開枠の 🌐 は省略（#237）

    # 買い枠を選んだ瞬間に売却モーダルが開く（1ステップ。売れる上限は min(実効口数, 自分の保有口数)）
    it2 = interaction(B, guild, ch)
    it2.data = {"values": [str(saved.frame.id)]}
    asyncio.run(view._on_pick_sell_offer(as_interaction(it2)))
    modal = it2.response.modals[-1]
    assert isinstance(modal, SellOfferModal) and modal.max_units == 20
    modal.units._value = "5"
    it3 = interaction(B, guild, ch)
    asyncio.run(modal.on_submit(as_interaction(it3)))
    redrawn = it3.response.edited[0]  # 売る板のまま、売ったあとの状況で描き直す
    assert redrawn["view"].side == kyosai.SIDE_SELL and "📤 売る板" in must(redrawn["embed"].description)
    assert "売却完了" in must(it3.followup.sent[0][1]["embed"].title)
    assert cog._kyosai.status(G, B)["units"] == 25 and cog._kyosai.status(G, A)["units"] == 5


def test_pressing_the_selected_tab_again_redraws_with_the_latest_offers(tmp_path):
    """更新ボタンの代わりに、選んでいるタブをもう一度押すと、ほかの人のあとからの出品も取り込んで描き直す（#241）。"""
    cog, ch, guild, bot = setup_cog(tmp_path)
    give(bot, A, 100)
    panel_b = BoardPanel(cog._kyosai, bot.repos.guild, B, G)  # 開いた時点では、オファーはないので選択肢も出ない
    assert not has_offer_select(panel_b)
    ok, saved = cog._kyosai.create_offer_frame(G, A, min_delta=-10, unit_price=50, target=kyosai.PUBLIC_TARGET)
    assert ok and not isinstance(saved, kyosai.Failure)
    tab = next(b for b in buttons(panel_b) if b.label == "📥 買う板")
    assert tab.style == discord.ButtonStyle.primary  # 選んでいるタブ
    it = interaction(B, guild, ch)
    asyncio.run(invoke(tab, as_interaction(it)))
    redrawn = it.response.edited[0]
    assert redrawn["view"].side == kyosai.SIDE_BUY
    assert offer_select(redrawn["view"]).options[0].value == str(saved.frame.id)  # 半板の選択肢にも最新の枠が載る
    assert f"#{saved.frame.id}" in must(redrawn["embed"].description)


def test_board_shows_depth_board_next_to_the_half_board_even_for_a_holder_of_no_units(tmp_path):
    """`/共済 板`（#253）: 気配板（#252）と選択中の半板を併置。口が 0 の人も気配と買う板が見られ、タブ再押しで最新に描き直す。"""
    cog, ch, guild, bot = setup_cog(tmp_path)
    bot.repos.for_guild(G).wallet.balance(B)
    panel_b = BoardPanel(cog._kyosai, bot.repos.guild, B, G)
    tab = next(b for b in buttons(panel_b) if b.label == "📥 買う板")
    assert tab.row == 0 and tab.style == discord.ButtonStyle.primary  # 初期タブは買う板
    desc0 = must(board_embed(cog._kyosai, G, B).description)
    assert "全員公開・定価のオファーがありません" in desc0 and "```" not in desc0
    assert "📊 気配板" in desc0 and "📥 買う板" in desc0  # 気配板と半板の併置

    give(bot, A, 100)
    for units, price, target in ((30, 1_100, kyosai.PUBLIC_TARGET), (20, 1_050, kyosai.PUBLIC_TARGET)):
        ok, saved = cog._kyosai.create_offer_frame(G, A, min_delta=-units, unit_price=price, target=target)
        assert ok and not isinstance(saved, kyosai.Failure)
    ok, _ = cog._kyosai.create_offer_frame(G, A, min_delta=-10, unit_price=10, target=kyosai.user_target(B))
    assert ok
    it2 = interaction(B, guild, ch)
    asyncio.run(invoke(tab, as_interaction(it2)))  # 選んでいるタブの再押しで、あとからの出品も取り込む
    view2, desc2 = it2.response.edited[0]["view"], must(it2.response.edited[0]["embed"].description)
    assert view2.side == "buy"
    assert "     30 |    @1,100  |" in desc2 and "     20 |    @1,050  |" in desc2
    assert desc2.index("@1,100") < desc2.index("@1,050") < desc2.index("（買い気配なし）")  # 最良売りが区切り線の直上
    assert "@10 " not in desc2  # 特定ユーザー宛ての枠は気配に載せない
    assert "最良売り" not in desc2  # 片側だけなら差は出さない
    assert offer_select(view2).options[0].value  # 半板の選択肢も同じ画面に出る

    set_test_balance(bot.repos, B, 100_000, guild_id=G)
    ok, _ = cog._kyosai.create_offer_frame(
        G, B, max_delta=15, unit_price=950, target=kyosai.PUBLIC_TARGET, side=kyosai.SIDE_BUY
    )
    assert ok
    it3 = interaction(B, guild, ch)
    asyncio.run(invoke(next(b for b in buttons(view2) if b.label == "📥 買う板"), as_interaction(it3)))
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
    # #239 Phase B: バンドにも方式ボタン（🏷️ 定価 / 🔨 競り）が出る。ここでは 🔨 競りのバンド競り盤を作る
    mode_labels = [b.label for b in buttons(picker) if b.label in ("🏷️ 定価", "🔨 競り")]
    assert mode_labels == ["🏷️ 定価", "🔨 競り"]
    it_auc = interaction(A, guild, ch)
    asyncio.run(invoke(next(b for b in buttons(picker) if b.label == "🔨 競り"), as_interaction(it_auc)))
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
    assert (
        band.side == kyosai.SIDE_BAND
        and band.min_delta == -20
        and band.max_delta == 20
        and band.unit_price is None
        and band.auction is True
    )
    assert "[-20..+20]" in must(it_add.origin_edits[0]["embed"].description)  # ツリーに設定バンドが表示される
    assert "[⇄ バンド 🔨]" in must(it_add.origin_edits[0]["embed"].description)  # 競りバンドはツリーで 🔨 付き

    # band 競り盤の配下には売り競り子・逆競り子を追加できる（#239 Phase B）
    panel_band = OfferFramePanel(cog._kyosai, bot.repos.guild, A, G, selected_id=band.id)
    it_add_b = interaction(A, guild, ch)
    asyncio.run(invoke(next(b for b in buttons(panel_band) if b.label == "➕ 追加"), as_interaction(it_add_b)))
    side_picker_b = it_add_b.followup.sent[0][1]["view"]
    sell_btn_b = next(b for b in buttons(side_picker_b) if (b.label or "").startswith("📤 売りオファー"))
    it_sb = interaction(A, guild, ch)
    asyncio.run(invoke(sell_btn_b, as_interaction(it_sb)))
    picker_b = it_sb.response.edited[0]["view"]
    it_auc_b = interaction(A, guild, ch)
    asyncio.run(invoke(next(b for b in buttons(picker_b) if b.label == "🔨 競り"), as_interaction(it_auc_b)))
    it_pub_b = interaction(A, guild, ch)
    asyncio.run(invoke(next(b for b in buttons(picker_b) if b.label == "🌐 全員公開"), as_interaction(it_pub_b)))
    modal_b = it_pub_b.response.modals[-1]
    modal_b.units._value = "8"
    modal_b.unit_price._value = "100"
    modal_b.duration._value = ""
    it_sub_b = interaction(A, guild, ch)
    asyncio.run(modal_b.on_submit(as_interaction(it_sub_b)))
    assert "オファー枠を追加しました" in must(it_sub_b.response.edited[0]["embed"].title)
    band_after = cog._kyosai.offer_frames(G, A)[0]
    assert len(band_after.children) == 1 and band_after.children[0].side == kyosai.SIDE_SELL
    assert band_after.children[0].auction is True and band_after.children[0].unit_price == 100

    # 📥 買いのルート枠: 買い口数を入れると max_delta が設定される。方式ボタン（定価/競り）が出る（#239）
    it_add2 = interaction(A, guild, ch)
    asyncio.run(invoke(next(b for b in buttons(panel) if b.label == "➕ 追加"), as_interaction(it_add2)))
    side_picker2 = it_add2.followup.sent[0][1]["view"]
    buy_btn = next(b for b in buttons(side_picker2) if (b.label or "").startswith("📥 買いオファー"))
    it_buy = interaction(A, guild, ch)
    asyncio.run(invoke(buy_btn, as_interaction(it_buy)))
    picker2 = it_buy.response.edited[0]["view"]
    mode_labels = [b.label for b in buttons(picker2) if b.label in ("🏷️ 定価", "🔨 競り")]
    assert mode_labels == ["🏷️ 定価", "🔨 競り"]  # 買いも方式（定価/逆競り）を選べる（#239）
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
    assert {b.label for b in buttons(picker) if b.label in ("🏷️ 定価", "🔨 競り")} == {
        "🏷️ 定価",
        "🔨 競り",
    }  # #302: 競りも選択可
    it_pub = interaction(A, guild, ch)
    asyncio.run(invoke(next(b for b in buttons(picker) if b.label == "🌐 全員公開"), as_interaction(it_pub)))
    modal = it_pub.response.modals[-1]
    assert (
        "最小の保有口数" in modal.lower.to_component_dict()["label"]
        and "最大の保有口数" in modal.upper.to_component_dict()["label"]
        and not hasattr(modal, "unit_price")
    )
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
    assert (
        "最小の保有口数" in modal.lower.to_component_dict()["label"]
        and modal.lower._value == "300"
        and modal.upper._value == "300"
    )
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


def test_board_panel_offer_auction_bid_modal_and_tick_settlement_announcement(tmp_path, monkeypatch):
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

    panel_b = BoardPanel(cog._kyosai, bot.repos.guild, B, G)
    sel = offer_select(panel_b)
    assert not [b for b in buttons(panel_b) if b.row == 4]  # 実行ボタンはなく、選択肢から 1 ステップで開く（#237）
    # 単価の安い順（完全単価順。#237）: 親競り枠(100) → バイアウト子枠(500) の順に並ぶ
    assert [o.value for o in sel.options] == [str(auc.id), str(buyout.id)]
    # 定価のバイアウト子枠を選ぶと購入モーダル、親の競り枠を選ぶと入札モーダルが開く
    it_buyout = interaction(B, guild, ch)
    it_buyout.data = {"values": [str(buyout.id)]}
    asyncio.run(panel_b._on_pick_buy_offer(as_interaction(it_buyout)))
    assert isinstance(it_buyout.response.modals[-1], BuyOfferModal)
    assert "🎯" in next(o.label for o in sel.options if o.value == str(buyout.id))  # 自分宛てにだけ 🎯
    assert "🌐" not in next(o.label for o in sel.options if o.value == str(auc.id))  # 公開枠の 🌐 は省略

    # 競り枠を選ぶと BidOfferModal が開き、送信で預かり金が確保される
    it_pick = interaction(B, guild, ch)
    it_pick.data = {"values": [str(auc.id)]}
    asyncio.run(panel_b._on_pick_buy_offer(as_interaction(it_pick)))
    modal = it_pick.response.modals[-1]
    assert isinstance(modal, BidOfferModal)
    modal.unit_price._value = "200"
    modal.units._value = "5"
    it_sub = interaction(B, guild, ch)
    asyncio.run(modal.on_submit(as_interaction(it_sub)))
    assert "オファー競りに入札しました" in must(it_sub.followup.sent[0][1]["embed"].title)
    redrawn = it_sub.response.edited[0]["view"]  # 元のパネルを、入札が載った状態で描き直す
    assert "最高@200" in next(o.label for o in offer_select(redrawn).options if o.value == str(auc.id))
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


def test_board_panel_lists_standby_bids_and_row2_select_cancels_one(tmp_path, monkeypatch):
    """`/共済 板` に待機中（返金済み standby）の競り入札の一覧が出て、row 2 の「↩️ 待機入札を取消」Select からその場で取消できる（#255・#253）。"""
    monkeypatch.setattr("domain.approval.is_allowed", lambda *a: True)
    C = 3
    cog, ch, guild, bot = setup_cog(tmp_path)
    give(bot, A, 10)
    for uid in (B, C):
        bot.repos.for_guild(G).wallet.balance(uid)
        set_test_balance(bot.repos, uid, 100_000, guild_id=G)
    ok, saved = cog._kyosai.create_offer_frame(
        G, A, min_delta=-10, unit_price=100, target=kyosai.PUBLIC_TARGET, auction=True
    )
    assert ok and not isinstance(saved, kyosai.Failure)
    auc = saved.frame
    assert cog._kyosai.bid_offer(G, B, auc.id, 200, 10)[0]
    ok_c, res_c = cog._kyosai.bid_offer(G, C, auc.id, 250, 10)
    assert ok_c and not isinstance(res_c, kyosai.Failure) and res_c["pruned_count"] == 1  # B は返金済み standby へ
    assert len(cog._kyosai.standby_bids(G, B)) == 1

    # 板の Embed に自分の待機入札の一覧が出る
    desc = must(board_embed(cog._kyosai, G, B).description)
    assert "待機中の入札" in desc and f"盤 #{auc.id}" in desc and "200" in desc

    # パネルの row 2（タブ row0・オファー row3 とは別）に取消 Select が出る
    panel_b = BoardPanel(cog._kyosai, bot.repos.guild, B, G)
    row2 = [s for s in selects(panel_b) if s.row == 2]
    assert len(row2) == 1 and "↩️ 待機入札を取消" in (row2[0].placeholder or "")
    bid_id = int(row2[0].options[0].value)

    # 選ぶとその場でキャンセルされ、パネルが描き直され、本人にだけ結果が出る
    it = interaction(B, guild, ch)
    it.data = {"values": [str(bid_id)]}
    asyncio.run(panel_b._on_pick_standby_cancel(as_interaction(it)))
    redrawn = it.response.edited[0]
    assert isinstance(redrawn["view"], BoardPanel)
    assert "取り消しました" in must(it.followup.sent[0][1]["embed"].title)
    assert cog._kyosai.standby_bids(G, B) == []
    assert [s for s in selects(redrawn["view"]) if s.row == 2] == []  # もう出ない

    # active 入札や他人の入札は手動キャンセルできない
    c_bid_id = cog._kyosai.standby_bids(G, C)  # C は active なので standby 一覧は空
    assert c_bid_id == []
    ok_x, why_x = cog._kyosai.cancel_standby_bid(G, B, 999999)
    assert not ok_x and isinstance(why_x, kyosai.Failure) and why_x.code == "kyosai_bid_not_found"


def _with_announce(guild, ch):
    """テスト用ギルドに告知チャンネル（システムチャンネル）を足す。"""
    guild.system_channel = ch
    guild.me = SimpleNamespace(id=999)


def test_offer_panel_buy_root_auction_toggle_creates_reverse_auction_and_announces(tmp_path, monkeypatch):
    """📥 買いのルート追加で 🔨 競り を選ぶと逆競り枠ができ、全員公開なら告知チャンネルに開始を投稿する（#239）。"""
    monkeypatch.setattr("domain.approval.is_allowed", lambda *a: True)
    cog, ch, guild, bot = setup_cog(tmp_path)
    _with_announce(guild, ch)
    bot.repos.for_guild(G).wallet.balance(A)
    set_test_balance(bot.repos, A, 100_000, guild_id=G)
    give(bot, A, 100)

    it_cmd = interaction(A, guild, ch)
    asyncio.run(invoke(cog.offer_frames, cog, as_interaction(it_cmd)))
    panel = it_cmd.response.sent[0]["view"]
    it_add = interaction(A, guild, ch)
    asyncio.run(invoke(next(b for b in buttons(panel) if b.label == "➕ 追加"), as_interaction(it_add)))
    side_picker = it_add.followup.sent[0][1]["view"]
    buy_btn = next(b for b in buttons(side_picker) if (b.label or "").startswith("📥 買いオファー"))
    it_buy = interaction(A, guild, ch)
    asyncio.run(invoke(buy_btn, as_interaction(it_buy)))
    picker = it_buy.response.edited[0]["view"]
    it_mode = interaction(A, guild, ch)
    asyncio.run(invoke(next(b for b in buttons(picker) if b.label == "🔨 競り"), as_interaction(it_mode)))
    picker2 = it_mode.response.edited[0]["view"]
    assert next(b for b in buttons(picker2) if b.label == "🔨 競り").style == discord.ButtonStyle.primary
    it_pub = interaction(A, guild, ch)
    asyncio.run(invoke(next(b for b in buttons(picker2) if b.label == "🌐 全員公開"), as_interaction(it_pub)))
    modal = it_pub.response.modals[-1]
    assert "買い提示上限単価" in modal.unit_price.to_component_dict()["label"]  # 逆競りでは単価 = 買い手の提示上限
    modal.units._value = "30"
    modal.unit_price._value = "100"
    modal.duration._value = ""
    it_sub = interaction(A, guild, ch)
    asyncio.run(modal.on_submit(as_interaction(it_sub)))
    assert "オファー枠を追加しました" in must(it_sub.response.edited[0]["embed"].title)
    assert "📥 買い・🔨 逆競り" in must(it_sub.response.edited[0]["embed"].description)
    frame = cog._kyosai.offer_frames(G, A)[0]
    assert frame.side == kyosai.SIDE_BUY and frame.auction is True and frame.max_delta == 30 and frame.unit_price == 100
    # 公開の逆競り開始が告知チャンネルへ（「📤 売る板」への誘導つき）
    assert ch.sent and "逆競り" in must(ch.sent[-1].description) and "📤 売る板" in must(ch.sent[-1].description)


def test_status_panel_sell_tab_opens_ask_modal_for_reverse_frame(tmp_path, monkeypatch):
    """「📤 売る板」に逆競り枠が載り、選ぶと売り入札モーダル（希望売却単価×希望口数）が開いて譲渡ロックされる（#239）。"""
    monkeypatch.setattr("domain.approval.is_allowed", lambda *a: True)
    cog, ch, guild, bot = setup_cog(tmp_path)
    _with_announce(guild, ch)
    bot.repos.for_guild(G).wallet.balance(A)
    set_test_balance(bot.repos, A, 100_000, guild_id=G)
    ok, saved = cog._kyosai.create_offer_frame(
        G, A, max_delta=20, unit_price=100, target=kyosai.PUBLIC_TARGET, side=kyosai.SIDE_BUY, auction=True
    )
    assert ok and not isinstance(saved, kyosai.Failure)
    give(bot, B, 30)

    panel_b = BoardPanel(cog._kyosai, bot.repos.guild, B, G)
    tab = next(b for b in buttons(panel_b) if b.label == "📤 売る板")
    it = interaction(B, guild, ch)
    asyncio.run(invoke(tab, as_interaction(it)))
    view = it.response.edited[0]["view"]
    desc = must(it.response.edited[0]["embed"].description)
    assert "🔨 逆競りオファー" in desc
    assert "譲渡可能 **30口**" in must(panel_embed(cog._kyosai, G, B).description)  # ロック前は全額譲渡可能
    opt = offer_select(view).options[0]
    assert opt.value == str(saved.frame.id) and "🔨" in opt.label and "買い上限" in opt.label

    # 選んだ瞬間に売り入札モーダルが開く（売れる上限は min(実効口数, 譲渡可能口数)）
    it2 = interaction(B, guild, ch)
    it2.data = {"values": [str(saved.frame.id)]}
    asyncio.run(view._on_pick_sell_offer(as_interaction(it2)))
    modal = it2.response.modals[-1]
    assert isinstance(modal, AskOfferModal) and modal.max_units == 20
    assert (
        "希望売却単価" in must(modal.unit_price.to_component_dict()["label"]) and modal.unit_price._value == "100"
    )  # 既定値は上限単価
    modal.unit_price._value = "80"
    modal.units._value = "6"
    it3 = interaction(B, guild, ch)
    asyncio.run(modal.on_submit(as_interaction(it3)))
    notice = must(it3.followup.sent[0][1]["embed"])
    assert "売り入札しました" in notice.title and "ロック" in notice.description
    assert "譲渡可能 **24口**（🔒 売り入札でロック中 6口）" in must(
        panel_embed(cog._kyosai, G, B).description
    )  # 状況 Embed にロック内訳が出る
    assert cog._kyosai.locked_units(G, B) == 6 and cog._kyosai.transferable_units(G, B) == 24
    assert cog._kyosai.status(G, B)["units"] == 30  # 所有権は本人のまま
    assert any("売り入札" in must(e.title) for e in ch.sent)  # 公開盤への売り入札を告知


def test_status_panel_lists_standby_sell_bid_and_row2_cancels_it(tmp_path, monkeypatch):
    """押し出された売り入札（standby）は「待機中の入札」に出て row 2 の取消 Select でその場で取り消せる（#239・#255）。"""
    monkeypatch.setattr("domain.approval.is_allowed", lambda *a: True)
    C = 3
    cog, ch, guild, bot = setup_cog(tmp_path)
    bot.repos.for_guild(G).wallet.balance(A)
    set_test_balance(bot.repos, A, 100_000, guild_id=G)
    give(bot, B, 10)
    give(bot, C, 10)
    ok, saved = cog._kyosai.create_offer_frame(
        G, A, max_delta=10, unit_price=100, target=kyosai.PUBLIC_TARGET, side=kyosai.SIDE_BUY, auction=True
    )
    assert ok and not isinstance(saved, kyosai.Failure)
    auc = saved.frame
    assert cog._kyosai.ask_offer(G, B, auc.id, 90, 10)[0]
    ok_c, res_c = cog._kyosai.ask_offer(G, C, auc.id, 80, 10)
    assert (
        ok_c and not isinstance(res_c, kyosai.Failure) and res_c["pruned_count"] == 1
    )  # 安い C が枠を埋め、B は standby へ

    desc = must(board_embed(cog._kyosai, G, B).description)
    assert "待機中の入札" in desc and "ロック解除済み" in desc and f"盤 #{auc.id}" in desc
    panel_b = BoardPanel(cog._kyosai, bot.repos.guild, B, G)
    row2 = [s for s in selects(panel_b) if s.row == 2]
    assert len(row2) == 1 and "売り入札" in row2[0].options[0].label
    bid_id = int(row2[0].options[0].value)

    it = interaction(B, guild, ch)
    it.data = {"values": [str(bid_id)]}
    asyncio.run(panel_b._on_pick_standby_cancel(as_interaction(it)))
    notice = must(it.followup.sent[0][1]["embed"])
    assert "取り消しました" in notice.title and "ロック" in notice.description
    assert cog._kyosai.standby_bids(G, B) == []
    assert cog._kyosai.locked_units(G, B) == 0 and cog._kyosai.transferable_units(G, B) == 10


def test_status_panel_band_auction_board_lists_both_side_children_and_standby_cancel(tmp_path, monkeypatch):
    """band 競り盤（#239 Phase B）では「📥 買う板」に売り競り子・「📤 売る板」に買い競り子が親競り盤つきで載り、
    押し出された standby 入札は「待機中の入札」と row 2 の取消 Select でその場で取り消せる。"""
    monkeypatch.setattr("domain.approval.is_allowed", lambda *a: True)
    C, D = 3, 4
    cog, ch, guild, bot = setup_cog(tmp_path)
    _with_announce(guild, ch)
    bot.repos.for_guild(G).wallet.balance(A)
    set_test_balance(bot.repos, A, 100_000, guild_id=G)
    for uid in (B, C, D):
        bot.repos.for_guild(G).wallet.balance(uid)
        set_test_balance(bot.repos, uid, 100_000, guild_id=G)
    give(bot, C, 10)
    svc = cog._kyosai
    ok, saved = svc.create_offer_frame(
        G, A, min_delta=-10, max_delta=10, side=kyosai.SIDE_BAND, auction=True, target=kyosai.PUBLIC_TARGET
    )
    assert ok and not isinstance(saved, kyosai.Failure)
    band = saved.frame
    ok_s, saved_sc = svc.create_offer_frame(
        G,
        A,
        parent_id=band.id,
        min_delta=-8,
        unit_price=100,
        side=kyosai.SIDE_SELL,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
    )
    assert ok_s and not isinstance(saved_sc, kyosai.Failure)
    sc = saved_sc.frame
    ok_b, saved_bc = svc.create_offer_frame(
        G,
        A,
        parent_id=band.id,
        max_delta=6,
        unit_price=100,
        side=kyosai.SIDE_BUY,
        auction=True,
        target=kyosai.PUBLIC_TARGET,
    )
    assert ok_b and not isinstance(saved_bc, kyosai.Failure)
    bc = saved_bc.frame

    # 「📥 買う板」には band 自身ではなく売り競り子だけが「親競り盤 #band」つきで載り、選ぶと入札モーダルが開く
    panel_b = BoardPanel(svc, bot.repos.guild, B, G)
    it = interaction(B, guild, ch)
    asyncio.run(invoke(next(b for b in buttons(panel_b) if b.label == "📥 買う板"), as_interaction(it)))
    view = it.response.edited[0]["view"]
    desc = must(it.response.edited[0]["embed"].description)
    assert f"🔨 競りオファー #{sc.id}" in desc and f"親競り盤 #{band.id}" in desc
    assert [o.value for o in offer_select(view).options] == [str(sc.id)]
    it2 = interaction(B, guild, ch)
    it2.data = {"values": [str(sc.id)]}
    asyncio.run(view._on_pick_buy_offer(as_interaction(it2)))
    modal = it2.response.modals[-1]
    assert isinstance(modal, BidOfferModal)
    modal.unit_price._value = "200"
    modal.units._value = "5"
    it3 = interaction(B, guild, ch)
    asyncio.run(modal.on_submit(as_interaction(it3)))
    assert "入札しました" in must(it3.followup.sent[0][1]["embed"].title)

    # 「📤 売る板」には買い競り子だけが載り、選ぶと売り入札モーダルが開いて譲渡ロックされる
    panel_c = BoardPanel(svc, bot.repos.guild, C, G)
    itc = interaction(C, guild, ch)
    asyncio.run(invoke(next(b for b in buttons(panel_c) if b.label == "📤 売る板"), as_interaction(itc)))
    viewc = itc.response.edited[0]["view"]
    assert f"🔨 逆競りオファー #{bc.id}" in must(itc.response.edited[0]["embed"].description)
    assert [o.value for o in offer_select(viewc).options] == [str(bc.id)]
    itc2 = interaction(C, guild, ch)
    itc2.data = {"values": [str(bc.id)]}
    asyncio.run(viewc._on_pick_sell_offer(as_interaction(itc2)))
    modalc = itc2.response.modals[-1]
    assert isinstance(modalc, AskOfferModal)
    modalc.unit_price._value = "100"
    modalc.units._value = "5"
    itc3 = interaction(C, guild, ch)
    asyncio.run(modalc.on_submit(as_interaction(itc3)))
    assert "売り入札しました" in must(itc3.followup.sent[0][1]["embed"].title)
    assert svc.locked_units(G, C) == 5 and svc.transferable_units(G, C) == 5

    # D が高単価で入札すると B は standby へ押し出され、「待機中の入札」に出て row 2 の取消 Select で取消できる
    ok_d, res_d = svc.bid_offer(G, D, sc.id, 300, 8)
    assert ok_d and not isinstance(res_d, kyosai.Failure) and res_d["pruned_count"] == 1
    standby = svc.standby_bids(G, B)
    assert len(standby) == 1 and standby[0]["board_frame_id"] == band.id and standby[0]["side"] == "buy"
    desc_b = must(board_embed(svc, G, B).description)
    assert "待機中の入札" in desc_b and f"盤 #{band.id}" in desc_b
    panel_b2 = BoardPanel(svc, bot.repos.guild, B, G)
    row2 = [s for s in selects(panel_b2) if s.row == 2]
    assert len(row2) == 1 and "↩️ 待機入札を取消" in (row2[0].placeholder or "")
    it4 = interaction(B, guild, ch)
    it4.data = {"values": [row2[0].options[0].value]}
    asyncio.run(panel_b2._on_pick_standby_cancel(as_interaction(it4)))
    assert "取り消しました" in must(it4.followup.sent[0][1]["embed"].title)
    assert svc.standby_bids(G, B) == []

    # 告知フォーマットは実改行（リテラル \n ではない）で出力される
    post = offer_auction_post(
        {
            "frame_id": band.id,
            "seller": A,
            "target_kind": kyosai.TARGET_PUBLIC,
            "status": "settled",
            "available_units": 10,
            "sold_units": 2,
            "total": 400,
            "fee": 20,
            "refunded_bids": 0,
            "winners": [{"buyer": B, "units": 2, "unit_price": 200, "total": 400, "fee": 20}],
            "side": kyosai.SIDE_BAND,
        }
    )
    assert post is not None and "\n約定:" in post[1] and "\\n" not in post[1]
