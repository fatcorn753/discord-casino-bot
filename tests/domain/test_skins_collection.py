"""ショップの拡充: 高額称号・演出の変更品・コレクション。見た目だけが変わり、勝率と配当は変わらない。"""

import asyncio
from types import SimpleNamespace

import pytest

from cogs.casino import common
from cogs.economy.cog import EconomyCog
from cogs.shop import actions as shop_actions
from cogs.shop.cog import SLOT_OF_KIND, UNEQUIP_NAMES, shop_slots
from domain import shop, skins
from infra.db.repositories import open_repositories
from tests.fakes import as_interaction, invoke, must
from tests.support import make_casino_deps, make_economy_cog, make_shop_cog, make_test_bot

U, G = 7, 10

PACHINKO_TEXT_SKINS = (
    "skin_vip",
    "skin_meme",
    "skin_numa",
    "skin_gaishutsu_pachinko",
    "skin_dopagaki",
    "skin_ikiri",
)  # パチンコの演出の文言まで変わるもの

pytestmark = pytest.mark.real_scope  # サーバーごとの記録を、本物の for_guild で扱う


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def eco(tmp_path):
    return open_repositories(str(tmp_path / "t.db"), strict=True).for_guild(G)


def own(eco, *item_ids, money=20_000_000):
    eco.wallet.credit(U, money, "テスト")
    for item_id in item_ids:
        item = shop.BY_ID[item_id]
        assert eco.shop.purchase(U, item.id, shop.label(item), item.price, item.unique).ok


# ----------------------------- カタログ ----------------------------- #
def test_catalog_has_the_new_titles_collection_and_skins_with_the_agreed_prices():
    assert [shop.BY_ID[i].price for i in ("title_creditor", "title_fixer", "title_100oku")] == [
        500_000,
        2_000_000,
        10_000_000,
    ]
    assert [i.price for i in shop.of_kind(shop.COLLECTION)] == [
        13_500,
        25_000,
        50_000,
        100_000,
        250_000,
        500_000,
        1_000_000,
        3_000_000,
        10_000_000,
    ]
    assert {i.id: i.price for i in shop.of_kind(shop.SKIN_DICE)} == {
        "skin_kuro": 5_000,
        "skin_gold_dice": 10_000,
        "skin_glass_dice": 20_000,
    }
    assert {i.id: i.price for i in shop.of_kind(shop.SKIN_PACHINKO)} == {
        "skin_vip": 15_000,
        "skin_meme": 11_451,
        "skin_numa": 30_000,
        "skin_gaishutsu_pachinko": 500_000,
        "skin_dopagaki": 77_777,
        "skin_ikiri": 15_000,
    }
    assert {i.id: i.price for i in shop.of_kind(shop.SKIN_SLOT)} == {"skin_gaishutsu": 500_000}  # 原作の外出券の値段
    assert len({i.id for i in shop.CATALOG}) == len(shop.CATALOG)  # 商品の番号は重ならない
    assert all(len(shop.of_kind(k)) <= 25 for k in shop.KIND_LABEL)  # 選択メニューは25個まで
    assert all(i.value for i in shop.of_kind(shop.COLLECTION))  # コレクションは絵文字を持つ


def test_every_skin_item_has_a_look_and_every_look_has_an_item():
    assert skins.check_catalog() == []
    assert all(skin.games and skin.title_prefix and skin.win_line and skin.lose_line for skin in skins.SKINS.values())


def test_collection_value_is_the_sum_of_what_is_owned():
    owned, total = shop.collection_value({"col_beer": 1, "col_throne": 1, "title_rookie": 1, "col_gold_bar": 0})
    assert [i.id for i in owned] == ["col_beer", "col_throne"] and total == 13_500 + 10_000_000
    assert shop.collection_value({}) == ([], 0)


# ----------------------------- 装備 ----------------------------- #
def test_skins_are_equipped_one_slot_per_game_and_collection_is_not_equipped(eco):
    own(eco, "skin_kuro", "skin_vip", "col_beer")
    assert eco.shop.equip(U, "skin_dice", "skin_kuro") and eco.shop.equip(U, "skin_pachinko", "skin_vip")
    prof = eco.shop.get_profile(U)
    assert prof["skin_dice"] == "skin_kuro" and prof["skin_pachinko"] == "skin_vip"
    assert prof["skin_blackjack"] is None and prof["skin_slot"] is None
    assert not eco.shop.equip(U, "skin_dice", "skin_gold_dice")  # 持っていないものは装備できない
    assert eco.shop.equip(U, "skin_dice", None) and eco.shop.get_profile(U)["skin_dice"] is None
    assert shop.COLLECTION not in SLOT_OF_KIND  # コレクションに、装備の枠はない
    assert set(shop_slots()) == {"title", "card_color", "card_icon", "skin_dice", "skin_pachinko", "skin_slot"}
    assert set(UNEQUIP_NAMES) >= {"skin_dice", "skin_pachinko", "skin_slot"}
    # 演出の枠はゲームごと。商品の種類の名前が、そのまま枠の名前
    assert set(skins.SLOT_OF_GAME.values()) <= set(shop.EQUIP_SLOTS)
    assert all(SLOT_OF_KIND[k] == k for k in shop.SKIN_KINDS)


