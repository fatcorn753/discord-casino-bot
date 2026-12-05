"""会社の画面（Embed）の組み立て。数字は domain/company.py、文言は cogs/company/texts.py。"""

import discord

from cogs.company.texts import CONDITION_TEXT, KIND_BLURB, KIND_MARK, PANEL_HINT
from cogs.shared import ui
from domain import company as company_mod
from domain.ports.contracts import CompanyBondOfferView, CompanyBondView, CompanyView, StakeHolding


def kind_label(kind: str) -> str:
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
            + ("　**満杯（これ以上は捨てられます）**" if full >= 0.999 else "")
            + f"\n今日: {condition}　生産 ×{c['yield_mult']:.1f}{div_note}"
            f"\n買取価格 **×{c['price']:.2f}**{crowd_note}"
            f"\nいま出荷すると **{ui.pelica(c['stock_value'])}**"
            f"（ピンハネ {company_mod.PINHANE_RATE:.0%} を引く前）"
        ),
        inline=False,
    )
    cost = c["upgrade_cost"]
    e.add_field(
        name="🏗️ 事業所",
        value=(
            f"ふつうの日の生産 {ui.pelica(int(c['daily_output']))}／日　倉庫は {company_mod.STORAGE_DAYS} 日分\n"
            f"維持費 {ui.pelica(c['upkeep'])}／日　変動費 {ui.pelica(c['variable_cost'])}／日"
            + ("（生産停止中のため0）" if paused else f"（生産量の {company_mod.VARIABLE_COST_RATE:.0%}）")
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
    e.add_field(name="📦 帝愛物産の買取予算", value=ui.pelica(c["budget"]), inline=False)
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


def holdings_embed(rows: list[StakeHolding]) -> discord.Embed:
    """自分の出資先（/会社 持分）。"""
    if not rows:
        return ui.embed(
            "🤝 出資先",
            f"まだどの会社にも出資していません。`/会社 出資` で、ほかの人の会社に"
            f" {ui.pelica(company_mod.STAKE_MIN)} から出資できます。",
            ui.INFO,
        )
    lines = [
        f"<@{r['owner_id']}> の **{r['name']}**（{kind_label(r['kind'])}）\n"
        f"　出資 {ui.pelica(r['amount'])}・持分 {r['share']:.0%}・配当率 {r['dividend_rate']:.0%}"
        f"・受け取った配当 {ui.pelica(r['dividends'])}"
        for r in rows
    ]
    return ui.embed(
        "🤝 出資先",
        "\n".join(lines) + "\n\n出資は払い戻しできません。会社が倒産すると、持分はなくなります。",
        ui.GOLD,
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
    for key, kind in company_mod.KINDS.items():
        lines.append(f"{kind_label(key)}（1日の生産 {kind.yield_rate:.1%}）: {KIND_BLURB.get(key, '')}")
    lines += [
        "",
        f"維持費は建設費の {company_mod.UPKEEP_RATE:.1%}／日、変動費は生産量の {company_mod.VARIABLE_COST_RATE:.0%}（生産停止中は0）。"
        f"売上からは帝愛のピンハネ {company_mod.PINHANE_RATE:.0%} が引かれます。",
    ]
    return ui.embed("🏢 会社", "\n".join(lines), ui.INFO)
