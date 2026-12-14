"""黒服狙撃（cogs/casino/manhunt_engine.py / manhunt_ui.py）の統合テスト。"""

import asyncio
import random
from types import SimpleNamespace

import pytest

from cogs.casino import manhunt_engine as engine
from cogs.casino import manhunt_ui as ui_mod
from domain.games import manhunt as rules
from domain.types import INITIAL_BALANCE
from tests.fakes import as_interaction, buttons, freeze_time, must
from tests.support import make_casino_deps, make_test_bot

G = 10
GUARD_UID = 1
HIDER_UID = 2


class Message:
    def __init__(self) -> None:
        self.edits: list[dict] = []

    async def edit(self, **kw) -> None:
        self.edits.append(kw)


class EphemeralMessage:
    def __init__(self) -> None:
        self.edits: list[dict] = []

    async def edit(self, **kw) -> None:
        self.edits.append(kw)


class Response:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.edited: list[dict] = []
        self.done = False

    def is_done(self) -> bool:
        return self.done

    async def defer(self) -> None:
        self.done = True

    async def send_message(self, *args, **kw) -> None:
        if args:
            kw["content"] = args[0]
        self.sent.append(kw)
        self.done = True

    async def edit_message(self, **kw) -> None:
        self.edited.append(kw)
        self.done = True


class Followup:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, *args, **kw):
        if args:
            kw["content"] = args[0]
        msg = EphemeralMessage()
        kw["_msg"] = msg
        self.sent.append(kw)
        return msg


def make_it(bot, uid: int, public_msg: Message | None = None):
    msg = public_msg or Message()

    async def original_response():
        return msg

    return SimpleNamespace(
        guild_id=G,
        channel_id=50,
        user=SimpleNamespace(id=uid, display_name=f"u{uid}"),
        client=bot,
        response=Response(),
        followup=Followup(),
        original_response=original_response,
    )


def run(coro):
    return asyncio.run(coro)


def assert_clean(bot, *uids: int) -> None:
    assert bot.repos.db.conn.execute("SELECT COUNT(*) FROM escrow").fetchone()[0] == 0
    for uid in uids:
        assert not bot.sessions.is_active(uid)
        total = bot.repos.db.conn.execute("SELECT SUM(delta) FROM ledger WHERE user_id=?", (uid,)).fetchone()[0]
        assert total == bot.repos.for_guild(G).wallet.balance(uid)


@pytest.fixture
def bot(tmp_path):
    b = make_test_bot(str(tmp_path / "t.db"))
    yield b
    b.repos.close()


@pytest.fixture(autouse=True)
def patch_engine(monkeypatch):
    monkeypatch.setattr(engine, "RNG", random.Random(42))
    monkeypatch.setattr(engine, "_MATCHES", {})
    monkeypatch.setattr(rules, "JOIN_SECONDS", 3600)
    monkeypatch.setattr(rules, "HIDER_READY_SECONDS", 3600)
    monkeypatch.setattr(rules, "RAISE_RESPONSE_SECONDS", 3600)
    monkeypatch.setattr(rules, "MOVE_SECONDS", 3600)


def _embed_text(embed) -> str:
    parts = [embed.title or "", embed.description or ""]
    for f in embed.fields:
        parts.append(f.name or "")
        parts.append(f.value or "")
    return "\n".join(parts)


def test_lobby_cancel_and_timeout_refund_host(bot):
    deps = make_casino_deps(bot)
    msg = Message()
    host_it = make_it(bot, GUARD_UID, msg)

    async def scenario():
        match = must(await ui_mod.open_match(as_interaction(host_it), deps, 200, rules.ROLE_GUARD))
        assert bot.repos.for_guild(G).wallet.balance(GUARD_UID) == INITIAL_BALANCE - 200
        # 潜伏者希望でない他人はキャンセルできない
        other_it = make_it(bot, HIDER_UID)
        await buttons(host_it.response.sent[0]["view"])[1].callback(as_interaction(other_it))
        assert "募集主だけ" in other_it.followup.sent[-1]["content"]
        # 募集主が取り消し
        cancel_it = make_it(bot, GUARD_UID)
        await buttons(host_it.response.sent[0]["view"])[1].callback(as_interaction(cancel_it))
        match.close()
        return match

    match = run(scenario())
    assert match.stage == engine.STAGE_FOLDED
    assert bot.repos.for_guild(G).wallet.balance(GUARD_UID) == INITIAL_BALANCE
    assert_clean(bot, GUARD_UID)

    # タイムアウト解散も返金
    msg2 = Message()
    host_it2 = make_it(bot, GUARD_UID, msg2)

    async def timeout_scenario():
        m = must(await ui_mod.open_match(as_interaction(host_it2), deps, 150, rules.ROLE_GUARD))
        await m.fold_lobby_timeout()
        m.close()
        return m

    m2 = run(timeout_scenario())
    assert m2.stage == engine.STAGE_FOLDED
    assert bot.repos.for_guild(G).wallet.balance(GUARD_UID) == INITIAL_BALANCE
    assert_clean(bot, GUARD_UID)