def test_using_a_collection_item_only_explains_and_a_skin_equips(eco):
    own(eco, "skin_gold_dice", "col_beer")
    sent = []

    class It:
        user = SimpleNamespace(id=U)
        guild = SimpleNamespace(id=G)
        guild_id = G
        response = SimpleNamespace(send_message=None)
        followup = SimpleNamespace(send=None)

    async def send(**kw):
        sent.append(kw["embed"].title + "|" + (kw["embed"].description or ""))

    it = It()
    it.response = SimpleNamespace(send_message=send, defer=send)
    cog = make_shop_cog(make_test_bot(repos=eco))
    run(shop_actions.use_item(cog, as_interaction(it), "col_beer"))
    run(shop_actions.use_item(cog, as_interaction(it), "skin_gold_dice"))
    assert (
        "コレクション" in sent[0]
        and eco.shop.get_profile(U)["skin_dice"] == "skin_gold_dice"
        and "装備しました" in sent[1]
    )


# ----------------------------- ゲームの見た目 ----------------------------- #
def active(eco, game, **equipped):
    prof = {"skin_dice": None, "skin_pachinko": None, **equipped}
    return skins.active_skin(prof, game)


def test_a_skin_only_works_in_the_games_it_is_for(eco):
    assert must(active(eco, skins.CHINCHIRO, skin_dice="skin_gold_dice")).item_id == "skin_gold_dice"
    for item in (
        "skin_vip",
        "skin_meme",
        "skin_numa",
        "skin_gaishutsu_pachinko",
        "skin_dopagaki",
        "skin_ikiri",
    ):  # どれもパチンコ専用。ブラックジャックには効かない
        assert active(eco, skins.PACHINKO, skin_pachinko=item)
        assert active(eco, skins.BLACKJACK, skin_pachinko=item) is None
        assert active(eco, skins.BLACKJACK, skin_blackjack=item) is None  # 枠に紛れ込んでいても効かない
    assert active(eco, skins.CHINCHIRO, skin_pachinko="skin_vip") is None  # 別の枠のものは、チンチロには効かない
    assert active(eco, "スロット", skin_dice="skin_kuro", skin_pachinko="skin_vip") is None
    assert all(len(s.games) == 1 for s in skins.SKINS.values())  # 1つの商品は、1つのゲームだけ
    assert active(eco, skins.CHINCHIRO) is None and skins.active_skin({}, skins.CHINCHIRO) is None


def make_bot(eco):
    return make_test_bot(repos=eco)


def play_ctx(eco, game, payout):
    bot = make_bot(eco)
    escrow = eco.escrow.place_bet(U, 1000, game)
    ctx = common.GameContext(make_casino_deps(bot), U, escrow, game, 1000, G, "たろう")
    ctx.skin = skins.active_skin(eco.shop.get_profile(U), game)
    net = ctx.settle(payout)
    return ctx, net


def test_skin_changes_title_and_adds_one_line_but_never_the_payout(eco):
    own(eco, "skin_gold_dice")
    ctx, net = play_ctx(eco, skins.CHINCHIRO, 3000)
    assert net == 2000 and common.game_title("🎲 地下チンチロ", ctx) == "🎲 地下チンチロ（たろう）"  # 装備前
    base_body = common.result_lines(ctx, 3000, net)
    eco.shop.equip(U, "skin_dice", "skin_gold_dice")
    ctx2, net2 = play_ctx(eco, skins.CHINCHIRO, 3000)
    assert net2 == net  # 配当は同じ
    assert common.game_title("🎲 地下チンチロ", ctx2) == "✨ 🎲 地下チンチロ（たろう）"
    body = common.result_lines(ctx2, 3000, net2)
    assert skins.SKINS["skin_gold_dice"].win_line in body and skins.SKINS["skin_gold_dice"].win_line not in base_body
    lose_ctx, lose_net = play_ctx(eco, skins.CHINCHIRO, 0)
    assert skins.SKINS["skin_gold_dice"].lose_line in common.result_lines(lose_ctx, 0, lose_net)
    draw_ctx, draw_net = play_ctx(eco, skins.CHINCHIRO, 1000)  # 引き分けは、一言なし
    draw_body = common.result_lines(draw_ctx, 1000, draw_net)
    assert (
        skins.SKINS["skin_gold_dice"].win_line not in draw_body
        and skins.SKINS["skin_gold_dice"].lose_line not in draw_body
    )


def test_start_game_reads_the_equipped_skin(eco):
    own(eco, "skin_vip")
    eco.shop.equip(U, "skin_pachinko", "skin_vip")
    deps = make_casino_deps(make_bot(eco))
    it = SimpleNamespace(user=SimpleNamespace(id=U, display_name="たろう"), guild_id=G, response=SimpleNamespace())

    async def send(**kw):
        raise AssertionError("始められるはず")

    it.response.send_message = send
    ctx = run(common.start_game(as_interaction(it), deps, 1000, "パチンコ"))
    assert ctx is not None and ctx.skin.item_id == "skin_vip"
    ctx.abort()
    ctx2 = run(common.start_game(as_interaction(it), deps, 1000, "チンチロ"))  # チンチロ用の枠は空
    assert ctx2 is not None and ctx2.skin is None
    ctx2.abort()


