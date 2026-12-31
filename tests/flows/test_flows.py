"""Discord 側のゲームの流れ（賭け金の預かり・精算・中断時の返金）を、偽の Interaction で確かめる。"""

import asyncio
import random
from types import SimpleNamespace
from typing import cast

import discord
import pytest

from cogs.casino import blackjack as play_bj
from cogs.casino import chinchiro as play_ch
from cogs.casino import common, simple
from cogs.casino import pachinko as play_pa
from domain import shop, skins, teiai
from domain.games import blackjack as bj
from domain.games import chinchiro as ch
from domain.types import INITIAL_BALANCE
from tests.fakes import as_interaction, as_item, buttons, fake_response, invoke, must, selects
from tests.support import fixed_mission, make_casino_deps, make_economy_cog, make_test_bot


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    async def nop(*a, **k):
        return None

    monkeypatch.setattr(asyncio, "sleep", nop)


@pytest.fixture
def bot(tmp_path):
    return make_test_bot(db_path=str(tmp_path / "t.db"))


class FakeInteraction:
    def __init__(self, uid=1, fail_edit_after=None, fail_with=None):
        self.user = SimpleNamespace(id=uid, display_name="テスト")
        self.guild_id = 10
        self.sent, self.edits = [], []
        self.fail_edit_after = fail_edit_after
        self.fail_with = fail_with or RuntimeError("編集に失敗")
        self.response = SimpleNamespace(send_message=self._send, edit_message=self._edit_msg)

    async def _send(self, *args, **kw):
        if args:
            kw["content"] = args[0]
        self.sent.append(kw)

    async def _edit_msg(self, **kw):
        self.edits.append(kw)

    async def edit_original_response(self, **kw):
        if self.fail_edit_after is not None and len(self.edits) >= self.fail_edit_after:
            raise self.fail_with
        self.edits.append(kw)


def run(coro):
    return asyncio.run(coro)


def title_of(interaction):
    return (interaction.edits[-1] if interaction.edits else interaction.sent[-1])["embed"].title


def assert_clean(bot, uid=1):
    """ゲーム後に、預かり金が残っておらず、次のゲームを始められる。"""
    assert bot.repos.db.conn.execute("SELECT COUNT(*) FROM escrow").fetchone()[0] == 0
    assert not bot.sessions.is_active(uid)


def ledger_matches_balance(bot, uid=1):
    total = bot.repos.db.conn.execute("SELECT SUM(delta) FROM ledger WHERE user_id=?", (uid,)).fetchone()[0]
    return total == bot.repos.wallet.balance(uid)


# ---------------------------- 賭け金の検証 ---------------------------- #
def test_bet_below_the_minimum_and_insufficient_are_rejected_without_charging(bot):
    deps = make_casino_deps(bot)
    it = FakeInteraction()
    assert run(common.start_game(as_interaction(it), deps, 1, "テスト")) is None
    assert it.sent[0]["ephemeral"] and "少なすぎ" in it.sent[0]["embed"].title
    it = FakeInteraction()
    assert run(common.start_game(as_interaction(it), deps, INITIAL_BALANCE + 1, "テスト")) is None
    assert "足りません" in it.sent[0]["embed"].title
    assert bot.repos.wallet.balance(1) == INITIAL_BALANCE
    assert_clean(bot)


def test_cannot_start_second_game_while_playing(bot):
    deps = make_casino_deps(bot)
    ctx = run(common.start_game(as_interaction(FakeInteraction()), deps, 100, "A"))
    assert ctx is not None
    it = FakeInteraction()
    assert run(common.start_game(as_interaction(it), deps, 100, "B")) is None
    assert "遊んでいる" in it.sent[0]["embed"].description
    assert bot.repos.wallet.balance(1) == INITIAL_BALANCE - 100  # 2つ目の賭け金は引かれていない
    ctx.settle(0)


# ------------------------- 結果が出るゲーム ------------------------- #
@pytest.mark.parametrize("play", ["slot", "roulette"])
def test_instant_games_settle_and_keep_ledger_consistent(bot, monkeypatch, play):
    monkeypatch.setattr(simple, "RNG", random.Random(5))
    deps = make_casino_deps(bot)
    for _ in range(30):
        it = FakeInteraction()
        if play == "slot":
            run(simple.play_slot(as_interaction(it), deps, 100))
        else:
            run(simple.play_roulette(as_interaction(it), deps, 100, "red"))
        assert_clean(bot)
        assert bot.repos.wallet.balance(1) >= 0
    assert ledger_matches_balance(bot)


def test_roulette_red_win_pays_double(bot, monkeypatch):
    monkeypatch.setattr(simple.roulette, "spin", lambda rng: 1)  # 出目は必ず赤の1
    it = FakeInteraction()
    run(simple.play_roulette(as_interaction(it), make_casino_deps(bot), 1000, "red"))
    assert bot.repos.wallet.balance(1) == INITIAL_BALANCE - 1000 + 2000


def _slot_texts(it) -> str:
    return "\n".join(str(m["embed"].description) for m in it.sent + it.edits if m.get("embed"))


@pytest.mark.parametrize("equipped", [False, True])
def test_slot_skin_swaps_only_the_symbols_and_never_the_payout(bot, monkeypatch, equipped):
    grid = ("7️⃣",) * 3 + ("🍒", "🍋", "🍇") + ("🔔", "💎", "🍒")  # 上段だけ 7️⃣ が揃う
    monkeypatch.setattr(simple.slot, "spin", lambda rng: grid)
    if equipped:
        item = shop.BY_ID["skin_gaishutsu"]
        bot.repos.wallet.credit(1, item.price, "テスト")
        assert bot.repos.shop.purchase(1, item.id, shop.label(item), item.price, item.unique).ok
        assert bot.repos.shop.equip(1, "skin_slot", "skin_gaishutsu")
    before = bot.repos.wallet.balance(1)
    it = FakeInteraction()
    run(simple.play_slot(as_interaction(it), make_casino_deps(bot), 100))
    text = _slot_texts(it)
    assert bot.repos.wallet.balance(1) == before - 100 + int(100 * simple.slot.multiplier(grid))  # 配当は同じ
    if equipped:
        assert "🍺🍺🍺" in text and "🥜" in text and "🎟️" in text  # 盤面・役・ラインの絵柄が差し替わる
        board = "\n".join(line for line in text.split("\n") if line.startswith("┃"))
        assert not any(s in board for s in ("7️⃣", "🍒", "🍋", "🍇", "🔔", "💎"))  # 盤面には、元の絵柄を出さない
        assert "横・上段 🍺🍺🍺（7️⃣）" in text  # 揃ったラインには、元の絵柄を添える
        # 盤面が出るすべての表示の下に、元の絵柄との対応表を小さく出す
        footers = {m["embed"].footer.text for m in it.sent + it.edits if m.get("embed")}
        assert footers == {"絵柄: 🥜=🍒 🍢=🍋 🍻=🍇 🥩=🔔 🎟️=💎 🍺=7️⃣"}
        assert "地上の空気だ" in text and "大当たり" in text  # 大当たりの見出し
    else:
        assert "7️⃣7️⃣7️⃣" in text and "🥜" not in text and "地上の空気だ" not in text
        assert all(m["embed"].footer.text is None for m in it.sent + it.edits if m.get("embed"))  # 装備なしは対応表なし
        assert "横・上段 7️⃣7️⃣7️⃣ 100倍" in text
    assert_clean(bot)