def test_full_match_hider_wins_via_quota_without_leaking_identity(bot, monkeypatch):
    clock_now = [1000.0]
    freeze_time(monkeypatch, bot.services.clock, lambda: clock_now[0])
    deps = make_casino_deps(bot)
    pub_msg = Message()
    host_it = make_it(bot, GUARD_UID, pub_msg)
    join_it = make_it(bot, HIDER_UID)

    async def scenario():
        match = must(await ui_mod.open_match(as_interaction(host_it), deps, 200, rules.ROLE_GUARD))
        lobby_view = host_it.response.sent[0]["view"]
        await buttons(lobby_view)[0].callback(as_interaction(join_it))
        assert match.stage == engine.STAGE_PLAYING
        assert match.guard_id == GUARD_UID and match.hider_id == HIDER_UID
        game = must(match.game)

        # 潜伏者パネルには正体・報酬スコアが出ているが、公開パネルでは 8 体が完全対称で正体も進捗も判別不能
        hider_panel_emb = join_it.followup.sent[0]["embed"]
        assert game.hider_unit in _embed_text(hider_panel_emb)
        assert "0/2" in _embed_text(hider_panel_emb)
        assert "💎 報酬:" in _embed_text(hider_panel_emb)
        assert "unit_0" not in _embed_text(hider_panel_emb)
        pub_text = _embed_text(pub_msg.edits[-1]["embed"])
        assert "0/2" not in pub_text
        assert "💎 報酬:" not in pub_text
        assert "unit_0" not in pub_text
        assert "潜伏者の正体" not in pub_text
        orig_hider = game.hider_unit
        alt_hider = next(u for u in rules.UNIT_IDS if u != orig_hider)
        game.hider_unit = alt_hider
        alt_pub_text = _embed_text(ui_mod.public_embed(match))
        game.hider_unit = orig_hider
        assert pub_text == alt_pub_text

        for t in range(1, rules.MAX_TURNS + 1):
            assert game.phase == rules.PHASE_MOVE
            if t <= 2:
                # バーストを 2 回確実に起こさせる
                for rid in rules.ROOM_IDS:
                    game.rooms[rid] = rules.RoomState(rid, 3, 0)
            else:
                for rid in rules.ROOM_IDS:
                    game.rooms[rid] = rules.RoomState(rid, 3, 8)
            assert await match.submit_hider_move(HIDER_UID, rules.MOVE_STAY) is None
            assert game.phase == rules.PHASE_GUARD
            # 進行中は潜伏者の正体・途中の進捗・秘匿報酬が出ない
            cur_pub = _embed_text(pub_msg.edits[-1]["embed"])
            assert "潜伏者の正体" not in cur_pub and "1/2" not in cur_pub and "獲得報酬" not in cur_pub
            if t == 1:
                # 狙撃ビューはギリシャ文字＋バースト履歴バッジ、定員操作ビューは現在人数を表示する
                shoot_view = ui_mod.ShootUnitView(match)
                shoot_labels = [b.label or "" for b in buttons(shoot_view)]
                assert all(uid in " ".join(shoot_labels) for uid in rules.UNIT_IDS)
                assert any("💥1" in lbl for lbl in shoot_labels)
                cap_view = ui_mod.ModifyCapacityView(match)
                assert any("(現" in (b.label or "") for b in buttons(cap_view))
            if t == 2:
                assert "ノルマ達成" in cur_pub
            clock_now[0] += 5.0
            assert await match.end_turn(GUARD_UID) is None
        match.close()
        return match

    match = run(scenario())
    assert match.stage == engine.STAGE_DONE
    assert must(match.game).winner == rules.ROLE_HIDER
    assert must(match.game).end_reason == rules.END_SURVIVED_QUOTA
    # 決着後は正体・獲得報酬が公開され、総ポット内で精算される
    g_obj = must(match.game)
    assert g_obj.hider_reward_score > 0.0
    final_text = _embed_text(pub_msg.edits[-1]["embed"])
    assert g_obj.hider_unit in final_text
    assert "潜伏者の獲得報酬" in final_text
    win_pay, lose_pay = rules.pvp_payouts(
        200,
        winner=rules.ROLE_HIDER,
        end_reason=rules.END_SURVIVED_QUOTA,
        hider_reward_score=g_obj.hider_reward_score,
    )
    assert win_pay + lose_pay == 200 + int(200 * (1 - rules.RAKE))
    assert bot.repos.for_guild(G).wallet.balance(HIDER_UID) == INITIAL_BALANCE + (win_pay - 200)
    assert bot.repos.for_guild(G).wallet.balance(GUARD_UID) == INITIAL_BALANCE - (200 - lose_pay)
    assert_clean(bot, GUARD_UID, HIDER_UID)