# ----------------------------- 残高カード・移行 ----------------------------- #
def test_balance_card_lists_the_collection_with_its_value(tmp_path):
    bot = make_test_bot(str(tmp_path / "t.db"), strict=True)
    g = bot.repos.for_guild(G)
    own(g, "col_beer", "col_gold_bar")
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
    key = next(k for k in fields if k.startswith("🏆 コレクション"))
    assert "1,013,500" in key and fields[key] == "🍺 🪙"


def test_old_profile_table_without_skin_columns_is_upgraded(tmp_path):
    import sqlite3

    path = str(tmp_path / "old.db")
    c = sqlite3.connect(path)
    c.execute(
        "CREATE TABLE profile (guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, title TEXT, card_color TEXT, "
        "card_icon TEXT, daily_boost INTEGER NOT NULL DEFAULT 0, insurance INTEGER NOT NULL DEFAULT 0, "
        "PRIMARY KEY (guild_id, user_id))"
    )
    c.execute("INSERT INTO profile (guild_id, user_id, title) VALUES (10, 7, 'title_rookie')")
    c.execute("PRAGMA user_version = 0")
    c.commit()
    c.close()
    again = open_repositories(path, strict=True).for_guild(G)
    prof = again.shop.get_profile(U)
    assert (
        prof["title"] == "title_rookie" and prof["skin_dice"] is None and prof["skin_pachinko"] is None
    )  # 既存の装備は残る
    with again.db.tx():
        again.db.conn.execute(
            "INSERT INTO user_equipment (guild_id, user_id, slot, item_id) VALUES (?, ?, 'skin_dice', 'skin_kuro')",
            (G, U),
        )  # 分離後の装備テーブルへ書ける
    assert again.shop.get_profile(U)["skin_dice"] == "skin_kuro"


def test_pachinko_banner_comes_from_the_skin_only_for_big_hits():
    from cogs.casino import pachinko as play_pa

    big = pachinko_spin((10,))
    huge = pachinko_spin((30, 2))
    small = pachinko_spin((2,))
    vip, numa = skins.SKINS["skin_vip"], skins.SKINS["skin_numa"]
    assert play_pa.banner_for(10, None) == play_pa.BANNER[10] and play_pa.banner_for(30, None) == play_pa.BANNER[30]
    assert play_pa.banner_for(10, vip) == vip.banner and play_pa.banner_for(30, numa) == numa.banner_big
    assert play_pa.banner_for(30, numa) != play_pa.banner_for(10, numa)  # 30倍と10倍の格差を潰さない
    assert play_pa.banner_for(2, vip) == ""  # 小当たりには、見出しを付けない
    assert (
        vip.banner in play_pa.reveal_frames(big, skin=vip)[0].text
        and numa.banner_big in play_pa.reveal_frames(huge, skin=numa)[0].text
    )
    assert "黒薔薇" not in play_pa.reveal_frames(big)[0].text  # 装備していなければ、いつもの見出し
    assert "当たり" in play_pa.reveal_frames(small, skin=vip)[0].text  # 小当たりは、いつもの見出し


def pachinko_spin(rounds):
    from domain.games import pachinko

    return pachinko.SpinInfo("", "", True, rounds, 0.1)


def test_pachinko_banner_keeps_the_gap_between_10x_and_30x_even_without_banner_big():
    from dataclasses import replace

    from cogs.casino import pachinko as play_pa

    plain = replace(skins.SKINS["skin_numa"], banner_big="")
    big = play_pa.banner_for(30, plain)
    assert plain.banner in big and play_pa.BANNER[30] in big  # 変更品の見出しに、いつもの激アツ見出しを添える
    assert play_pa.banner_for(10, plain) == plain.banner


CHINCHIRO_KEYS = {"pinzoro", "arashi", "shigoro", "me", "menashi", "hifumi"}


def test_every_chinchiro_skin_has_a_line_for_every_role():
    chinchiro_skins = [
        s
        for s in (*skins.SKINS.values(), *(x for season in skins.SEASONS for x in season.skins))
        if skins.CHINCHIRO in s.games
    ]
    assert chinchiro_skins
    for skin in chinchiro_skins:
        assert set(skin.role_win or {}) == CHINCHIRO_KEYS, skin.item_id
        assert set(skin.role_lose or {}) == CHINCHIRO_KEYS, skin.item_id


def test_big_banner_is_set_on_every_pachinko_skin_that_has_a_banner():
    for skin in skins.SKINS.values():
        if skin.banner and skins.PACHINKO in skin.games:
            assert skin.banner_big and skin.banner_big != skin.banner, skin.item_id


def _graphemes(text: str) -> int:
    """絵文字1つぶん（異体字セレクタ・ZWJ を除いた文字数）。"""
    return len(text.replace("️", "").replace("‍", ""))


