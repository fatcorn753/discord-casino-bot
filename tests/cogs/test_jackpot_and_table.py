"""共有ジャックポットと、チンチロの卓。"""

import asyncio
import math
import random
from types import SimpleNamespace

import pytest

from cogs.casino import chinchiro_engine, chinchiro_table, common
from domain.games import chinchiro as rules
from domain.games import jackpot
from domain.types import INITIAL_BALANCE
from tests.fakes import as_interaction, must
from tests.support import make_casino_deps, make_test_bot

G = 10


@pytest.fixture
def bot(tmp_path):
    b = make_test_bot(str(tmp_path / "t.db"))
    yield b
    b.repos.close()


def run(coro):
    return asyncio.run(coro)


def pool(bot) -> int:
    return bot.repos.for_guild(G).escrow.jackpot_pool()


def play(bot, uid: int, bet: int, payout: int) -> common.GameContext:
    deps = make_casino_deps(bot)
    escrow = must(bot.repos.for_guild(G).escrow.place_bet(uid, bet, "スロット"))
    ctx = common.GameContext(deps, uid, escrow, "スロット", bet, G, f"u{uid}")
    ctx.settle(payout)
    return ctx


# ----------------------------- 共有ジャックポット ----------------------------- #
def test_losses_feed_the_pool_without_changing_the_bank_share(bot):
    bot.repos.for_guild(G).wallet.credit(1, 2_000, "テスト")  # 初期残高だけでは 2,000 賭けられないため足す
    play(bot, 1, 2_000, 0)  # 2千負け
    assert pool(bot) == int(2_000 * jackpot.SHARE)
    play(bot, 1, 1_000, 3_000)  # 勝ちは積まない
    assert pool(bot) == int(2_000 * jackpot.SHARE)


def test_chance_grows_with_the_bet_but_is_capped_and_needs_a_minimum_pool():
    # 指数飽和型 p = MAX_CHANCE * (1 - exp(-bet / SCALE))。小さい賭け金ではほぼ線形に立ち上がり、
    # 大きい賭け金では MAX_CHANCE に滑らかに漸近する（かつての min による角がない）
    assert jackpot.chance(500, jackpot.MIN_POOL) == pytest.approx(
        jackpot.MAX_CHANCE * (1 - math.exp(-500 / jackpot.SCALE))
    )
    assert jackpot.chance(10**9, jackpot.MIN_POOL) == pytest.approx(jackpot.MAX_CHANCE)
    assert 0 < jackpot.chance(500, jackpot.MIN_POOL) < jackpot.chance(10**5, jackpot.MIN_POOL) < jackpot.MAX_CHANCE
    assert jackpot.chance(500, jackpot.MIN_POOL - 1) == 0.0
    assert jackpot.chance(0, 10**9) == 0.0
    rng = random.Random(1)
    assert not any(jackpot.draw(rng, 500, jackpot.MIN_POOL - 1) for _ in range(1000))


def test_chance_is_smooth_with_no_corner_at_the_cap():
    # どの賭け金でも単調増加・上に凸で、折れ曲がり（微分不可能な角）がないことを確認する
    xs = list(range(1, 100_000, 100))
    ps = [jackpot.chance(x, jackpot.MIN_POOL) for x in xs]
    first = [b - a for a, b in zip(ps, ps[1:], strict=False)]
    second = [b - a for a, b in zip(first, first[1:], strict=False)]
    assert all(d > 0 for d in first)
    assert all(d <= 0 for d in second)


def test_a_hit_pays_the_whole_pool_once_and_resets_it(bot, monkeypatch):
    eco = bot.repos.for_guild(G)
    for uid in (1, 2):
        eco.wallet.balance(uid)
    with eco.db.tx():
        eco.db.conn.execute("INSERT INTO jackpot (guild_id, pool) VALUES (?, 50000)", (eco.escrow.guild_id,))
    monkeypatch.setattr(jackpot, "draw", lambda rng, bet, pool, **_: True)
    ctx = play(bot, 2, 1_000, 0)
    assert ctx.jackpot_won == 50_000 + int(1_000 * jackpot.SHARE) and ctx.jackpot_pool == 0
    assert eco.wallet.balance(2) == INITIAL_BALANCE - 1_000 + ctx.jackpot_won
    assert "共有ジャックポット" in common.result_lines(ctx, 0, ctx.jackpot_won - 1_000)
    assert eco.escrow.jackpot_claim(1) == 0  # 空の積み立ては払わない


