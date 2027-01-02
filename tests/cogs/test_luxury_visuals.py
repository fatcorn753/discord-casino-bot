"""帝愛・地下カジノ共通ビジュアル基盤・残高会員証・カジノ全9ゲーム描画のテスト。"""

import asyncio
import io
import random
import threading
from types import SimpleNamespace
from typing import Any, cast

import discord
import pytest
from PIL import Image, ImageStat

from cogs.casino import blackjack, chinchiro, pachinko, poker_engine, poker_ui, simple
from cogs.casino.common import BeginFailure, CasinoDeps, begin_context
from cogs.casino.visuals import (
    render_blackjack_table,
    render_chinchiro_solo,
    render_chinchiro_table,
    render_ecard_table,
    render_kurofuda_board,
    render_kurofuda_hand,
    render_manhunt_board,
    render_pachinko_cabinet,
    render_poker_hand,
    render_poker_table,
    render_roulette_wheel,
    render_slot_machine,
)
from cogs.economy.balance_card import render_balance_card
from cogs.economy.cog import EconomyCog
from cogs.shared import ui
from cogs.shared.visual import sanitize_text
from domain import skins
from domain.games import blackjack as bj_rules
from domain.games import chinchiro as ch
from domain.games import ecard, manhunt, slot
from domain.games import kurofuda as kf
from services.economy import BalanceCard
from tests.fakes import as_interaction, invoke
from tests.support import make_economy_cog, make_test_bot


def _assert_valid_webp(data: bytes, expected_size: tuple[int, int], *, max_bytes: int = 90_000) -> None:
    assert data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    assert len(data) < max_bytes, f"WebP 容量が上限超過しています: {len(data)} bytes"
    img = Image.open(io.BytesIO(data))
    assert img.size == expected_size
    stddev = ImageStat.Stat(img.convert("RGB")).stddev
    assert sum(stddev) > 30.0, f"画像が単色崩壊しています: stddev={stddev}"


def _sample_card(
    status: str,
    *,
    balance: int = 50_000,
    debt: int = 0,
    color_id: str | None = None,
    title: str = "常連",
    frozen: bool = False,
) -> BalanceCard:
    return BalanceCard(
        stats=cast(
            Any,
            {
                "user_id": 42,
                "balance": balance,
                "debt": debt,
                "games_played": 20,
                "biggest_win": 12_000,
                "daily_streak": 5,
            },
        ),
        rank=(1, balance, 10),
        groups={
            "liquid": balance,
            "fixed": 10_000,
            "gross": balance + 10_000,
            "liabilities": debt,
            "net": balance + 10_000 - debt,
        },
        display_status=status,
        profile=cast(Any, {"card_color": color_id, "card_icon": None, "title_name": title, "frozen": frozen}),
        has_frozen_equipment=frozen,
        inventory={"col_gold_watch": 1} if balance > 1000 else {},
        crypto_held=0,
        bonds_held=0,
        play=cast(Any, {"plays": 20, "wins": 12, "net_total": 8_000, "best_streak": 4}),
    )


def _tiny_avatar_png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (32, 32), (180, 120, 40, 255)).save(buf, format="PNG")
    return buf.getvalue()


def test_sanitize_text_strips_emojis_and_keeps_japanese_and_greek() -> None:
    assert sanitize_text("🎰 カイジ α→β 🔥 2026") == "カイジ α→β 2026"
    assert sanitize_text("🛡️ 破産太郎️") == "破産太郎"


@pytest.mark.parametrize(
    ("status", "color_id", "debt", "frozen", "name"),
    [
        ("wealthy", None, 0, False, "帝愛王"),
        ("katagi", "cardcolor_red", 0, False, "長いユーザー名テスト🎰✨1234567890"),
        ("underground", None, 30_000, False, "地下の男"),
        ("bankrupt", None, 90_000, True, "破産太郎"),
    ],
)
def test_render_balance_card_all_statuses(
    status: str, color_id: str | None, debt: int, frozen: bool, name: str
) -> None:
    card = _sample_card(status, debt=debt, color_id=color_id, frozen=frozen)
    _assert_valid_webp(render_balance_card(card, name), (800, 467))
    _assert_valid_webp(
        render_balance_card(card, name, avatar_bytes=_tiny_avatar_png(), trust_exit_fee=5_000), (800, 467)
    )