@pytest.mark.parametrize("skin_id", ["skin_vip", "skin_gaishutsu_pachinko", "skin_dopagaki", "skin_ikiri"])
def test_vip_pachinko_reel_symbols_and_deco_are_single_emoji_and_do_not_clash(skin_id):
    from domain.games import pachinko

    vip = skins.SKINS[skin_id]
    assert vip.reel_symbols and vip.frame_deco
    assert set(pachinko.REEL_SYMBOLS) <= set(vip.reel_symbols)  # 既定のどの絵柄にも飾りがある
    assert all(_graphemes(v) == 1 for v in vip.reel_symbols.values())  # リールの幅が崩れない
    assert len(set(vip.reel_symbols.values())) == len(vip.reel_symbols)  # 別の絵柄が同じ見た目にならない
    assert all(
        _graphemes(v) == 1 for k, v in vip.frame_deco.items() if _graphemes(k) == 1
    )  # 長い鍵（見出しの一部）は除く
    assert all(s.reel_symbols is None for season in skins.SEASONS for s in season.skins)


def test_vip_pachinko_shows_black_rose_symbols_only_when_equipped():
    import random
    import re

    from cogs.casino import pachinko as play_pa
    from domain.games import pachinko

    vip = skins.SKINS["skin_vip"]
    default_symbols = set(pachinko.REEL_SYMBOLS) | {play_pa.SPINNING}
    reel_map = must(vip.reel_symbols)
    rose_symbols = set(reel_map.values()) | {"🌀"}  # 回転中の絵柄は、いつものまま
    reel_re = re.compile(r"^┃ (\S+) ┃ (\S+) ┃ (\S+) ┃$")
    for rounds, spin_args in (((2,), ("", "", True)), ((10,), ("", "normal", True)), ((30, 2), ("", "premium", True))):
        spin = pachinko.SpinInfo(*spin_args, rounds, 0.1)
        plain = play_pa.hit_scene(random.Random(5), spin, "1回転目")
        dressed = play_pa.hit_scene(random.Random(5), spin, "1回転目", skin=vip)
        assert [f.mood for f in plain] == [f.mood for f in dressed] and len(plain) == len(dressed)
        for p, d in zip(plain, dressed, strict=True):
            assert len(d.text) <= 1000  # embed の説明の上限（4096）に、ずっと届かない
            p_reels = [x for x in p.text.split("\n") if x.startswith("┃")]
            d_reels = [x for x in d.text.split("\n") if x.startswith("┃")]
            assert len(p_reels) == len(d_reels)  # リールの行の数は変わらない
            for pl, dl in zip(p_reels, d_reels, strict=True):
                pm, dm = must(reel_re.match(pl)), must(reel_re.match(dl))
                assert set(pm.groups()) <= default_symbols
                assert set(dm.groups()) <= rose_symbols  # リールは、黒薔薇の絵柄だけ
                assert [reel_map.get(x, x) for x in pm.groups()] == list(dm.groups())
    hit30 = play_pa.spin_frames(random.Random(5), pachinko.SpinInfo("", "", True, (30,), 0.1), skin=vip)
    assert "┃ 🥀 ┃ 🥀 ┃ 🥀 ┃" in hit30[-1].text  # 激アツは、代表の黒薔薇が揃う
    hit10 = play_pa.spin_frames(random.Random(5), pachinko.SpinInfo("", "", True, (10,), 0.1), skin=vip)
    assert "┃ 🔮 ┃ 🔮 ┃ 🔮 ┃" in hit10[-1].text
    plain10 = play_pa.spin_frames(random.Random(5), pachinko.SpinInfo("", "", True, (10,), 0.1))
    assert "┃ 7️⃣ ┃ 7️⃣ ┃ 7️⃣ ┃" in plain10[-1].text  # 装備なしは、いつもの絵柄のまま


def test_vip_pachinko_deco_changes_hold_row_and_cutin_without_touching_default():
    import random

    from cogs.casino import pachinko as play_pa
    from domain.games import pachinko

    vip = skins.SKINS["skin_vip"]
    spin = pachinko.SpinInfo("", "premium", True, (30,), 0.1)
    staging = play_pa.Staging("gold", "premium")
    plain = play_pa.spin_frames(random.Random(2), spin, staging=staging)
    dressed = play_pa.spin_frames(random.Random(2), spin, staging=staging, skin=vip)
    assert "保留: ⚪🔵⚪⚪" in plain[0].text and "保留: ⚪🍷⚪⚪" in dressed[0].text
    assert "🌀" in "".join(f.text for f in dressed)  # 回転中の絵柄は、いつものまま
    assert play_pa.skin_frames(plain, None) is plain  # 装備なしは、同じものをそのまま返す


