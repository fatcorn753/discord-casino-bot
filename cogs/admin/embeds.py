"""運営コマンド（`/運営`）が出す埋め込みの組み立て。Discord への送受信はしない。"""

import datetime
from collections.abc import Sequence
from typing import Any

import discord

from cogs.admin.texts import (
    ANNOUNCE_TITLE as ANNOUNCE_TITLE,
)
from cogs.admin.texts import (
    LEVEL_NAME as LEVEL_NAME,
)
from cogs.admin.texts import (
    OMEN_NAME as OMEN_NAME,
)
from cogs.admin.texts import (
    TIER_NAME as TIER_NAME,
)
from cogs.shared import ui
from domain import approval
from domain import labor as lab
from domain.duration import format_minutes
from domain.games import pachinko, rtplevel
from domain.ports.contracts import LaborClickReport, LaborClickReportRow, PachinkoStats

MAX_IMAGE_BYTES = ui.MAX_IMAGE_BYTES


def announce_embed(title: str, body: str, filename: str = "") -> discord.Embed:
    """お知らせの見た目。画像があれば、添付ファイルを埋め込みの中に出す。"""
    e = ui.embed(title or ANNOUNCE_TITLE, body, ui.GOLD)
    if filename:
        e.set_image(url=f"attachment://{filename}")
    return e


def bulk_preview_lines(quizzes: list) -> str:
    lines = []
    for i, q in enumerate(quizzes, start=1):
        text = q["question"].replace("\n", " ")
        lines.append(
            f"`{i:>2}.` {text[:40]}{'…' if len(text) > 40 else ''}　正解「{q['choices'][0][:20]}」　{q['reward']:,}ペリカ　"
            + (format_minutes(q["minutes"]) if q["minutes"] else "無期限")
        )
    return "\n".join(lines)


SMALL_SAMPLE = 100  # これより少ない回転数の行には「参考」を付ける（当たり率がまだ安定しないため）


def pachinko_stats_embed(data: PachinkoStats, scope: str) -> discord.Embed:
    """設計した数字と、実際の記録を並べる（セット全体と、予告・リーチごとの回転）。"""
    sets, hit_sets, bet, back, balls, starts, chain_max = data["sets"]
    if not sets:
        return ui.embed(f"🎰 パチンコ統計（{scope}）", "まだ記録がありません。", ui.INFO)
    spins, spin_hits = data["spins"]

    def rows(group: dict[str, tuple[int, int]], names: dict, designed: dict) -> str:
        lines = []
        for key, name in names.items():
            n, h = group.get(key, (0, 0))
            actual = f"{h / n:.1%}" if n else "—"
            lines.append(
                f"{name}: {n:,}回転　実績 **{actual}** ／ 設計 {designed[key]:.1%}"
                + ("（参考）" if n < SMALL_SAMPLE else "")
            )
        return "\n".join(lines)

    per_set_design = pachinko.BALLS_PER_SET * pachinko.P_START
    e = ui.embed(
        f"🎰 パチンコ統計（{scope}）",
        f"{sets:,}セット（{balls:,}発）　スタート入賞: 1セットあたり 実績 **{starts / sets:.2f}回** ／ 設計 {per_set_design:.2f}回\n"
        f"当たったセット: 実績 **{hit_sets / sets:.1%}** ／ 設計 {pachinko.hit_rate():.1%}\n"
        f"還元率: 実績 **{back / bet:.1%}** ／ 設計 {pachinko.rtp():.1%}（賭け金 {ui.pelica(bet)}）　最大連チャン {chain_max}連\n"
        f"1回転の当たり率: 実績 **{spin_hits / spins:.2%}** ／ 設計 {pachinko.mean_hit_prob():.2%}（{spins:,}回転）",
        ui.INFO,
    )
    e.add_field(
        name="予告の色ごとの当たり率（1回転あたり）",
        value=rows(data["omen"], OMEN_NAME, pachinko.hit_rate_by_omen()),
        inline=False,
    )
    e.add_field(
        name="リーチの格ごとの当たり率（1回転あたり）",
        value=rows(data["tier"], TIER_NAME, pachinko.hit_rate_by_tier()),
        inline=False,
    )
    e.set_footer(
        text=f"{SMALL_SAMPLE}回転に満たない行は参考値です。還元率は連チャンの偏りで大きくぶれます（還元率レベルをかける前の数字です）"
    )
    return e