def test_pachinko_push_frame_shows_the_button_then_clears_it(bot, monkeypatch):
    """PUSH のコマでボタンを出し、押されなくても先へ進む。次のコマでボタンを消し、ゲームは最後まで精算される。"""
    item = shop.BY_ID["skin_dopagaki"]
    bot.repos.wallet.credit(1, item.price, "テスト")
    assert bot.repos.shop.purchase(1, item.id, shop.label(item), item.price, item.unique).ok
    assert bot.repos.shop.equip(1, "skin_pachinko", "skin_dopagaki")
    frames = [play_pa.Frame("a"), play_pa.Frame("PUSH", "red", push=True), play_pa.Frame("b")]
    monkeypatch.setattr(play_pa, "single_frames", lambda rng, result, skin: frames)
    it = FakeInteraction()
    run(play_pa.play_pachinko(as_interaction(it), make_casino_deps(bot), 100))
    views = [m.get("view") for m in it.edits]
    assert isinstance(views[1], play_pa.PushView) and views[0] is None and views[2] is None
    assert views[1].is_finished()  # 待ちが終わったら、ボタンは止める
    # 連続のセットで PUSH が続いても、待つのは PUSH_MAX 回まで
    many = [play_pa.Frame("PUSH", "red", push=True)] * (play_pa.PUSH_MAX + 2)
    monkeypatch.setattr(play_pa, "single_frames", lambda rng, result, skin: many)
    it = FakeInteraction()
    run(play_pa.play_pachinko(as_interaction(it), make_casino_deps(bot), 100))
    assert sum(isinstance(m.get("view"), play_pa.PushView) for m in it.edits) == play_pa.PUSH_MAX
    dopagaki = skins.SKINS["skin_dopagaki"]
    pushed = must(play_pa._pushed_embed(SimpleNamespace(skin=dopagaki, name=None), "", 1))
    assert pushed.footer.text == play_pa.pachinko_legend(dopagaki) != ""  # 押したコマにも対応表
    assert_clean(bot)


def test_roulette_validates_number_before_charging(bot):
    deps = make_casino_deps(bot)
    it = FakeInteraction()
    run(simple.play_roulette(as_interaction(it), deps, 100, "number", None))
    assert "数字が必要" in it.sent[0]["embed"].title and bot.repos.wallet.balance(1) == INITIAL_BALANCE
    it = FakeInteraction()
    run(simple.play_roulette(as_interaction(it), deps, 100, "red", 7))
    assert "数字は不要" in it.sent[0]["embed"].title and bot.repos.wallet.balance(1) == INITIAL_BALANCE


def http_error(status):
    import discord

    cls = discord.NotFound if status == 404 else discord.HTTPException  # 実際の Discord も 404 は NotFound になる
    return cls(fake_response(status), "err")


def test_display_failure_after_result_does_not_change_the_result(bot, monkeypatch):
    """演出の途中でメッセージが消えても、結果は先に精算済み（外れが返金に変わらない）。"""
    monkeypatch.setattr(simple.roulette, "spin", lambda rng: 2)  # 赤に賭けたが、出目は黒の2＝ハズレ
    it = FakeInteraction(fail_edit_after=1, fail_with=http_error(404))
    run(simple.play_roulette(as_interaction(it), make_casino_deps(bot), 500, "red"))
    assert bot.repos.wallet.balance(1) == INITIAL_BALANCE - 500
    assert_clean(bot)


def test_non_display_error_after_settle_keeps_result(bot, monkeypatch):
    monkeypatch.setattr(simple, "RNG", random.Random(1))
    it = FakeInteraction(fail_edit_after=1)  # 想定外の例外（バグ）
    before = bot.repos.wallet.balance(1)
    with pytest.raises(RuntimeError):
        run(simple.play_slot(as_interaction(it), make_casino_deps(bot), 500))
    after = bot.repos.wallet.balance(1)
    reels = simple.slot.spin(random.Random(1))
    assert after == before - 500 + int(500 * simple.slot.multiplier(reels))  # 返金ではなく、精算した結果のまま
    assert_clean(bot)


def test_error_before_settle_refunds_bet(bot, monkeypatch):
    def boom(rng):
        raise ValueError("バグ")

    monkeypatch.setattr(simple.slot, "spin", boom)
    with pytest.raises(ValueError):
        run(simple.play_slot(as_interaction(FakeInteraction()), make_casino_deps(bot), 500))
    assert bot.repos.wallet.balance(1) == INITIAL_BALANCE  # 精算の前に失敗したら、賭け金は返る
    assert bot.repos.wallet.stats(1)["games_played"] == 0  # 返金は成績に数えない
    assert_clean(bot)


def test_pachinko_plays_all_frames_and_settles(bot, monkeypatch):
    monkeypatch.setattr(play_pa, "RNG", random.Random(2))
    monkeypatch.setattr(play_pa, "STEP", 0)
    deps = make_casino_deps(bot)
    bot.repos.wallet.credit(1, 100_000, "テスト")  # 40回遊ぶので、残高を増やしておく
    for _ in range(40):
        it = FakeInteraction()
        run(play_pa.play_pachinko(as_interaction(it), deps, 100))
        assert len(it.edits) >= 4 and "パチンコ" in title_of(it)
        assert_clean(bot)
    assert ledger_matches_balance(bot)
    stats = bot.repos.pachinko.pachinko_stats()
    assert stats["sets"][0] == 40 and stats["spins"][0] == stats["sets"][5]  # セットと回転ごとに、統計用の記録が残る
    assert sum(n for n, _ in stats["omen"].values()) == stats["spins"][0]


# ------------------------------ チンチロ ------------------------------ #
def make_chinchiro_view(bot, bet, dealer_dice, player_dice_list):
    ctx = must(run(common.start_game(as_interaction(FakeInteraction()), make_casino_deps(bot), bet, "チンチロ")))
    dealer_rolls = [(dealer_dice, ch.classify(dealer_dice))]
    view = play_ch.ChinchiroView(ctx, as_interaction(FakeInteraction()), dealer_rolls)
    view.player_rolls = [(d, ch.classify(d)) for d in player_dice_list]
    return ctx, view


def test_chinchiro_win_pays_by_role(bot):
    ctx, view = make_chinchiro_view(bot, 1000, (1, 1, 3), [(1, 1, 1)])  # 子がピンゾロ（5倍）
    view.final_embed()
    assert bot.repos.wallet.balance(1) == INITIAL_BALANCE + 5000
    assert_clean(bot)


def test_chinchiro_skins_change_only_the_look_not_the_payout(bot):
    from domain import skins

    deps = make_casino_deps(bot)
    results = {}
    for name in (None, "skin_gold_dice", "skin_kuro"):
        bot.repos.wallet.credit(1, 100_000, "テスト")
        before = bot.repos.wallet.balance(1)
        ctx = must(run(common.start_game(as_interaction(FakeInteraction()), deps, 1000, "チンチロ")))
        ctx.skin = skins.SKINS.get(name) if name else None
        view = play_ch.ChinchiroView(ctx, as_interaction(FakeInteraction()), [((1, 1, 3), ch.classify((1, 1, 3)))])
        view.player_rolls = [((1, 1, 1), ch.classify((1, 1, 1)))]  # 子がピンゾロ（5倍）
        embed = view.final_embed()
        results[name] = (bot.repos.wallet.balance(1) - before, embed.description)
    assert results[None][0] == results["skin_gold_dice"][0] == results["skin_kuro"][0] == 5000  # 配当は同じ
    plain, gold, kuro = (results[k][1] for k in (None, "skin_gold_dice", "skin_kuro"))
    assert "🟡⚀ 🟡⚀ 🟡⚀" in gold and "🟡" not in plain  # サイコロの飾り
    assert (
        must(skins.SKINS["skin_gold_dice"].role_win)["pinzoro"] in gold and "黄金のピンゾロ" not in plain
    )  # 役ごとの地の文
    assert "黒服「ピンゾロ…。5倍" in kuro and "⚫⚀ ⚫⚀ ⚫⚀" in kuro and "黒服「…失礼。" in kuro  # 実況と、役の文


def test_chinchiro_loss_beyond_balance_becomes_debt(bot):
    # 全財産を賭けて、親のピンゾロ（5倍払い）で負ける: 残高は0、払い切れない分は借金になる
    ctx, view = make_chinchiro_view(bot, INITIAL_BALANCE, (1, 1, 1), [(2, 2, 3)])
    embed = view.final_embed()
    assert (
        bot.repos.wallet.balance(1) == teiai.SEED and bot.repos.debt.debt(1) == INITIAL_BALANCE * 4 + teiai.SEED
    )  # 手元が空なので、種銭
    assert "借金" in must(embed.description) and "種銭" in must(embed.description)
    assert_clean(bot)
    assert ledger_matches_balance(bot)


def test_chinchiro_lose_double_extra_comes_from_remaining_balance(bot):
    bot.repos.wallet.credit(1, 10_000 - INITIAL_BALANCE, "テスト")  # 残高 10,000
    ctx, view = make_chinchiro_view(bot, 1000, (1, 1, 1), [(2, 2, 3)])  # 親ピンゾロ: 5倍 = 賭け金1000 + 追加4000
    view.final_embed()
    assert bot.repos.wallet.balance(1) == 10_000 - 1000 - 4000
    assert ledger_matches_balance(bot)