def test_guard_wins_by_sniping_and_at_turn_6_if_quota_unmet(bot, monkeypatch):
    clock_now = [2000.0]
    freeze_time(monkeypatch, bot.services.clock, lambda: clock_now[0])
    deps = make_casino_deps(bot)
    pub_msg = Message()
    host_it = make_it(bot, GUARD_UID, pub_msg)
    join_it = make_it(bot, HIDER_UID)

    async def snipe_scenario():
        match = must(await ui_mod.open_match(as_interaction(host_it), deps, 300, rules.ROLE_GUARD))
        await buttons(host_it.response.sent[0]["view"])[0].callback(as_interaction(join_it))
        game = must(match.game)
        npc = next(u for u in rules.UNIT_IDS if u != game.hider_unit)
        assert await match.submit_hider_move(HIDER_UID, rules.MOVE_STAY) is None
        assert "次ターン予告" in _embed_text(pub_msg.edits[-1]["embed"])
        # 1ターン目: 1発目外れ、同ターンの2発目は拒否
        assert await match.shoot_unit(GUARD_UID, npc) is None
        assert match.stage == engine.STAGE_PLAYING and game.bullets == 1
        same_turn_err = await match.shoot_unit(GUARD_UID, game.hider_unit)
        assert same_turn_err is not None and "1ターンに狙撃できるのは" in same_turn_err
        clock_now[0] += 4.0
        assert await match.end_turn(GUARD_UID) is None
        # 2ターン目に進めて2発目で命中
        assert await match.submit_hider_move(HIDER_UID, rules.MOVE_STAY) is None
        assert await match.shoot_unit(GUARD_UID, game.hider_unit) is None
        match.close()
        return match

    m1 = run(snipe_scenario())
    g1 = must(m1.game)
    assert m1.stage == engine.STAGE_DONE and g1.winner == rules.ROLE_GUARD
    assert g1.end_reason == rules.END_SNIPED
    w1, l1 = rules.pvp_payouts(
        300, winner=rules.ROLE_GUARD, end_reason=rules.END_SNIPED, hider_reward_score=g1.hider_reward_score
    )
    assert w1 + l1 == 300 + int(300 * (1 - rules.RAKE))
    assert bot.repos.for_guild(G).wallet.balance(GUARD_UID) == INITIAL_BALANCE + (w1 - 300)
    assert bot.repos.for_guild(G).wallet.balance(HIDER_UID) == INITIAL_BALANCE - (300 - l1)
    assert_clean(bot, GUARD_UID, HIDER_UID)

    # ノルマ未達で 6 ターン終了 -> 黒服勝ち（潜伏者は稼いだ報酬に応じた戦利品分を持ち帰り）
    async def quota_fail_scenario():
        m = must(
            await ui_mod.open_match(as_interaction(make_it(bot, GUARD_UID, Message())), deps, 100, rules.ROLE_GUARD)
        )
        await m.join(HIDER_UID, "u2")
        await m.mark_hider_ready(HIDER_UID)
        game = must(m.game)
        for _ in range(rules.MAX_TURNS):
            for rid in rules.ROOM_IDS:
                game.rooms[rid] = rules.RoomState(rid, 3, 8)
            await m.submit_hider_move(HIDER_UID, rules.MOVE_STAY)
            clock_now[0] += 3.0
            await m.end_turn(GUARD_UID)
        m.close()
        return m

    m2 = run(quota_fail_scenario())
    g2 = must(m2.game)
    assert m2.stage == engine.STAGE_DONE and g2.end_reason == rules.END_QUOTA_FAILED
    assert g2.hider_reward_score > 0.0
    w2, l2 = rules.pvp_payouts(
        100, winner=rules.ROLE_GUARD, end_reason=rules.END_QUOTA_FAILED, hider_reward_score=g2.hider_reward_score
    )
    assert bot.repos.for_guild(G).wallet.balance(GUARD_UID) == INITIAL_BALANCE + (w1 - 300) + (w2 - 100)
    assert bot.repos.for_guild(G).wallet.balance(HIDER_UID) == INITIAL_BALANCE - (300 - l1) - (100 - l2)
    assert_clean(bot, GUARD_UID, HIDER_UID)