def test_balance_command_attaches_card_image(tmp_path) -> None:
    bot = make_test_bot(db_path=str(tmp_path / "t.db"))
    bot.repos.wallet.credit(1, 5_000, "テスト")
    cog = make_economy_cog(bot)
    sent: list[dict[str, Any]] = []

    async def _send(*args: Any, **kw: Any) -> None:
        sent.append(kw)

    async def _noop(**kw: Any) -> None:
        return None

    it = SimpleNamespace(
        user=SimpleNamespace(id=1, display_name="テスト", display_avatar=SimpleNamespace(url="https://x/y.png")),
        guild_id=10,
        response=SimpleNamespace(send_message=_send, defer=_noop),
        followup=SimpleNamespace(send=_send),
        edit_original_response=_noop,
    )
    asyncio.run(invoke(EconomyCog.balance, cog, as_interaction(it)))
    assert sent[0]["embed"].image.url == "attachment://balance_card.webp"
    assert isinstance(sent[0]["file"], discord.File)
    assert sent[0]["file"].filename == "balance_card.webp"


def test_ui_attach_embed_image_and_safe_edit_attachments() -> None:
    emb = ui.embed("test")
    assert ui.attach_embed_image(emb, None, "x.png") is None
    f = ui.attach_embed_image(emb, _tiny_avatar_png(), "x.png")
    assert f is not None and f.filename == "x.png"
    assert emb.image.url == "attachment://x.png"

    calls: list[dict[str, Any]] = []

    async def _edit_message(**kw: Any) -> None:
        calls.append(kw)

    it = SimpleNamespace(
        response=SimpleNamespace(is_done=lambda: False, edit_message=_edit_message),
        message=None,
    )
    asyncio.run(ui.safe_edit_message(as_interaction(it), embed=emb, attachments=[f]))
    assert calls[0]["attachments"] == [f]


