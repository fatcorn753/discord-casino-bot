"""ショップの演出（スキン）のサンプル。買う前に、見た目の一部だけを静止画で見せる。

本番と同じ組み立て（絵柄・飾りの差し替え、見出し、一言）を使うので、スキンを足してもサンプルを書き直さなくていい。
驚きを残すため、見せるのはリーチと当たりなど1〜2場面だけ。足すコマ（昇格・PUSH・暗転など）は見せない。
"""

import random

import discord

from cogs.casino import pachinko as play_pa
from cogs.casino.chinchiro import TITLE as CHINCHIRO_TITLE
from cogs.casino.chinchiro import roll_comment
from cogs.casino.simple import _slot_board, _swap_symbols, slot_hit_lines, slot_legend
from cogs.casino.texts import skin_dice_text
from cogs.shared import ui
from domain import shop, skins
from domain.games import chinchiro as rules
from domain.games import pachinko, slot

SAMPLE_NOTE = "※ サンプルは一部です。勝率・配当は変わりません"
HIDDEN_NOTE = "※ サンプルは一部です。ほかにも隠し演出あり。勝率・配当は変わりません"


def skin_preview(item_id: str) -> discord.Embed | None:
    """演出の景品のサンプル。演出でない景品なら None。"""
    item, skin = shop.BY_ID.get(item_id), skins.SKINS.get(item_id)
    if item is None or skin is None:
        return None
    match item.kind:
        case "skin_pachinko":
            title, body, color = _pachinko(skin)
        case "skin_slot":
            title, body, color = _slot(skin)
        case "skin_dice":
            title, body, color = _dice(skin)
        case _:
            return None
    head = f"{skin.start_line}\n\n" if skin.start_line else ""
    embed = ui.embed(f"👀 サンプル: {skin.title_prefix}{title}", head + body, color)
    embed.set_footer(text=HIDDEN_NOTE if skin.extra_frames else SAMPLE_NOTE)
    return embed


def _pachinko(skin) -> tuple[str, str, int]:
    """リーチのコマと、大当たり（10倍）の出目と見出し。"""
    reels = pachinko.pick_reels(10, pachinko.SUPER, random.Random(0))  # 10倍の出目は、乱数によらず決まっている
    sym = reels[0]
    reach = play_pa._text_frame(
        "", (sym, sym, play_pa.SPINNING), f"**{play_pa._pick(skin, 'reach_text', 'リーチ！')}**", "blue"
    )
    hit = play_pa._text_frame("", reels, skin.win_line, "gold")
    reach, hit = play_pa.skin_frames([reach, hit], skin)
    banner = play_pa.banner_for(10, skin) or "# 🎉 当たり！！ 🎉"
    legend = play_pa.pachinko_legend(skin)  # どの絵柄が、元のどれに変わるか（買う前に分かるように）
    body = f"{reach.text}\n\n{hit.text}\n{banner}" + (f"\n\n{legend}" if legend else "")
    return play_pa.TITLE, body, play_pa.frame_color(hit, 0, skin)


def _slot(skin) -> tuple[str, str, int]:
    """大当たり（7️⃣ が上段に揃う）の盤面と見出し。"""
    grid = (slot.JACKPOT,) * 3 + ("🍒", "🍋", "🍇") + ("🔔", "💎", "🍒")
    table = dict(skin.reel_symbols or {})
    banner = f"{skin.banner}\n" if skin.banner else ""
    label = _swap_symbols(slot.label(grid), table)
    hits = "\n".join(slot_hit_lines(grid, table))
    legend = slot_legend(table)  # どの絵柄が、元のどれに変わるか（買う前に分かるように）
    board = _slot_board(grid, slot.SIZE, table)
    body = f"{banner}{board}\n**{label}**\n{hits}\n{skin.win_line}" + (f"\n\n{legend}" if legend else "")
    return "🎰 スロット", body, ui.GOLD


def _dice(skin) -> tuple[str, str, int]:
    """ピンゾロを振ったところと、勝ったときの文。"""
    dice = (1, 1, 1)
    hand = rules.classify(dice)
    line = f"1回目: {skin_dice_text(dice, skin)} **{hand.name}**{roll_comment(skin, hand.name)}"
    win = (skin.role_win or {}).get(rules.PINZORO) or skin.win_line
    return CHINCHIRO_TITLE, f"{line}\n{win}", ui.GOLD