def test_chinchiro_draw_returns_bet(bot):
    ctx, view = make_chinchiro_view(bot, 500, (2, 2, 4), [(4, 2, 2)])
    view.final_embed()
    assert bot.repos.wallet.balance(1) == INITIAL_BALANCE


def test_chinchiro_timeout_rolls_for_the_player(bot, monkeypatch):
    """放置したら、代わりに振る。席を外しただけで、最弱の役の倍払いにはしない。賭け金は預かったままにならない。"""
    monkeypatch.setattr(ch, "roll_dice", lambda rng: (4, 5, 6))
    ctx, view = make_chinchiro_view(bot, 400, (2, 2, 4), [])  # 放置
    run(view.on_timeout())
    assert bot.repos.wallet.balance(1) == INITIAL_BALANCE + 800  # シゴロの2倍勝ち
    assert "代わりに振りました" in must(view.final_embed().description)
    assert_clean(bot)


def test_chinchiro_full_flow_with_button(bot, monkeypatch):
    monkeypatch.setattr(play_ch, "RNG", random.Random(4))
    it = FakeInteraction()
    run(play_ch.play_chinchiro(as_interaction(it), make_casino_deps(bot), 300))
    view = it.edits[-1]["view"]
    assert view is not None and not bot.repos.db.conn.execute("SELECT COUNT(*) FROM escrow").fetchone()[0] == 0
    for _ in range(3):  # 押し続ければ必ず終わる（最大3回）
        if view.ctx.done:
            break
        press = FakeInteraction()
        run(invoke(view.roll, press))
    assert view.ctx.done
    assert_clean(bot)
    assert ledger_matches_balance(bot)


# ---------------------------- ブラックジャック ---------------------------- #
def make_bj(bot, bet, player, dealer, deck=()):
    ctx = must(
        run(common.start_game(as_interaction(FakeInteraction()), make_casino_deps(bot), bet, "ブラックジャック"))
    )
    game = bj.Game(random.Random(0))
    c = lambda *ranks: [(r, "♠") for r in ranks]  # noqa: E731
    game.player, game.dealer, game.finished, game.deck = c(*player), c(*dealer), False, c(*deck)
    return ctx, play_bj.BlackjackView(ctx, as_interaction(FakeInteraction()), game)


def test_blackjack_stand_win_and_natural(bot):
    ctx, view = make_bj(bot, 1000, ("10", "9"), ("10", "7"))
    view.game.stand()
    view.final_embed()
    assert bot.repos.wallet.balance(1) == INITIAL_BALANCE + 1000
    ctx, view = make_bj(bot, 1000, ("A", "K"), ("10", "7"))
    view.game.stand()
    view.final_embed()
    assert bot.repos.wallet.balance(1) == INITIAL_BALANCE + 1000 + 1500  # ブラックジャックは3:2
    assert_clean(bot)


def test_blackjack_double_down_doubles_bet_and_payout(bot):
    bot.repos.wallet.credit(1, 2000, "テスト")  # ダブルの追加分を手元で払えるようにする
    ctx, view = make_bj(bot, 1000, ("5", "6"), ("10", "7"), deck=("10",))  # 11 + 10 = 21 で勝ち
    pressed = FakeInteraction()
    run(invoke(view.double_button, pressed))
    assert ctx.bet == 2000 and view.game.doubled
    assert bot.repos.wallet.balance(1) == INITIAL_BALANCE + 2000 + 2000  # 賭け金2000が倍になって戻る
    assert_clean(bot)
    assert ledger_matches_balance(bot)


def test_blackjack_double_refused_when_even_teiai_credit_cannot_cover_it(bot):
    bot.repos.wallet.credit(1, 10_000, "テスト")
    bot.repos.wallet.debit_up_to(1, bot.repos.wallet.balance(1) - 5_100, "テスト")  # 残高 5,100
    ctx, view = make_bj(
        bot, 5_000, ("5", "6"), ("10", "7"), deck=("10",)
    )  # 預けて残り 100 → 足りない 4,900 は信用の枠（3,000）超え
    pressed = FakeInteraction()
    run(invoke(view.double_button, pressed))
    assert not view.game.doubled and pressed.sent and pressed.sent[0]["ephemeral"]
    assert bot.repos.escrow.escrow_amount(ctx.escrow_id) == 5_000 and bot.repos.debt.debt(1) == 0
    ctx.abort()
    assert_clean(bot)


def test_blackjack_double_on_teiai_credit_after_confirmation(bot, monkeypatch):
    async def agree(interaction, title, description, label):
        return True

    monkeypatch.setattr(play_bj, "confirm_action", agree)
    bot.repos.wallet.credit(1, 1_200 - INITIAL_BALANCE, "テスト")  # 残高 1,200
    ctx, view = make_bj(
        bot, 1000, ("5", "6"), ("10", "7"), deck=("10",)
    )  # 預けて残り 200 → 足りない 800 を、帝愛から借りる
    run(invoke(view.double_button, FakeInteraction()))
    assert view.game.doubled and ctx.bet == 2000
    assert (
        bot.repos.debt.debt(1) == 200 and cast(FakeInteraction, view.origin).edits
    )  # 800 借りた。勝って、純利益2,000の3割（600）が天引きで返済され、残り200
    assert_clean(bot)


def test_blackjack_double_on_credit_is_cancelled_without_borrowing(bot, monkeypatch):
    async def decline(interaction, title, description, label):
        return False

    monkeypatch.setattr(play_bj, "confirm_action", decline)
    bot.repos.wallet.debit_up_to(1, INITIAL_BALANCE - 1200, "テスト")
    ctx, view = make_bj(bot, 1000, ("5", "6"), ("10", "7"), deck=("10",))
    run(invoke(view.double_button, FakeInteraction()))
    assert (
        not view.game.doubled and bot.repos.debt.debt(1) == 0 and bot.repos.escrow.escrow_amount(ctx.escrow_id) == 1000
    )
    ctx.abort()
    assert_clean(bot)


def test_blackjack_timeout_stands_and_settles(bot):
    ctx, view = make_bj(bot, 500, ("10", "9"), ("10", "7"))
    run(view.on_timeout())
    assert ctx.done and bot.repos.wallet.balance(1) == INITIAL_BALANCE + 500
    assert_clean(bot)


def test_only_the_bettor_can_press_buttons(bot):
    ctx, view = make_bj(bot, 100, ("10", "9"), ("10", "7"))
    other = FakeInteraction(uid=2)
    assert run(view.interaction_check(as_interaction(other))) is False and other.sent[0]["ephemeral"]
    assert run(view.interaction_check(as_interaction(FakeInteraction(uid=1)))) is True
    ctx.abort()


def test_view_error_refunds_bet(bot, monkeypatch):
    ctx, view = make_bj(bot, 800, ("10", "9"), ("10", "7"))
    it = FakeInteraction()
    monkeypatch.setattr(it, "channel", SimpleNamespace(send=lambda **k: asyncio.sleep(0)), raising=False)
    run(view.on_error(as_interaction(it), RuntimeError("x"), as_item(None)))
    assert bot.repos.wallet.balance(1) == INITIAL_BALANCE and view.ctx.done
    assert_clean(bot)


# ------------------------- コマンド定義の検証 ------------------------- #
def _names(payload):
    yield payload["name"]
    for o in payload.get("options", []):
        yield from _names(o)


