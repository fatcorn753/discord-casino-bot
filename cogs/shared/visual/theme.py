"""帝愛・地下カジノ共通のカラーパレットとスキン・身分テーマ定義。"""

from dataclasses import dataclass

RGBA = tuple[int, int, int, int]
RGB = tuple[int, int, int]


@dataclass(frozen=True)
class Palette:
    """盤面・筐体・カードの統一カラートークン。"""

    bg_center: RGB
    bg_edge: RGB
    panel_fill: RGBA
    panel_alt: RGBA
    gold_light: RGB
    gold: RGB
    gold_dark: RGB
    accent: RGB
    danger: RGB
    success: RGB
    text: RGB
    muted: RGB
    border: RGBA


@dataclass(frozen=True)
class BalanceTheme:
    """残高会員証カードの身分・装備カラー別テーマ。"""

    tier_label: str
    tier_sub: str
    bg_center: RGB
    bg_edge: RGB
    accent: RGB
    accent_light: RGB
    stripe_color: RGBA | None
    stamp_text: str | None
    panel_fill: RGBA
    gold_mode: bool


TEIAI_NOIR = Palette(
    bg_center=(34, 29, 25),
    bg_edge=(10, 9, 10),
    panel_fill=(19, 17, 19, 224),
    panel_alt=(28, 24, 23, 210),
    gold_light=(249, 230, 172),
    gold=(216, 174, 83),
    gold_dark=(138, 97, 28),
    accent=(216, 174, 83),
    danger=(214, 58, 76),
    success=(46, 186, 122),
    text=(245, 241, 230),
    muted=(179, 170, 152),
    border=(216, 174, 83, 195),
)

VELVET_EMERALD = Palette(
    bg_center=(20, 68, 52),
    bg_edge=(6, 22, 18),
    panel_fill=(11, 26, 21, 220),
    panel_alt=(18, 42, 34, 200),
    gold_light=(250, 232, 176),
    gold=(216, 174, 83),
    gold_dark=(132, 92, 26),
    accent=(216, 174, 83),
    danger=(220, 60, 74),
    success=(52, 211, 153),
    text=(245, 241, 230),
    muted=(178, 194, 184),
    border=(216, 174, 83, 205),
)

VELVET_CRIMSON = Palette(
    bg_center=(68, 18, 28),
    bg_edge=(16, 6, 9),
    panel_fill=(24, 10, 14, 226),
    panel_alt=(40, 14, 21, 208),
    gold_light=(250, 230, 170),
    gold=(216, 174, 83),
    gold_dark=(138, 94, 28),
    accent=(225, 76, 95),
    danger=(240, 68, 86),
    success=(56, 194, 132),
    text=(246, 240, 234),
    muted=(194, 172, 172),
    border=(216, 174, 83, 200),
)

KUROFUDA_NOIR = Palette(
    bg_center=(42, 24, 68),
    bg_edge=(12, 9, 18),
    panel_fill=(18, 13, 26, 228),
    panel_alt=(28, 19, 40, 212),
    gold_light=(249, 230, 172),
    gold=(216, 174, 83),
    gold_dark=(138, 97, 28),
    accent=(167, 139, 250),
    danger=(232, 72, 88),
    success=(52, 211, 153),
    text=(246, 242, 250),
    muted=(186, 176, 202),
    border=(167, 139, 250, 195),
)

MANHUNT_TACTICAL = Palette(
    bg_center=(52, 22, 24),
    bg_edge=(8, 7, 10),
    panel_fill=(14, 13, 16, 232),
    panel_alt=(24, 20, 22, 216),
    gold_light=(249, 230, 172),
    gold=(216, 174, 83),
    gold_dark=(138, 97, 28),
    accent=(224, 122, 95),
    danger=(251, 113, 133),
    success=(52, 211, 153),
    text=(245, 241, 230),
    muted=(186, 174, 166),
    border=(224, 122, 95, 195),
)

