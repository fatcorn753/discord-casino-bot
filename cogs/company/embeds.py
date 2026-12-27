"""会社の画面（Embed）の組み立て。数字は domain/company.py、文言は cogs/company/texts.py。"""

import discord

from cogs.company.texts import CONDITION_TEXT, KIND_BLURB, KIND_MARK, PANEL_HINT
from cogs.shared import ui
from domain import company as company_mod
from domain import fund as fund_mod
from domain.ports.contracts import (
    CompanyBondBuyResult,
    CompanyBondOfferView,
    CompanyBondView,
    CompanyFlash,
    CompanyIrDraft,
    CompanyListRow,
    CompanyView,
)


def kind_label(kind: str) -> str:
    if kind == fund_mod.FUND_KIND:
        return fund_mod.FUND_KIND_NAME
    return f"{KIND_MARK.get(kind, '🏭')} {company_mod.KIND_NAMES[kind]}"


def meter(ratio: float, width: int = 10) -> str:
    filled = max(0, min(width, round(ratio * width)))
    return "█" * filled + "░" * (width - filled)


def company_embed(c: CompanyView) -> discord.Embed:
    """自分の会社の状況。"""
    full = c["stock"] / c["storage_cap"] if c["storage_cap"] else 0.0
    color = ui.ERROR if c["unpaid_days"] else ui.GOLD if full >= 0.999 else ui.INFO
    paused = bool(c.get("paused", 0))
    status_tag = "　⏸️ **生産停止中**" if paused else ""
    e = ui.embed(f"🏢 {c['name']}", f"帝愛の子会社　{kind_label(c['kind'])} **Lv{c['level']}**{status_tag}", color)
    e.add_field(
        name="💰 会社資金",
        value=f"**{ui.pelica(c['funds'])}**　（これまでの売上 {ui.pelica(c['sold_total'])}）",
        inline=False,
    )
    condition = CONDITION_TEXT.get(c["condition"], c["condition"])
    crowd_note = f"（同業 {c['same_kind_active']}社・混雑 ×{c['crowd_mult']:.0%}）" if c["crowd_mult"] < 1.0 else ""
    div_note = (
        f"　🌐 多様性シナジー **+{c['diversity_mult'] - 1.0:.0%}**（稼働 {c['active_kinds']}業種）"
        if c["diversity_mult"] > 1.0
        else ""
    )
    e.add_field(
        name="📦 倉庫",
        value=(
            f"`{meter(full)}` {full:.0%}"
            + ("　**満杯（生産・変動費を自動停止中）**" if full >= 0.999 else "")
            + f"\n今日: {condition}　生産 ×{c['yield_mult']:.1f}{div_note}"
            f"\n買取価格 **×{c['price']:.2f}**{crowd_note}"
            f"\nいま出荷すると **{ui.pelica(c['stock_value'])}**"
            f"（ピンハネ {company_mod.PINHANE_RATE:.0%} を引く前）"
        ),
        inline=False,
    )
    cost = c["upgrade_cost"]
    storage_full = bool(c.get("storage_full", full >= 0.999))
    var_note = (
        "（生産停止中のため0）"
        if paused
        else "（満庫のため自動停止中）"
        if storage_full
        else f"（生産量の {company_mod.VARIABLE_COST_RATE:.0%}）"
    )
    e.add_field(
        name="🏗️ 事業所",
        value=(
            f"ふつうの日の生産 {ui.pelica(int(c['daily_output']))}／日　倉庫は {company_mod.STORAGE_DAYS} 日分\n"
            f"維持費 {ui.pelica(c['upkeep'])}／日　変動費 {ui.pelica(c['variable_cost'])}／日"
            + var_note
            + (
                f"\n⚠️ **未払い・赤字 {c['unpaid_days']}日**（{company_mod.BANKRUPT_DAYS}日連続で倒産）"
                if c["unpaid_days"]
                else ""
            )
            + "\n"
            + (f"増築（Lv{c['level'] + 1}）: {ui.pelica(cost)}" if cost is not None else "増築: 最大です")
        ),
        inline=False,
    )
    own_left = c.get("own_grant_left")
    budget_val = (
        f"{ui.pelica(c['budget'])}（うち自社保証枠の残り {ui.pelica(own_left)}）"
        if own_left is not None and own_left > 0
        else ui.pelica(c["budget"])
    )
    e.add_field(name="📦 帝愛物産の買取予算", value=budget_val, inline=False)
    order_kind = c.get("order_kind")
    if order_kind and order_kind in company_mod.KIND_NAMES:
        order_mult = float(c.get("order_bonus_mult") or 1.0)
        order_rem = int(c.get("order_remaining") or 0)
        match_tag = "　🎯 **自社の業種が対象！**" if order_kind == c["kind"] and order_rem > 0 else ""
        rem_text = f"残り目標 {ui.pelica(order_rem)}" if order_rem > 0 else "本日の目標は達成済み"
        e.add_field(
            name="📋 本日の帝愛の注文",
            value=f"{kind_label(order_kind)}　買取 **×{order_mult:.2f}**（{rem_text}）{match_tag}",
            inline=False,
        )
    if c.get("investors"):
        e.add_field(
            name="🤝 出資（既存）",
            value=(
                f"出資者 {c['investors']}人・出資の合計 **{ui.pelica(c['stakes_total'])}**"
                f"（上限 {ui.pelica(c['stake_cap'])}）\n"
                f"配当率 **{c.get('dividend_rate') or 0:.0%}**（出荷の買取代金から、出資額の比で配ります）\n"
                f"個人の残高へ引き出せるのは {ui.pelica(c['withdrawable'])} まで"
            ),
            inline=False,
        )
    bond_lines: list[str] = []
    if c.get("bonds_principal"):
        overdue_tag = f"　⚠️ **延滞 {c['bond_overdue']}件**" if c.get("bond_overdue") else ""
        bond_lines.append(
            f"発行中: 保有者 {c['bond_holders']}人・元本 **{ui.pelica(c['bonds_principal'])}**"
            f"／未返済残高 **{ui.pelica(c['bonds_owed'])}**（借入上限 {ui.pelica(c['bond_cap'])}）{overdue_tag}"
        )
        bond_lines.append(f"個人の残高へ引き出せるのは {ui.pelica(c['withdrawable'])} まで（社債引当分はロック）")
    offer = c.get("open_bond_offer")
    if offer is not None:
        bond_lines.append(
            f"募集中: 残り **{ui.pelica(offer['remaining'])}**／目標 {ui.pelica(offer['target'])}"
            f"（{offer['term_days']}日・基礎 {offer['base_rate']:.1%}・業績ボーナス {offer['bonus_rate']:.0%}・締切 <t:{int(offer['expires_at'])}:R>）"
        )
    if bond_lines:
        e.add_field(name="📜 会社債", value="\n".join(bond_lines), inline=False)
    flash_on = bool(c.get("flash_on", 0))
    ir_note = (
        "今日はもう出しました"
        if c.get("ir_done_today")
        else f"今日は出せます（広報費 {ui.pelica(company_mod.IR_FEE)}）"
    )
    e.add_field(
        name="📣 会社からの発信",
        value=(
            f"決算速報: **{'オン' if flash_on else 'オフ'}**（オンなら、毎日の決算と増築を告知チャンネルへ）\n"
            f"お知らせ: {ir_note}"
        ),
        inline=False,
    )
    e.set_footer(text=PANEL_HINT)
    return e


