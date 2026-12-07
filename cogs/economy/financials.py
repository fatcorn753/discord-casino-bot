"""財務 3 表（B/S・P/L・C/F）の表示ビューと `/ペリカ 残高` からの導線（#186）。

- **B/S（貸借対照表）**: ランキングと同じ資産区分（流動資産・固定資産・総資産・運転資本・負債・純資産）。
  個人への貸付金は 3 日基準で短期（流動）／長期・延滞（固定）に分かれます（#184）。
- **P/L（損益計算書）・C/F（キャッシュフロー計算書）**: `services/financials.py`（`FinancialsService`）の
  期間集計を、タブと期間（今日／今週／通算）ボタンで切り替えて表示します（台帳基盤は #185）。

いずれも `ephemeral=True` で本人にだけ表示されます。他人の `/ペリカ 残高` にはボタンを出しません。
"""

import logging

import discord

from cogs.shared import ui
from cogs.shared.ranking import section_lines
from domain import financials as fin
from domain.types import CURRENT_LIABILITY_KEYS, FIXED_KEYS, FIXED_LIABILITY_KEYS, LIQUID_KEYS, asset_groups
from services.financials import CashFlowReport, FinancialsService, ProfitLossReport
from services.ranking import RankingService

# ledger.kind の表示名（P/L・C/F の細目に使う）。語彙は domain/financials.py の ALL_KINDS が正本
KIND_LABELS: dict[str, str] = {
    "admin_adjust": "運営の調整",
    "admin_credit": "運営からの付与",
    "admin_debit": "運営による没収",
    "admin_debt_set_memo": "運営による借金の設定（メモ）",
    "arena_bet": "闘技場の賭け",
    "arena_payout": "闘技場の配当",
    "auction_buy": "競売での購入",
    "bankrupt_company_return": "破産で戻った会社資金",
    "bankrupt_deposit_return": "破産で戻った預金",
    "bankrupt_residual": "破産整理のあまり",
    "bond_buy": "債券の購入",
    "bond_redemption": "債券の償還",
    "bond_seizure": "債券の差し押さえ",
    "bond_sell": "債券の売却",
    "cds_payout": "CDS の配当",
    "cds_stake": "CDS の掛け金",
    "cdx_buy": "CDX トランチの購入",
    "cdx_payout": "CDX トランチの配当",
    "cdx_sell": "CDX トランチの売却",
    "company_bond_buy": "会社債の引受",
    "company_bond_default_dividend": "会社債の倒産配当",
    "company_bond_interest": "会社債の利息ボーナス",
    "company_bond_repay": "会社債の元本償還",
    "company_dividend": "会社の配当",
    "company_found": "会社の設立",
    "company_invest": "会社への出資",
    "company_withdraw": "会社からの引き出し",
    "crypto_buy": "証券の購入",
    "crypto_sell": "証券の売却",
    "daily": "デイリーボーナス",
    "debt_incurrence_memo": "借金の発生（メモ）",
    "debt_interest_memo": "帝愛の利息（メモ）",
    "debt_repay": "帝愛への返済",
    "debt_withhold": "収入からの天引き返済",
    "escape_fine_memo": "海外逃亡の罰金（メモ）",
    "gains_tax": "キャピタルゲイン税",
    "gains_tax_memo": "源泉徴収（メモ）",
    "game_bet": "ゲームの賭け金",
    "game_bet_add": "追加の賭け",
    "game_insurance": "保険券の払戻",
    "game_payout": "ゲームの払戻",
    "game_penalty": "ゲームの追加支払い",
    "game_refund": "ゲームの返金",
    "horse_buy": "競走馬の購入",
    "horse_prize": "競馬の賞金",
    "horse_retire": "馬の引退金",
    "initial_grant": "初期支給",
    "jackpot": "ジャックポット",
    "kyosai_auction_bid": "共済口の競り入札",
    "kyosai_auction_refund": "共済口の競りの返金",
    "kyosai_dividend": "共済の配当",
    "kyosai_excess_charge": "共済の超過損失の負担",
    "kyosai_unit_buy": "共済口の購入",
    "kyosai_unit_sell": "共済口の売却",
    "labor_contract": "作業員の契約",
    "labor_dorm_upgrade": "寮の強化",
    "labor_earn": "地下作業の稼ぎ",
    "labor_renew": "作業員の契約更新",
    "labor_tool_upgrade": "工具の強化",
    "living_cost": "生活費",
    "loan_bankrupt_dividend": "貸付の配当（借り手の破産）",
    "loan_borrow": "個人からの借入",
    "loan_collect": "貸付の回収",
    "loan_lend": "個人への貸付",
    "loan_repay": "貸付の返済",
    "margin_close": "信用取引の決済",
    "margin_deposit": "信用取引の担保",
    "margin_interest_memo": "信用金利（メモ）",
    "margin_rebate_memo": "リベート（メモ）",
    "margin_spread": "売買スプレッド",
    "memo_purchase": "裏情報メモの購入",
    "mission_bonus": "ミッション全達成ボーナス",
    "mission_reward": "ミッション報酬",
    "option_buy": "オプションの購入",
    "option_buyback": "オプションの買い戻し",
    "option_expiry": "オプションの満期",
    "option_margin": "オプションの証拠金",
    "option_payout": "オプションの配当",
    "option_premium": "オプションのプレミアム",
    "option_sell": "オプションの売却",
    "other": "その他",
    "p2p_bid": "P2P の入札",
    "p2p_bid_refund": "P2P の入札の返金",
    "p2p_buy": "P2P での購入",
    "p2p_sell": "P2P での売却",
    "pinhane": "帝愛のピンハネ",
    "pinhane_memo": "帝愛のピンハネ（メモ）",
    "poll_rig": "投票の書き換え",
    "quiz_author_reward": "クイズ出題報酬",
    "quiz_reward": "クイズ報酬",
    "quiz_reward_pay": "クイズ報酬の支払い",
    "race_bet": "馬券",
    "race_entry_fee": "出走料",
    "race_entry_refund": "出走料の返金",
    "race_payout": "競馬の払戻",
    "raffle_fee": "抽選参加費",
    "raffle_prize": "抽選当選",
    "raffle_refund": "抽選の返金",
    "seed_loan": "帝愛の種銭貸付",
    "seizure_cash": "強制回収",
    "seizure_memo": "差し押さえ（メモ）",
    "shop_purchase": "ショップでの購入",
    "stream_bet": "配信への賭け",
    "stream_payout": "配信の配当",
    "teiai_market_buy": "帝愛市での購入",
    "transfer_fee": "送金手数料",
    "transfer_in": "送金の受け取り",
    "transfer_out": "送金",
    "trust_deposit": "帝愛信託への預入",
    "trust_interest": "帝愛信託の利息",
    "trust_withdraw": "帝愛信託からの引出",
}