def test_result_shows_the_current_pool(bot):
    bot.repos.for_guild(G).wallet.credit(1, 2_000, "テスト")  # 初期残高だけでは 2,000 賭けられないため足す
    ctx = play(bot, 1, 2_000, 0)
    assert f"いま **{int(2_000 * jackpot.SHARE):,}" in common.result_lines(ctx, 0, -2_000)


# ----------------------------- チンチロの卓 ----------------------------- #
class Message:
    def __init__(self):
        self.edits = []

    async def edit(self, **kw):
        self.edits.append(kw)


class Response:
    def __init__(self):
        self.sent, self.edited = [], []

    def is_done(self):
        return bool(self.sent or self.edited)

    async def send_message(self, *args, **kw):
        self.sent.append((args, kw))

    async def edit_message(self, **kw):
        self.edited.append(kw)

    async def defer(self):
        pass


def interaction(bot, uid, msg):
    async def original_response():
        return msg

    return SimpleNamespace(
        guild_id=G,
        channel_id=20,
        user=SimpleNamespace(id=uid, display_name=f"u{uid}"),
        client=bot,
        response=Response(),
        followup=SimpleNamespace(),
        original_response=original_response,
    )


async def no_sleep(_):
    return None


def hand(kind, value=0):
    return [((1, 1, 1), rules.Hand(kind, value))]


def test_pot_payouts_go_to_the_strongest_hand_minus_the_rake():
    bet = 1_000
    p = rules.pot_payouts({1: rules.Hand(rules.SHIGORO), 2: rules.Hand(rules.ME, 3), 3: rules.Hand(rules.HIFUMI)}, bet)
    assert p == {1: bet + (2 * bet - int(3 * bet * rules.TABLE_RAKE)), 2: 0, 3: 0}
    tie = rules.pot_payouts({1: rules.Hand(rules.ME, 5), 2: rules.Hand(rules.ME, 5), 3: rules.Hand(rules.MENASHI)}, bet)
    assert tie[1] == tie[2] == bet + (bet - int(3 * bet * rules.TABLE_RAKE)) // 2 and tie[3] == 0
    even = rules.pot_payouts({1: rules.Hand(rules.ME, 2), 2: rules.Hand(rules.ME, 2)}, bet)
    assert even == {1: bet, 2: bet}  # 全員が同じ強さなら、全額戻る
    # 払い戻しの合計は、出した額を超えない（ペリカを作らない）
    assert sum(p.values()) <= 3 * bet and sum(tie.values()) <= 3 * bet


class OrderedRng(random.Random):
    """振る順を決める shuffle を、何もしない（座った順のまま）にした乱数。"""

    def shuffle(self, x) -> None:
        pass


def patch_table(monkeypatch, hands):
    monkeypatch.setattr(chinchiro_engine, "RNG", OrderedRng(0))
    monkeypatch.setattr(chinchiro_engine, "ROLL_ANIM_SECONDS", 0)  # 振っている演出の待ちは、テストでは省く
    monkeypatch.setattr(chinchiro_engine, "_TABLES", {})  # 卓の台帳を、テストごとに空にする
    monkeypatch.setattr(chinchiro_engine, "JOIN_SECONDS", 3600)  # 締切のタスクは走らせない
    monkeypatch.setattr(chinchiro_engine, "ROLL_SECONDS", 3600)
    it = iter(hands)
    monkeypatch.setattr(rules, "play_hand", lambda rng: next(it))


def cancel(table):
    table.close()