def test_all_commands_load_and_follow_discord_rules(bot, tmp_path):
    import re
    import sys

    import discord

    from cogs.loader import COG_MODULES
    from cogs.shared.bot import CasinoBot

    cmd_bot = CasinoBot(
        command_prefix="!",
        intents=discord.Intents.default(),
        config={},
        repos=bot.repos,
        sessions=bot.sessions,
        services=bot.services,
        bridges=bot.bridges,
    )
    saved = {m: sys.modules.get(m) for m in COG_MODULES}

    async def load():
        try:
            for module in COG_MODULES:
                await cmd_bot.load_extension(module)
            return [c.to_dict(cmd_bot.tree) for c in cmd_bot.tree.get_commands()]
        finally:
            await cmd_bot.close()

    try:
        payloads = asyncio.run(load())
    finally:
        for mod_name, orig in saved.items():
            if orig is not None:
                sys.modules[mod_name] = orig
                pkg_name, _, attr = mod_name.rpartition(".")
                if pkg_name in sys.modules:
                    setattr(sys.modules[pkg_name], attr, orig)
    names = [n for p in payloads for n in _names(p)]
    assert {p["name"] for p in payloads} == {
        "ペリカ",
        "カジノ",
        "ショップ",
        "サンタ",
        "help",
        "証券",
        "運営",
        "クイズ",
        "貸付",
        "イベント",
        "競馬",
        "会社",
        "地下",
        "投票",
        "相談",
        "共済",
        "配信",
    }
    assert [n for n in names if re.search(r"[A-Z]", n) or not 1 <= len(n) <= 32] == []

    missing = []

    def walk(d, path):
        if d.get("options") and d["options"][0]["type"] in (1, 2):
            for o in d["options"]:
                walk(o, f"{path} {o['name']}")
        else:
            missing.extend(f"{path}/{o['name']}" for o in d.get("options", []) if not o.get("description"))
            assert 1 <= len(d["description"]) <= 100, path

    for p in payloads:
        walk(p, p["name"])
    assert missing == []
    admin = next(p for p in payloads if p["name"] == "運営")  # 管理者用は、DM専用の「運営」にまとまっている
    assert admin["contexts"] == [1, 2] and all(
        o["description"].startswith("[管理者]") for o in admin["options"] if o["type"] != 2
    )
    assert {o["name"] for o in admin["options"]} == {
        "お知らせ",
        "競馬開催",
        "ユーザー",
        "統計",
        "サーバー",
        "相談",
        "抽選",
        "クイズ",
        "イベント",
        "還元率",
        "機能",
    }
    quiz = next(p for p in payloads if p["name"] == "クイズ")
    assert {o["name"] for o in quiz["options"]} == {"挑戦", "出題", "取り下げ"}  # サーバー内のクイズに管理者用は出ない
    casino = next(p for p in payloads if p["name"] == "カジノ")
    # Activity は初期値で無効。使えない `開く` は一覧に出ない
    assert {o["name"] for o in casino["options"]} == {
        "チンチロ",
        "チンチロ卓",
        "パチンコ",
        "スロット",
        "ブラックジャック",
        "ルーレット",
        "黒服狙撃",
        "ポーカー",
        "eカード",
        "黒札",
    }
    kyosai = next(p for p in payloads if p["name"] == "共済")
    # 口座・ガバナンスは /共済 状況、P2P 市場は /共済 板、オファー枠管理は /共済 オファー に配置（#191・#193・#253）
    assert {o["name"] for o in kyosai["options"]} == {"状況", "板", "オファー", "動議"}


# ----------------- 抜け道・競合に対する回帰テスト ----------------- #
def test_chinchiro_all_in_is_allowed_and_debt_is_collected_from_next_income(bot):
    it = FakeInteraction()
    run(
        play_ch.play_chinchiro(as_interaction(it), make_casino_deps(bot), INITIAL_BALANCE)
    )  # 全財産でも遊べる（倍払いの超過は借金になる）
    assert it.edits and it.edits[-1].get("view") is not None
    it.edits[-1]["view"].ctx.abort()
    ctx, view = make_chinchiro_view(bot, INITIAL_BALANCE, (1, 1, 1), [(2, 2, 3)])
    view.final_embed()
    debt = INITIAL_BALANCE * 4 + teiai.SEED
    assert bot.repos.debt.debt(1) == debt and bot.repos.wallet.balance(1) == teiai.SEED
    bot.repos.wallet.credit(1, 3000, "テスト")  # 付与などの入金は、天引きされない（借金 7,000 を超えない額）
    assert bot.repos.wallet.balance(1) == teiai.SEED + 3000 and bot.repos.debt.debt(1) == debt
    ok, paid = bot.repos.debt.repay_debt(1)  # 自分から返す
    assert (
        ok and paid == teiai.SEED + 3000 and bot.repos.wallet.balance(1) == 0 and bot.repos.debt.debt(1) == debt - paid
    )
    bot.repos.wallet.credit(1, 20_000, "テスト")
    ok, paid2 = bot.repos.debt.repay_debt(1)  # 完済して、残りが残高になる
    assert ok and bot.repos.debt.debt(1) == 0 and bot.repos.wallet.balance(1) == 20_000 - (debt - paid)
    assert_clean(bot)
    assert ledger_matches_balance(bot)


def test_chinchiro_loss_is_always_fully_collectable_at_max_bet(bot):
    """残高の1/10を賭けて親のピンゾロ×自分のヒフミ（10倍払い）で負けても、払い切れる（上限で頭打ちにならない）。"""
    bet = INITIAL_BALANCE // 10
    ctx, view = make_chinchiro_view(bot, bet, (1, 1, 1), [(3, 2, 1)])
    view.final_embed()
    assert ctx.penalty_taken == bet * 9
    assert bot.repos.wallet.balance(1) == INITIAL_BALANCE - bet * 10


def test_chinchiro_timeout_and_button_race_settles_once(bot):
    bot.repos.wallet.credit(1, 2_000, "テスト")  # 5倍払い（2,500）を残高から払えるようにする
    ctx, view = make_chinchiro_view(bot, 500, (1, 1, 1), [])  # 親のピンゾロ。子は放置
    first = view.final_embed()
    balance = bot.repos.wallet.balance(1)
    second = view.final_embed()  # 競合して2回呼ばれても
    assert first is second and bot.repos.wallet.balance(1) == balance  # 倍払いが二重に引かれない
    assert balance == INITIAL_BALANCE + 2_000 - 500 * 5


def test_chinchiro_deleting_message_after_seeing_dealer_roll_settles_as_menashi(bot, monkeypatch):
    """画面を消しても、目なしで振ったものとして精算される（強い親を見てから消して損を減らせない）。"""
    from domain.games import chinchiro as rules

    strong = [((1, 1, 1), rules.Hand(rules.PINZORO))]
    monkeypatch.setattr(rules, "play_hand", lambda rng: strong)
    bot.repos.wallet.credit(1, 2_000, "テスト")  # 5倍払い（1,500）を残高から払えるようにする
    it = FakeInteraction(fail_edit_after=0, fail_with=http_error(404))  # 親の出目を見せる編集で、メッセージが消えていた
    run(play_ch.play_chinchiro(as_interaction(it), make_casino_deps(bot), 300))
    assert (
        bot.repos.wallet.balance(1) == INITIAL_BALANCE + 2_000 - 300 * 5
    )  # 賭け金＋ピンゾロの5倍払い（4倍分）を引かれる
    assert_clean(bot)


def test_chinchiro_deleting_message_while_rolling_also_settles(bot, monkeypatch):
    from domain.games import chinchiro as rules

    strong = [((1, 1, 1), rules.Hand(rules.PINZORO))]
    monkeypatch.setattr(rules, "play_hand", lambda rng: strong)
    monkeypatch.setattr(
        rules, "roll_dice", lambda rng: (1, 2, 4)
    )  # 振る目も固定する（ヒフミが出ると、倍払いが10倍になって結果が変わる）
    bot.repos.wallet.credit(1, 2_000, "テスト")  # 5倍払い（1,500）を残高から払えるようにする
    ctx, view = make_chinchiro_view(bot, 300, (1, 1, 1), [(1, 2, 4), (1, 2, 4), (1, 2, 4)])
    it = FakeInteraction(fail_edit_after=0, fail_with=http_error(404))
    run(invoke(view.roll, it))
    assert bot.repos.wallet.balance(1) == INITIAL_BALANCE + 2_000 - 300 * 5  # 返金されない
    assert_clean(bot)


def test_chinchiro_server_error_during_dealer_roll_refunds(bot, monkeypatch):
    monkeypatch.setattr(play_ch, "RNG", random.Random(4))
    it = FakeInteraction(fail_edit_after=0, fail_with=http_error(503))  # Discord 側の障害は、遊ぶ人のせいではない
    with pytest.raises(discord.HTTPException):
        run(play_ch.play_chinchiro(as_interaction(it), make_casino_deps(bot), 300))
    assert bot.repos.wallet.balance(1) == INITIAL_BALANCE
    assert_clean(bot)