def test_all_casino_visual_renderers() -> None:
    _assert_valid_webp(
        render_blackjack_table([("A", "♠"), ("9", "♥")], [("10", "♦"), ("8", "♣")], 1_000, reveal_dealer=False),
        (800, 450),
    )
    _assert_valid_webp(
        render_blackjack_table(
            [("K", "♣"), ("8", "♦")],
            [("A", "♠"), ("Q", "♥")],
            2_000,
            reveal_dealer=True,
            doubled=True,
            outcome="blackjack",
            net=3_000,
        ),
        (800, 450),
    )

    seats_poker = [
        {"uid": 1, "name": "A", "stack": 1000, "total_bet": 200, "folded": False, "all_in": False, "active": True},
        {
            "uid": 2,
            "name": "B",
            "stack": 800,
            "total_bet": 200,
            "folded": False,
            "all_in": True,
            "active": False,
            "hole": [(14, 0), (14, 1)],
            "hand_label": "ワンペア",
        },
    ]
    _assert_valid_webp(
        render_poker_table([(14, 2), (10, 0), (2, 1)], 400, "フロップ", seats_poker, showdown=True, winners=[2]),
        (800, 467),
    )
    _assert_valid_webp(
        render_poker_hand(
            [(14, 0), (13, 0)],
            [(12, 0), (11, 0), (10, 0)],
            stack=1000,
            total_bet=200,
            hand_name="ロイヤル",
            hint="最強",
            best_five=[(14, 0), (13, 0), (12, 0), (11, 0), (10, 0)],
        ),
        (760, 300),
    )

    names = {1: "アリス", 2: "ボブ", 3: "キャロル"}
    kgame = kf.KurofudaGame([1, 2, 3], names=names, rng=random.Random(1))
    _assert_valid_webp(render_kurofuda_board(kgame, names, 500), (800, 467))
    _assert_valid_webp(render_kurofuda_hand(kgame, names, 1, 500), (800, 409))

    _assert_valid_webp(
        render_ecard_table(
            header="利根川AI戦",
            turn=1,
            emperor_name="利根川",
            slave_name="カイジ",
            emp_has_trump=True,
            emp_citizens=4,
            slv_has_trump=True,
            slv_citizens=4,
            emp_status="伏せ済み",
            slv_status="選択待ち",
            history=[],
            emp_locked=True,
            show_watch=True,
            watch_used=False,
        ),
        (800, 450),
    )
    _assert_valid_webp(
        render_ecard_table(
            header="対人戦",
            turn=2,
            emperor_name="A",
            slave_name="B",
            emp_has_trump=False,
            emp_citizens=3,
            slv_has_trump=False,
            slv_citizens=3,
            emp_status="公開",
            slv_status="公開",
            history=[(1, ecard.CITIZEN, ecard.CITIZEN, "draw"), (2, ecard.EMPEROR, ecard.SLAVE, ecard.SIDE_SLAVE)],
            emp_card=ecard.EMPEROR,
            slv_card=ecard.SLAVE,
            banner="下剋上",
        ),
        (800, 450),
    )

    for skin_id in (None, "skin_gold_dice", "skin_glass_dice", "skin_kuro"):
        sk = skins.SKINS[skin_id] if skin_id else None
        _assert_valid_webp(
            render_chinchiro_solo(
                [((2, 2, 5), ch.classify((2, 2, 5)))],
                [((1, 1, 1), ch.classify((1, 1, 1)))],
                500,
                outcome="win",
                net=2500,
                skin=sk,
            ),
            (800, 433),
        )
    _assert_valid_webp(
        render_chinchiro_table(
            1000,
            [{"name": "A", "dice": (4, 5, 6), "hand_name": "シゴロ", "best": True, "net": 980}],
            last_dice=(4, 5, 6),
            jackpot_line="JACKPOT!",
        ),
        (800, 467),
    )

    grid = ("7️⃣", "7️⃣", "7️⃣", "🍒", "🍋", "🍇", "🔔", "💎", "🍒")
    _assert_valid_webp(render_slot_machine(grid, stopped_cols=1, bet=100), (800, 450))
    _assert_valid_webp(
        render_slot_machine(
            grid,
            stopped_cols=3,
            skin=skins.SKINS["skin_gaishutsu"],
            bet=100,
            net=10000,
            winning_lines=[slot.LINES[0][1]],
            jackpot=True,
        ),
        (800, 450),
    )
    _assert_valid_webp(render_roulette_wheel("赤", 100), (800, 450))
    _assert_valid_webp(render_roulette_wheel("赤", 100, result=1, won=True, net=100), (800, 450))

    for sk_id in (None, "skin_vip", "skin_numa", "skin_dopagaki", "skin_gaishutsu_pachinko"):
        sk = skins.SKINS[sk_id] if sk_id else None
        for stage in ("launch", "push", "result"):
            _assert_valid_webp(
                render_pachinko_cabinet(stage=stage, bet=500, top_mult=30, chains=3, net=15000, skin=sk),
                (800, 450),
            )

    mgame = manhunt.ManhuntGame(random.Random(3))
    mgame.resolve_moves(manhunt.MOVE_STAY, random.Random(4))
    _assert_valid_webp(render_manhunt_board(mgame, bet=1000, hider_unit=None), (800, 450))
    _assert_valid_webp(render_manhunt_board(mgame, bet=1000, hider_unit=mgame.hider_unit), (800, 450))


def test_kurofuda_public_board_does_not_leak_private_hands() -> None:
    """公開盤面（viewer_uid=None, god_view=False）は生存者の手札と未使用再起札の内容を漏らさない。"""
    names = {1: "アリス", 2: "ボブ"}
    g1 = kf.KurofudaGame([1, 2], names=names, rng=random.Random(7))
    g2 = kf.KurofudaGame([1, 2], names=names, rng=random.Random(7))
    g1.hands[1] = [1]
    g2.hands[1] = [10]
    g1.hands[2] = [2]
    g2.hands[2] = [9]
    g1.comeback = 3
    g2.comeback = 8
    assert render_kurofuda_board(g1, names, 500) == render_kurofuda_board(g2, names, 500)
    assert render_kurofuda_board(g1, names, 500, god_view=True) != render_kurofuda_board(g2, names, 500, god_view=True)