def test_guard_loses_immediately_when_out_of_ammo(bot, monkeypatch):
    clock_now = [2500.0]
    freeze_time(monkeypatch, bot.services.clock, lambda: clock_now[0])
    deps = make_casino_deps(bot)
    pub_msg = Message()

    async def scenario():
        m = must(await ui_mod.open_match(as_interaction(make_it(bot, GUARD_UID, pub_msg)), deps, 250, rules.ROLE_GUARD))
        await m.join(HIDER_UID, "u2")
        await m.mark_hider_ready(HIDER_UID)
        game = must(m.game)
        npcs = [u for u in rules.UNIT_IDS if u != game.hider_unit]
        await m.submit_hider_move(HIDER_UID, rules.MOVE_STAY)
        assert await m.shoot_unit(GUARD_UID, npcs[0]) is None
        assert not game.finished
        clock_now[0] += 3.0
        assert await m.end_turn(GUARD_UID) is None
        await m.submit_hider_move(HIDER_UID, rules.MOVE_STAY)
        assert await m.shoot_unit(GUARD_UID, npcs[1]) is None
        m.close()
        return m

    m = run(scenario())
    assert m.stage == engine.STAGE_DONE
    assert must(m.game).winner == rules.ROLE_HIDER
    assert must(m.game).end_reason == rules.END_OUT_OF_AMMO
    assert "残弾を撃ち尽くした" in _embed_text(pub_msg.edits[-1]["embed"])
    assert bot.repos.for_guild(G).wallet.balance(HIDER_UID) == INITIAL_BALANCE + int(250 * (1 - rules.RAKE))
    assert bot.repos.for_guild(G).wallet.balance(GUARD_UID) == INITIAL_BALANCE - 250
    assert_clean(bot, GUARD_UID, HIDER_UID)


def test_guard_clock_expiry_grants_hider_victory(bot, monkeypatch):
    clock_now = [3000.0]
    freeze_time(monkeypatch, bot.services.clock, lambda: clock_now[0])
    deps = make_casino_deps(bot)

    async def scenario():
        m = must(
            await ui_mod.open_match(as_interaction(make_it(bot, GUARD_UID, Message())), deps, 100, rules.ROLE_GUARD)
        )
        await m.join(HIDER_UID, "u2")
        await m.mark_hider_ready(HIDER_UID)
        await m.submit_hider_move(HIDER_UID, rules.MOVE_STAY)
        clock_now[0] += rules.GUARD_CLOCK_SECONDS + 5.0  # 持ち時間超過
        await m.end_turn(GUARD_UID)
        m.close()
        return m

    m = run(scenario())
    assert m.stage == engine.STAGE_DONE
    assert must(m.game).winner == rules.ROLE_HIDER
    assert must(m.game).end_reason == rules.END_CLOCK_EXPIRED
    assert bot.repos.for_guild(G).wallet.balance(HIDER_UID) == INITIAL_BALANCE + int(100 * (1 - rules.RAKE))
    assert bot.repos.for_guild(G).wallet.balance(GUARD_UID) == INITIAL_BALANCE - 100
    assert_clean(bot, GUARD_UID, HIDER_UID)


