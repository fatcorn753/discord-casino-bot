"""調速機の画面。みんな向けの予告と、持ち主向けの判断の知らせ・様子。"""

import datetime
from collections.abc import Mapping

import discord

from cogs.shared import ui
from domain import governor
from domain.games import rtplevel
from domain.governor import Decision
from domain.ports.catalog_types.economy import GovernorLevelContract
from services.governor import GovernorStatus, Plan

HOW_TO_START = "本番にする: /運営 機能 調速機"
_WHY = {
    governor.TIGHTEN: "お金が増えすぎて値打ちが下がるのを防ぐため、少しだけ引き締めます。増え方が落ち着いたら、同じ決まりで戻します。",
    governor.LOOSEN: "お金の増え方が落ち着いたので、少しゆるめます。",
    governor.SHRINK_BACK: "もっと気軽に遊べるように、少しゆるめます。",
}


def monday(week: str) -> str:
    day = datetime.date.fromisoformat(week)
    return f"{day.month}/{day.day}（月）"


def change_lines(current: int, proposed: int, base_levels: Mapping[str, int]) -> list[str]:
    """段を変えると、何がいくつになるか。変わらないものは書かない。"""
    before, after = governor.LEVELS[current], governor.LEVELS[proposed]
    lines = []
    if before.interest != after.interest:
        lines.append(f"💰 帝愛信託の利息: ふだんの{before.interest:.0%} → **{after.interest:.0%}**")
    if before.living != after.living:
        lines.append(f"🏠 生活費: ふだんの{before.living:.0%} → **{after.living:.0%}**")
    if before.rtp != after.rtp:
        lines.append("🎰 100ペリカ賭けると、平均で戻る額")
        old, new = governor.shifted(base_levels, current), governor.shifted(base_levels, proposed)
        lines += [
            f"・{game}: 約{rtplevel.approx_rtp(game, old[game]) * 100:.1f} → "
            f"**約{rtplevel.approx_rtp(game, new[game]) * 100:.1f}**"
            for game in base_levels
        ]
    return lines


def notice_embed(plan: Plan) -> discord.Embed:
    """みんな向けの予告。"""
    lines = [_WHY[plan.reason], "", *change_lines(plan.current, plan.proposed, plan.base_levels)]
    e = ui.embed(f"🎚️ {monday(plan.week)} 0:00 からの調整", "\n".join(lines), ui.INFO)
    e.set_footer(text="全員同じです。決まりといまの数字は /help の「還元率と公平性」で見られます")
    return e


def _rate(growth: float | None) -> str:
    return "—" if growth is None else f"{growth:+.1%}"


def decision_embed(guild_name: str, plan: Plan, decision: Decision) -> discord.Embed:
    """持ち主向けの、今週の判断。"""
    lines = [
        f"地力の増え方（直近{governor.WEEKS}週の中央値）: **{_rate(plan.growth)}**",
        governor.REASON_TEXT[decision.reason],
    ]
    if plan.changed:
        applied = decision.step != plan.current
        head = f"{monday(plan.week)}から変わります（予告ずみ）" if applied else "動かすなら、こうします"
        lines += ["", f"**{head}**", *change_lines(plan.current, plan.proposed, plan.base_levels)]
    title = "調速機の判断" if plan.live else "調速機の案（お試し中なので、何も変えていません）"
    e = ui.embed(f"🎚️ {title}（{guild_name}）", "\n".join(lines), ui.INFO)
    e.set_footer(text="止める: /運営 機能 停止" if plan.live else HOW_TO_START)
    return e


def level_text(level: GovernorLevelContract) -> str:
    rtp = "標準" if level.rtp == 0 else f"{level.rtp:+d}段階"
    return f"信託の利息 {level.interest:.0%}・生活費 {level.living:.0%}・還元率 {rtp}"


def status_embed(guild_name: str, status: GovernorStatus, tz_hours: float) -> discord.Embed:
    """持ち主向けの、調速機の様子と最近の判断。"""
    tz = datetime.timezone(datetime.timedelta(hours=tz_hours))
    mode = (
        "▶️ 本番" if status.live else f"🧪 お試し（案は {status.trials} 回。{governor.TRIAL_WEEKS} 回から本番にできる）"
    )
    e = ui.embed(f"🎚️ 調速機（{guild_name}）", f"{mode}\nいま: {level_text(status.level)}", ui.INFO)
    if status.decisions:
        rows = []
        for d in status.decisions:
            at = datetime.datetime.fromtimestamp(d.starts_at, tz)
            step = f"段 {d.step:+d}" if d.step == d.proposed else f"段 {d.step:+d}（案 {d.proposed:+d}）"
            rows.append(f"{at.month}/{at.day}〜　{step}　地力 {_rate(d.growth)}　{governor.REASON_TEXT[d.reason]}")
        e.add_field(name="最近の判断（段は 0 がふだん、＋が引き締め）", value="\n".join(rows), inline=False)
    e.set_footer(text="止める: /運営 機能 停止" if status.live else HOW_TO_START)
    return e