def test_kurofuda_awakened_debtor_hand_differs() -> None:
    """債務者1枚目が出された後は2枚目の手札が下剋上覚醒デザインへ切り替わる。"""
    names = {1: "カイジ", 2: "利根川"}
    g_idle = kf.KurofudaGame([1, 2], names=names, rng=random.Random(11))
    g_awake = kf.KurofudaGame([1, 2], names=names, rng=random.Random(11))
    g_idle.hands[1] = [1, 7]
    g_awake.hands[1] = [1, 7]
    g_idle.discards[2] = []
    g_awake.discards[2] = [1]
    img_idle = render_kurofuda_hand(g_idle, names, 1, 500)
    img_awake = render_kurofuda_hand(g_awake, names, 1, 500)
    _assert_valid_webp(img_idle, (800, 409))
    _assert_valid_webp(img_awake, (800, 409))
    assert img_idle != img_awake


def test_manhunt_public_board_hides_hider_identity() -> None:
    """黒服狙撃の公開盤面は潜伏者ユニットが変わっても同一の見た目になり、潜伏者専用盤面とのみ差が出る。"""
    g1 = manhunt.ManhuntGame(random.Random(5))
    g2 = manhunt.ManhuntGame(random.Random(5))
    other = next(u for u in manhunt.UNIT_IDS if u != g1.hider_unit)
    g2.hider_unit = other
    assert render_manhunt_board(g1, bet=1000, hider_unit=None) == render_manhunt_board(g2, bet=1000, hider_unit=None)
    assert render_manhunt_board(g1, bet=1000, hider_unit=None) != render_manhunt_board(
        g1, bet=1000, hider_unit=g1.hider_unit
    )


def _file_bytes(file: discord.File | None) -> bytes:
    assert isinstance(file, discord.File)
    return cast(io.BytesIO, file.fp).getvalue()


def test_blackjack_dealer_frame_payloads_do_not_leak_result() -> None:
    """BJ のディーラー進行コマ画像は各段で異なり、決着バナーや損益を先に漏らさない。"""
    bot = make_test_bot()
    deps = CasinoDeps(bot.services.casino, bot.services.teiai, bot.repos.guild, bot.config)
    bot.repos.for_guild(10).wallet.credit(1, 5_000, "テスト")
    ctx = begin_context(deps, 10, 1, "P1", 1_000, "ブラックジャック")
    assert not isinstance(ctx, BeginFailure)
    game = bj_rules.Game(random.Random(1))
    game.player = [("10", "♠"), ("9", "♠")]
    game.dealer = [("2", "♥"), ("3", "♥"), ("10", "♦"), ("4", "♣")]
    view = blackjack.BlackjackView(ctx, as_interaction(SimpleNamespace()), game)

    payloads = view.dealer_frame_payloads()
    assert len(payloads) == 3
    frame_bytes: list[bytes] = []
    for emb, file in payloads:
        desc = emb.description or ""
        assert all(word not in desc for word in ("損益", "勝ち", "負け"))
        raw = _file_bytes(file)
        _assert_valid_webp(raw, (800, 450))
        frame_bytes.append(raw)

    _, final_file = view.final_payload()
    final_bytes = _file_bytes(final_file)
    _assert_valid_webp(final_bytes, (800, 450))
    assert len({*frame_bytes, final_bytes}) == 4


def test_poker_runout_payloads_do_not_leak_river_or_winner() -> None:
    """ポーカーのオールイン進行画像は5枚目の場札が変わっても同一で、勝者情報を先に漏らさない。"""

    async def _run() -> None:
        bot = make_test_bot()
        deps = CasinoDeps(bot.services.casino, bot.services.teiai, bot.repos.guild, bot.config)
        table = poker_engine.PokerTable(deps, host_id=1, buyin=1_000, total_hands=1, rng=random.Random(5))
        for uid in (1, 2):
            bot.repos.for_guild(10).wallet.credit(uid, 5_000, "テスト")
            ctx = begin_context(deps, 10, uid, f"P{uid}", 1_000, "ポーカー")
            assert not isinstance(ctx, BeginFailure)
            table.seats[uid], table.names[uid] = ctx, f"P{uid}"
        await table.start()
        assert table.hand is not None
        for _ in range(2):
            uid = table.hand.current_uid
            assert uid is not None
            assert await table.act(uid, "all_in" if table.hand.current_bet <= 100 else "check_call") is None
        assert table.phase == poker_engine.FINISHED and table.hand.runout_from == 0

        first_payloads = poker_ui.runout_payloads(table)
        assert len(first_payloads) == 3
        first_bytes = [_file_bytes(f) for _, f in first_payloads]
        for raw in first_bytes:
            _assert_valid_webp(raw, (800, 467))

        orig = table.hand.board[4]
        table.hand.board[4] = (2, 3) if orig != (2, 3) else (14, 0)
        second_bytes = [_file_bytes(f) for _, f in poker_ui.runout_payloads(table)]
        assert first_bytes == second_bytes

    asyncio.run(_run())