def test_blackjack_double_press_is_ignored_after_finish(bot):
    ctx, view = make_bj(bot, 1000, ("10", "9"), ("10", "7"))
    first, second = FakeInteraction(), FakeInteraction()
    second.response.defer = lambda **k: asyncio.sleep(0)
    run(invoke(view.stand_button, first))
    cards = list(view.game.player)
    run(invoke(view.hit_button, second))  # 精算後に届いた2回目の操作
    assert view.game.player == cards and bot.repos.wallet.balance(1) == INITIAL_BALANCE + 1000


def test_transfer_blocked_while_playing_and_needs_min_games(bot, tmp_path, monkeypatch):
    from cogs.economy.cog import TRANSFER_MIN_GAMES, EconomyCog

    wallet, escrow = bot.repos.wallet, bot.repos.escrow
    r = wallet.transfer(1, 2, 100, 0.1, 20_000, 0.0, TRANSFER_MIN_GAMES)
    assert not r.ok and r.reason.code == "transfer_min_games"  # 1回も遊んでいない人は送れない
    for _ in range(TRANSFER_MIN_GAMES):
        escrow.settle(escrow.place_bet(1, 10, "テスト"), 10, "テスト")
    assert wallet.transfer(1, 2, 100, 0.1, 20_000, 0.0, TRANSFER_MIN_GAMES).ok
    # ゲーム中の送金はコマンド側で止める
    cog = make_economy_cog(bot)
    bot.sessions.try_start(1)
    it = FakeInteraction()
    monkeypatch.setattr(it, "guild", SimpleNamespace(id=10), raising=False)
    member = SimpleNamespace(id=2, bot=False, mention="@b")
    run(invoke(EconomyCog.transfer, cog, it, member, 100))
    assert "遊んでいる" in it.sent[0]["embed"].description
    bot.sessions.end(1)


def test_transfer_fee_rounds_up_and_does_not_count_toward_limit(bot):
    wallet, escrow = bot.repos.wallet, bot.repos.escrow
    for _ in range(3):
        escrow.settle(escrow.place_bet(1, 10, "テスト"), 10, "テスト")
    r = wallet.transfer(1, 2, 5, 0.1, 20_000, 0.0, 3)
    assert r.ok and r.fee == 1  # 少額でも手数料は切り上げ
    wallet.credit(1, 100_000, "テスト")
    assert wallet.transfer(1, 2, 1000, 0.1, 1200, 0.0, 3).ok  # 送った額は 5 + 1000 = 1005（手数料は数えない）
    assert not wallet.transfer(1, 2, 200, 0.1, 1200, 0.0, 3).ok  # 1205 になるので上限を超える
    assert wallet.transfer(1, 2, 195, 0.1, 1200, 0.0, 3).ok  # ちょうど上限の 1200 までは送れる


def test_balance_of_others_does_not_create_accounts(bot):
    assert bot.repos.wallet.peek_stats(99) is None
    assert bot.repos.db.conn.execute("SELECT COUNT(*) FROM accounts WHERE user_id=99").fetchone()[0] == 0


def test_daily_cannot_be_claimed_again_if_clock_goes_back(bot):
    import datetime

    d = datetime.date(2026, 10, 20)
    assert bot.repos.wallet.claim_daily(1, d).ok
    assert not bot.repos.wallet.claim_daily(1, d - datetime.timedelta(days=1)).ok  # 時計が戻っても再受取できない


def test_failed_start_does_not_leave_the_user_locked(bot):
    deps = make_casino_deps(bot)
    it = FakeInteraction()
    assert run(common.start_game(as_interaction(it), deps, 5, "テスト")) is None  # 範囲外
    assert not bot.sessions.is_active(1)
    assert run(common.start_game(as_interaction(FakeInteraction()), deps, 100, "テスト")) is not None


def test_second_instance_is_refused_by_the_lock(tmp_path, monkeypatch):
    import fcntl
    import importlib
    import sys

    import pytest as _pytest

    # main.py はインポート時に config.json を読むため、ロックの動きだけを同じ方法で確かめる
    path = tmp_path / "bot.lock"
    first = open(path, "w")
    fcntl.flock(first, fcntl.LOCK_EX | fcntl.LOCK_NB)
    second = open(path, "w")
    with _pytest.raises(OSError):
        fcntl.flock(second, fcntl.LOCK_EX | fcntl.LOCK_NB)  # 2つ目は取れない
    first.close()
    fcntl.flock(second, fcntl.LOCK_EX | fcntl.LOCK_NB)  # 1つ目が終われば取れる
    second.close()
    assert importlib and sys


def test_win_result_shows_streak_and_mission_celebration(bot, monkeypatch):
    from domain import missions

    monkeypatch.setattr(
        missions,
        "today_missions",
        lambda day: [fixed_mission("streak2"), fixed_mission("play5"), fixed_mission("win3")],
    )

    monkeypatch.setattr(simple.roulette, "spin", lambda rng: 1)  # 出目は必ず赤の1
    deps = make_casino_deps(bot)
    texts = []
    for _ in range(2):
        it = FakeInteraction()
        run(simple.play_roulette(as_interaction(it), deps, 1000, "red"))
        e = (it.edits[-1] if it.edits else it.sent[-1])["embed"]
        texts.append(e.description)
    assert "連勝" not in texts[0] and "2連勝中" in texts[1]
    assert "ミッション達成" in texts[1] and "2連勝する" in texts[1]
    assert ledger_matches_balance(bot)


def test_result_title_shows_profit_and_order_puts_dice_before_mission_notice(bot, monkeypatch):
    from domain import missions

    monkeypatch.setattr(
        missions,
        "today_missions",
        lambda day: [fixed_mission("play5"), fixed_mission("win3"), fixed_mission("wager5k")],
    )

    monkeypatch.setattr(simple.roulette, "spin", lambda rng: 1)  # 出目は必ず赤の1
    deps = make_casino_deps(bot)
    plays = [FakeInteraction() for _ in range(5)]
    for it in plays:
        run(simple.play_roulette(as_interaction(it), deps, 1000, "red"))
    it = plays[-1]
    e = (it.edits[-1] if it.edits else it.sent[-1])["embed"]
    assert "ペリカ" in e.title and "+1,000" in e.title  # タイトルに損益
    d = e.description
    assert d.index("あなたの賭け") < d.index("賭け金") < d.index("ミッション達成")  # 出目 → 数字 → ミッション通知


def test_help_is_short_and_has_a_page_per_category():
    import asyncio

    from cogs.help.cog import HOME, Help, HelpView, page_embed
    from cogs.help.texts import PAGES

    sent = []

    async def send(**kw):
        sent.append(kw)

    it = SimpleNamespace(response=SimpleNamespace(send_message=send))
    asyncio.run(invoke(Help.help, Help(), it))
    e = sent[0]["embed"]
    assert (
        "はじめの3ステップ" in e.description and sent[0]["ephemeral"] is True and len(e.description) < 400
    )  # 最初の画面は短く
    view = sent[0]["view"]
    pick = selects(view)[0]
    # どのページも選択肢から開ける（開けない説明を作らない）。選択肢は25個まで・説明は100文字まで（Discord の上限）
    assert [o.value for o in pick.options] == list(PAGES) and len(pick.options) <= 25
    assert all(o.description and len(o.description) <= 100 and len(o.label) <= 100 for o in pick.options)
    text = ""
    odds_text = ""
    for key in PAGES:
        page = page_embed(key)
        body = must(page.description) + "".join(must(f.name) + must(f.value) for f in page.fields)
        if key == "odds":
            odds_text = must(page.title) + body
        else:
            text += must(page.title) + body
        assert len(page) <= 6000 and len(page.fields) <= 25  # Discord の上限
        assert all(len(must(f.value)) <= 1024 and len(must(f.name)) <= 256 for f in page.fields)
        # 読みやすさ: 1ページは欄2〜5個、1欄は6行まで、1行は80文字まで（詰め込まない）
        assert 2 <= len(page.fields) <= 5, key
        for f in page.fields:
            lines = must(f.value).split("\n")
            assert len(lines) <= 6 and all(len(line) <= 80 for line in lines), (key, f.name)
    assert "還元率" in odds_text  # 還元率は、専用のページだけに出す
    assert "7️⃣" in text and "還元率" not in text and "期待値" not in text and "借金" in text and "空売り" in text
    assert "共有ジャックポット" in text and "チンチロ卓" in text and "発掘品" in text
    admin = page_embed("admin")
    assert "サーバー許可" not in text and "ランキング掲示" in "".join(must(f.value) for f in admin.fields)
    pelica = page_embed("pelica")
    assert "ランキング掲示" not in must(page_embed(HOME).description) and "ランキング掲示" not in "".join(
        must(f.value) for f in pelica.fields
    )  # 管理者のコマンドを初心者向けに混ぜない

    edits = []

    async def edit_message(**kw):
        edits.append(kw)

    click = SimpleNamespace(response=SimpleNamespace(edit_message=edit_message))
    pick._values = ["game"]
    asyncio.run(invoke(pick, click))  # 選択肢で「ゲーム」を選ぶ
    assert edits[0]["embed"].title == page_embed("game").title and isinstance(edits[0]["view"], HelpView)
    assert [o.value for o in selects(edits[0]["view"])[0].options if o.default] == ["game"]