def test_table_pot_goes_to_the_strongest_roller(bot, monkeypatch):
    # 座る順: 1, 2（3 は立つ）。振る順は座った順（1 が目、2 が嵐）。2 が総取りする
    patch_table(monkeypatch, [hand(rules.ME, 6), hand(rules.ARASHI, 4)])
    deps, msg = make_casino_deps(bot), Message()
    eco = bot.repos.for_guild(G)

    async def scenario():
        table = must(await chinchiro_table.open_table(as_interaction(interaction(bot, 1, msg)), deps, 1_000))
        assert await table.sit(2, "u2") is None
        assert await table.sit(2, "u2") == "もう座っています。"
        assert await table.sit(3, "u3") is None
        assert await table.stand(3)  # 始まる前は立てる（全額戻る）
        assert await table.roll(1) == "まだ始まっていません。"
        await table.play()
        await table.play()  # 二度目は何もしない
        assert await table.sit(4, "u4") == "もう始まっています。"
        assert await table.roll(4) == "この卓に座っていません。"
        assert "の番です" in must(await table.roll(2))  # 1 の番なので、2 はまだ振れない
        assert await table.roll(1) is None
        assert await table.roll(1) == "もう振りました。"
        assert not table.all_rolled
        assert await table.roll(2) is None  # 全員が振ったので、そのまま精算する
        assert table.all_rolled and table.phase == chinchiro_engine.DONE
        await table.finish()  # 二度目は何もしない
        cancel(table)
        return table

    table = run(scenario())
    assert all(c.done for c in table.seats.values())
    win = 1_000 - int(2_000 * rules.TABLE_RAKE)
    assert eco.wallet.balance(2) == INITIAL_BALANCE + win
    assert eco.wallet.balance(1) == INITIAL_BALANCE - 1_000
    assert eco.wallet.balance(3) == INITIAL_BALANCE
    assert eco.db.conn.execute("SELECT COUNT(*) FROM escrow").fetchone()[0] == 0  # 預かり金は残らない
    final = msg.edits[-1]["embed"]
    assert "決着" in must(final.title) and "u2** の総取り" in must(final.description)


def test_finish_auto_rolls_those_who_did_not_roll(bot, monkeypatch):
    patch_table(monkeypatch, [hand(rules.ME, 2), hand(rules.ME, 2)])
    deps, msg = make_casino_deps(bot), Message()
    eco = bot.repos.for_guild(G)

    async def scenario():
        table = must(await chinchiro_table.open_table(as_interaction(interaction(bot, 1, msg)), deps, 1_000))
        assert await table.sit(2, "u2") is None
        await table.play()
        assert await table.roll(1) is None
        await table.finish()  # 時間切れ: 2 は自動で振る
        cancel(table)
        return table

    table = run(scenario())
    assert set(table.rolls) == {1, 2}
    assert eco.wallet.balance(1) == eco.wallet.balance(2) == INITIAL_BALANCE  # 同じ強さなので全額戻る
    assert "引き分け" in must(msg.edits[-1]["embed"].description)


def test_one_player_table_folds_and_refunds(bot, monkeypatch):
    patch_table(monkeypatch, [])
    deps, msg = make_casino_deps(bot), Message()

    async def scenario():
        table = must(await chinchiro_table.open_table(as_interaction(interaction(bot, 1, msg)), deps, 1_000))
        await table.play()
        assert await table.roll(1) == "もう決着しています。"
        cancel(table)

    run(scenario())
    assert "たたみました" in must(msg.edits[-1]["embed"].description)
    assert bot.repos.for_guild(G).wallet.balance(1) == INITIAL_BALANCE


def test_empty_table_folds(bot, monkeypatch):
    patch_table(monkeypatch, [])
    deps, msg = make_casino_deps(bot), Message()

    async def scenario():
        table = must(await chinchiro_table.open_table(as_interaction(interaction(bot, 1, msg)), deps, 1_000))
        assert await table.stand(1)
        await table.play()
        cancel(table)

    run(scenario())
    assert "たたみました" in must(msg.edits[-1]["embed"].description)
    assert bot.repos.for_guild(G).wallet.balance(1) == INITIAL_BALANCE


# --------------------- 卓の進め方（Discord に依存しない） --------------------- #
def engine_table(deps, host=1, bet=1_000):
    """Discord の投稿なしで卓を立てる。"""
    table = chinchiro_engine.ChinchiroTable(deps, G, bet, host, 0)
    ctx = common.begin_context(deps, G, host, f"u{host}", bet, chinchiro_engine.GAME)
    assert isinstance(ctx, common.GameContext)
    table.seat_host(ctx)
    return table