def rtp_table_embed(levels: dict, title: str, shift: int = 0) -> discord.Embed:
    """ゲームごとの、いまのレベルと、還元率の目安。"""
    lines = []
    for game in rtplevel.GAMES:
        level = levels[game]
        shown = rtplevel.approx_rtp(game, level)
        mark = "" if level == rtplevel.DEFAULT_LEVEL else "　⚠️ 標準から変更中"
        extra = (
            "（赤・黒などの目安。数字賭けは別）"
            if game == "ルーレット"
            else ("（目安）" if game in ("チンチロ", "ブラックジャック") else "")
        )
        lines.append(f"**{game}**　レベル **{level}**（{LEVEL_NAME[level]}）　還元率 約{shown:.1%}{extra}{mark}")
    if shift:
        lines += ["", f"🎚️ からくりの調速機が、全ゲームを {shift:+d} 段階動かしています（上は、動かしたあとの値）"]
    e = ui.embed(title, "\n".join(lines), ui.INFO)
    e.set_footer(
        text="レベル1〜6。3が標準。1段階で還元率が約4ポイント動きます。勝ち分だけが増減します（/help の還元率のページにも反映されます）"
    )
    return e


def click_history_embed(name: str, report: LaborClickReport, tz_hours: float, hours: int) -> discord.Embed:
    """「働く」を押した記録（1時間ごと）。自動操作の疑いを、持ち主が見て判断するための数字。決めつけはしない。"""
    tz = datetime.timezone(datetime.timedelta(hours=tz_hours))
    rows = report["rows"]
    if not rows:
        return ui.embed(f"🕵️ {name} の「働く」の記録", f"過去{hours}時間に、押した記録はありません。", ui.INFO)

    def is_mech(r: LaborClickReportRow) -> bool:
        return r["clicks"] >= lab.MECH_MIN_CLICKS and r["cv"] is not None and r["cv"] < lab.MECH_CV_MAX

    mech = sum(1 for r in rows if is_mech(r))
    lines = [
        f"押した回数 **{report['clicks']:,}回**　稼ぎ **{report['pay']:,}ペリカ**",
        f"押した時間 **{report['active_hours']}時間**（過去{hours}時間のうち）　休まず押し続けた最長 **{report['longest_run']}時間**",
        f"押す間隔が機械的に規則正しい時間（{lab.MECH_MIN_CLICKS}回以上・ばらつき {lab.MECH_CV_MAX} 未満）: **{mech}時間**",
        f"（これが **{lab.SUSPECT_HOURS}時間連続**すると、自動で、その日のクリックの稼ぎが打ち止めになります）",
        "",
        "**1時間ごと**（間隔のばらつき = 標準偏差 ÷ 平均。人間が手で押すと、ふつう 0.3 以上）",
    ]
    for r in rows[-24:]:
        at = datetime.datetime.fromtimestamp(r["hour"] * 3600, tz)
        gap = f"平均{r['mean_gap']:.2f}秒" if r["mean_gap"] else "—"
        cv = f"ばらつき{r['cv']:.2f}" if r["cv"] is not None else "—"
        low = f"最短{r['min_gap']:.2f}秒" if r["min_gap"] is not None else ""
        mark = " ⚠️" if is_mech(r) else ""
        lines.append(f"`{at:%m/%d %H時}` {r['clicks']:>4}回　{gap}　{cv}　{low}{mark}")
    e = ui.embed(f"🕵️ {name} の「働く」の記録", "\n".join(lines)[:4000], ui.INFO)
    e.set_footer(
        text="目安です。人間でも、規則的に押す人はいます。24時間ずっと押し続けていないか、時間のあき方を見てください。"
    )
    return e


_STATUS_LABEL = {
    "katagi": "カタギ",
    "underground": "地下（債務あり）",
    "bankrupt": "破産中",
}


def user_inspect_embed(guild_name: str, member_label: str, info: dict[str, Any], clicks_24h: int) -> discord.Embed:
    """運営向けのユーザー照会パネル。"""
    status_text = _STATUS_LABEL.get(info["status"], info["status"])
    bl_text = "🚫 あり" if info["blacklisted"] else "なし"
    grace_until = info["grace_until"]
    grace_text = f"⚠️ <t:{int(grace_until)}:R>（<t:{int(grace_until)}:f>）" if grace_until is not None else "なし"
    escape_wait = float(info["escape_wait"])
    escape_text = f"回復待ち（残り約 {escape_wait / 3600:.1f} 時間）" if escape_wait > 0 else "挑戦可"
    e = ui.embed(f"🔍 ユーザー照会: {member_label}", f"サーバー: **{guild_name}**", ui.INFO)
    e.add_field(
        name="💴 資産・負債",
        value=(
            f"現金: **{ui.pelica(info['cash'])}**\n"
            f"銀行預金: **{ui.pelica(info['deposit'])}**\n"
            f"帝愛借金: **{ui.pelica(info['debt'])}**\n"
            f"純資産: **{ui.pelica(info['net'])}**"
        ),
        inline=True,
    )
    e.add_field(
        name="⚖️ 身分・制限",
        value=(f"身分: **{status_text}**\nBL: **{bl_text}**\n破産猶予: {grace_text}\n海外逃亡: {escape_text}"),
        inline=True,
    )
    e.add_field(
        name="🎲 活動",
        value=(
            f"口座: {'あり' if info['exists'] else '未作成'}\n"
            f"ゲーム: **{info['games']:,}回**（総獲得 {ui.pelica(info['total_won'])}）\n"
            f"採掘クリック（24h）: **{clicks_24h:,}回**"
        ),
        inline=False,
    )
    return e