def _last_view(it):
    return next(e["view"] for e in reversed(it.edits) if e.get("view") is not None)


@pytest.mark.parametrize("game", ["slot", "roulette", "pachinko"])
def test_replay_button_plays_again_with_same_and_double_bet(bot, monkeypatch, game):
    from cogs.casino import pachinko as play_pa

    monkeypatch.setattr(simple, "STEP", 0)
    monkeypatch.setattr(play_pa, "STEP", 0)
    deps = make_casino_deps(bot)
    start = {
        "slot": lambda it: simple.play_slot(it, deps, 100),
        "roulette": lambda it: simple.play_roulette(it, deps, 100, "red"),
        "pachinko": lambda it: play_pa.play_pachinko(it, deps, 100),
    }[game]
    it = FakeInteraction()
    run(start(it))
    view = _last_view(it)
    assert "同じ額" in view.again.label and "200" in view.double.label
    again = FakeInteraction()
    run(invoke(view.again, again))  # 同じ額でもう一度
    assert any("embed" in k for k in again.sent + again.edits) and again.edits and "ペリカ" in title_of(again)
    assert bot.repos.wallet.stats(1)["games_played"] == 2
    dbl = FakeInteraction()
    run(invoke(view.double, dbl))
    assert bot.repos.wallet.stats(1)["games_played"] == 3 and ledger_matches_balance(bot) and assert_clean(bot) is None


def test_replay_button_only_for_the_player_and_double_is_always_offered(bot, monkeypatch):
    monkeypatch.setattr(simple, "STEP", 0)
    deps = make_casino_deps(bot)
    it = FakeInteraction()
    run(simple.play_roulette(as_interaction(it), deps, 100, "red"))
    view = _last_view(it)
    other = FakeInteraction(uid=2)
    assert run(view.interaction_check(other)) is False and "他の人" in other.sent[-1]["content"]
    from cogs.casino.common import ReplayView

    assert any(
        "倍にして（2,000,000）" in (c.label or "") for c in buttons(ReplayView(deps, 1, 1_000_000, None))
    )  # 上限がないので、大きな額でも出る
    assert any("倍にして" in (c.label or "") for c in view.children)
    # #420: 借金中は天引き（30%）後の手取りに合わせて 1.7 倍になる
    with bot.repos.db.tx():
        bot.repos.debt.owe_for(0, 1, 5_000, "テスト")
    debtor_view = ReplayView(deps, 1, 3_000, None, guild_id=0)
    assert debtor_view.double_bet == 5_100
    assert any("1.7倍にして（5,100）" in (c.label or "") for c in buttons(debtor_view))


def test_chinchiro_result_has_replay_button_with_original_bet(bot, monkeypatch):
    monkeypatch.setattr(play_ch, "STEP", 0)
    ctx, view = make_chinchiro_view(bot, 300, (1, 2, 4), [])
    monkeypatch.setattr(ch, "roll_dice", lambda rng: (4, 5, 6))  # シゴロで、1回で決着
    it = FakeInteraction()
    run(invoke(view.roll, it))  # 振って精算まで進める
    replay = _last_view(it)
    assert "同じ額" in replay.again.label and "300" in replay.again.label
    again = FakeInteraction()
    run(invoke(replay.again, again))
    assert (
        bot.sessions.try_start(1) is not None and "地下チンチロ" in again.sent[-1]["embed"].title
    )  # 新しいゲームが始まって、親が振っている


def test_blackjack_result_replay_uses_the_original_bet_not_the_doubled_one(bot):
    bot.repos.wallet.credit(1, 2000, "テスト")  # ダブルの追加分を手元で払えるようにする
    ctx, view = make_bj(bot, 1000, ("5", "6"), ("10", "7"), deck=("10",))
    it = FakeInteraction()
    view.origin = as_interaction(it)  # 結果は、ゲームの画面（origin）を書き換えて出す
    run(invoke(view.double_button, it))  # ダブルで賭け金が2000になる
    replay = _last_view(it)
    assert "1,000" in replay.again.label and "2,000" in replay.double.label
    assert it.edits[-1]["view"] is replay


def test_blackjack_double_win_shows_flair_counts_for_mission_and_has_no_other_game_hint(bot, monkeypatch):
    from domain import missions

    monkeypatch.setattr(
        missions,
        "today_missions",
        lambda day: [fixed_mission("bj_double"), fixed_mission("game_スロット"), fixed_mission("play5")],
    )
    bot.repos.wallet.credit(1, 2000, "テスト")  # ダブルの追加分を手元で払えるようにする
    ctx, view = make_bj(bot, 1000, ("5", "6"), ("10", "7"), deck=("10",))  # 11 に10を引いて21。ダブルで勝つ
    it = FakeInteraction()
    view.origin = as_interaction(it)
    run(invoke(view.double_button, it))
    text = it.edits[-1]["embed"].description
    assert (
        "ダブルダウン成功" in text and "ミッション達成" in text and "ブラックジャックでダブルダウンに成功する" in text
    )
    assert "別のゲーム" not in text and "👉" not in text


def test_blackjack_turns_the_dealer_cards_one_by_one_without_leaking_the_result(bot, monkeypatch):
    """スタンドのあと、ディーラーの札を1枚ずつ見せる。結果のコマまで、勝敗も損益も出さない。精算は先に済ませる。"""
    from cogs.casino import blackjack as play_bj

    settled: list[bool] = []

    async def sleep(_seconds):
        settled.append(ctx.done)

    monkeypatch.setattr(play_bj.asyncio, "sleep", sleep)
    ctx, view = make_bj(bot, 1000, ("10", "9"), ("2", "3"), deck=("10", "4"))  # 2+3+4+10=19 か、それに近い形で引く
    it = FakeInteraction()
    view.origin = as_interaction(it)
    run(invoke(view.stand_button, it))
    texts = [e["embed"].description for e in it.edits]
    drawn = len(view.game.dealer) - 2
    assert drawn >= 1 and len(texts) == 1 + drawn + 1  # 伏せ札 → 引くたびに1コマ → 結果
    assert all("損益" not in t and "勝ち" not in t and "負け" not in t for t in texts[:-1]) and "損益" in texts[-1]
    assert settled and all(settled)


def test_blackjack_timeout_says_it_stood_for_you(bot):
    ctx, view = make_bj(bot, 1000, ("10", "9"), ("10", "7"))
    run(view.on_timeout())
    assert "操作がなかったので、スタンド" in must(view.final_embed().description)


def test_replay_buttons_are_disabled_when_the_balance_is_short(bot):
    """押してから「足りません」と断らない。残高が尽きたら、次にできることを出す。"""
    from cogs.casino.common import ReplayView, result_lines

    deps = make_casino_deps(bot)
    bot.repos.wallet.set_balance(1, 150, "テスト")
    view = ReplayView(deps, 1, 100, None, guild_id=0)
    assert not view.again.disabled and view.double.disabled
    bot.repos.wallet.set_balance(1, 0, "テスト")
    assert ReplayView(deps, 1, 100, None, guild_id=0).again.disabled
    bot.repos.wallet.set_balance(1, 1_000, "テスト")
    game, _ = make_bj(bot, 1000, ("10", "9"), ("10", "7"))
    game.settle(0)
    assert "/地下 作業" in result_lines(game, 0, -1000)