def test_engine_runs_without_discord_and_tells_listeners(bot, monkeypatch):
    patch_table(monkeypatch, [hand(rules.ME, 6), hand(rules.ARASHI, 4)])
    deps = make_casino_deps(bot)
    seen = []

    async def listener(table):
        seen.append((table.phase, len(table.seats), len(table.rolls)))

    async def scenario():
        table = engine_table(deps)
        table.listeners.append(listener)
        assert await table.sit(2, "u2") is None
        await table.play()
        assert await table.roll(1) is None
        assert await table.roll(2) is None  # 全員が振ったので、精算まで進む
        table.close()
        return table

    table = run(scenario())
    e = chinchiro_engine
    # 1人ごとに「振っている」→「出目が出た」と2回知らせる（最後の人は、出目が出たら精算まで進む）
    assert seen == [
        (e.LOBBY, 2, 0),
        (e.ROLLING, 2, 0),
        (e.ROLLING, 2, 0),
        (e.ROLLING, 2, 1),
        (e.ROLLING, 2, 1),
        (e.DONE, 2, 2),
    ]
    assert table.winners == [2] and table.results[0].user_id == 2
    assert table.results[0].net == 1_000 - int(2_000 * rules.TABLE_RAKE) and table.results[1].net == -1_000


def test_roll_order_is_shuffled_and_only_the_current_player_can_roll(bot, monkeypatch):
    patch_table(monkeypatch, [hand(rules.ME, 2), hand(rules.ME, 3), hand(rules.ME, 4)])

    class Reversed(random.Random):
        def shuffle(self, x) -> None:
            x.reverse()

    monkeypatch.setattr(chinchiro_engine, "RNG", Reversed(0))
    deps = make_casino_deps(bot)

    async def scenario():
        table = engine_table(deps)
        assert await table.sit(2, "u2") is None
        assert await table.sit(3, "u3") is None
        await table.play()
        assert table.order == [3, 2, 1] and table.current_uid == 3
        assert "u3" in must(await table.roll(1))
        assert await table.roll(3) is None
        assert table.current_uid == 2
        table.close()
        return table

    run(scenario())


def test_idle_player_is_rolled_automatically_one_turn_at_a_time(bot, monkeypatch):
    patch_table(monkeypatch, [hand(rules.ME, 2), hand(rules.ME, 5)])
    monkeypatch.setattr(chinchiro_engine, "ROLL_SECONDS", 0.05)  # 放置されたら、持ち時間で自動で振る
    deps = make_casino_deps(bot)

    async def scenario():
        table = engine_table(deps)
        assert await table.sit(2, "u2") is None
        await table.play()
        await asyncio.sleep(0.05 + 0.1)
        assert table.phase == chinchiro_engine.DONE and set(table.rolls) == {1, 2}  # 誰も押さなくても決着する
        table.close()
        return table

    run(scenario())


def test_each_press_throws_once_and_menashi_needs_another_press(bot, monkeypatch):
    # 1 は 目なし → 目なし → 4の目（3回）、2 は 嵐。押すたびに1回ずつ出て、役が決まるまで同じ人の番が続く
    menashi = ((1, 2, 4), rules.Hand(rules.MENASHI))
    first = [menashi, menashi, ((4, 4, 2), rules.Hand(rules.ME, 2))]
    patch_table(monkeypatch, [first, hand(rules.ARASHI, 4)])
    deps = make_casino_deps(bot)

    async def scenario():
        table = engine_table(deps)
        assert await table.sit(2, "u2") is None
        await table.play()
        assert await table.roll(1) is None
        assert len(table.rolls[1]) == 1 and table.current_uid == 1  # 目なし: 1 の番のまま
        assert "2回目を振る番" in must(chinchiro_table.table_embed(table).description)  # 次は同じ人の2回目
        assert "ノーカン" in must(chinchiro_table.table_embed(table).description)  # 目なしの実況
        assert "の番です" in must(await table.roll(2))
        assert await table.roll(1) is None
        assert await table.roll(1) is None
        assert len(table.rolls[1]) == 3 and table.is_done(1) and table.current_uid == 2
        assert table.leaders == [1]
        mid = must(chinchiro_table.table_embed(table).description)
        assert "👑 1. **u1**" in mid and "いまの最強" in mid
        assert await table.roll(2) is None
        assert table.phase == chinchiro_engine.DONE and table.winners == [2]
        table.close()

    run(scenario())


