"""スキンの見た目が、文だけでなく画像にも届いているか。スキンを足したときの、色・絵の付け忘れをここで見つける。"""

import random
from collections.abc import Callable
from typing import Any

import pytest

from cogs.casino import pachinko as play_pa
from cogs.casino.visuals import (
    render_blackjack_table,
    render_chinchiro_solo,
    render_chinchiro_table,
    render_pachinko_cabinet,
    render_roulette_wheel,
    render_slot_machine,
)
from cogs.shared.visual import symbol_path
from cogs.shared.visual.theme import own_palette
from domain import skins
from domain.games import pachinko, slot

# 季節演出は conftest がテスト中だけ外すので、読み込みのときに取っておく
ALL_SKINS = [*skins.SKINS.values(), *(s for season in skins.SEASONS for s in season.skins)]
GRID = ("🍒", "🍋", "🍇", "🔔", "💎", "7️⃣", "🍒", "🍋", "🍇")

RENDER: dict[str, Callable[[Any], bytes]] = {
    "チンチロ": lambda s: render_chinchiro_solo([], [], 100, active_dice=(1, 2, 3), skin=s),
    "パチンコ": lambda s: render_pachinko_cabinet(stage="launch", bet=100, skin=s),
    "ブラックジャック": lambda s: render_blackjack_table([("A", "♠")], [("9", "♥")], 100, skin=s),
    "スロット": lambda s: render_slot_machine(GRID, skin=s, bet=100),
    "ルーレット": lambda s: render_roulette_wheel("赤", 100, result=1, skin=s),
}


@pytest.mark.parametrize("skin", ALL_SKINS, ids=lambda s: s.item_id)
def test_every_skin_has_its_own_colors_and_a_picture_for_every_symbol(skin):
    assert own_palette(skin.item_id) is not None, "cogs/shared/visual/theme.py に色を足してください"
    symbols = {skin.title_prefix.strip(), *(skin.reel_symbols or {}).values()}
    missing = [s for s in symbols if symbol_path(s) is None]
    assert not missing, f"scripts/fetch_emoji_icons.py を動かして、画像を足してください: {missing}"


@pytest.mark.parametrize("skin", ALL_SKINS, ids=lambda s: s.item_id)
def test_every_skin_changes_the_picture_of_its_games(skin):
    for game in skin.games:
        assert RENDER[game](skin) != RENDER[game](None), game


@pytest.mark.parametrize("game", RENDER)
def test_every_game_picture_can_show_a_skin(game):
    """専用のスキンを売っていないゲーム（ブラックジャックなど）も、季節演出で変わるように、描画は受け取れる。"""
    assert RENDER[game](skins.SKINS["skin_vip"]) != RENDER[game](None)


def test_the_chinchiro_table_picture_follows_the_skin():
    assert render_chinchiro_table(100, [], skin=skins.SKINS["skin_kuro"]) != render_chinchiro_table(100, [])


def test_default_reel_symbols_have_pictures():
    digits = {s for s in pachinko.REEL_SYMBOLS if s[0].isdigit()}  # 数字は、盤面の字体で書く
    assert all(symbol_path(s) for s in (*slot.SYMBOLS, *(set(pachinko.REEL_SYMBOLS) - digits)))


@pytest.mark.parametrize("skin", [None, skins.SKINS["skin_vip"]], ids=["plain", "vip"])
def test_the_result_picture_shows_the_same_reels_as_the_text(skin):
    seen = set()
    for seed in range(120):
        result = pachinko.roll_set(random.Random(seed))
        frames = play_pa.single_frames(random.Random(seed), result, skin)
        top = play_pa.top_round([result])
        reels = play_pa.result_reels(frames, top, skin)
        assert (len(set(reels)) == 1) == (top > 0)  # 揃うのは、当たったときだけ
        text = "\n".join(f.text for f in frames)
        if skin and top >= 10:
            assert reels[0] == skin.reel_symbols[pachinko.pick_reels(top, "", random.Random(0))[0]]
        if top == 2:
            assert play_pa.reel_line(*reels) in text
        seen.add(top)
    assert {0, 2, 10} <= seen