_SKIN_PALETTES: dict[str, Palette] = {
    "skin_vip": Palette(
        bg_center=(58, 18, 46),
        bg_edge=(14, 6, 16),
        panel_fill=(26, 11, 24, 228),
        panel_alt=(42, 18, 38, 212),
        gold_light=(248, 218, 232),
        gold=(214, 166, 192),
        gold_dark=(132, 66, 106),
        accent=(225, 86, 132),
        danger=(239, 68, 92),
        success=(192, 132, 252),
        text=(248, 240, 246),
        muted=(198, 172, 192),
        border=(214, 166, 192, 195),
    ),
    "skin_numa": Palette(
        bg_center=(18, 56, 46),
        bg_edge=(6, 18, 16),
        panel_fill=(10, 26, 22, 230),
        panel_alt=(18, 42, 34, 210),
        gold_light=(246, 230, 162),
        gold=(204, 170, 74),
        gold_dark=(110, 92, 26),
        accent=(52, 211, 153),
        danger=(225, 68, 76),
        success=(74, 222, 128),
        text=(238, 246, 240),
        muted=(154, 184, 172),
        border=(204, 170, 74, 200),
    ),
    "skin_gaishutsu": Palette(
        bg_center=(76, 44, 18),
        bg_edge=(22, 12, 8),
        panel_fill=(32, 18, 10, 226),
        panel_alt=(48, 28, 14, 208),
        gold_light=(254, 235, 168),
        gold=(238, 178, 64),
        gold_dark=(152, 92, 18),
        accent=(245, 158, 11),
        danger=(234, 88, 64),
        success=(74, 222, 128),
        text=(252, 246, 232),
        muted=(212, 188, 152),
        border=(238, 178, 64, 205),
    ),
    "skin_gaishutsu_pachinko": Palette(
        bg_center=(76, 44, 18),
        bg_edge=(22, 12, 8),
        panel_fill=(32, 18, 10, 226),
        panel_alt=(48, 28, 14, 208),
        gold_light=(254, 235, 168),
        gold=(238, 178, 64),
        gold_dark=(152, 92, 18),
        accent=(245, 158, 11),
        danger=(234, 88, 64),
        success=(74, 222, 128),
        text=(252, 246, 232),
        muted=(212, 188, 152),
        border=(238, 178, 64, 205),
    ),
    "skin_dopagaki": Palette(
        bg_center=(68, 22, 84),
        bg_edge=(14, 6, 28),
        panel_fill=(24, 10, 38, 232),
        panel_alt=(44, 16, 62, 214),
        gold_light=(255, 242, 150),
        gold=(255, 198, 52),
        gold_dark=(190, 92, 18),
        accent=(255, 79, 216),
        danger=(255, 45, 85),
        success=(0, 229, 255),
        text=(255, 250, 255),
        muted=(214, 194, 232),
        border=(255, 214, 90, 220),
    ),
    "skin_ikiri": Palette(
        bg_center=(24, 34, 82),
        bg_edge=(10, 10, 26),
        panel_fill=(14, 18, 42, 228),
        panel_alt=(24, 30, 66, 210),
        gold_light=(255, 240, 130),
        gold=(255, 210, 56),
        gold_dark=(162, 108, 14),
        accent=(51, 225, 255),
        danger=(255, 47, 179),
        success=(51, 225, 255),
        text=(244, 248, 255),
        muted=(172, 190, 224),
        border=(51, 225, 255, 195),
    ),
    "skin_meme": Palette(
        bg_center=(28, 54, 32),
        bg_edge=(10, 16, 12),
        panel_fill=(16, 28, 18, 226),
        panel_alt=(24, 44, 26, 210),
        gold_light=(250, 238, 154),
        gold=(220, 194, 72),
        gold_dark=(130, 104, 22),
        accent=(74, 222, 128),
        danger=(248, 113, 113),
        success=(74, 222, 128),
        text=(244, 250, 242),
        muted=(172, 198, 174),
        border=(220, 194, 72, 195),
    ),
    "skin_gold_dice": Palette(
        bg_center=(68, 50, 18),
        bg_edge=(18, 13, 6),
        panel_fill=(28, 21, 10, 226),
        panel_alt=(44, 32, 14, 210),
        gold_light=(255, 242, 184),
        gold=(232, 186, 72),
        gold_dark=(142, 98, 22),
        accent=(246, 206, 98),
        danger=(225, 68, 76),
        success=(74, 222, 128),
        text=(252, 246, 232),
        muted=(208, 190, 152),
        border=(232, 186, 72, 215),
    ),
    "skin_glass_dice": VELVET_CRIMSON,
    "skin_kuro": Palette(
        bg_center=(32, 34, 40),
        bg_edge=(9, 10, 13),
        panel_fill=(16, 17, 22, 232),
        panel_alt=(26, 28, 35, 214),
        gold_light=(238, 242, 248),
        gold=(194, 200, 212),
        gold_dark=(104, 112, 126),
        accent=(212, 176, 96),
        danger=(224, 62, 78),
        success=(62, 196, 136),
        text=(244, 246, 250),
        muted=(168, 174, 186),
        border=(194, 200, 212, 185),
    ),
}