def bond_list_embed(offers: list[CompanyBondOfferView], holdings: list[CompanyBondView]) -> discord.Embed:
    """募集中の会社債と、自分が保有している会社債の一覧（/会社 社債一覧）。"""
    e = ui.embed("📜 会社債", "帝愛銀行から隔離された、個人 ↔ 会社資金の業績連動型融資です。", ui.INFO)
    if offers:
        offer_lines = [
            f"<@{o['owner_id']}> の **{o['company_name']}**（{kind_label(o['company_kind'])} Lv{o['company_level']}）\n"
            f"　残り **{ui.pelica(o['remaining'])}**／{ui.pelica(o['target'])}・期間 {o['term_days']}日"
            f"・基礎 {o['base_rate']:.1%}＋売上ボーナス {o['bonus_rate']:.0%}（上限元本+{company_mod.BOND_BONUS_CAP_RATIO:.0%}）"
            f"・締切 <t:{int(o['expires_at'])}:R>"
            for o in offers
        ]
        e.add_field(name="📢 募集中（`/会社 融資 社長 金額` で引受）", value="\n".join(offer_lines), inline=False)
    else:
        e.add_field(name="📢 募集中", value="いま募集中の会社債はありません。", inline=False)
    if holdings:
        hold_lines = [
            f"<@{b['owner_id']}> の **{b['company_name']}**（{kind_label(b['company_kind'])}）"
            + (" ⚠️ **延滞中**" if b["status"] == "overdue" else "")
            + f"\n　元本 {ui.pelica(b['principal'])}・基礎利息 {ui.pelica(b['base_interest'])}"
            f"・業績ボーナス {ui.pelica(b['accrued_bonus'])}・未返済 **{ui.pelica(b['remaining'])}**"
            f"（満期 <t:{int(b['due_at'])}:R>）"
            for b in holdings
        ]
        e.add_field(name="💼 あなたの保有社債", value="\n".join(hold_lines), inline=False)
    else:
        e.add_field(name="💼 あなたの保有社債", value="保有中の会社債はありません。", inline=False)
    return e


LIST_PAGE_SIZE = 10  # 1ページの会社数（Select の上限 25 と、embed の文字数に収まる範囲）


