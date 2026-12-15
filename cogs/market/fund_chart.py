"""投資信託ファンド専用の高視認性 PNG チャート描画（Pillow）。"""

import datetime
import io
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from domain import fund as fund_mod
from domain.ports.contracts import FundDetail

_W, _H = 960, 540
_BG = (30, 31, 34, 255)
_CARD = (43, 45, 49, 255)
_GRID = (62, 65, 73, 255)
_TEXT = (242, 243, 245, 255)
_MUTED = (176, 181, 189, 255)
_UP = (35, 165, 90, 255)
_DOWN = (242, 63, 67, 255)
_AVG_LINE = (254, 231, 92, 255)

_ASSET_COLORS: dict[str, tuple[int, int, int, int]] = {
    "cs": (168, 85, 247, 255),
    "teio": (59, 130, 246, 255),
    "numa": (249, 115, 22, 255),
    "gold": (234, 179, 8, 255),
    "cash": (100, 116, 139, 255),
}
_ASSET_SHORT: dict[str, str] = {
    "cs": "CS",
    "teio": "TEIO",
    "numa": "NUMA",
    "gold": "GOLD",
    "cash": "現金",
}

_FONT_DIR = Path(__file__).resolve().parents[2] / "assets" / "fonts"


@lru_cache(maxsize=16)
def _font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    filename = "MPLUS1p-Bold.ttf" if bold else "MPLUS1p-Regular.ttf"
    path = _FONT_DIR / filename
    if path.exists():
        return ImageFont.truetype(str(path), size)
    return ImageFont.load_default()


def _format_ts(ts: float, period_key: str, tz_hours: float) -> str:
    tz = datetime.timezone(datetime.timedelta(hours=tz_hours))
    dt = datetime.datetime.fromtimestamp(ts, tz=tz)
    return dt.strftime("%H:%M") if period_key == "24h" else dt.strftime("%m/%d")


def _draw_dashed_line(
    draw: ImageDraw.ImageDraw, x0: int, x1: int, y: int, color: tuple[int, int, int, int], dash: int = 8, gap: int = 6
) -> None:
    x = x0
    while x < x1:
        draw.line([(x, y), (min(x + dash, x1), y)], fill=color, width=2)
        x += dash + gap


def _draw_curve(
    img: Image.Image,
    draw: ImageDraw.ImageDraw,
    pts: list[tuple[float, float]],
    accent: tuple[int, int, int, int],
    plot_bottom: int,
) -> None:
    if len(pts) < 2:
        x, y = pts[0]
        draw.ellipse([(x - 5, y - 5), (x + 5, y + 5)], fill=accent)
        return
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    poly = [(pts[0][0], float(plot_bottom)), *pts, (pts[-1][0], float(plot_bottom))]
    odraw.polygon(poly, fill=(accent[0], accent[1], accent[2], 42))
    img.alpha_composite(overlay)
    draw.line(pts, fill=accent, width=4, joint="curve")
    lx, ly = pts[-1]
    draw.ellipse([(lx - 7, ly - 7), (lx + 7, ly + 7)], fill=(accent[0], accent[1], accent[2], 100))
    draw.ellipse([(lx - 4, ly - 4), (lx + 4, ly + 4)], fill=accent)


def _draw_composition(draw: ImageDraw.ImageDraw, detail: FundDetail) -> None:
    summary = detail["summary"]
    weights = summary["weights"]
    bar_x0, bar_x1, bar_y0, bar_y1 = 36, _W - 36, 424, 444
    bar_w = bar_x1 - bar_x0
    draw.rounded_rectangle([(bar_x0, bar_y0), (bar_x1, bar_y1)], radius=8, fill=_GRID)
    cursor = float(bar_x0)
    for key in fund_mod.ASSET_KEYS:
        w = max(0.0, float(weights.get(key, 0.0)))
        if w <= 0.005:
            continue
        seg = bar_w * w
        x_end = min(float(bar_x1), cursor + seg)
        draw.rectangle([(int(cursor), bar_y0), (int(x_end), bar_y1)], fill=_ASSET_COLORS[key])
        cursor = x_end

    # 凡例
    lx, ly = 36, 454
    f_leg = _font(14, bold=True)
    for key in fund_mod.ASSET_KEYS:
        pct = round(float(weights.get(key, 0.0)) * 100)
        label = f"{_ASSET_SHORT[key]} {pct}%"
        draw.ellipse([(lx, ly + 4), (lx + 10, ly + 14)], fill=_ASSET_COLORS[key])
        draw.text((lx + 15, ly), label, font=f_leg, fill=_TEXT)
        lx += int(draw.textlength(label, font=f_leg)) + 32

    # 社長コメント / 報酬ライン
    comment = summary["comment"]
    fee_line = f"信託報酬 {summary['mgmt_fee'] * 100:.2f}%/日 ・ 成功報酬 {summary['perf_fee'] * 100:.0f}%"
    bottom_text = f"💬 {comment}" if comment else fee_line
    if len(bottom_text) > 54:
        bottom_text = bottom_text[:53] + "…"
    draw.text((36, 486), bottom_text, font=_font(15), fill=_MUTED)