def test_double_bet_call_fold_and_insufficient_balance(bot, monkeypatch):
    clock_now = [4000.0]
    freeze_time(monkeypatch, bot.services.clock, lambda: clock_now[0])
    deps = make_casino_deps(bot)
    pub_msg = Message()

    async def scenario():
        m = must(await ui_mod.open_match(as_interaction(make_it(bot, GUARD_UID, pub_msg)), deps, 100, rules.ROLE_GUARD))
        await m.join(HIDER_UID, "u2")
        await m.mark_hider_ready(HIDER_UID)
        # 1ターン目: 潜伏者が次T倍プッシュを予約（公開Embedには非公開、潜伏者Embedには表示）
        assert await m.reserve_double_bet(HIDER_UID) is None
        assert "予約" not in _embed_text(pub_msg.edits[-1]["embed"])
        assert "予約済み" in _embed_text(ui_mod.hider_embed(m))
        await m.submit_hider_move(HIDER_UID, rules.MOVE_STAY)
        clock_now[0] += 2.0
        assert await m.end_turn(GUARD_UID) is None
        assert must(m.game).phase == rules.PHASE_RAISE_RESPONSE
        assert await m.respond_raise(GUARD_UID, True) is None
        assert must(m.game).bet_rate == 2 and m.current_stake == 200
        assert bot.repos.for_guild(G).wallet.balance(GUARD_UID) == INITIAL_BALANCE - 200
        assert bot.repos.for_guild(G).wallet.balance(HIDER_UID) == INITIAL_BALANCE - 200

        # 2ターン目: 双方が同時予約 -> 相打ち倍プッシュで即 4 倍（400）へ上昇
        assert await m.reserve_double_bet(GUARD_UID) is None
        assert await m.reserve_double_bet(HIDER_UID) is None
        await m.submit_hider_move(HIDER_UID, rules.MOVE_STAY)
        clock_now[0] += 2.0
        assert await m.end_turn(GUARD_UID) is None
        assert must(m.game).bet_rate == 4 and m.current_stake == 400
        assert must(m.game).phase == rules.PHASE_MOVE
        assert bot.repos.for_guild(G).wallet.balance(GUARD_UID) == INITIAL_BALANCE - 400
        assert bot.repos.for_guild(G).wallet.balance(HIDER_UID) == INITIAL_BALANCE - 400

        # 3ターン目: 潜伏者が予約し Turn 4 開始時に黒服がフォールド -> 4倍レート（400）で精算
        assert await m.reserve_double_bet(HIDER_UID) is None
        await m.submit_hider_move(HIDER_UID, rules.MOVE_STAY)
        clock_now[0] += 2.0
        assert await m.end_turn(GUARD_UID) is None
        assert await m.respond_raise(GUARD_UID, False) is None
        m.close()
        return m

    m = run(scenario())
    assert m.stage == engine.STAGE_DONE
    assert must(m.game).winner == rules.ROLE_HIDER
    assert must(m.game).end_reason == rules.END_FOLDED
    assert bot.repos.for_guild(G).wallet.balance(HIDER_UID) == INITIAL_BALANCE + int(400 * (1 - rules.RAKE))
    assert bot.repos.for_guild(G).wallet.balance(GUARD_UID) == INITIAL_BALANCE - 400
    assert_clean(bot, GUARD_UID, HIDER_UID)

    # 残高不足の倍プッシュ予約拒否
    async def short_balance_scenario():
        # 賭け金 600 -> 残高 400 未満なので倍プッシュ予約不可
        bot.repos.for_guild(G).wallet.credit(GUARD_UID, 400, "補充")
        m2 = must(
            await ui_mod.open_match(as_interaction(make_it(bot, GUARD_UID, Message())), deps, 600, rules.ROLE_GUARD)
        )
        await m2.join(HIDER_UID, "u2")
        await m2.mark_hider_ready(HIDER_UID)
        err = await m2.reserve_double_bet(GUARD_UID)
        assert err is not None and "満たない" in err
        assert must(m2.game).bet_rate == 1
        for ctx in m2.seats.values():
            ctx.abort()
        m2.close()

    run(short_balance_scenario())
    assert_clean(bot, GUARD_UID, HIDER_UID)


