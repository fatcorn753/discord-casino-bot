"""ランキングの表示（`/ペリカ ランキング` と、自動更新のランキング掲示板で共通）。"""

import discord

from cogs.shared import ui
from cogs.shared.texts import PART_LABELS
from domain import teiai
from services.ranking import RankingService

MEDALS = ui.MEDALS
TOP_N = 10


# 括弧内に出す B/S 区分（主数値の流動資産と重複しない区分だけ）
_GROUP_KEYS = ("fixed", "liabilities")
_GROUP_NAMES = {"fixed": "固定", "liabilities": "負債"}


def _groups_text(g: dict[str, int]) -> str:
    """流動資産の横に添える、固定資産・負債の小計（0 の区分は省く）。"""
    shown = [f"{_GROUP_NAMES[k]} {g[k]:,}" for k in _GROUP_KEYS if g[k]]
    return f"（{'・'.join(shown)}）" if shown else ""


def build_embed(
    repos: RankingService,
    guild_ids: set | None,
    title: str,
    viewer_id: int | None = None,
    header: str = "",
    footer: str | None = None,
) -> discord.Embed:
    """上位 TOP_N 人の流動資産ランキングの埋め込みを作る。guild_ids を渡すと、その人たちの中での順位。

    viewer_id を渡すと、その人が圏外のときに、自分の順位を最後に足す。
    """
    ranked = repos.ranked_assets(guild_ids)
    if not ranked:
        e = ui.embed(title, f"{header}まだ誰も遊んでいません。`/ペリカ デイリー` から始めましょう。", ui.INFO)
    else:
        wealthy = repos.wealthy_ids()  # カタギでない人・富豪は、名前の横に身分の印

        def row(rank: int, uid: int, total: int, g: dict[str, int]) -> str:
            mark = teiai.STATUS_MARK.get(repos.display_status(uid, wealthy), "")
            return f"{MEDALS.get(rank, f'`{rank:>2}`')} <@{uid}>{mark}\u3000**{ui.pelica(total)}**{_groups_text(g)}"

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