def _recording_interaction(log: list[tuple[discord.Embed, bool]]) -> Any:
    """埋め込みと、「添付を指定したか」を順に記録する偽の interaction。"""

    async def _record(**kw: Any) -> None:
        if kw.get("embed") is not None:
            log.append((kw["embed"], "file" in kw or "attachments" in kw))

    return as_interaction(
        SimpleNamespace(
            user=SimpleNamespace(id=1, display_name="A", mention="<@1>"),
            guild_id=10,
            response=SimpleNamespace(send_message=_record, edit_message=_record, is_done=lambda: False),
            edit_original_response=_record,
            message=None,
        )
    )


def test_edits_without_image_clear_the_previous_attachment() -> None:
    """画像なしの表示へ書き換えるときは、前の画像を消す（残すと埋め込みの外に古い画像が出る）。"""
    calls: list[dict[str, Any]] = []

    async def _edit(**kw: Any) -> None:
        calls.append(kw)

    target = SimpleNamespace(edit=_edit, edit_original_response=_edit)
    asyncio.run(ui.edit_message_with_file(target, embed=ui.embed("x")))
    asyncio.run(ui.edit_original_with_file(as_interaction(target), embed=ui.embed("x")))
    assert [c["attachments"] for c in calls] == [[], []]


def test_game_frames_never_leave_a_stale_image(monkeypatch) -> None:
    """ルーレットは全コマで画像を維持しつつ途中再送をせず、パチンコも全コマで筐体画像を維持する。"""
    monkeypatch.setattr(simple, "STEP", 0)
    monkeypatch.setattr(pachinko, "STEP", 0)
    monkeypatch.setattr(pachinko, "PUSH_SECONDS", 0)
    bot = make_test_bot()
    bot.repos.for_guild(10).wallet.credit(1, 50_000, "テスト")
    deps = CasinoDeps(bot.services.casino, bot.services.teiai, bot.repos.guild, bot.config)

    wheel: list[tuple[discord.Embed, bool]] = []
    asyncio.run(simple.play_roulette(_recording_interaction(wheel), deps, 100, "red"))
    assert len(wheel) == 4
    assert all(emb.image.url == "attachment://roulette.webp" for emb, _ in wheel)
    assert [touched for _, touched in wheel] == [True, False, False, True]

    for _ in range(5):
        shots: list[tuple[discord.Embed, bool]] = []
        asyncio.run(pachinko.play_pachinko(_recording_interaction(shots), deps, 100))
        assert len(shots) >= 2
        assert all(emb.image.url == "attachment://pachinko.webp" for emb, _ in shots)
        assert shots[0][1] and shots[-1][1]


def test_chinchiro_keeps_the_board_image_while_rolling(monkeypatch) -> None:
    """チンチロは、振っている間は再送せず盤面画像を維持し、確定時だけ画像を差し替える。"""
    monkeypatch.setattr(chinchiro, "STEP", 0)
    bot = make_test_bot()
    bot.repos.for_guild(10).wallet.credit(1, 5_000, "テスト")
    deps = CasinoDeps(bot.services.casino, bot.services.teiai, bot.repos.guild, bot.config)
    ctx = begin_context(deps, 10, 1, "A", 100, "チンチロ")
    assert not isinstance(ctx, BeginFailure)
    shots: list[tuple[discord.Embed, bool]] = []

    async def _run() -> None:
        it = _recording_interaction(shots)
        view = chinchiro.ChinchiroView(ctx, it, [((2, 2, 5), ch.classify((2, 2, 5)))])
        await invoke(view.roll, it)

    asyncio.run(_run())
    assert len(shots) == 2
    assert all(emb.image.url == "attachment://chinchiro.webp" for emb, _ in shots)
    assert [touched for _, touched in shots] == [False, True]