# 季節演出（catalogs/skins.yaml の seasons）の色。item_id の先頭で引く（5ゲームで同じ色を使う）
_SEASON_PALETTES: dict[str, Palette] = {}


def skin_id_of(skin: object) -> str | None:
    """スキンオブジェクトから item_id を安全に取得する。"""
    if skin is None:
        return None
    item_id = getattr(skin, "item_id", None)
    return str(item_id) if item_id else None


def own_palette(skin_id: str) -> Palette | None:
    """そのスキンのために決めた色（決めていなければ None）。"""
    season = next((p for prefix, p in _SEASON_PALETTES.items() if skin_id.startswith(prefix)), None)
    return season or _SKIN_PALETTES.get(skin_id)


def palette_for_skin(skin_id: str | None, *, default: Palette = TEIAI_NOIR) -> Palette:
    """装備スキン ID に応じたカラーパレットを返す。"""
    return (own_palette(skin_id) if skin_id else None) or default


def _rgb_from_int(color: int) -> RGB:
    return ((color >> 16) & 0xFF, (color >> 8) & 0xFF, color & 0xFF)


def _mix(a: RGB, b: RGB, ratio: float) -> RGB:
    t = max(0.0, min(1.0, ratio))
    return (
        int(a[0] + (b[0] - a[0]) * t),
        int(a[1] + (b[1] - a[1]) * t),
        int(a[2] + (b[2] - a[2]) * t),
    )


def balance_theme(status: str, card_color: int | None) -> BalanceTheme:
    """残高カードの身分と装備カード色から会員証テーマを構築する。"""
    if status == "bankrupt":
        return BalanceTheme(
            tier_label="破産者・差押対象",
            tier_sub="DEFAULTED / SEIZED",
            bg_center=(52, 20, 24),
            bg_edge=(14, 11, 13),
            accent=(225, 58, 72),
            accent_light=(252, 165, 165),
            stripe_color=(210, 38, 56, 36),
            stamp_text="差押",
            panel_fill=(20, 12, 15, 224),
            gold_mode=False,
        )
    if status == "underground":
        return BalanceTheme(
            tier_label="地下労働者",
            tier_sub="UNDERGROUND DEBTOR",
            bg_center=(54, 34, 24),
            bg_edge=(13, 12, 15),
            accent=(234, 118, 52),
            accent_light=(253, 198, 138),
            stripe_color=(234, 118, 52, 26),
            stamp_text=None,
            panel_fill=(22, 16, 15, 224),
            gold_mode=False,
        )
    if status == "wealthy":
        accent = _rgb_from_int(card_color) if card_color is not None else (228, 188, 92)
        return BalanceTheme(
            tier_label="帝愛インペリアル",
            tier_sub="IMPERIAL BLACK CARD",
            bg_center=_mix((44, 35, 20), accent, 0.16),
            bg_edge=(8, 8, 10),
            accent=_mix(accent, (236, 198, 104), 0.55),
            accent_light=(255, 242, 194),
            stripe_color=None,
            stamp_text=None,
            panel_fill=(16, 14, 12, 228),
            gold_mode=True,
        )
    # katagi (一般会員)
    if card_color is not None:
        base = _rgb_from_int(card_color)
        return BalanceTheme(
            tier_label="帝愛メンバー",
            tier_sub="UNDERGROUND MEMBER",
            bg_center=_mix((28, 30, 36), base, 0.28),
            bg_edge=(9, 10, 13),
            accent=_mix(base, (226, 194, 118), 0.35),
            accent_light=_mix(base, (255, 248, 224), 0.55),
            stripe_color=None,
            stamp_text=None,
            panel_fill=(16, 17, 22, 226),
            gold_mode=False,
        )
    return BalanceTheme(
        tier_label="帝愛メンバー",
        tier_sub="UNDERGROUND MEMBER",
        bg_center=(36, 31, 25),
        bg_edge=(10, 10, 12),
        accent=(216, 174, 83),
        accent_light=(249, 232, 178),
        stripe_color=None,
        stamp_text=None,
        panel_fill=(18, 16, 18, 226),
        gold_mode=True,
    )