PERIOD_LABELS: dict[str, str] = {fin.PERIOD_TODAY: "今日", fin.PERIOD_WEEK: "今週", fin.PERIOD_ALL: "通算"}


def _kind_lines(by_kind: dict[str, int], limit: int = 5) -> str:
    """区分の細目を、絶対値の大きい順に最大 limit 件。「・label +1,234ペリカ」の改行区切り。"""
    rows = sorted(by_kind.items(), key=lambda kv: -abs(kv[1]))[:limit]
    return "".join(f"\n　・{KIND_LABELS.get(kind, kind)} {value:+,}ペリカ" for kind, value in rows)


def _period_range_text(since: float, until: float) -> str:
    start = "はじめから" if since <= 0 else f"<t:{int(since)}:D>"
    return f"{start} 〜 <t:{int(until)}:D>"


def bs_embed(repos: RankingService, user_id: int, name: str) -> discord.Embed:
    """貸借対照表（B/S）。ランキングと同じ区分に、運転資本（流動資産 − 流動負債）も載せる。時点の数字なので期間はない。"""
    found = next(((total, parts) for uid, total, parts in repos.net_assets() if uid == user_id), None)
    if found is None:
        return ui.embed(
            f"🧾 {name} の貸借対照表（B/S）", "まだ口座がありません。`/ペリカ デイリー` から始めましょう。", ui.INFO
        )
    _total, parts = found
    g = asset_groups(parts)

    def section(keys: tuple[str, ...], negate: bool = False) -> list[str]:
        return section_lines(repos, user_id, parts, keys, negate)

    lines = [f"**💧 流動資産: {ui.pelica(g['liquid'])}**"] + (section(LIQUID_KEYS) or ["（なし）"])
    lines.append(f"\n**🏛️ 固定資産: {ui.pelica(g['fixed'])}**")
    lines += section(FIXED_KEYS) or ["（なし）"]
    lines.append(f"\n**総資産（流動＋固定）: {ui.pelica(g['gross'])}**")
    lines.append(f"\n**📉 流動負債: {ui.pelica(g['current_liabilities'])}**")
    lines += section(CURRENT_LIABILITY_KEYS, negate=True) or ["（なし）"]
    lines.append(f"\n**🧱 固定負債: {ui.pelica(g['fixed_liabilities'])}**")
    lines += section(FIXED_LIABILITY_KEYS, negate=True) or ["（なし）"]
    lines.append(f"\n**負債合計（流動＋固定）: {ui.pelica(g['liabilities'])}**")
    lines.append(f"\n**🧾 純資産（総資産 − 負債）: {ui.pelica(g['net'])}**")
    lines.append(f"**⚖️ 運転資本（流動資産 − 流動負債）: {ui.pelica(g['liquid_net'])}**")
    e = ui.embed(f"🧾 {name} の貸借対照表（B/S）", "\n".join(lines), ui.GOLD)
    e.set_footer(
        text="短期貸借（3日以下）は流動、長期・延滞は固定 ｜ 着せ替え等は買値、馬は購入価格＋引退金の見込み、発掘品は目安の価値、工具・寮は強化費用"
    )
    return e