# ----------------------------- VIP黒薔薇: パチンコの演出の文言 ----------------------------- #
@pytest.mark.parametrize("skin_id", ["skin_vip", "skin_gaishutsu_pachinko", "skin_dopagaki", "skin_ikiri"])
def test_vip_pachinko_texts_have_the_same_lengths_as_defaults_and_fit(skin_id):
    from cogs.casino import texts

    vip = skins.SKINS[skin_id]
    # 長さが違うと rng.choice の結果が変わり、乱数列がずれる
    assert {k: len(v) for k, v in must(vip.stories).items()} == {k: len(v) for k, v in texts.PACHINKO_STORIES.items()}
    assert set(must(vip.omen_text)) == set(texts.PACHINKO_OMEN_TEXT)
    assert len(must(vip.step_text)) == len(texts.PACHINKO_STEP_TEXT)
    assert {k: len(v) for k, v in must(vip.cutin).items()} == {k: len(v) for k, v in texts.PACHINKO_CUTIN.items()}
    assert len(must(vip.whispers)) == len(texts.PACHINKO_NORMAL_WHISPERS)
    assert len(must(vip.revive_text)) == len(texts.PACHINKO_REVIVE_TEXT)
    assert len(must(vip.chain_wait)) == len(texts.PACHINKO_CHAIN_WAIT)
    assert vip.reach_text and vip.pseudo_text
    everything = [
        *[t for v in must(vip.stories).values() for pair in v for t in pair],
        *must(vip.omen_text).values(),
        *must(vip.step_text),
        *[t for v in must(vip.cutin).values() for t in v],
        *must(vip.whispers),
        *[t for pair in must(vip.revive_text) for t in pair],
        *must(vip.chain_wait),
    ]
    assert all(0 < len(t) <= 60 for t in everything)  # 1コマの文字数に、ずっと届かない
    # frame_deco で別の絵文字に化ける絵文字は、文中に使わない
    assert not any(k in t for k in must(vip.frame_deco) for t in everything)


def test_other_skins_and_seasons_have_no_pachinko_text_override():
    texts_fields = ("stories", "omen_text", "step_text", "cutin", "whispers", "revive_text", "chain_wait")
    others = [s for s in skins.SKINS.values() if s.item_id not in PACHINKO_TEXT_SKINS]
    others += [s for season in skins.SEASONS for s in season.skins]
    for s in others:
        assert all(getattr(s, f) is None for f in texts_fields) and not s.reach_text and not s.pseudo_text, s.item_id


def test_vip_pachinko_texts_show_only_when_equipped_and_frames_do_not_change():
    import random

    from cogs.casino import pachinko as play_pa
    from cogs.casino import texts
    from domain.games import pachinko

    vip = skins.SKINS["skin_vip"]
    default_phrases = {
        *[t for v in texts.PACHINKO_STORIES.values() for pair in v for t in pair],
        *texts.PACHINKO_OMEN_TEXT.values(),
        *texts.PACHINKO_STEP_TEXT,
        *[t for v in texts.PACHINKO_CUTIN.values() for t in v],
        *texts.PACHINKO_NORMAL_WHISPERS,
        *[t for pair in texts.PACHINKO_REVIVE_TEXT for t in pair],
    }
    rose_titles = {t for v in must(vip.stories).values() for t, _ in v}
    seen_titles: set[str] = set()
    for seed in range(60):
        for tier, omen, rounds in (("normal", "blue", (10,)), ("super", "red", (30,)), ("premium", "gold", (30, 2))):
            spin = pachinko.SpinInfo(omen, tier, True, rounds, 0.1)
            st = play_pa.Staging(omen, tier)
            plain = play_pa.hit_scene(random.Random(seed), spin, "1回転目")
            dressed = play_pa.hit_scene(random.Random(seed), spin, "1回転目", skin=vip)
            # コマの数・色・乱数の消費が、装備の有無で同じ
            assert len(plain) == len(dressed) and [f.mood for f in plain] == [f.mood for f in dressed]
            p_rng, d_rng = random.Random(seed), random.Random(seed)
            p_frames = play_pa.spin_frames(p_rng, spin, staging=st)
            d_frames = play_pa.spin_frames(d_rng, spin, staging=st, skin=vip)
            assert p_rng.random() == d_rng.random() and len(p_frames) == len(d_frames)
            plain_text = "\n".join(f.text for f in plain)
            dressed_text = "\n".join(f.text for f in dressed)
            assert not any(p in dressed_text for p in default_phrases)
            assert "リーチ！" not in dressed_text and "擬似連" not in dressed_text
            assert "蕾が、ほころぶ" in dressed_text and "蕾が、ほころぶ" not in plain_text
            assert all(len(f.text) <= 1000 for f in dressed)
            seen_titles |= {t for t in rose_titles if t in dressed_text}
    assert seen_titles == rose_titles  # 全部の演出名が、乱数しだいで出る
    # 連チャン待ちのひと言も、同じコマ数のまま黒薔薇になる
    spin = pachinko.SpinInfo("", "", True, (10, 2, 2), 0.1)
    p = play_pa.reveal_frames(spin, rng=random.Random(1))
    d = play_pa.reveal_frames(spin, skin=vip, rng=random.Random(1))
    assert len(p) == len(d)
    assert any(w in f.text for f in d for w in must(vip.chain_wait))
    assert not any(w in f.text for f in d for w in texts.PACHINKO_CHAIN_WAIT)


def test_vip_pachinko_pseudo_and_revive_texts_use_black_rose_wording():
    import random

    from cogs.casino import pachinko as play_pa
    from cogs.casino import texts
    from domain.games import pachinko

    vip = skins.SKINS["skin_vip"]
    lines = []
    for seed in range(40):
        spin = pachinko.SpinInfo("gold", "premium", True, (30,), 0.1)
        frames = play_pa.spin_frames(random.Random(seed), spin, staging=play_pa.Staging("gold", "premium"), skin=vip)
        lines += [f.text for f in frames]
    text = "\n".join(lines)
    assert "花びら返し 2" in text  # 擬似連の呼び名
    assert any(line in text for line, _ in must(vip.revive_text))  # 復活の台詞
    assert not any(line in text for line, _ in texts.PACHINKO_REVIVE_TEXT)