def company_list_embed(rows: list[CompanyListRow], page: int, pages: int) -> discord.Embed:
    """サーバーの会社一覧（/会社 一覧）の1ページ分。rows はそのページの会社。"""
    if not rows:
        return ui.embed("🏢 会社一覧", "まだ会社はありません。`/会社 設立` で作れます。", ui.INFO)
    lines = []
    for r in rows:
        line = f"**{r['name']}**（{kind_label(r['kind'])} Lv{r['level']}）　社長 <@{r['owner_id']}>"
        if r["stakes_total"] > 0:
            line += f"\n　配当率 {r['dividend_rate']:.0%}・出資の合計 {ui.pelica(r['stakes_total'])}"
        if r["bond_remaining"] > 0:
            line += f"\n　📜 会社債 募集中（残り {ui.pelica(r['bond_remaining'])}）"
        lines.append(line)
    e = ui.embed("🏢 会社一覧", "\n".join(lines), ui.INFO)
    e.set_footer(text=f"{page + 1} / {pages} ページ・募集中の会社を選んで、融資ボタンを押せます")
    return e


def bond_result_embed(lender_id: int, owner_id: int, result: CompanyBondBuyResult) -> discord.Embed:
    """会社債を引き受けたときの告知（/会社 融資 と、一覧の融資ボタンで共通）。"""
    return ui.ok_embed(
        "📜 会社債を引き受けました",
        f"<@{lender_id}> が、<@{owner_id}> の **{result['company_name']}** に"
        f" **{ui.pelica(result['principal'])}** を融資しました。\n"
        f"満期: <t:{int(result['due_at'])}:R>（{result['term_days']}日）　"
        f"基礎利息: **{ui.pelica(result['base_interest'])}**＋売上ボーナス {result['bonus_rate']:.0%}\n"
        "満期時に会社資金から自動償還されます（会社が倒産すると元本割れのリスクがあります）。",
    )


def guide_embed() -> discord.Embed:
    """会社を持っていない人に出す案内。"""
    cost = company_mod.found_total_cost()
    lines = [
        f"`/会社 設立` で、自分だけの会社を作れます（**{ui.pelica(cost)}**："
        f"登記費 {ui.pelica(company_mod.FOUND_FEE)}＋資本金 {ui.pelica(company_mod.INITIAL_CAPITAL)}（会社資金に入る）"
        f"＋事業所の建設費 {ui.pelica(company_mod.BUILD_COSTS[0])}）。",
        "",
    ]
    for key in company_mod.KINDS:
        lines.append(
            f"{kind_label(key)}（ふつうの日の生産 {ui.pelica(int(company_mod.daily_output(key, 1)))}／日）: {KIND_BLURB.get(key, '')}"
        )
    lines += [
        "",
        f"維持費は建設費の {company_mod.UPKEEP_RATE:.1%}／日、変動費は生産量の {company_mod.VARIABLE_COST_RATE:.0%}（生産停止中は0）。"
        f"売上からは帝愛のピンハネ {company_mod.PINHANE_RATE:.0%} が引かれます。",
    ]
    return ui.embed("🏢 会社", "\n".join(lines), ui.INFO)


# ------------------------------ 会社側からの発信（お知らせ IR・決算速報） ------------------------------ #
# 告知チャンネルに出す embed には、会社資金の額と在庫を載せない（非公開）。社長は表示だけで通知しない（送る側で allowed_mentions=NONE）。
def _company_line(name: str, kind: str, level: int) -> str:
    return f"**{name}**　{kind_label(kind)} **Lv{level}**"


def ir_embed(draft: CompanyIrDraft) -> discord.Embed:
    """社長のお知らせ（パネルの「お知らせを出す」）。"""
    e = ui.embed(f"📣 {draft['name']} からのお知らせ", draft["body"], ui.INFO)
    e.add_field(name="🏢 会社", value=_company_line(draft["name"], draft["kind"], draft["level"]), inline=False)
    e.add_field(name="👤 社長", value=f"<@{draft['user_id']}>", inline=False)
    return e


def closing_flash_embed(f: CompanyFlash) -> discord.Embed:
    """日次の決算速報。売上・純益・配当率だけを出す。"""
    color = ui.OK if f["profit"] >= 0 else ui.ERROR
    sign = "+" if f["profit"] >= 0 else "−"
    e = ui.embed(f"📰 決算速報（{f['day']}）", _company_line(f["name"], f["kind"], f["level"]), color)
    e.add_field(name="売上", value=ui.pelica(f["sales"]), inline=True)
    e.add_field(name="純益", value=f"{sign}{ui.pelica(abs(f['profit']))}", inline=True)
    e.add_field(name="配当率", value=f"{f['dividend_rate']:.0%}", inline=True)
    return e


def upgrade_flash_embed(c: CompanyView) -> discord.Embed:
    """増築の速報。"""
    return ui.embed(
        "📰 増築速報",
        f"{_company_line(c['name'], c['kind'], c['level'])}\n事業所を Lv{c['level']} に増築しました。",
        ui.GOLD,
    )


def dividend_flash_embed(c: CompanyView) -> discord.Embed:
    """配当率変更の速報。"""
    return ui.embed(
        "📰 配当率変更の速報",
        f"{_company_line(c['name'], c['kind'], c['level'])}\n配当率を **{c['dividend_rate'] or 0:.0%}** に変更しました。",
        ui.GOLD,
    )