def render_fund_chart(
    detail: FundDetail,
    *,
    owner_name: str,
    period_key: str = "24h",
    tz_hours: float = 9.0,
) -> bytes:
    """FundDetail からダークテーマ高解像度 PNG チャートのバイト列を生成する。"""
    img = Image.new("RGBA", (_W, _H), _BG)
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([(16, 16), (_W - 16, _H - 16)], radius=18, fill=_CARD)

    summary = detail["summary"]
    chg = detail["period_change_pct"]
    accent = _UP if chg >= 0 else _DOWN
    period_label = fund_mod.PERIODS.get(period_key, ("24時間", 86400))[0]

    # ヘッダー左: 社名・社長・AUM
    draw.text((36, 28), f"📈 {summary['name']}", font=_font(27, bold=True), fill=_TEXT)
    sub = f"社長: {owner_name[:14]}   |   純資産 {summary['aum']:,} P   |   投資家 {summary['investors']}人"
    draw.text((36, 68), sub, font=_font(15), fill=_MUTED)

    # ヘッダー右: 現在基準価額 + 期間騰落率
    nav_str = f"{summary['nav']:,.1f} P"
    f_nav = _font(32, bold=True)
    nav_w = draw.textlength(nav_str, font=f_nav)
    draw.text((_W - 36 - nav_w, 24), nav_str, font=f_nav, fill=_TEXT)

    arrow = "▲" if chg >= 0 else "▼"
    chg_str = f"{period_label} {chg:+.2f}% {arrow}"
    f_chg = _font(16, bold=True)
    chg_w = draw.textlength(chg_str, font=f_chg)
    draw.text((_W - 36 - chg_w, 66), chg_str, font=f_chg, fill=accent)

    # プロット領域
    x0, x1, y0, y1 = 96, _W - 36, 114, 380
    history = detail["history"] or [(0.0, summary["nav"])]
    navs = [v for _, v in history]
    avg_cost = detail["viewer_avg_cost"]
    if avg_cost > 0:
        navs.append(avg_cost)
    lo, hi = min(navs), max(navs)
    pad = max(10.0, (hi - lo) * 0.14)
    lo_y, hi_y = max(0.0, lo - pad), hi + pad
    span_y = max(1.0, hi_y - lo_y)

    # 横グリッドと Y 軸ラベル
    f_axis = _font(13)
    for i in range(5):
        frac = i / 4.0
        yy = int(y1 - frac * (y1 - y0))
        val = lo_y + frac * span_y
        draw.line([(x0, yy), (x1, yy)], fill=_GRID, width=1)
        lbl = f"{val:,.0f}"
        lw = draw.textlength(lbl, font=f_axis)
        draw.text((x0 - 10 - lw, yy - 8), lbl, font=f_axis, fill=_MUTED)

    # 折れ線座標
    n = len(history)
    if n == 1:
        pts = [((x0 + x1) / 2.0, y1 - (history[0][1] - lo_y) / span_y * (y1 - y0))]
    else:
        t0, t1 = history[0][0], history[-1][0]
        t_span = max(1.0, t1 - t0)
        pts = [(x0 + (ts - t0) / t_span * (x1 - x0), y1 - (val - lo_y) / span_y * (y1 - y0)) for ts, val in history]
    _draw_curve(img, draw, pts, accent, y1)

    # 本人の平均取得単価ライン
    if avg_cost > 0:
        ay = int(y1 - (avg_cost - lo_y) / span_y * (y1 - y0))
        _draw_dashed_line(draw, x0, x1, ay, _AVG_LINE)
        tag = f"平均取得 {avg_cost:,.0f}P"
        tw = draw.textlength(tag, font=f_axis)
        draw.rounded_rectangle([(x0 + 8, ay - 22), (x0 + 20 + tw, ay - 2)], radius=6, fill=(45, 42, 24, 230))
        draw.text((x0 + 14, ay - 20), tag, font=f_axis, fill=_AVG_LINE)

    # X 軸ラベル（開始・中間・最新）
    idxs = [0, n // 2, n - 1] if n >= 3 else ([0, n - 1] if n == 2 else [0])
    for idx in dict.fromkeys(idxs):
        lbl = _format_ts(history[idx][0], period_key, tz_hours)
        px = pts[idx][0]
        tw = draw.textlength(lbl, font=f_axis)
        tx = max(float(x0), min(float(x1) - tw, px - tw / 2.0))
        draw.text((int(tx), y1 + 8), lbl, font=f_axis, fill=_MUTED)

    _draw_composition(draw, detail)

    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()