def test_calls_follow_the_situation(bot, monkeypatch):
    # 1: 目なし → 5の目。2: 6の目（トップに立つ）。3: 2の目（届かない）。
    menashi = ((1, 2, 4), rules.Hand(rules.MENASHI))
    patch_table(
        monkeypatch,
        [[menashi, ((5, 5, 2), rules.Hand(rules.ME, 2))], hand(rules.ME, 6), hand(rules.ME, 2)],
    )
    deps = make_casino_deps(bot)

    def call(table):
        return must(chinchiro_table.table_embed(table).description)

    async def scenario():
        table = engine_table(deps)
        assert await table.sit(2, "u2") is None and await table.sit(3, "u3") is None
        await table.play()
        await table.roll(1)
        assert "ノーカン！ノーカン！" in call(table)  # 目なしの1回目
        await table.roll(1)
        assert "2回目でやっと" in call(table) and "これが基準" in call(table)  # 最初に役が決まった人
        await table.roll(2)
        assert "トップに立った" in call(table) and "まだ1人" in call(table)
        table.close()

    run(scenario())


def test_call_shows_on_the_result_and_with_a_skin_that_has_no_commentary(bot, monkeypatch):
    patch_table(monkeypatch, [hand(rules.ME, 6), hand(rules.ME, 2)])
    deps = make_casino_deps(bot)

    async def scenario():
        table = engine_table(deps)
        assert await table.sit(2, "u2") is None
        await table.play()
        await table.roll(1)
        table.skin = SimpleNamespace(
            roll_speaker="", roll_mark="🔔", title_prefix=""
        )  # 飾りだけの変更品（季節演出など）
        assert "「" in chinchiro_table._call(table)
        table.skin = SimpleNamespace(
            roll_speaker="黒服", roll_mark="", title_prefix=""
        )  # 実況のある変更品は、そちらを出す
        assert chinchiro_table._call(table) == ""
        table.skin = None
        await table.roll(2)
        table.close()
        return table

    final = must(chinchiro_table.result_embed(run(scenario())).description)
    assert "u2「" in final and "に負けた" in final  # 最後に振った人への実況も、結果に出る


def test_idle_player_is_auto_rolled_until_the_hand_is_decided(bot, monkeypatch):
    menashi = ((1, 2, 4), rules.Hand(rules.MENASHI))
    patch_table(monkeypatch, [[menashi, ((4, 4, 2), rules.Hand(rules.ME, 2))], hand(rules.ME, 1)])
    monkeypatch.setattr(chinchiro_engine, "ROLL_SECONDS", 0.05)
    deps = make_casino_deps(bot)

    async def scenario():
        table = engine_table(deps)
        assert await table.sit(2, "u2") is None
        await table.play()
        await asyncio.sleep(0.05 + 0.15)
        assert table.phase == chinchiro_engine.DONE and len(table.rolls[1]) == 2
        table.close()

    run(scenario())


def test_rolling_embed_shows_turn_and_waiting(bot, monkeypatch):
    patch_table(monkeypatch, [hand(rules.ME, 2), hand(rules.ME, 5)])
    deps = make_casino_deps(bot)

    async def scenario():
        table = engine_table(deps)
        assert await table.sit(2, "u2") is None
        await table.play()
        embed = chinchiro_table.table_embed(table)
        table.close()
        return embed

    text = must(run(scenario()).description)
    assert "▶ 1. **u1**" in text and "順番待ち" in text and "振る順はランダム" in text


def test_engine_keeps_going_when_a_listener_fails(bot, monkeypatch):
    patch_table(monkeypatch, [hand(rules.ME, 2), hand(rules.ME, 5)])
    deps = make_casino_deps(bot)

    async def broken(table):
        raise RuntimeError("表示に失敗")

    async def scenario():
        table = engine_table(deps)
        table.listeners.append(broken)
        assert await table.sit(2, "u2") is None
        await table.play()
        await table.finish()
        table.close()
        return table

    assert run(scenario()).phase == chinchiro_engine.DONE


def test_engine_sit_reports_why_it_could_not_seat(bot):
    deps = make_casino_deps(bot)

    async def scenario():
        table = engine_table(deps)
        poor = await table.sit(2, "u2")
        deps.guild_repo.set_feature(G, "chinchiro", False)  # 管理者が止めた
        stopped = await table.sit(3, "u3")
        table.close()
        return table, poor, stopped

    table, poor, stopped = run(scenario())
    assert poor is None  # 残高が足りる人は座れる
    assert isinstance(stopped, common.BeginFailure) and stopped.title == "⏸️ 停止中"
    assert set(table.seats) == {1, 2}