def test_blackjack_stand_frame0_reuses_existing_image() -> None:
    """BJ スタンド直後の 1 コマ目は既存盤面画像を再アップロードせず維持する。"""
    bot = make_test_bot()
    deps = CasinoDeps(bot.services.casino, bot.services.teiai, bot.repos.guild, bot.config)
    bot.repos.for_guild(10).wallet.credit(1, 5_000, "テスト")
    ctx = begin_context(deps, 10, 1, "P1", 1_000, "ブラックジャック")
    assert not isinstance(ctx, BeginFailure)
    game = bj_rules.Game(random.Random(1))
    game.player = [("10", "♠"), ("9", "♠")]
    game.dealer = [("2", "♥"), ("3", "♥"), ("10", "♦"), ("4", "♣")]
    view = blackjack.BlackjackView(ctx, as_interaction(SimpleNamespace()), game)

    payloads = view.dealer_frame_payloads(keep_first=True)
    assert len(payloads) == 3
    assert payloads[0][0].image.url == "attachment://blackjack_table.webp"
    assert payloads[0][1] is None
    for _, file in payloads[1:]:
        _assert_valid_webp(_file_bytes(file), (800, 450))


def test_roulette_animated_spin_returns_multi_frame_webp() -> None:
    """ルーレット回転時は 12 コマの軽量 Animated WebP を返す。"""
    data = render_roulette_wheel("赤", 1_000, animated=True)
    _assert_valid_webp(data, (800, 450), max_bytes=160_000)
    img = Image.open(io.BytesIO(data))
    assert getattr(img, "n_frames", 1) == 12


def test_ui_keep_embed_image_sets_attachment_url() -> None:
    emb = ui.embed("x")
    out = ui.keep_embed_image(emb, "sample.webp")
    assert out is emb
    assert emb.image.url == "attachment://sample.webp"


def test_slot_animated_spin_and_no_mid_reupload(monkeypatch) -> None:
    """スロット回転時は 12 コマの Animated WebP を返し、play_slot 途中コマは再送しない。"""
    grid = ("7️⃣", "7️⃣", "7️⃣", "🍒", "🍋", "🍇", "🔔", "💎", "🍒")
    data = render_slot_machine(grid, stopped_cols=0, bet=1_000, animated=True)
    _assert_valid_webp(data, (800, 450), max_bytes=180_000)
    assert getattr(Image.open(io.BytesIO(data)), "n_frames", 1) == 12

    monkeypatch.setattr(simple, "STEP", 0)
    bot = make_test_bot()
    bot.repos.for_guild(10).wallet.credit(1, 50_000, "テスト")
    deps = CasinoDeps(bot.services.casino, bot.services.teiai, bot.repos.guild, bot.config)
    shots: list[tuple[discord.Embed, bool]] = []
    asyncio.run(simple.play_slot(_recording_interaction(shots), deps, 100))
    assert len(shots) == 4
    assert all(emb.image.url == "attachment://slot.webp" for emb, _ in shots)
    assert [touched for _, touched in shots] == [True, False, False, True]


def test_pachinko_animated_launch_and_push() -> None:
    """沼パチンコは launch (12 コマ) と push (10 コマ) で軽量 Animated WebP を返す。"""
    launch = render_pachinko_cabinet(stage="launch", bet=500, sets=1, animated=True)
    _assert_valid_webp(launch, (800, 450), max_bytes=180_000)
    assert getattr(Image.open(io.BytesIO(launch)), "n_frames", 1) == 12

    push = render_pachinko_cabinet(stage="push", bet=500, sets=1, animated=True)
    _assert_valid_webp(push, (800, 450), max_bytes=160_000)
    assert getattr(Image.open(io.BytesIO(push)), "n_frames", 1) == 10


