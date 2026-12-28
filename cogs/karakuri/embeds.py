"""からくり（自動運営）の画面。みんな向けの週報と、持ち主向けの日誌・見張りの知らせ。"""

import discord

from cogs.shared import ui
from domain import karakuri, weekly
from domain.karakuri import Alert, WeekRecord
from services.karakuri import WeekReport

POPULAR = 3  # 週報に載せる、よく遊ばれたゲームの数
GAME_LINES = 10
SOURCE_LINES = 8
ALERT_LINES = 20


def public_embed(report: WeekReport) -> discord.Embed:
    """みんな向けの週報。金額や個人の成績は出さない（順位は週間ランキングが出す）。"""
    popular = [g for g in report.measure.games if g.plays > 0][:POPULAR]
    lines = [
        f"**{report.record.players}人**が、あわせて **{report.record.plays:,}回** 遊びました。",
        "",
        "**よく遊ばれたゲーム**",
        *(f"{ui.MEDALS[rank]} {g.game} — {g.plays:,}回" for rank, g in enumerate(popular, 1)),
    ]
    return ui.embed(f"📜 先週のカジノ（{weekly.week_label(report.record.week)}）", "\n".join(lines), ui.INFO)


def _rate(value: float | None) -> str:
    return "—" if value is None else f"{value:+.1%}"


def _supply_text(r: WeekRecord) -> str:
    return (
        f"{r.supply_start:,} → **{r.supply_end:,}**（{r.net:+,}）\n"
        f"・地力 **{r.structural:+,}**（{_rate(r.growth)}／目標 {karakuri.TARGET_GROWTH:+.0%}）\n"
        f"・運 {r.luck:+,}\n"
        f"・投資や貸し借りなど {r.other:+,}\n"
        f"→ {karakuri.verdict(r.growth)}"
    )


def owner_embed(guild_name: str, report: WeekReport, title: str, history: list[WeekRecord]) -> discord.Embed:
    """持ち主向けの日誌。history は新しい順の、締めた週の記録。"""
    r, m = report.record, report.measure
    e = ui.embed(f"⚙️ {title}（{guild_name}）", f"遊んだ人 **{r.players}人**　ゲーム **{r.plays:,}回**", ui.INFO)
    e.add_field(name="お金の総量", value=_supply_text(r), inline=False)
    if m.sources:
        rows = [f"{s.net:+,}　{karakuri.source_label(s.kind)}" for s in m.sources[:SOURCE_LINES]]
        e.add_field(name="ゲーム以外の出入り（大きい順）", value="\n".join(rows), inline=False)
    if m.games:
        rows = [f"{g.game}: {g.plays:,}回　理論 {g.expected:+,}　実際 {g.actual:+,}" for g in m.games[:GAME_LINES]]
        e.add_field(name="ゲーム（プレイヤーから見た増減）", value="\n".join(rows), inline=False)
    if history:
        rows = [f"{weekly.week_label(h.week)}　地力 {_rate(h.growth)}　{h.players}人　{h.plays:,}回" for h in history]
        e.add_field(name="これまでの週", value="\n".join(rows), inline=False)
    e.set_footer(text="いまは測るだけで、還元率・利息・生活費は動かしません ｜ 止める: /運営 機能 停止")
    return e


def alerts_embed(guild_name: str, alerts: list[Alert]) -> discord.Embed:
    e = ui.embed(
        f"👀 見張りからの知らせ（{guild_name}）", "\n".join(f"・{a.text}" for a in alerts[:ALERT_LINES]), ui.WARN
    )
    e.set_footer(text="同じ内容は、その週のうちは 1 度だけ知らせます")
    return e
