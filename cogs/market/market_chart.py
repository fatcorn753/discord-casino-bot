"""証券（/証券 市況）専用の高視認性 PNG チャート描画（単一銘柄チャート + 4銘柄一覧ミニチャート）。"""

import datetime
import io
from collections.abc import Mapping, Sequence

from PIL import Image, ImageDraw

from cogs.market.fund_chart import _BG, _CARD, _DOWN, _GRID, _MUTED, _TEXT, _UP, _draw_curve, _font
from domain import market

_W, _H = 960, 480
_SUM_W, _SUM_H = 960, 440


def _fmt_ts(ts: float, period_key: str, tz_hours: float) -> str:
    tz = datetime.timezone(datetime.timedelta(hours=tz_hours))
    dt = datetime.datetime.fromtimestamp(ts, tz=tz)
    return dt.strftime("%H:%M") if period_key in ("1h", "6h", "24h") else dt.strftime("%m/%d")


def render_market_chart(
    symbol: str,
    period: str,
    hist: Sequence[tuple[float, float, int]],
    *,
    tz_hours: float = 9.0,
) -> bytes | None:
    """単一銘柄の高解像度ダークテーマ PNG チャートを生成する。データが無ければ None。"""
    if not hist:
        return None
    prices = [float(p) for _, p, _ in hist]
    s = market.summary(prices)
    if s is None:
        return None

    sym = market.BY_KEY[symbol]
    period_label = market.PERIODS[period][0]
    chg = float(s["change"])
    accent = _UP if chg >= 0 else _DOWN

    img = Image.new("RGBA", (_W, _H), _BG)
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([(16, 16), (_W - 16, _H - 16)], radius=18, fill=_CARD)

    # ヘッダー左: 銘柄名・高値/安値
    draw.text((36, 26), f"{sym.name}（{period_label}）", font=_font(27, bold=True), fill=_TEXT)
    hl = f"高値 {market.fmt(s['high'])}   |   安値 {market.fmt(s['low'])}"
    draw.text((36, 66), hl, font=_font(15), fill=_MUTED)

    # ヘッダー右: 現在価格・騰落率
    last_str = market.pel(s["last"])
    f_last = _font(32, bold=True)
    lw = draw.textlength(last_str, font=f_last)
    draw.text((_W - 36 - lw, 22), last_str, font=f_last, fill=_TEXT)

    arrow = "▲" if chg >= 0 else "▼"
    chg_str = f"{chg:+.2f}% {arrow}"
    f_chg = _font(17, bold=True)
    cw = draw.textlength(chg_str, font=f_chg)
    draw.text((_W - 36 - cw, 64), chg_str, font=f_chg, fill=accent)

    # プロット領域
    x0, x1, y0, y1 = 96, _W - 36, 112, _H - 54
    lo, hi = min(prices), max(prices)
    pad = max(1.0, (hi - lo) * 0.14)
    lo_y, hi_y = max(0.0, lo - pad), hi + pad
    span_y = max(1.0, hi_y - lo_y)

    f_axis = _font(13)
    for i in range(5):
        frac = i / 4.0
        yy = int(y1 - frac * (y1 - y0))
        val = lo_y + frac * span_y
        draw.line([(x0, yy), (x1, yy)], fill=_GRID, width=1)
        lbl = f"{val:,.0f}"
        tw = draw.textlength(lbl, font=f_axis)
        draw.text((x0 - 10 - tw, yy - 8), lbl, font=f_axis, fill=_MUTED)

    n = len(hist)
    if n == 1:
        pts = [((x0 + x1) / 2.0, y1 - (prices[0] - lo_y) / span_y * (y1 - y0))]
    else:
        t0, t1 = float(hist[0][0]), float(hist[-1][0])
        t_span = max(1.0, t1 - t0)
        pts = [
            (x0 + (float(ts) - t0) / t_span * (x1 - x0), y1 - (float(p) - lo_y) / span_y * (y1 - y0))
            for ts, p, _ in hist
        ]
    _draw_curve(img, draw, pts, accent, y1)

    idxs = [0, n // 2, n - 1] if n >= 3 else ([0, n - 1] if n == 2 else [0])
    for idx in dict.fromkeys(idxs):
        lbl = _fmt_ts(float(hist[idx][0]), period, tz_hours)
        px = pts[idx][0]
        tw = draw.textlength(lbl, font=f_axis)
        tx = max(float(x0), min(float(x1) - tw, px - tw / 2.0))
        draw.text((int(tx), y1 + 10), lbl, font=f_axis, fill=_MUTED)

    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def render_market_summary_chart(
    hist_24h: Mapping[str, Sequence[tuple[float, float, int]]],
    latest: Mapping[str, float],
) -> bytes | None:
    """4銘柄の24時間ミニチャートを 2x2 グリッドで一覧表示する PNG を生成する。"""
    if not any(hist_24h.get(s.key) for s in market.SYMBOLS):
        return None

    img = Image.new("RGBA", (_SUM_W, _SUM_H), _BG)
    draw = ImageDraw.Draw(img)

    pad_outer, gap = 16, 14
    card_w = (_SUM_W - pad_outer * 2 - gap) // 2
    card_h = (_SUM_H - pad_outer * 2 - gap) // 2

    for idx, sym in enumerate(market.SYMBOLS[:4]):
        col, row = idx % 2, idx // 2
        cx0 = pad_outer + col * (card_w + gap)
        cy0 = pad_outer + row * (card_h + gap)
        cx1, cy1 = cx0 + card_w, cy0 + card_h
        draw.rounded_rectangle([(cx0, cy0), (cx1, cy1)], radius=14, fill=_CARD)

        rows = hist_24h.get(sym.key) or ()
        prices = [float(p) for _, p, _ in rows]
        cur = float(latest.get(sym.key, prices[-1] if prices else sym.start))
        s = market.summary(prices) if prices else None
        chg = float(s["change"]) if s is not None else 0.0
        accent = _UP if chg >= 0 else _DOWN

        draw.text((cx0 + 18, cy0 + 14), sym.name, font=_font(20, bold=True), fill=_TEXT)
        price_str = market.pel(cur)
        f_p = _font(22, bold=True)
        pw = draw.textlength(price_str, font=f_p)
        draw.text((cx1 - 18 - pw, cy0 + 12), price_str, font=f_p, fill=_TEXT)

        arrow = "▲" if chg >= 0 else "▼"
        chg_str = f"24h {chg:+.2f}% {arrow}"
        f_c = _font(14, bold=True)
        cw = draw.textlength(chg_str, font=f_c)
        draw.text((cx1 - 18 - cw, cy0 + 42), chg_str, font=f_c, fill=accent)

        if not prices:
            continue
        px0, px1 = cx0 + 18, cx1 - 18
        py0, py1 = cy0 + 68, cy1 - 18
        lo, hi = min(prices), max(prices)
        span = max(1.0, (hi - lo) * 1.2)
        base = lo - (hi - lo) * 0.1
        n = len(prices)
        if n == 1:
            pts = [((px0 + px1) / 2.0, (py0 + py1) / 2.0)]
        else:
            pts = [
                (px0 + i / (n - 1) * (px1 - px0), py1 - (p - base) / span * (py1 - py0)) for i, p in enumerate(prices)
            ]
        draw.line([(px0, py1), (px1, py1)], fill=_GRID, width=1)
        _draw_curve(img, draw, pts, accent, py1)

    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()
