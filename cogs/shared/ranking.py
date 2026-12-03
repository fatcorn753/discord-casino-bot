"""ランキングの表示（`/ペリカ ランキング` と、自動更新のランキング掲示板で共通）。"""

import discord

from cogs.shared import ui
from cogs.shared.texts import PART_LABELS
from domain import teiai
from services.ranking import RankingService

MEDALS = ui.MEDALS
TOP_N = 10


# 各 measure の括弧内に出す B/S 区分（主数値と重複しない区分だけ。net は全区分）
_GROUP_KEYS = {
    "net": ("liquid", "fixed", "liabilities"),
    "gross": ("liquid", "fixed"),
    "liquid": ("fixed", "liabilities"),
    "liquid_net": ("liquid", "liabilities"),
}
_GROUP_NAMES = {"liquid": "流動", "fixed": "固定", "liabilities": "負債"}


def _groups_text(g: dict[str, int], measure: str = "net") -> str:
    """主数値の内訳になる区分の小計（0 の区分は省く）。主数値と同額になる区分だけのときは、重複なので出さない。

    net（純資産）は 流動・固定・負債、gross（総資産）は 流動・固定、liquid（流動資産）は 固定・負債、
    liquid_net（運転資本 = 流動資産 − 負債）は 流動・負債を括弧に出す。
    """
    keys = _GROUP_KEYS.get(measure, _GROUP_KEYS["net"])
    parts = [(k, g[k]) for k in keys if g[k]]
    shown = [f"{_GROUP_NAMES[k]} {v:,}" for k, v in parts]
    # 区分が 1 つだけで主数値と同額になるとき（例: 固定なしの総資産・負債なしの運転資本）は、重複なので出さない
    if len(parts) == 1 and parts[0][1] == g[measure]:
        return ""
    return f"（{'・'.join(shown)}）" if shown else ""


def build_embed(
    repos: RankingService,
    guild_ids: set | None,
    title: str,
    viewer_id: int | None = None,
    header: str = "",
    footer: str | None = None,
    measure: str = "net",
) -> discord.Embed:
    """上位 TOP_N 人のランキングの埋め込みを作る。guild_ids を渡すと、その人たちの中での順位。

    measure は "net"（純資産）・"gross"（総資産）・"liquid"（流動資産）・"liquid_net"（運転資本 = 流動資産 − 負債。負債が上回ればマイナス表示）のどれか（domain.types.asset_groups のキー）。
    viewer_id を渡すと、その人が圏外のときに、自分の順位を最後に足す。
    """
    ranked = repos.ranked_assets(measure, guild_ids)
    if not ranked:
        e = ui.embed(title, f"{header}まだ誰も遊んでいません。`/ペリカ デイリー` から始めましょう。", ui.INFO)
    else:
        wealthy = repos.wealthy_ids()  # カタギでない人・富豪は、名前の横に身分の印

        def row(rank: int, uid: int, total: int, g: dict[str, int]) -> str:
            mark = teiai.STATUS_MARK.get(repos.display_status(uid, wealthy), "")
            return f"{MEDALS.get(rank, f'`{rank:>2}`')} <@{uid}>{mark}\u3000**{ui.pelica(total)}**{_groups_text(g, measure)}"

        lines = [row(r, uid, total, g) for r, (uid, total, g) in enumerate(ranked[:TOP_N], 1)]
        if viewer_id:  # 閲覧者が圏外なら、その順位の行も末尾に足す
            me = next(((r, t) for r, t in enumerate(ranked, 1) if t[0] == viewer_id), None)
            if me is not None and me[0] > TOP_N:
                lines.append("…\n" + row(me[0], *me[1]))
        e = ui.embed(title, header + "\n".join(lines), ui.GOLD)
    if footer:
        e.set_footer(text=footer)
    return e


def company_notes(v) -> list[str]:
    """資産の内訳の「🏢 会社」の行の下に添える、内訳の行。出資のやりとりがなければ空（行は1つの数字のまま）。"""
    notes = []
    if v["stakes_total"]:
        notes.append(
            f"　└ 会社資金 {ui.pelica(v['funds'])} ＋ 建設費 {ui.pelica(v['invested'])}"
            f" − 出資の合計 {ui.pelica(v['stakes_total'])}（出資者の分）"
        )
    if v["held"]:
        shrunk = f"（目減り後 {ui.pelica(v['held_value'])}）" if v["held_value"] != v["held"] else ""
        notes.append(f"　└ 他社への出資 {ui.pelica(v['held'])}{shrunk}")
    return notes


def section_lines(repos: RankingService, user_id: int, parts: dict[str, int], keys, negate: bool = False) -> list[str]:
    """区分ごとの行。「会社」の行には、出資があれば内訳を添える。"""
    out: list[str] = []
    for k in keys:
        if not parts.get(k):
            continue
        out.append(f"{PART_LABELS[k]}: **{ui.pelica(-parts[k] if negate else parts[k])}**")
        if k == "company":
            out += company_notes(repos.company_valuation(user_id))
    return out


def build_breakdown_embed(repos: RankingService, user_id: int, name: str) -> discord.Embed:
    """その人の総資産の、おおまかな内訳（貸借対照表の区分: 流動資産／固定資産／負債／純資産）。"""
    from domain.types import FIXED_KEYS, LIABILITY_KEYS, LIQUID_KEYS, asset_groups

    found = next(((total, p) for uid, total, p in repos.net_assets() if uid == user_id), None)
    if found is None:
        return ui.embed(f"🧾 {name} の資産の内訳", "まだ口座がありません。", ui.INFO)
    _total, parts = found
    g = asset_groups(parts)

    def section(keys, negate=False):
        return section_lines(repos, user_id, parts, keys, negate)

    lines = ["**💧 流動資産**"] + (section(LIQUID_KEYS) or ["（なし）"])
    lines.append("\n**🏛️ 固定資産**")
    lines += section(FIXED_KEYS) or ["（なし）"]
    lines.append(f"\n**総資産（流動＋固定）: {ui.pelica(g['gross'])}**")
    lines.append("\n**📉 負債**")
    lines += section(LIABILITY_KEYS, negate=True) or ["（なし）"]
    lines.append(f"\n**負債合計: {ui.pelica(g['liabilities'])}**")
    lines.append(f"\n**🧾 純資産（総資産 − 負債）: {ui.pelica(g['net'])}**")
    e = ui.embed(f"🧾 {name} の資産の内訳", "\n".join(lines), ui.GOLD)
    e.set_footer(
        text="着せ替え・コレクションは買値、馬は購入価格＋引退金の見込み、発掘品は目安の価値、地下作業の工具・寮はこれまでの強化費用で数えます"
    )
    return e