def test_role_guard_on_buttons_and_feature_flag(bot):
    deps = make_casino_deps(bot)

    async def scenario():
        m = must(
            await ui_mod.open_match(as_interaction(make_it(bot, GUARD_UID, Message())), deps, 100, rules.ROLE_GUARD)
        )
        await m.join(HIDER_UID, "u2")
        await m.mark_hider_ready(HIDER_UID)
        post = ui_mod.MatchPost(m)
        pub_view = ui_mod.PublicMatchView(m, post)
        # 潜伏者本人以外は潜伏者パネルを開けない
        spectator_it = make_it(bot, 999)
        await next(b for b in buttons(pub_view) if "潜伏者パネル" in (b.label or "")).callback(
            as_interaction(spectator_it)
        )
        assert "潜伏者本人" in spectator_it.response.sent[-1]["content"]
        # 黒服操作ボタンは潜伏者が押せない
        hider_it = make_it(bot, HIDER_UID)
        await next(b for b in buttons(pub_view) if "倍プッシュ" in (b.label or "")).callback(as_interaction(hider_it))
        assert "黒服" in hider_it.response.sent[-1]["content"]
        for ctx in m.seats.values():
            ctx.abort()
        m.close()

    run(scenario())
    assert_clean(bot, GUARD_UID, HIDER_UID)

    # 機能オフで開始拒否
    bot.repos.guild.set_feature(G, "manhunt", False)
    it_off = make_it(bot, GUARD_UID)
    res = run(ui_mod.open_match(as_interaction(it_off), deps, 100))
    assert res is None
    assert "停止中" in must(it_off.response.sent[0]["embed"].title)
    assert_clean(bot, GUARD_UID)


def test_host_as_hider_auto_opens_panel_and_ui_improvements(bot, monkeypatch):
    """#435 / #436: 募集主が潜伏者でも専用パネルが自動オープンされ、メンション通知・全6Tログ・アイコン・残時間・盤面最適化が効く。"""
    monkeypatch.setattr(engine, "RNG", random.Random(77))
    deps = make_casino_deps(bot)

    class FakeChannel:
        def __init__(self) -> None:
            self.sent: list[dict] = []

        async def send(self, *args, **kw):
            if args:
                kw["content"] = args[0]
            msg = Message()
            kw["_msg"] = msg
            self.sent.append(kw)
            return msg

    async def scenario():
        chan = FakeChannel()
        host_ephemeral = Message()
        host_it = make_it(bot, HIDER_UID, host_ephemeral)
        host_it.channel = chan

        # 募集主を潜伏者希望で募集 → 公開募集は channel.send、募集主へ Ephemeral 先出し
        m = must(await ui_mod.open_match(as_interaction(host_it), deps, 100, rules.ROLE_HIDER))
        assert len(chan.sent) == 1
        assert host_it.response.sent[0]["ephemeral"] is True
        post = m.listeners[0]
        assert isinstance(post, ui_mod.MatchPost)
        assert post.host_message is host_ephemeral

        # 2人目（黒服）が参加 → 募集主の Ephemeral が自動で潜伏者パネルに書き換わり STAGE_PLAYING へ
        join_it = make_it(bot, GUARD_UID)
        join_it.channel = chan
        await post.lobby.join_btn.callback(as_interaction(join_it))
        assert m.stage == engine.STAGE_PLAYING
        assert post.hider_message is host_ephemeral
        assert len(host_ephemeral.edits) >= 1
        # マッチング成立のメンション通知が送られている（#436-3）
        assert any(f"<@{HIDER_UID}>" in (s.get("content") or "") and s.get("delete_after") for s in chan.sent)

        # 移動フェーズの潜伏者パネルは1表統合（🧭 盤面と移動候補）、時計は停止中表記（#436-4, #436-5）
        move_emb = ui_mod.hider_embed(m)
        assert [f.name for f in move_emb.fields] == ["🧭 盤面と移動候補（[左]/[留]/[右] が移動可能）"]
        assert "停止中" in must(move_emb.description)

        # 公開パネルの潜伏者ボタンは 🎭 アイコン（#436-2）
        pub_view = ui_mod.PublicMatchView(m, post)
        assert any("🎭 潜伏者パネル" == (b.label or "") for b in buttons(pub_view))

        # 6 ターン進めて全 6 ターンが history_embed に出ることを確認（#436-1）
        for t in range(1, rules.MAX_TURNS + 1):
            await m.submit_hider_move(HIDER_UID, rules.MOVE_STAY)
            if t == 1:
                guard_hider_emb = ui_mod.hider_embed(m)
                assert must(guard_hider_emb.fields[0].name).startswith("🔮 次ターン予告")
                assert "終了 <t:" in must(guard_hider_emb.description)
                # 移動ボタンは移動待ち表記で無効
                hv = ui_mod.HiderConsoleView(m)
                assert all("移動待ち" in (b.label or "") and b.disabled for b in buttons(hv) if b.row == 0)
            await m.end_turn(GUARD_UID)
        hist = ui_mod.history_embed(m)
        assert len(hist.fields) == rules.MAX_TURNS
        m.close()

    run(scenario())
    assert_clean(bot, GUARD_UID, HIDER_UID)