def test_engine_sit_needs_enough_balance(bot):
    deps = make_casino_deps(bot)

    async def scenario():
        table = engine_table(deps, bet=INITIAL_BALANCE)
        eco = bot.repos.for_guild(G)
        eco.wallet.balance(2)
        with eco.db.tx():
            eco.db.conn.execute("UPDATE accounts SET balance = 10 WHERE user_id = 2")
        got = await table.sit(2, "u2")
        table.close()
        return got

    got = run(scenario())
    assert isinstance(got, common.BeginFailure) and got.title == "ペリカが足りません"


# --------------------------- 卓のボタン --------------------------- #
class Followup:
    def __init__(self):
        self.sent = []

    async def send(self, *args, **kw):
        self.sent.append((args, kw))


def button_interaction(bot, uid, msg):
    it = interaction(bot, uid, msg)
    it.followup = Followup()
    deferred = []

    async def defer():
        deferred.append(True)

    it.response.defer = defer
    it.response.is_done = lambda: bool(deferred or it.response.sent or it.response.edited)
    return it


def test_buttons_defer_then_edit_the_post(bot, monkeypatch):
    patch_table(monkeypatch, [hand(rules.ME, 6), hand(rules.ME, 1)])
    deps, msg = make_casino_deps(bot), Message()

    async def scenario():
        table = must(await chinchiro_table.open_table(as_interaction(interaction(bot, 1, msg)), deps, 1_000))
        post = table.listeners[0]
        assert isinstance(post, chinchiro_table.TablePost)
        lobby = post.lobby
        two = button_interaction(bot, 2, msg)
        await lobby.sit.callback(as_interaction(two))
        again = button_interaction(bot, 2, msg)
        await lobby.sit.callback(as_interaction(again))
        not_host = button_interaction(bot, 2, msg)
        await lobby.begin.callback(as_interaction(not_host))
        await lobby.begin.callback(as_interaction(button_interaction(bot, 1, msg)))
        rolling = must(post.rolling)
        for uid in (1, 2):
            await rolling.roll.callback(as_interaction(button_interaction(bot, uid, msg)))
        table.close()
        return table, two, again, not_host, lobby, rolling

    table, two, again, not_host, lobby, rolling = run(scenario())
    assert not two.followup.sent  # 座れたら、投稿が書き換わるだけ
    assert again.followup.sent[0][0] == ("もう座っています。",)
    assert not_host.response.sent[0][0] == ("始められるのは、卓を立てた人だけです。",)
    assert table.phase == chinchiro_engine.DONE and lobby.is_finished() and rolling.is_finished()
    assert "u1** の総取り" in must(msg.edits[-1]["embed"].description) and msg.edits[-1]["view"] is None
    assert chinchiro_engine.table_at(G, 20) is table  # 投稿から立てた卓も、チャンネルの台帳に載る


# --------------------- 卓の演出スキン（卓を立てた人の装備を、卓の全員に見せる） --------------------- #
def skinned_table(deps, skin_id):
    """卓を立てた人（1）の変更品を決めて、卓を立てる（Discord の投稿なし）。"""
    from domain import skins

    table = chinchiro_engine.ChinchiroTable(deps, G, 1_000, 1, 0)
    ctx = common.begin_context(deps, G, 1, "u1", 1_000, chinchiro_engine.GAME)
    assert isinstance(ctx, common.GameContext)
    ctx.skin = skins.SKINS.get(skin_id) if skin_id else None
    table.seat_host(ctx)
    return table


def play_out(deps, monkeypatch, skin_id, hands):
    patch_table(monkeypatch, hands)

    async def scenario():
        table = skinned_table(deps, skin_id)
        lobby = chinchiro_table.table_embed(table)
        assert await table.sit(2, "u2") is None
        await table.play()
        assert await table.roll(1) is None
        rolling = chinchiro_table.table_embed(table)
        assert await table.roll(2) is None
        table.close()
        return table, lobby, rolling, chinchiro_table.table_embed(table)

    return run(scenario())