# ドパガキ仕様は、わざと画面をうるさくするスキンなので外す
@pytest.mark.parametrize("skin_id", [s for s in PACHINKO_TEXT_SKINS if s != "skin_dopagaki"])
def test_vip_pachinko_screens_do_not_repeat_the_same_emoji_too_often(skin_id):
    """同じ絵文字が1画面に並びすぎると安っぽい。リール行と保留行を除いて、1コマで同じ絵文字は2回まで。"""
    import random
    import re

    from cogs.casino import pachinko as play_pa
    from domain.games import pachinko

    emoji = re.compile("[\U0001f300-\U0001faff\u2660-\u2667\u25aa\u2728\u26a1][\ufe0f]?")
    vip = skins.SKINS[skin_id]
    spins = [
        pachinko.SpinInfo("gold", pachinko.PREMIUM, True, (30, 30, 10, 2, 2, 2, 2), 0.2),
        pachinko.SpinInfo("red", pachinko.SUPER, True, (10, 2, 2), 0.2),
        pachinko.SpinInfo("blue", pachinko.NORMAL, True, (2,), 0.05),
        pachinko.SpinInfo("", "", True, (2,), 0.01),
    ]
    for seed in range(40):
        for spin in spins:
            for f in play_pa.hit_scene(random.Random(seed), spin, "1回転目", skin=vip):
                body = "\n".join(line for line in f.text.split("\n") if not line.startswith(("┃", "保留:")))
                found = emoji.findall(body)
                assert all(found.count(e) <= 2 for e in set(found)), (seed, f.text)


def test_meme_skin_changes_pachinko_look_without_touching_default():
    """ネタ枠（skin_meme）は、パチンコ専用で、リールと飾りが別の絵文字になる。黒い絵文字は使わない。"""
    import random

    from cogs.casino import pachinko as play_pa
    from domain.games import pachinko

    meme = skins.SKINS["skin_meme"]
    assert meme.games == (skins.PACHINKO,)
    spin = pachinko.SpinInfo("gold", pachinko.PREMIUM, True, (30, 2), 0.2)
    plain = play_pa.hit_scene(random.Random(3), spin, "1回転目")
    dressed = play_pa.hit_scene(random.Random(3), spin, "1回転目", skin=meme)
    assert [f.mood for f in plain] == [f.mood for f in dressed] and len(plain) == len(dressed)  # 乱数・コマ数は同じ
    text = "\n".join(f.text for f in dressed)
    assert "ｷﾀ" in text and "🗿" in text and "🐸" in text
    assert not any(b in text for b in "🖤♠♣⚫🌑")  # 暗い背景で見えにくい黒は使わない
    numa = "\n".join(
        f.text for f in play_pa.hit_scene(random.Random(3), spin, "1回転目", skin=skins.SKINS["skin_numa"])
    )
    assert "ざわ" in numa and "🐊" in numa and not any(b in numa for b in "🖤♠♣⚫🌑🕳")


def test_slot_skin_symbols_are_distinct_and_cover_every_slot_symbol():
    from domain.games import slot

    table = skins.SKINS["skin_gaishutsu"].reel_symbols or {}
    assert set(table) == set(slot.SYMBOLS)  # 全部の絵柄を差し替える（混ざると役が読めない）
    shown = set(table.values())
    assert len(shown) == len(table) and not shown & (set(slot.SYMBOLS) | {"🌀"})  # 重ならず、元の絵柄・回転中とも別
    assert skins.SKINS["skin_gaishutsu"].games == ("スロット",)


def test_gaishutsu_pachinko_changes_the_look_without_touching_the_spin():
    """パチンコ版の「地下の一日外出」は、絵柄・飾り・文言だけが地上の外出になり、乱数とコマ数は変わらない。"""
    import random

    from cogs.casino import pachinko as play_pa
    from domain.games import pachinko

    skin = skins.SKINS["skin_gaishutsu_pachinko"]
    assert skin.games == (skins.PACHINKO,) and shop.BY_ID[skin.item_id].kind == shop.SKIN_PACHINKO
    spin = pachinko.SpinInfo("gold", pachinko.PREMIUM, True, (30, 2), 0.2)
    plain = play_pa.hit_scene(random.Random(3), spin, "1回転目")
    dressed = play_pa.hit_scene(random.Random(3), spin, "1回転目", skin=skin)
    assert [f.mood for f in plain] == [f.mood for f in dressed] and len(plain) == len(dressed)
    text = "\n".join(f.text for f in dressed)
    assert "🍻" in text and "プシュッ" in text and "1️⃣" not in text and "7️⃣" not in text
    assert not any(b in text for b in "🖤♠♣⚫🌑🕳")  # 暗い背景で見えにくい黒は使わない


def test_every_skin_keeps_the_plain_hold_ball_white():
    """保留のまだ色の付いていない玉は、どのスキンでも ⚪ のまま（色の玉だけが変わる）。"""
    assert all("⚪" not in (s.frame_deco or {}) for s in skins.SKINS.values())
    assert all("⚪" not in (s.frame_deco or {}) for season in skins.SEASONS for s in season.skins)