def test_jackpot_win_is_included_in_the_headline(bot):
    from cogs.casino.common import result_lines, title_net

    ctx, _view = make_bj(bot, 100, ("10", "9"), ("10", "7"))
    ctx.settle(0)
    ctx.jackpot_won = 12_000
    assert title_net(ctx, -100) == "+11,900ペリカ" and "ジャックポット込み **+11,900ペリカ**" in result_lines(
        ctx, 0, -100
    )


def test_busy_message_names_the_game_in_progress(bot):
    make_bj(bot, 100, ("10", "9"), ("10", "7"))
    assert "ブラックジャック" in must(bot.sessions.try_start(1))


def test_blackjack_natural_flair(bot):
    ctx, view = make_bj(bot, 1000, ("A", "K"), ("10", "7"))
    assert "ナチュラルブラックジャック" in must(view.final_embed().description)


def _all_titles(it):
    return [e["embed"].title for e in it.sent + it.edits if e.get("embed") is not None]


@pytest.mark.parametrize("game", ["slot", "roulette", "pachinko", "chinchiro", "blackjack"])
def test_every_game_title_shows_the_players_name(bot, monkeypatch, game):
    from cogs.casino import pachinko as play_pa

    monkeypatch.setattr(simple, "STEP", 0)
    monkeypatch.setattr(play_pa, "STEP", 0)
    monkeypatch.setattr(play_ch, "STEP", 0)
    deps = make_casino_deps(bot)
    it = FakeInteraction()  # display_name は「テスト」
    if game == "slot":
        run(simple.play_slot(as_interaction(it), deps, 100))
    elif game == "roulette":
        run(simple.play_roulette(as_interaction(it), deps, 100, "red"))
    elif game == "pachinko":
        run(play_pa.play_pachinko(as_interaction(it), deps, 100))
    elif game == "chinchiro":
        run(play_ch.play_chinchiro(as_interaction(it), deps, 100))
    else:
        run(play_bj.play_blackjack(as_interaction(it), deps, 100))
    titles = _all_titles(it)
    assert titles and all("（テスト）" in t for t in titles), titles


# ------------------- 演出の表示に失敗したときの記録 ------------------- #
def test_display_failure_is_logged_with_game_step_and_status_and_settlement_still_holds(bot, caplog):
    it = FakeInteraction(fail_edit_after=1, fail_with=http_error(503))  # 途中のコマの書き換えで、Discord 側の障害
    run(simple.play_roulette(as_interaction(it), make_casino_deps(bot), 100, "red"))
    out = caplog.text
    assert "演出の表示に失敗: ルーレット/途中のコマ 2/2: " in out and "status=503" in out
    assert_clean(bot)  # 精算は済み、次のゲームを始められる
    assert ledger_matches_balance(bot)


@pytest.mark.parametrize(
    "play, name",
    [
        (lambda it, deps: simple.play_slot(it, deps, 100), "スロット"),
        (lambda it, deps: play_pa.play_pachinko(it, deps, 100), "パチンコ"),
    ],
)
def test_display_failure_is_logged_for_every_animated_game(bot, caplog, play, name):
    it = FakeInteraction(fail_edit_after=0, fail_with=http_error(404))  # 最初の書き換えで、メッセージが消えていた
    run(play(it, make_casino_deps(bot)))
    out = caplog.text
    assert f"演出の表示に失敗: {name}/" in out and "status=404" in out
    assert_clean(bot)


def test_log_display_failure_handles_errors_without_status(caplog):
    common.log_display_failure("テスト", "結果の表示", RuntimeError("boom"))
    assert "演出の表示に失敗: テスト/結果の表示: RuntimeError status=? code=?: boom" in caplog.text


# ------------------- パチンコ: 連続投入とボタン ------------------- #
def test_pachinko_sets_play_in_one_go_and_settle_once(bot, monkeypatch):
    monkeypatch.setattr(play_pa, "RNG", random.Random(7))
    monkeypatch.setattr(play_pa, "STEP", 0)
    it = FakeInteraction()
    run(play_pa.play_pachinko(as_interaction(it), make_casino_deps(bot), 200, 5))  # 200 × 5セット = 1,000
    stats = bot.repos.pachinko.pachinko_stats()
    assert stats["sets"][0] == 5 and stats["sets"][2] == 5 * 200 and bot.repos.wallet.stats(1)["total_wagered"] == 1000
    assert bot.repos.wallet.stats(1)["games_played"] == 1  # 連続投入は、1回の遊びとして数える
    assert "×" in it.sent[0]["embed"].description and "5セット" in it.sent[0]["embed"].description
    final = it.edits[-1]["embed"]
    assert "5セット" in final.description or "セット" in final.description
    tables = [e for e in it.edits[:-1] if "入賞" in e["embed"].description and "回転目" not in e["embed"].description]
    # 表はセットの数ぶん（あいだに、ガセのリーチが入ることがある）
    assert len(tables) == 5 and ledger_matches_balance(bot)
    assert_clean(bot)


def test_pachinko_sets_total_has_no_cap_but_needs_the_balance_and_nothing_is_charged_otherwise(bot):
    it = FakeInteraction()
    run(play_pa.play_pachinko(as_interaction(it), make_casino_deps(bot), 1_000_000, 2))  # 合計200万は、残高に足りない
    assert (
        "足りません" in it.sent[0]["embed"].title
        and bot.repos.wallet.balance(1) == INITIAL_BALANCE
        and bot.repos.pachinko.pachinko_stats()["sets"][0] == 0
    )


def test_pachinko_with_a_skin_changes_only_the_look(bot, monkeypatch):
    from domain import shop, skins

    monkeypatch.setattr(play_pa, "STEP", 0)
    deps = make_casino_deps(bot)
    bot.repos.wallet.credit(1, 2_000_000, "テスト")
    vip = shop.BY_ID["skin_vip"]
    assert bot.repos.shop.purchase(1, vip.id, shop.label(vip), vip.price, vip.unique).ok
    results = {}
    for equipped in (False, True):
        bot.repos.shop.equip(1, "skin_pachinko", vip.id if equipped else None)
        monkeypatch.setattr(play_pa, "RNG", random.Random(3))  # 同じ乱数なら、同じ結果になるはず
        it = FakeInteraction()
        run(play_pa.play_pachinko(as_interaction(it), deps, 100, 1))
        results[equipped] = it
    plain, skinned = results[False], results[True]
    title = lambda it: it.edits[-1]["embed"].title  # noqa: E731
    assert not title(plain).startswith("🥀") and title(skinned).startswith("🥀")  # タイトルに飾りが付く
    assert title(skinned).split(" — ")[1] == title(plain).split(" — ")[1]  # 損益は同じ（配当は変わらない）
    body = skinned.edits[-1]["embed"].description
    assert skins.SKINS["skin_vip"].win_line in body or skins.SKINS["skin_vip"].lose_line in body
    assert skins.SKINS["skin_vip"].start_line in skinned.sent[0]["embed"].description  # 始まりの地の文
    # 装備中は、すべての表示の下に元の絵柄との対応表を出す。装備なしは出さない
    footers = lambda it: {m["embed"].footer.text for m in it.sent + it.edits if m.get("embed")}  # noqa: E731
    assert footers(skinned) == {"絵柄: 💜=1️⃣ ♦️=2️⃣ 🍇=3️⃣ ♥️=4️⃣ 🌹=5️⃣ 💎=6️⃣ 🔮=7️⃣ 🥀=🔥"}
    assert footers(plain) == {None}