def test_chinchiro_animated_roll_and_dealer_no_mid_reupload(monkeypatch) -> None:
    """チンチロのソロは rolling+animated で 12 コマ WebP を返し（毎手番送り直す卓は静止画）、親の中間振り直しは再送しない。"""
    solo = render_chinchiro_solo([], [], 500, rolling=True, animated=True)
    _assert_valid_webp(solo, (800, 433), max_bytes=180_000)
    assert getattr(Image.open(io.BytesIO(solo)), "n_frames", 1) == 12

    table = render_chinchiro_table(
        1_000,
        [{"name": "A", "dice": None, "hand_name": "順番待ち", "best": False, "net": None}],
        last_dice=None,
    )
    _assert_valid_webp(table, (800, 467), max_bytes=180_000)
    assert getattr(Image.open(io.BytesIO(table)), "n_frames", 1) == 1

    monkeypatch.setattr(chinchiro, "STEP", 0)
    monkeypatch.setattr(
        ch,
        "play_hand",
        lambda _rng: [((1, 2, 4), ch.classify((1, 2, 4))), ((4, 5, 6), ch.classify((4, 5, 6)))],
    )
    bot = make_test_bot()
    bot.repos.for_guild(10).wallet.credit(1, 5_000, "テスト")
    deps = CasinoDeps(bot.services.casino, bot.services.teiai, bot.repos.guild, bot.config)
    shots: list[tuple[discord.Embed, bool]] = []
    asyncio.run(chinchiro.play_chinchiro(_recording_interaction(shots), deps, 100))
    # start(True) -> roll1(False) -> land1中間(False) -> roll2(False) -> land2確定(True) -> turn(False)
    assert [touched for _, touched in shots] == [True, False, False, False, True, False]
    assert all(emb.image.url == "attachment://chinchiro.webp" for emb, _ in shots)


@pytest.mark.parametrize(
    ("module", "render", "play"),
    [
        (simple, "render_slot_machine", lambda it, deps: simple.play_slot(it, deps, 100)),
        (simple, "render_roulette_wheel", lambda it, deps: simple.play_roulette(it, deps, 100, "red")),
        (pachinko, "render_pachinko_cabinet", lambda it, deps: pachinko.play_pachinko(it, deps, 100)),
        (chinchiro, "render_chinchiro_solo", lambda it, deps: chinchiro.play_chinchiro(it, deps, 100)),
    ],
)
def test_multi_frame_render_does_not_block_event_loop(monkeypatch, module, render, play) -> None:
    """複数コマの描画は別スレッドで行う（数百 ms かかり、そのまま呼ぶと全員の操作が止まる）。"""
    on_main: list[bool] = []
    original = getattr(module, render)

    def spy(*args, **kw):
        if kw.get("animated"):
            on_main.append(threading.current_thread() is threading.main_thread())
        return original(*args, **kw)

    monkeypatch.setattr(module, render, spy)
    monkeypatch.setattr(module, "STEP", 0)
    monkeypatch.setattr(pachinko, "PUSH_SECONDS", 0)
    bot = make_test_bot()
    bot.repos.for_guild(10).wallet.credit(1, 50_000, "テスト")
    deps = CasinoDeps(bot.services.casino, bot.services.teiai, bot.repos.guild, bot.config)
    asyncio.run(play(_recording_interaction([]), deps))
    assert on_main and not any(on_main)


def test_ecard_animated_tense_and_upset_render() -> None:
    """Eカードは未公開緊張状態で 10 コマ脈動 WebP を返し、下剋上公開時も正常描画される。"""
    tense = render_ecard_table(
        header="利根川AI戦",
        turn=1,
        emperor_name="利根川",
        slave_name="カイジ",
        emp_has_trump=True,
        emp_citizens=4,
        slv_has_trump=True,
        slv_citizens=4,
        emp_status="伏せ済み",
        slv_status="伏せ済み",
        history=[],
        emp_locked=True,
        slv_locked=True,
        banner="ざわ…ざわ…",
        animated=True,
    )
    _assert_valid_webp(tense, (800, 450), max_bytes=160_000)
    assert getattr(Image.open(io.BytesIO(tense)), "n_frames", 1) == 10

    upset = render_ecard_table(
        header="対人戦",
        turn=2,
        emperor_name="A",
        slave_name="B",
        emp_has_trump=False,
        emp_citizens=3,
        slv_has_trump=False,
        slv_citizens=3,
        emp_status="公開",
        slv_status="公開",
        history=[(2, ecard.EMPEROR, ecard.SLAVE, ecard.SIDE_SLAVE)],
        emp_card=ecard.EMPEROR,
        slv_card=ecard.SLAVE,
        banner="奴隷・下剋上！",
    )
    _assert_valid_webp(upset, (800, 450))