def pl_embed(report: ProfitLossReport, name: str, period: str) -> discord.Embed:
    """損益計算書（P/L）。実現ベース（資産・負債の振替は除外）の収益・費用・当期純損益。"""
    st = report.statement
    lines = [
        f"**収益: {ui.pelica(st.revenue.total)}**{_kind_lines(st.revenue.by_kind)}",
        f"\n**費用: {ui.pelica(st.expense.total)}**{_kind_lines(st.expense.by_kind)}",
        f"\n**当期純損益（収益 − 費用）: {st.net:+,}ペリカ**",
    ]
    e = ui.embed(f"📉 {name} の損益計算書（P/L）｜{PERIOD_LABELS.get(period, period)}", "\n".join(lines), ui.GOLD)
    e.set_footer(
        text=f"期間: {_period_range_text(report.since, report.until)} ｜ 振替（預入/引出・借入/返済・資産の売買など）は収益・費用に含めません"
    )
    return e


def cf_embed(report: CashFlowReport, name: str, period: str) -> discord.Embed:
    """キャッシュフロー計算書（C/F）。営業・投資・財務の 3 区分と期首・期末残高。"""
    st = report.statement
    start = "（記録なし）" if report.cash_start is None else ui.pelica(report.cash_start)
    end = "（記録なし）" if report.cash_end is None else ui.pelica(report.cash_end)
    lines = [
        f"**営業キャッシュフロー: {st.operating.total:+,}ペリカ**{_kind_lines(st.operating.by_kind)}",
        f"\n**投資キャッシュフロー: {st.investing.total:+,}ペリカ**{_kind_lines(st.investing.by_kind)}",
        f"\n**財務キャッシュフロー: {st.financing.total:+,}ペリカ**{_kind_lines(st.financing.by_kind)}",
        f"\n**純増減: {st.net:+,}ペリカ**（期首残高 {start} → 期末残高 {end}）",
    ]
    e = ui.embed(
        f"💸 {name} のキャッシュフロー計算書（C/F）｜{PERIOD_LABELS.get(period, period)}", "\n".join(lines), ui.GOLD
    )
    e.set_footer(
        text=f"期間: {_period_range_text(report.since, report.until)} ｜ 営業＋投資＋財務 = 期末残高 − 期首残高（常に一致します）"
    )
    return e


