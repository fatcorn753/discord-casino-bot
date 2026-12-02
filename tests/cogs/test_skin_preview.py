"""ショップの演出のサンプル: すべての演出に出せて、隠し演出は見せない。"""

from cogs.casino.skin_preview import HIDDEN_NOTE, SAMPLE_NOTE, skin_preview
from domain import shop, skins
from tests.fakes import must


def test_every_skin_has_a_sample_in_its_own_look():
    for item in (i for i in shop.CATALOG if i.kind.startswith("skin_")):
        skin = skins.SKINS[item.id]
        embed = must(skin_preview(item.id))
        text = must(embed.description)
        assert must(embed.title).startswith(f"👀 サンプル: {skin.title_prefix}")
        assert skin.start_line in text and len(text) <= 4096
        if item.kind != "skin_dice":  # パチンコ・スロットは、絵柄が差し替わる
            assert all(new in text for old, new in (skin.reel_symbols or {}).items() if old in ("7️⃣",))


def test_sample_hides_the_extra_frames_and_says_so():
    """ドパガキ仕様の昇格・PUSH・暗転・カウントダウン・群予告は、サンプルに出さない（「隠し演出あり」とだけ書く）。"""
    embed = must(skin_preview("skin_dopagaki"))
    text = must(embed.description).split("\n\n絵柄:")[0]  # 対応表の「=3️⃣」は、カウントダウンではない
    assert not any(k in text for k in ("昇 格", "P U S H", "⬛", "3️⃣", "群 予 告"))
    assert embed.footer.text == HIDDEN_NOTE
    assert must(skin_preview("skin_vip")).footer.text == SAMPLE_NOTE


def test_non_skin_items_have_no_sample():
    assert skin_preview(shop.INSURANCE) is None and skin_preview("no_such_item") is None


def test_slot_sample_shows_which_symbol_each_new_one_replaces():
    """スロットの演出のサンプルには、差し替えた絵柄と元の絵柄の対応表と、揃ったラインの元の絵柄が出る。"""
    text = must(must(skin_preview("skin_gaishutsu")).description)
    assert "絵柄: 🥜=🍒 🍢=🍋 🍻=🍇 🥩=🔔 🎟️=💎 🍺=7️⃣" in text
    assert "横・上段 🍺🍺🍺（7️⃣）" in text


def test_pachinko_sample_shows_which_symbol_each_new_one_replaces():
    text = must(must(skin_preview("skin_vip")).description)
    assert "絵柄: 💜=1️⃣ ♦️=2️⃣ 🍇=3️⃣ ♥️=4️⃣ 🌹=5️⃣ 💎=6️⃣ 🔮=7️⃣ 🥀=🔥" in text