def test_blackjack_win_is_still_and_hidden_dealer_value() -> None:
    """BJ の結果は止まった 1 枚で、伏せ札時は 1 枚目のみ基準の非漏洩表示になる。"""
    win = render_blackjack_table(
        [("K", "♣"), ("8", "♦")],
        [("A", "♠"), ("Q", "♥")],
        2_000,
        reveal_dealer=True,
        doubled=True,
        outcome="blackjack",
        net=3_000,
    )
    _assert_valid_webp(win, (800, 450), max_bytes=120_000)
    assert getattr(Image.open(io.BytesIO(win)), "n_frames", 1) == 1

    # 伏せ札（2 枚目）が変わっても画像は同一（結果非漏洩）
    h1 = render_blackjack_table([("A", "♠"), ("9", "♥")], [("10", "♦"), ("8", "♣")], 1_000, reveal_dealer=False)
    h2 = render_blackjack_table([("A", "♠"), ("2", "♣")], [("10", "♦"), ("8", "♣")], 1_000, reveal_dealer=False)
    assert h1 == h2


def test_kurofuda_gekokujo_is_still_and_no_leak() -> None:
    """黒札は債務者 1 枚以上でも毎手番送り直すので静止画で、非公開手札・再起札を漏らさない。"""
    names = {1: "アリス", 2: "ボブ"}
    g1 = kf.KurofudaGame([1, 2], names=names, rng=random.Random(7))
    g2 = kf.KurofudaGame([1, 2], names=names, rng=random.Random(7))
    g1.discards[1] = [1]
    g2.discards[1] = [1]
    g1.hands[1], g2.hands[1] = [2], [10]
    g1.hands[2], g2.hands[2] = [3], [9]
    g1.comeback, g2.comeback = 4, 8
    b1 = render_kurofuda_board(g1, names, 500)
    b2 = render_kurofuda_board(g2, names, 500)
    _assert_valid_webp(b1, (800, 467), max_bytes=160_000)
    assert getattr(Image.open(io.BytesIO(b1)), "n_frames", 1) == 1
    assert b1 == b2

    hand = render_kurofuda_hand(g1, names, 1, 500)
    _assert_valid_webp(hand, (800, 409), max_bytes=160_000)
    assert getattr(Image.open(io.BytesIO(hand)), "n_frames", 1) == 1


def test_manhunt_is_still_and_no_leak() -> None:
    """黒服狙撃は毎ターン送り直すので静止画で、公開盤面は潜伏者を漏らさない。"""
    g1 = manhunt.ManhuntGame(random.Random(5))
    g2 = manhunt.ManhuntGame(random.Random(5))
    g2.hider_unit = next(u for u in manhunt.UNIT_IDS if u != g1.hider_unit)
    g2.hider_bursts = 1  # 未達成のうちは、裏ノルマの回数も公開の盤面に出さない
    p1 = render_manhunt_board(g1, bet=1_000, hider_unit=None)
    p2 = render_manhunt_board(g2, bet=1_000, hider_unit=None)
    _assert_valid_webp(p1, (800, 450), max_bytes=120_000)
    assert getattr(Image.open(io.BytesIO(p1)), "n_frames", 1) == 1
    assert p1 == p2


def test_activity_and_attachment_theme_and_dice_consistency() -> None:
    """Activity の config.json / tokens.css と Python ビジュアル側のスキン・サイコロ素材定義が完全一致する。"""
    import json
    from pathlib import Path

    from cogs.shared.visual.dice import dice_material_for_skin
    from cogs.shared.visual.theme import _SKIN_PALETTES

    root = Path(__file__).resolve().parents[2]
    cfg = json.loads((root / "assets" / "activity" / "config.json").read_text(encoding="utf-8"))
    for skin_id, expected_mat in cfg["diceAssets"]["skinMap"].items():
        assert dice_material_for_skin(skin_id) == expected_mat, f"{skin_id} のサイコロ素材が不一致"

    tokens_css = (root / "assets" / "activity" / "styles" / "tokens.css").read_text(encoding="utf-8")
    missing = [sid for sid in _SKIN_PALETTES if f'[data-skin="{sid}"]' not in tokens_css]
    assert not missing, f"tokens.css に未定義のスキンパレットがあります: {missing}"
