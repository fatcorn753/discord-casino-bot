"""季節演出の仕組み（中身は見本。本物は catalogs/skins.yaml の seasons）: 期間中だけ、装備のない人の見た目とデイリーの文言が変わる。"""

import datetime

import pytest

from cogs.economy import embeds
from domain import skins
from domain.types import DailyResult
from infra.catalogs.shop import SeasonConfig, SkinConfig
from tests.fakes import must

JST = datetime.timezone(datetime.timedelta(hours=9))
NEW_YEAR = datetime.datetime(2027, 1, 1, 9, 0, tzinfo=JST)
GAMES = ("チンチロ", "パチンコ", "ブラックジャック", "スロット", "ルーレット")


def _sample_skin(game: str, key: str) -> skins.Skin:
    return skins.Skin(
        f"season_newyear_{key}", (game,), "🎍 ", "始まり", "勝ち", "負け", dice_mark="🌸", dice_mark_once=True
    )


SAMPLE = skins.Season(
    "newyear",
    "お正月",
    datetime.datetime(2027, 1, 1, tzinfo=JST),
    datetime.datetime(2027, 1, 8, tzinfo=JST),
    tuple(
        _sample_skin(g, k) for g, k in zip(GAMES, ("dice", "pachinko", "blackjack", "slot", "roulette"), strict=True)
    ),
    "🧧 お年玉",
    "ぽち袋が届いた…！",
    "🐑",
)


@pytest.fixture(autouse=True)
def sample_season(no_seasons, monkeypatch):
    """カタログに季節演出がない時期でも仕組みを確かめられるよう、見本の季節を入れる。"""
    monkeypatch.setattr(skins, "SEASONS", (SAMPLE,))


def at(*args) -> datetime.datetime:
    return datetime.datetime(*args, tzinfo=JST)


def test_new_year_covers_every_casino_game_until_the_end_of_the_7th():
    for game in GAMES:
        assert must(skins.season_skin(game, NEW_YEAR)).title_prefix == "🎍 "
    assert skins.season_skin("チンチロ", at(2027, 1, 7, 23, 59, 59)) is not None
    assert skins.season_skin("チンチロ", at(2027, 1, 8, 0, 0)) is None  # 8日の0時で終わる
    assert skins.season_skin("チンチロ", at(2026, 12, 31, 23, 59)) is None  # 始まる前
    assert skins.season_skin("チンチロ", at(2027, 1, 1, 0, 0)) is not None
    assert skins.season_skin("競馬", NEW_YEAR) is None  # カジノのゲームだけ


def test_an_equipped_skin_wins_over_the_season():
    assert must(skins.skin_for({"skin_dice": "skin_gold_dice"}, "チンチロ", NEW_YEAR)).item_id == "skin_gold_dice"
    assert must(skins.skin_for({}, "チンチロ", NEW_YEAR)).item_id == "season_newyear_dice"
    assert skins.skin_for({}, "チンチロ", at(2027, 1, 8)) is None
    # 別のゲーム用の変更品を装備していても、そのゲームでは季節演出になる
    assert must(skins.skin_for({"skin_pachinko": "skin_numa"}, "ブラックジャック", NEW_YEAR)).item_id == (
        "season_newyear_blackjack"
    )


def test_daily_bonus_reads_as_a_new_year_gift_only_during_the_season():
    result = DailyResult(ok=True, amount=1000, streak=3, balance=5000)
    season = skins.active_season(NEW_YEAR)
    e = embeds.daily_embed(result, "18時", 0, season)
    assert "お年玉" in must(e.title) and "ぽち袋が届いた" in must(e.description)
    assert "+1,000" in must(e.description)  # 額は変わらない
    plain = embeds.daily_embed(result, "18時", 0, skins.active_season(at(2027, 1, 8)))
    assert plain.title is not None and "デイリーボーナス" in plain.title and "ぽち袋" not in must(plain.description)


def test_a_season_must_end_after_it_starts_and_have_a_timezone():
    skin = SkinConfig(item_id="x", games=("チンチロ",), title_prefix="", start_line="", win_line="", lose_line="")
    with pytest.raises(ValueError):
        SeasonConfig(
            id="s", name="s", start="2026-12-26T00:00:00+09:00", end="2026-12-01T00:00:00+09:00", skins=(skin,)
        )
    with pytest.raises(ValueError):
        SeasonConfig(id="s", name="s", start="2026-12-01T00:00:00", end="2026-12-26T00:00:00", skins=(skin,))


def test_house_horses_run_as_the_zodiac_sheep_only_during_the_season():
    from cogs.horse.cards import house_mark, runner_icon
    from cogs.horse.cog import lane_text

    house, owned = {"owner_id": 0}, {"owner_id": 42}
    assert runner_icon(house, NEW_YEAR) == "🐑" and house_mark(house, NEW_YEAR) == "🐑 "
    assert runner_icon(owned, NEW_YEAR) == "🐎" and house_mark(owned, NEW_YEAR) == ""  # 馬主のいる馬は、そのまま
    assert runner_icon(house, at(2027, 1, 8)) == "🐎" and house_mark(house, at(2027, 1, 8)) == ""
    entries = [
        {**house, "lane": 1, "silks": "🔴", "name": "ハヤテ"},
        {**owned, "lane": 2, "silks": "🔵", "name": "タロウ"},
    ]
    text = lane_text(entries, [0.5, 0.5], 1, NEW_YEAR)
    assert text.count("🐑") == 1 and text.count("🐎") == 1


def test_new_year_dice_mark_sits_only_on_the_leftmost_die():
    """季節の飾り（dice_mark_once）は、最左のサイコロだけに付く（全部に付けると見づらい）。色の玉の飾りは、今までどおり全部に付く。"""
    from cogs.casino.texts import DICE_FACES, skin_dice_text

    new_year = must(skins.skin_for({}, "チンチロ", NEW_YEAR))
    assert skin_dice_text((1, 2, 3), new_year) == f"🌸{DICE_FACES[1]} {DICE_FACES[2]} {DICE_FACES[3]}"
    gold = skins.SKINS["skin_gold_dice"]
    assert skin_dice_text((1, 2, 3), gold).count("🟡") == 3
    assert skin_dice_text((1, 2, 3)) == f"{DICE_FACES[1]} {DICE_FACES[2]} {DICE_FACES[3]}"
