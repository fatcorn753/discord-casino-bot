"""帝愛・地下カジノ共通ビジュアルデザインシステム。"""

from cogs.shared.visual.canvas import (
    draw_chip_stack,
    draw_diagonal_stripes,
    draw_divider,
    draw_gold_text,
    draw_luxury_frame,
    draw_panel,
    draw_pill,
    encode_png,
    load_sprite,
    luxury_backdrop,
    paste_alpha,
)
from cogs.shared.visual.cards import normalize_suit, paste_card_with_shadow, render_card_back, render_playing_card
from cogs.shared.visual.dice import dice_material_for_skin, render_die
from cogs.shared.visual.fonts import mincho, sanitize_text, sans, truncate_text
from cogs.shared.visual.theme import (
    TEIAI_NOIR,
    VELVET_CRIMSON,
    VELVET_EMERALD,
    BalanceTheme,
    Palette,
    balance_theme,
    palette_for_skin,
    skin_id_of,
)

__all__ = [
    "TEIAI_NOIR",
    "VELVET_CRIMSON",
    "VELVET_EMERALD",
    "BalanceTheme",
    "Palette",
    "balance_theme",
    "dice_material_for_skin",
    "draw_chip_stack",
    "draw_diagonal_stripes",
    "draw_divider",
    "draw_gold_text",
    "draw_luxury_frame",
    "draw_panel",
    "draw_pill",
    "encode_png",
    "load_sprite",
    "luxury_backdrop",
    "mincho",
    "normalize_suit",
    "palette_for_skin",
    "paste_alpha",
    "paste_card_with_shadow",
    "render_card_back",
    "render_die",
    "render_playing_card",
    "sanitize_text",
    "sans",
    "skin_id_of",
    "truncate_text",
]