def test_dopagaki_uses_big_multi_line_headlines_and_keeps_the_spin():
    """ドパガキ仕様は、大当たり・激アツの見出しが複数行の大見出しになる。乱数とコマ数は変わらない。"""
    import random
    from dataclasses import replace

    from cogs.casino import pachinko as play_pa
    from domain.games import pachinko

    skin = skins.SKINS["skin_dopagaki"]
    assert skin.banner.count("\n") >= 1 and skin.banner_big.count("# ") >= 2
    # 見出しは飾りの差し替えを通るので、差し替えに当たる絵文字を使わない（化けないように）
    assert not any(k in h for k in must(skin.frame_deco) for h in (skin.banner, skin.banner_big))
    spin = pachinko.SpinInfo("gold", pachinko.PREMIUM, True, (30, 10, 2), 0.2)
    plain = play_pa.hit_scene(random.Random(4), spin, "1回転目")
    no_extra = play_pa.hit_scene(random.Random(4), spin, "1回転目", skin=replace(skin, extra_frames=None))
    dressed = play_pa.hit_scene(random.Random(4), spin, "1回転目", skin=skin)
    assert [f.mood for f in plain] == [f.mood for f in no_extra]  # 足すコマ以外は、乱数もコマも同じ
    # 足すコマ: 群予告 2・PUSH 1・カウントダウン 3・ブラックアウト 1（プレミアム・激アツ確変の当たり。この乱数では予告は赤止まり）
    assert len(dressed) == len(plain) + 7
    moods = [f.mood for f in dressed]
    assert "black" in moods and any("3️⃣" in f.text for f in dressed) and any("群 予 告" in f.text for f in dressed)
    # 金予告で当たる回転だけ、保留が虹に昇格する（外れには出さない）
    gold = play_pa.Staging("gold", pachinko.PREMIUM)
    upgraded = play_pa.spin_frames(random.Random(4), spin, "1回転目", gold, skin=skin)
    assert any("🌈 虹 昇 格" in f.text for f in upgraded)
    miss = pachinko.SpinInfo("gold", pachinko.SUPER, False, (), 0.2)
    missed = play_pa.spin_frames(random.Random(4), miss, "1回転目", play_pa.Staging("gold", pachinko.SUPER), skin=skin)
    assert not any("昇 格" in f.text for f in missed)
    text = "\n".join(f.text for f in dressed)
    assert "脳汁 ドバドバ 確定" in text and "ﾋﾟｺﾝ" in text and "🤯" in text
    # 決まり文句も大見出しになり、元の小さい見出しは残らない
    assert "# 🤯 全 回 転 ！！ 🤯" in text or "# ‼️ カットイン！！ ‼️" in text
    assert not any(k in text for k in ("**全回転！！**", "**カットイン！**", "**【予告】**", "**連チャン終了**"))
    # 文字のあるコマには、どれも見出し（# / ##）が1つ以上ある（リールだけのコマは、差し替える文字がない）
    # ブラックアウトは、わざと文字を出さない暗転のコマなので除く
    worded = [
        f.text.split("\n") for f in dressed if f.mood != "black" and (not f.text.startswith("┃") or "\n" in f.text)
    ]
    assert all(any(line.startswith("#") for line in lines) for lines in worded)


def test_dopagaki_colors_cycle_per_frame_and_other_skins_keep_the_mood_color():
    """ドパガキ仕様は、同じ色合いでもコマごとに色が変わる（虹色の点滅）。ほかの見た目は色合いの固定色のまま。"""
    from cogs.casino import pachinko as play_pa

    skin = skins.SKINS["skin_dopagaki"]
    frame = play_pa.Frame("x", "gold")
    colors = [play_pa.frame_color(frame, i, skin) for i in range(len(must(skin.mood_colors)["gold"]))]
    assert len(set(colors)) == len(colors) >= 7
    assert play_pa.frame_color(frame, 0, skin) == play_pa.frame_color(frame, len(colors), skin)  # 一周したら戻る
    assert play_pa.frame_color(frame, 3) == play_pa.frame_color(frame, 0) == play_pa.MOOD_COLOR["gold"]
    assert play_pa.frame_color(play_pa.Frame("x", "black"), 0) != 0  # 0 は Discord で「色なし」になる


def test_skin_staging_rejects_unknown_moods_hooks_and_bad_colors():
    """演出の追加（色・コマ）は、書き間違いを読み込み時に止める。"""
    from pydantic import TypeAdapter

    from infra.catalogs.shop import SkinConfig

    base = {
        "item_id": "x",
        "games": ("パチンコ",),
        "title_prefix": "",
        "start_line": "",
        "win_line": "",
        "lose_line": "",
    }
    TypeAdapter(SkinConfig).validate_python(
        {**base, "mood_colors": {"gold": ("#ff0000",)}, "extra_frames": {"pre_reveal": (("3", "red"),)}}
    )
    for bad in (
        {"mood_colors": {"purple": ("#ff0000",)}},
        {"mood_colors": {"gold": ("red",)}},
        {"mood_colors": {"gold": ()}},
        {"extra_frames": {"somewhere": (("3", "red"),)}},
        {"extra_frames": {"pre_reveal": (("3", "purple"),)}},
        {"extra_frames": {"pre_reveal": (("", "red"),)}},
    ):
        with pytest.raises(ValueError):
            TypeAdapter(SkinConfig).validate_python({**base, **bad})


