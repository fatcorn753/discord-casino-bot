"""投資信託ファンドの Embed・チャート添付ファイル生成（cogs/market/fund_views.py から利用）。"""

import io

import discord

from cogs.company.pick import owner_name
from cogs.market.fund_chart import render_fund_chart
from cogs.shared import ui
from domain import fund as fund_mod
from domain.ports.contracts import FundDetail


def fund_embed(
    detail: FundDetail,
    *,
    guild: discord.Guild | None,
    period_key: str,
    include_personal: bool = True,
    show_portfolio: bool = False,
) -> discord.Embed:
    s = detail["summary"]
    chg = detail["period_change_pct"]
    period_lbl = fund_mod.PERIODS.get(period_key, ("24時間", 86400))[0]
    color = ui.OK if chg >= 0 else ui.ERROR
    embed = ui.embed(f"📈 {s['name']}", f"社長: <@{s['owner_id']}>（{owner_name(guild, s['owner_id'])}）", color)
    embed.add_field(name="基準価額（1口）", value=f"**{s['nav']:,.1f} P**\n{period_lbl} `{chg:+.2f}%`")
    embed.add_field(name="純資産総額（AUM）", value=f"**{s['aum']:,} P**\n投資家 `{s['investors']}人`")
    embed.add_field(
        name="報酬",
        value=f"信託 `{s['mgmt_fee'] * 100:.2f}%/日`\n成功 `{s['perf_fee'] * 100:.0f}%`",
    )
    if show_portfolio:
        aum = max(1, s["aum"])
        cash_val = int(detail["cash"])
        p_lines = [f"・**現金（運用待機）**: `{cash_val:,} P`（{s['weights'].get('cash', 0) * 100:.1f}%）"]
        for sym in fund_mod.SYMBOLS:
            w = s["weights"].get(sym, 0.0)
            val = int(aum * w)
            p_lines.append(f"・**{fund_mod.ASSET_LABELS[sym]}**: `{val:,} P`（{w * 100:.1f}%）")
        embed.add_field(name="📦 ファンド内の資産内訳", value="\n".join(p_lines), inline=False)
    if include_personal and (detail["viewer_units"] > 1e-6 or detail["viewer_sip_amount"] > 0):
        parts: list[str] = []
        if detail["viewer_units"] > 1e-6:
            pnl = detail["viewer_pnl"]
            sign = "+" if pnl >= 0 else ""
            parts.append(
                f"**{detail['viewer_units']:.2f}口**（評価額 **{detail['viewer_value']:,} P**）\n"
                f"平均取得 `{detail['viewer_avg_cost']:,.1f} P` / 損益 `{sign}{pnl:,} P`"
            )
        if detail["viewer_sip_amount"] > 0:
            parts.append(f"📅 毎日積立中（NISA枠）: **{detail['viewer_sip_amount']:,} P/日**（スプレッド無料）")
        embed.add_field(name="あなたの保有・積立", value="\n".join(parts), inline=False)
    if s["comment"]:
        embed.add_field(name="💬 社長コメント", value=s["comment"], inline=False)
    embed.set_image(url="attachment://fund_chart.png")
    return embed


def chart_file(detail: FundDetail, guild: discord.Guild | None, period_key: str, tz_hours: float) -> discord.File:
    png = render_fund_chart(
        detail,
        owner_name=owner_name(guild, detail["summary"]["owner_id"]),
        period_key=period_key,
        tz_hours=tz_hours,
    )
    return discord.File(io.BytesIO(png), filename="fund_chart.png")


def detail_for_public(detail: FundDetail) -> FundDetail:
    return {
        **detail,
        "viewer_units": 0.0,
        "viewer_avg_cost": 0.0,
        "viewer_value": 0,
        "viewer_pnl": 0,
        "viewer_sip_amount": 0,
    }