def test_table_skin_of_the_host_changes_title_dice_lines_but_not_the_payout(bot, monkeypatch):
    from domain import skins

    kuro = skins.SKINS["skin_kuro"]
    deps = make_casino_deps(bot)
    eco = bot.repos.for_guild(G)
    # 1 が嵐（勝ち）、2 が目（負け。勝った人の役は嵐）
    plain, plain_lobby, _, plain_final = play_out(deps, monkeypatch, None, [hand(rules.ARASHI, 4), hand(rules.ME, 6)])
    win = 1_000 - int(2_000 * rules.TABLE_RAKE)
    assert eco.wallet.balance(1) == INITIAL_BALANCE + win
    plain_body = must(plain_final.description)
    assert "⚫" not in plain_body and kuro.win_line not in plain_body and not must(plain_final.title).startswith("🕴️")

    bot.repos.for_guild(G).wallet.credit(1, 100_000, "テスト")
    bot.repos.for_guild(G).wallet.credit(2, 100_000, "テスト")
    before = {u: eco.wallet.balance(u) for u in (1, 2)}
    table, lobby, rolling, final = play_out(deps, monkeypatch, "skin_kuro", [hand(rules.ARASHI, 4), hand(rules.ME, 6)])
    assert eco.wallet.balance(1) - before[1] == win and eco.wallet.balance(2) - before[2] == -1_000  # 配当は同じ
    assert must(lobby.title).startswith(kuro.title_prefix) and kuro.start_line in must(lobby.description)
    assert must(rolling.title).startswith(kuro.title_prefix) and "⚫⚀" in must(rolling.description)
    assert "黒服「…" in must(rolling.description)  # 1回振るごとの実況
    body = must(final.description)
    assert must(final.title).startswith(kuro.title_prefix) and "決着" in must(final.title)
    assert must(kuro.role_win)["arashi"] in body  # 勝った人: 自分の役の文
    assert must(kuro.role_lose)["arashi"] in body  # 負けた人: 勝った人の役の文
    assert kuro.win_line not in body and kuro.lose_line not in body  # 役の文があるので、一言は重ねない
    assert table.skin is kuro


def test_table_skin_says_nothing_extra_on_a_draw_and_uses_win_lose_lines_without_role_lines(bot, monkeypatch):
    from dataclasses import replace

    from domain import skins

    deps = make_casino_deps(bot)
    _, _, _, draw = play_out(deps, monkeypatch, "skin_kuro", [hand(rules.ME, 2), hand(rules.ME, 2)])
    kuro = skins.SKINS["skin_kuro"]
    assert "引き分け" in must(draw.description) and kuro.win_line not in must(draw.description)
    assert kuro.lose_line not in must(draw.description)
    # 役の文がない変更品は、勝ち負けの一言になる
    monkeypatch.setitem(
        skins.SKINS, "skin_gold_dice", replace(skins.SKINS["skin_gold_dice"], role_win={}, role_lose={})
    )
    gold = skins.SKINS["skin_gold_dice"]
    _, _, _, final = play_out(deps, monkeypatch, "skin_gold_dice", [hand(rules.SHIGORO), hand(rules.ME, 3)])
    assert gold.win_line in must(final.description) and gold.lose_line in must(final.description)


def test_table_skin_stays_even_if_the_host_leaves_the_table(bot, monkeypatch):
    from domain import skins

    patch_table(monkeypatch, [])
    table = skinned_table(make_casino_deps(bot), "skin_gold_dice")

    async def scenario():
        assert await table.stand(1)
        table.close()

    run(scenario())
    assert table.skin is skins.SKINS["skin_gold_dice"]


@pytest.mark.parametrize(("chosen", "expected"), [(180, 180), (30, 30), (None, None), (999, None)])
def test_host_picks_how_long_the_table_takes_seats(bot, monkeypatch, chosen, expected):
    """卓を立てた人が募集時間を選べる。選ばない・選べない値なら1分。締切もボタンの寿命も、それに合わせる。"""
    patch_table(monkeypatch, [])
    deps, msg = make_casino_deps(bot), Message()
    now = deps.casino.clock.now().timestamp()

    async def scenario():
        args = () if chosen is None else (chosen,)
        table = must(await chinchiro_table.open_table(as_interaction(interaction(bot, 1, msg)), deps, 1_000, *args))
        view_timeout = chinchiro_table.TableView(table).timeout
        await table.play()
        cancel(table)
        return table, view_timeout

    table, view_timeout = run(scenario())
    expected = (
        expected or chinchiro_engine.JOIN_SECONDS
    )  # いつもの長さ（このテストでは、締切を走らせないよう長くしてある）
    assert table.join_seconds == expected and round(table.closes_at - now) == expected
    assert view_timeout == expected + 30
