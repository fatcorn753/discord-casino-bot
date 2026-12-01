"""帝愛共済（/共済 状況 のパネルと /共済 動議 の動議の投稿）: 投稿を覚え、締めたら結果に書き換えてボタンを外す。

入札・投票・受諾・取消は個別コマンドを持たず、`/共済 状況` のパネル（ボタン・選択肢・モーダル）から操作する（#191）。
"""

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import discord
import pytest

from cogs.kyosai.cog import KyosaiCog, motion_embed
from cogs.kyosai.panel import KyosaiPanel
from infra.db.repositories import open_repositories
from tests.fakes import as_bot, as_guild, as_interaction, buttons, invoke, must
from tests.support import give_test_kyosai_units, make_test_bot, set_test_balance

G, A, B = 10, 1, 2
CH, MSG = 555, 4242

pytestmark = pytest.mark.real_scope


class Response:
    def __init__(self):
        self.sent, self.edited, self.modals = [], [], []

    async def send_message(self, *args, **kw):
        self.sent.append(kw)

    async def edit_message(self, **kw):
        self.edited.append(kw)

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

    return SimpleNamespace(
        guild_id=G,
        guild=guild,
        channel_id=CH,
        message=ch.msg,
        user=SimpleNamespace(id=uid, mention=f"<@{uid}>"),
        response=Response(),
        followup=Followup(),
        original_response=original_response,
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
    """個別の 入札・投票・受諾・取消 コマンドは削除し、/共済 は 状況・譲渡・動議 に整理した（#191）。"""
    assert {c.name for c in KyosaiCog.group.commands} == {"状況", "譲渡", "動議"}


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
    assert "🔨 入札する" in labels and "賛成" in labels and "反対" in labels and "🔄 更新" in labels


def test_panel_vote_updates_the_announcement_post_and_the_panel(tmp_path):
    """パネルの賛成・反対ボタンで投票したときも、告知の投稿が最新の票数の Embed に書き換わり、ボタン（view）は渡されない。"""
    cog, ch, guild, bot = setup_cog(tmp_path)
    give(bot, A, 5000)
    give(bot, B, 100)
    mid = propose(cog, ch, guild)
    panel = KyosaiPanel(cog._kyosai, bot.repos.guild, B, G)
    assert panel.motion_id == mid  # 動議が1件なら最初から選ばれている
    no_btn = next(b for b in buttons(panel) if b.label == "反対")
    it = interaction(B, guild, ch)
    asyncio.run(invoke(no_btn, as_interaction(it)))
    edit = ch.msg.edits[-1]
    assert "view" not in edit  # 告知のボタンは残す
    assert "反対 **100口**" in must(edit["embed"].description)  # 最新の票数に書き換わる
    assert it.response.edited and it.response.edited[0].get("view") is not None  # パネルは最新の状況で描き直す
    assert "反対" in it.followup.sent[0][0][0]


def test_panel_motion_select_changes_the_target(tmp_path):
    cog, ch, guild, bot = setup_cog(tmp_path)
    give(bot, A, 5000)
    give(bot, B, 200)
    mid_a = propose(cog, ch, guild, uid=A)
    propose(cog, ch, guild, uid=B)
    panel = KyosaiPanel(cog._kyosai, bot.repos.guild, B, G)
    it = interaction(B, guild, ch)
    it.data = {"values": [str(mid_a)]}
    asyncio.run(panel._on_pick_motion(as_interaction(it)))
    assert panel.motion_id == mid_a and it.response.edited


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


def test_panel_accept_and_cancel_offers_without_typing_ids(tmp_path):
    cog, ch, guild, bot = setup_cog(tmp_path)
    give(bot, A, 1000)
    bot.repos.for_guild(G).wallet.balance(B)  # 口座を作ってから残高を設定する
    set_test_balance(bot.repos, B, 100_000, guild_id=G)
    ok, oid = cog._kyosai.offer(G, A, B, 100, 5000)
    assert ok and oid
    panel_b = KyosaiPanel(cog._kyosai, bot.repos.guild, B, G)
    assert panel_b.offer_id == oid  # 申し出が1件なら最初から選ばれている
    accept = next(b for b in buttons(panel_b) if b.label == "✅ 受諾する")
    it = interaction(B, guild, ch)
    asyncio.run(invoke(accept, as_interaction(it)))
    assert "受け取りました" in it.followup.sent[0][0][0]
    assert cog._kyosai.status(G, B)["units"] == 100

    ok, oid2 = cog._kyosai.offer(G, A, B, 50, 0)
    assert ok and oid2
    panel_a = KyosaiPanel(cog._kyosai, bot.repos.guild, A, G)
    assert panel_a.offer_id == oid2
    cancel = next(b for b in buttons(panel_a) if b.label == "❌ 取消する")
    it = interaction(A, guild, ch)
    asyncio.run(invoke(cancel, as_interaction(it)))
    assert "取り消しました" in it.followup.sent[0][0][0]
    assert cog._kyosai.offers(G, A) == []


def test_embed_of_an_open_motion_still_shows_the_deadline():
    m = {"id": 1, "proposer": A, "premium": 0.005, "closes": 100, "status": "open", "yes": 1, "no": 0}
    assert "締切 <t:100:R>" in must(motion_embed(m).description)