def test_dopagaki_reach_waits_on_push_right_before_the_result():
    """ドパガキ仕様は、リーチの出目の直前に PUSH のコマを出す（当たりでも外れでも）。ほかの見た目には出ない。"""
    import random

    from cogs.casino import pachinko as play_pa
    from domain.games import pachinko

    skin = skins.SKINS["skin_dopagaki"]
    for hit, rounds in ((True, (10,)), (False, ())):
        spin = pachinko.SpinInfo("", pachinko.SUPER, hit, rounds, 0.2)
        frames = play_pa.spin_frames(random.Random(1), spin, "1回転目", play_pa.Staging("", pachinko.SUPER), skin=skin)
        pushes = [i for i, f in enumerate(frames) if f.push]
        assert pushes == [len(frames) - 2] and "P U S H" in frames[-2].text  # 出目のコマの1つ前
    plain = play_pa.spin_frames(random.Random(1), spin, "", play_pa.Staging("", pachinko.SUPER))
    assert not any(f.push for f in plain)
    # リーチなしの突然の当たりには出さない
    sudden = pachinko.SpinInfo("", "", True, (2,), 0.2)
    assert not any(
        f.push for f in play_pa.spin_frames(random.Random(1), sudden, "", play_pa.Staging("", ""), skin=skin)
    )


def test_push_button_shows_the_pushed_frame_and_the_wait_ends_on_its_own(monkeypatch):
    """PUSH を押すと、押したコマに変わって待ちが終わる。押さなくても、時間が来たら先へ進む。"""
    import asyncio

    from cogs.casino import pachinko as play_pa

    monkeypatch.setattr(play_pa, "PUSH_SECONDS", 0.05)

    async def scenario():
        edits = []

        async def edit_message(**kw):
            edits.append(kw)

        pushed = play_pa.ui.embed("t", "💥")
        view = play_pa.PushView(1, pushed)
        it = SimpleNamespace(response=SimpleNamespace(edit_message=edit_message))
        await view.push.callback(as_interaction(it))
        assert await view.wait_press(0.01) is True
        assert edits == [{"embed": pushed, "view": None}]
        idle = play_pa.PushView(1, None)
        assert await idle.wait_press(0.01) is False

    asyncio.run(scenario())


def test_representative_emoji_is_the_top_paying_symbol():
    """タイトルの先頭の飾り（代表の絵文字）は、いちばん配当の高い絵柄（パチンコは激アツの 🔥、スロットは 7️⃣）と同じ。"""
    for item in shop.CATALOG:
        skin = skins.SKINS.get(item.id)
        top = {"skin_pachinko": "🔥", "skin_slot": "7️⃣"}.get(item.kind)
        if skin is None or top is None or not skin.reel_symbols:
            continue
        assert skin.reel_symbols[top] == skin.title_prefix.strip(), item.id
        # いちばん上の見出し（パチンコは激アツ、スロットは大当たり）にも、代表の絵文字を出す
        assert skin.title_prefix.strip() in (skin.banner_big or skin.banner), item.id


def test_ikiri_call_length_follows_the_hit_size_and_the_pattern_varies_without_touching_rng():
    import random

    from cogs.casino import pachinko as play_pa
    from domain.games import pachinko

    skin = skins.SKINS["skin_ikiri"]

    def calls(first):
        spin = pachinko.SpinInfo("gold", pachinko.PREMIUM, True, (first, 2), 0.2)
        frames = play_pa.reveal_frames(spin, skin=skin, rng=random.Random(5))
        return [
            f.text
            for f in frames[
                : next(
                    i
                    for i, f in enumerate(frames)
                    if "俺の おごりな" in f.text or "ぱーりーない" in f.text or "当たり" in f.text
                )
            ]
        ]

    small = {tuple(calls(2)) for _ in range(60)}
    mid = {tuple(calls(10)) for _ in range(60)}
    big = {tuple(calls(30)) for _ in range(60)}
    assert {len(c) for c in small} == {1} and len(small) == 3  # 小当たりは軽い1コマ、案は3つ
    assert {len(c) for c in mid} == {3} and len(mid) == 4  # 10倍は3コマ、案は4つ
    assert {len(c) for c in big} == {6} and len(big) >= 3  # 30倍は、3コマのコール + 盛り上げ3コマ
    plain = play_pa.reveal_frames(
        pachinko.SpinInfo("gold", pachinko.PREMIUM, True, (10, 2), 0.2), skin=None, rng=random.Random(5)
    )
    assert [f.text for f in plain][-1]  # 演出なしでも動く（コールは出ない）
    r1, r2 = random.Random(9), random.Random(9)
    play_pa.reveal_frames(pachinko.SpinInfo("gold", pachinko.PREMIUM, True, (10, 2), 0.2), skin=skin, rng=r1)
    play_pa.reveal_frames(pachinko.SpinInfo("gold", pachinko.PREMIUM, True, (10, 2), 0.2), skin=skin, rng=r2)
    assert r1.random() == r2.random()  # 別案の選びは、演出の乱数を進めない