def economy_summary_embed(guild_name: str, data: dict[str, Any]) -> discord.Embed:
    """運営向けのサーバー経済サマリー。"""
    bank = data["bank"]
    ratio = bank["ratio"]
    core_ratio = bank["core_ratio"]
    ratio_text = f"{ratio:.1%}" if ratio is not None else "—"
    core_text = f"{core_ratio:.1%}" if core_ratio is not None else "—"
    e = ui.embed(f"📊 経済サマリー（{guild_name}）", f"口座数: **{data['users']:,}人**", ui.INFO)
    e.add_field(
        name="💴 ペリカ流通",
        value=(
            f"総現金: **{ui.pelica(data['total_cash'])}**\n"
            f"手持ち中央値: **{ui.pelica(data['median_cash'])}**\n"
            f"総純資産: **{ui.pelica(data['total_net'])}**\n"
            f"純資産中央値: **{ui.pelica(data['median_net'])}**"
        ),
        inline=True,
    )
    e.add_field(
        name="🏦 帝愛銀行・借金",
        value=(
            f"総借金: **{ui.pelica(data['total_debt'])}**（{data['debtors']:,}人）\n"
            f"破産猶予中: **{data['grace_count']:,}人**\n"
            f"信託預金: **{ui.pelica(bank['deposits'])}** / 社債: **{ui.pelica(bank['bonds'])}**\n"
            f"準備率: **{ratio_text}**（コア **{core_text}** / `{bank['level']}`）"
        ),
        inline=True,
    )
    return e


def approval_request_embed(guild: discord.Guild) -> discord.Embed:
    """新しいサーバーに追加されたときの、持ち主向け承認依頼。"""
    embed = ui.embed("🆕 新しいサーバーに追加されました", color=ui.GOLD)
    embed.add_field(name="サーバー", value=f"{guild.name}\n`{guild.id}`", inline=True)
    embed.add_field(name="持ち主", value=f"<@{guild.owner_id}>", inline=True)
    embed.add_field(name="メンバー数", value=f"{guild.member_count or '?'}人", inline=True)
    embed.set_footer(text="許可するまで、このサーバーではコマンドが使えません")
    if guild.icon:
        embed.set_thumbnail(url=guild.icon.url)
    return embed


def approved_notice_embed() -> discord.Embed:
    """サーバーが承認されたときの、サーバー側への挨拶。"""
    return ui.ok_embed(
        "遊べるようになりました",
        "Bot の持ち主に承認されました。`/help` で遊び方、`/ペリカ デイリー` からどうぞ。",
    )


def server_list_embed(bot_guilds: Sequence[discord.Guild], status_rows: list, config: dict) -> discord.Embed:
    """許可・承認待ち・断ったサーバーの一覧。"""
    joined = {g.id: g for g in bot_guilds}
    rows = {r["guild_id"]: r for r in status_rows}
    pre = approval.preapproved(config)
    groups = {"✅ 許可": [], "⏳ 承認待ち": [], "🚫 断った": []}
    for gid in pre:
        groups["✅ 許可"].append((gid, joined[gid].name if gid in joined else "（設定ファイルで許可）", gid in joined))
    for gid, r in rows.items():
        if gid in pre:
            continue
        key = {approval.APPROVED: "✅ 許可", approval.PENDING: "⏳ 承認待ち", approval.DENIED: "🚫 断った"}[r["status"]]
        groups[key].append((gid, joined[gid].name if gid in joined else (r["name"] or "?"), gid in joined))
    e = ui.embed(
        "🌐 サーバーの許可状況",
        f"承認制: **{'ON' if approval.requires_approval(config) else 'OFF'}**　参加中: {len(joined)}サーバー",
        ui.INFO,
    )
    for title, items in groups.items():
        e.add_field(
            name=f"{title}（{len(items)}）",
            value="\n".join(f"{'🟢' if on else '⚪'} {name}　`{gid}`" for gid, name, on in items)[:1024] or "なし",
            inline=False,
        )
    e.set_footer(text="🟢 = いま参加中 / ⚪ = 参加していない")
    return e