class FinancialStatementsView(ui.OwnerView):
    """財務 3 表のタブ（B/S・P/L・C/F）と、P/L・C/F の期間（今日／今週／通算）を切り替える View。押せるのは開いた本人だけ。"""

    TABS = ("bs", "pl", "cf")

    def __init__(
        self,
        financials_svc: FinancialsService,
        ranking_svc: RankingService,
        user_id: int,
        guild_id: int,
        name: str,
    ):
        super().__init__(
            user_id,
            timeout=300,
            owner_message="これは他の人の財務 3 表です。`/ペリカ 財務` で自分のものを開けます。",
        )
        self._fin = financials_svc
        self._ranking = ranking_svc.for_guild(guild_id)
        self.guild_id = guild_id
        self.user_id = user_id
        self._name = name
        self.tab = "bs"
        self.period = fin.PERIOD_ALL

    def embed(self) -> discord.Embed:
        if self.tab == "pl":
            return pl_embed(
                self._fin.profit_loss_period(self.guild_id, self.user_id, self.period), self._name, self.period
            )
        if self.tab == "cf":
            return cf_embed(
                self._fin.cash_flow_period(self.guild_id, self.user_id, self.period), self._name, self.period
            )
        return bs_embed(self._ranking, self.user_id, self._name)

    def _tab_buttons(self) -> dict[str, discord.ui.Button]:
        return {"bs": self.bs_tab, "pl": self.pl_tab, "cf": self.cf_tab}

    def _period_buttons(self) -> dict[str, discord.ui.Button]:
        return {fin.PERIOD_TODAY: self.period_today, fin.PERIOD_WEEK: self.period_week, fin.PERIOD_ALL: self.period_all}

    def _sync_styles(self) -> None:
        for key, button in self._tab_buttons().items():
            button.style = discord.ButtonStyle.primary if key == self.tab else discord.ButtonStyle.secondary
        for key, button in self._period_buttons().items():
            button.disabled = self.tab == "bs"  # B/S は時点の数字なので、期間ボタンは無効にする
            button.style = (
                discord.ButtonStyle.primary
                if key == self.period and self.tab != "bs"
                else discord.ButtonStyle.secondary
            )

    async def _switch(
        self, interaction: discord.Interaction, tab: str | None = None, period: str | None = None
    ) -> None:
        await interaction.response.defer()
        if tab is not None:
            self.tab = tab
        if period is not None:
            self.period = period
        self._sync_styles()
        await interaction.edit_original_response(embed=self.embed(), view=self)

    async def on_error(self, interaction: discord.Interaction, error: Exception, item) -> None:
        logging.getLogger(__name__).exception("財務3表の切り替えに失敗しました: %r", error)

    @discord.ui.button(label="貸借対照表", emoji="🧾", style=discord.ButtonStyle.primary, row=0)
    async def bs_tab(self, interaction: discord.Interaction, _button: discord.ui.Button):
        await self._switch(interaction, tab="bs")

    @discord.ui.button(label="損益計算書", emoji="📉", style=discord.ButtonStyle.secondary, row=0)
    async def pl_tab(self, interaction: discord.Interaction, _button: discord.ui.Button):
        await self._switch(interaction, tab="pl")

    @discord.ui.button(label="キャッシュフロー", emoji="💸", style=discord.ButtonStyle.secondary, row=0)
    async def cf_tab(self, interaction: discord.Interaction, _button: discord.ui.Button):
        await self._switch(interaction, tab="cf")

    @discord.ui.button(label="今日", emoji="🗓️", style=discord.ButtonStyle.secondary, row=1)
    async def period_today(self, interaction: discord.Interaction, _button: discord.ui.Button):
        await self._switch(interaction, period=fin.PERIOD_TODAY)

    @discord.ui.button(label="今週", emoji="📅", style=discord.ButtonStyle.secondary, row=1)
    async def period_week(self, interaction: discord.Interaction, _button: discord.ui.Button):
        await self._switch(interaction, period=fin.PERIOD_WEEK)

    @discord.ui.button(label="通算", emoji="♾️", style=discord.ButtonStyle.primary, row=1)
    async def period_all(self, interaction: discord.Interaction, _button: discord.ui.Button):
        await self._switch(interaction, period=fin.PERIOD_ALL)


class BalanceMenuView(ui.OwnerView):
    """`/ペリカ 残高`（自分を表示したときだけ）に付けるメニュー。📊 財務3表 ボタンから ephemeral の財務 3 表を開く。"""

    def __init__(
        self,
        financials_svc: FinancialsService,
        ranking_svc: RankingService,
        user_id: int,
        guild_id: int,
        name: str,
    ):
        super().__init__(
            user_id,
            timeout=300,
            owner_message="これは他の人の残高です。`/ペリカ 残高` で自分のものを開けます。",
        )
        self._financials_svc = financials_svc
        self._ranking_svc = ranking_svc
        self._user_id = user_id
        self._guild_id = guild_id
        self._name = name

    def statements_view(self) -> FinancialStatementsView:
        return FinancialStatementsView(
            self._financials_svc, self._ranking_svc, self._user_id, self._guild_id, self._name
        )

    @discord.ui.button(label="財務3表", emoji="📊", style=discord.ButtonStyle.secondary)
    async def open_financials(self, interaction: discord.Interaction, _button: discord.ui.Button):
        view = self.statements_view()
        await interaction.response.send_message(
            embed=view.embed(), view=view, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
        )