def test_pachinko_buttons_again_double_and_extra_sets(bot, monkeypatch):
    monkeypatch.setattr(play_pa, "RNG", random.Random(3))
    monkeypatch.setattr(play_pa, "STEP", 0)
    deps = make_casino_deps(bot)
    bot.repos.wallet.credit(1, 50_000, "テスト")
    it = FakeInteraction()
    run(play_pa.play_pachinko(as_interaction(it), deps, 100, 1))
    view = _last_view(it)
    labels = [c.label for c in view.children]
    assert any("同じ額" in label for label in labels) and any(
        "×5連続（500）" in label for label in labels
    )  # 1セットのときは ×5連続
    extra = next(c for c in view.children if "×5連続" in c.label)
    again = FakeInteraction()
    run(invoke(extra, again))
    assert bot.repos.pachinko.pachinko_stats()["sets"][0] == 1 + 5
    view5 = _last_view(again)
    assert any("×10連続（1,000）" in c.label for c in view5.children)  # 5セットのあとは ×10連続
    same = FakeInteraction()
    run(next(c for c in view5.children if "同じ額" in c.label).callback(same))
    assert bot.repos.pachinko.pachinko_stats()["sets"][0] == 1 + 5 + 5  # 同じ額 = 同じセット数のまま
    big = FakeInteraction()
    run(play_pa.play_pachinko(as_interaction(big), deps, 100, 10))
    assert not any(
        "連続" in c.label for c in _last_view(big).children if c.label
    )  # 10セットなら、これ以上の連続ボタンはない
    assert ledger_matches_balance(bot)


# ------------------------------ 演出スキンが既定の演出に負けない ------------------------------ #
def chinchiro_result(bot, skin_id, dealer_dice, player_dice):
    """スキンを付けた1人用チンチロの結果の本文と、損益。"""
    from domain import skins

    before = bot.repos.wallet.balance(1)
    ctx, view = make_chinchiro_view(bot, 1000, dealer_dice, [player_dice])
    ctx.skin = skins.SKINS.get(skin_id) if skin_id else None
    embed = view.final_embed()
    return must(embed.description), bot.repos.wallet.balance(1) - before


def test_chinchiro_skin_wins_over_the_default_line_when_the_dealer_rolls_hifumi(bot):
    from domain import skins

    kuro = skins.SKINS["skin_kuro"]
    plain, plain_net = chinchiro_result(bot, None, (1, 2, 3), (2, 2, 5))  # 親ヒフミ、子は目で勝ち
    skinned, net = chinchiro_result(bot, "skin_kuro", (1, 2, 3), (2, 2, 5))
    assert "親がヒフミ…！ 倍もらう" in plain
    assert must(kuro.role_win)["hifumi"] in skinned and "親がヒフミ…！ 倍もらう" not in skinned
    assert net == plain_net  # 配当は同じ


def test_chinchiro_does_not_say_the_skin_win_or_lose_line_on_top_of_the_role_line(bot):
    from domain import skins

    gold = skins.SKINS["skin_gold_dice"]
    body, _ = chinchiro_result(bot, "skin_gold_dice", (1, 1, 3), (1, 1, 1))  # 子がピンゾロで勝ち
    assert must(gold.role_win)["pinzoro"] in body and gold.win_line not in body  # 役の文があれば、一言は重ねない
    body, _ = chinchiro_result(bot, "skin_gold_dice", (1, 1, 1), (2, 2, 3))  # 親がピンゾロで負け
    assert must(gold.role_lose)["pinzoro"] in body and gold.lose_line not in body
    body, net = chinchiro_result(bot, "skin_gold_dice", (2, 2, 4), (4, 2, 2))  # 引き分け: これまでどおり、一言なし
    assert net == 0 and gold.win_line not in body and gold.lose_line not in body


def test_chinchiro_falls_back_to_the_win_line_when_the_skin_has_no_line_for_the_role(bot, monkeypatch):
    from dataclasses import replace

    from domain import skins

    monkeypatch.setitem(skins.SKINS, "skin_gold_dice", replace(skins.SKINS["skin_gold_dice"], role_win={}))
    body, _ = chinchiro_result(bot, "skin_gold_dice", (1, 1, 3), (1, 1, 1))
    assert skins.SKINS["skin_gold_dice"].win_line in body  # 役の文がなければ、いつもの文のあとに一言を出す
    assert "ピンゾロ…ッ！ 5倍" in body


def test_pachinko_skin_replaces_the_default_flavor_text_and_keeps_the_frame_count(bot, monkeypatch):
    from dataclasses import replace

    from domain import skins

    vip = skins.SKINS["skin_vip"]
    results = {}
    for equipped in (False, True):
        monkeypatch.setattr(play_pa, "RNG", random.Random(3))
        monkeypatch.setattr(play_pa, "STEP", 0)
        ctx = must(run(common.start_game(as_interaction(FakeInteraction()), make_casino_deps(bot), 100, "パチンコ")))
        ctx.skin = vip if equipped else None
        sets = [play_pa.pachinko.roll_set(random.Random(7))]  # 同じ結果を、スキンあり・なしで見比べる
        rng = random.Random(11)
        frames = play_pa.single_frames(rng, sets[0], ctx.skin)
        net = ctx.settle(0 if not sets[0].mult else 100 * sets[0].mult, keep_session=True, rtp_done=True)
        results[equipped] = (len(frames), play_pa.result_body(ctx, sets, 100 * sets[0].mult, net), sets[0])
        ctx.release()
    assert results[False][0] == results[True][0]  # コマの数は変わらない
    default = play_pa.flavor_text(play_pa.top_round([results[True][2]]))
    assert default in results[False][1] and default not in results[True][1]
    skinned_body = results[True][1]
    assert vip.win_line in skinned_body or vip.lose_line in skinned_body
    # 回転の演出に、変更品の飾りと一言が入る
    hit = play_pa.pachinko.SpinInfo("", "", True, (10,), 0.1)
    miss = play_pa.pachinko.SpinInfo("", "normal", False, (), 0.1)
    plain_hit = play_pa.spin_frames(random.Random(1), hit, "1回転目")
    skin_hit = play_pa.spin_frames(random.Random(1), hit, "1回転目", skin=vip)
    assert len(plain_hit) == len(skin_hit)  # 同じ乱数なら、コマの数も同じ
    assert vip.win_line in skin_hit[-1].text and vip.title_prefix + "1回転目" in skin_hit[-1].text
    assert vip.win_line not in plain_hit[-1].text
    skin_miss = play_pa.spin_frames(random.Random(1), miss, "1回転目", skin=replace(vip))
    assert vip.lose_line in skin_miss[-1].text and "ハズレ" in skin_miss[-1].text


def test_blackjack_skin_shows_start_line_first_and_banner_only_on_a_win(bot):
    from dataclasses import replace

    from domain import skins

    vip = skins.SKINS["skin_vip"]
    ctx, view = make_bj(bot, 1000, ("10", "9"), ("10", "7"))
    ctx.skin = vip
    assert vip.start_line in must(view.embed().description)  # 最初の表示の地の文
    view.game.player.append(("2", "♠"))  # 3枚目以降は、始まりの文を繰り返さない
    assert vip.start_line not in must(view.embed().description)
    view.game.player.pop()
    view.game.stand()
    assert must(view.final_embed().description).startswith(vip.banner)  # 勝ち: 見出し
    ctx2, view2 = make_bj(bot, 1000, ("10", "7"), ("10", "9"))
    ctx2.skin = vip
    view2.game.stand()
    lose = must(view2.final_embed().description)
    assert vip.banner not in lose and vip.lose_line in lose  # 負けには見出しを付けない
    ctx3, view3 = make_bj(bot, 1000, ("10", "9"), ("10", "9"))
    ctx3.skin = replace(vip, banner="")
    view3.game.stand()
    assert "黒薔薇の祝福" not in must(view3.final_embed().description)  # 見出しのない変更品は、いつもどおり


@pytest.mark.parametrize("play", ["slot", "roulette"])
def test_slot_and_roulette_show_the_skin_start_line_first(bot, monkeypatch, play):
    import datetime

    from domain import skins

    skin = skins.Skin(
        "t", (("スロット" if play == "slot" else "ルーレット"),), "🎄 ", "雪の降る盤を見つめる…", "勝", "負"
    )
    far = (datetime.datetime(2000, 1, 1, tzinfo=datetime.UTC), datetime.datetime(2100, 1, 1, tzinfo=datetime.UTC))
    monkeypatch.setattr(skins, "SEASONS", (skins.Season("t", "t", far[0], far[1], (skin,)),))
    it = FakeInteraction()
    if play == "slot":
        run(simple.play_slot(as_interaction(it), make_casino_deps(bot), 100))
    else:
        run(simple.play_roulette(as_interaction(it), make_casino_deps(bot), 100, "red"))
    assert skin.start_line in must(it.sent[0]["embed"].description)
    assert not any(skin.start_line in must(e["embed"].description) for e in it.edits[:-1])  # 最初の表示だけ
    assert_clean(bot)
