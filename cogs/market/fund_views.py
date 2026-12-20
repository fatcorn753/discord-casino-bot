"""投資信託ファンドの投資家パネル（/証券 ファンド）および社長運用パネル（/会社 状況）。"""

import io

import discord

from cogs.company.pick import owner_name
from cogs.market.fund_chart import render_fund_chart
from cogs.shared import ui
from cogs.shared.messages import format_failure
from domain import fund as fund_mod
from domain.errors import Failure
from domain.ports.contracts import FundDetail, FundSummary
from services.company import CompanyService
from services.economy import EconomyService
from services.fund import FundService

NONE = discord.AllowedMentions.none()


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


def _chart_file(detail: FundDetail, guild: discord.Guild | None, period_key: str, tz_hours: float) -> discord.File:
    png = render_fund_chart(
        detail,
        owner_name=owner_name(guild, detail["summary"]["owner_id"]),
        period_key=period_key,
        tz_hours=tz_hours,
    )
    return discord.File(io.BytesIO(png), filename="fund_chart.png")


def _detail_for_public(detail: FundDetail) -> FundDetail:
    return {
        **detail,
        "viewer_units": 0.0,
        "viewer_avg_cost": 0.0,
        "viewer_value": 0,
        "viewer_pnl": 0,
        "viewer_sip_amount": 0,
    }


class FundSipModal(discord.ui.Modal):
    """毎日自動積立（積立NISA枠・スプレッド無料）の設定フォーム。"""

    def __init__(self, panel: "FundPanel", current_amount: int) -> None:
        super().__init__(title="📅 毎日積立（NISA枠・スプレッド無料）")
        self._panel = panel
        self.amount = discord.ui.TextInput(
            label=f"1日あたりの積立額（{fund_mod.SIP_MIN:,}〜{fund_mod.SIP_MAX:,}P / 0で解除）",
            default=str(current_amount) if current_amount > 0 else "",
            placeholder="例: 2000（解除は 0）",
            max_length=10,
        )
        self.add_item(self.amount)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        raw = self.amount.value.replace(",", "").strip()
        if not raw.isdigit():
            return await ui.reply_error(interaction, "半角の数字で金額を入力してください。", title="設定できません")
        await self._panel.execute_sip(interaction, int(raw))


class FundBuyModal(discord.ui.Modal):
    """ファンド購入額の入力フォーム。"""

    def __init__(self, panel: "FundPanel", balance: int) -> None:
        super().__init__(title="ファンドを購入")
        self._panel = panel
        self.amount = discord.ui.TextInput(
            label=f"購入額（ペリカ / 手元 {balance:,}P）",
            placeholder=f"最低 {fund_mod.MIN_BUY:,}P（例: 10000）",
            max_length=12,
        )
        self.add_item(self.amount)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        raw = self.amount.value.replace(",", "").strip()
        if not raw.isdigit():
            return await ui.reply_error(interaction, "半角の数字で金額を入力してください。", title="購入できません")
        await self._panel.execute_buy(interaction, int(raw))


class FundQuickBuyView(ui.OwnerView):
    """ワンタップ割合購入（10% / 25% / 50% / 全額 / 金額指定）。"""

    def __init__(self, panel: "FundPanel", user_id: int, balance: int) -> None:
        super().__init__(user_id, timeout=120)
        self._panel = panel
        self._balance = balance
        self._done = False
        for label, pct in (("10%", 0.10), ("25%", 0.25), ("50%", 0.50), ("全額", 1.0)):
            amt = int(balance * pct)
            btn = discord.ui.Button(
                label=f"{label}（{amt:,}P）",
                style=discord.ButtonStyle.success,
                disabled=amt < fund_mod.MIN_BUY,
                row=0,
            )

            async def _cb(interaction: discord.Interaction, a: int = amt) -> None:
                if self._done:
                    await ui.reply_error(interaction, "すでに購入処理を実行済みです。", title="処理済み")
                    return
                self._done = True
                self.stop()
                await self._panel.execute_buy(interaction, a)

            btn.callback = _cb
            self.add_item(btn)
        custom = discord.ui.Button(label="金額を指定して買う", style=discord.ButtonStyle.primary, row=1)
        custom.callback = self._on_custom
        self.add_item(custom)

    async def _on_custom(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(FundBuyModal(self._panel, self._balance))


class FundQuickSellView(ui.OwnerView):
    """ワンタップ割合解約（25% / 50% / 全解約）。"""

    def __init__(self, panel: "FundPanel", user_id: int) -> None:
        super().__init__(user_id, timeout=120)
        self._panel = panel
        self._done = False
        for label, ratio in (("25% 解約", 0.25), ("50% 解約", 0.50), ("全解約", 1.0)):
            btn = discord.ui.Button(label=label, style=discord.ButtonStyle.danger, row=0)

            async def _cb(interaction: discord.Interaction, r: float = ratio) -> None:
                if self._done:
                    await ui.reply_error(interaction, "すでに解約処理を実行済みです。", title="処理済み")
                    return
                self._done = True
                self.stop()
                await self._panel.execute_sell(interaction, r)

            btn.callback = _cb
            self.add_item(btn)


class FundRebalanceModal(discord.ui.Modal):
    """社長用: 目標配分（合計100%）とコメントを入力してリバランスするフォーム。"""

    def __init__(self, owner_panel: "FundOwnerPanel", weights: dict[str, float], comment: str) -> None:
        super().__init__(title="ファンド配分リバランス（合計100%）")
        self._panel = owner_panel
        self.cs = discord.ui.TextInput(
            label="CSトークン（%）", default=str(round(weights.get("cs", 0) * 100)), max_length=3
        )
        self.teio = discord.ui.TextInput(
            label="TEIO重工（%）", default=str(round(weights.get("teio", 0) * 100)), max_length=3
        )
        self.numa = discord.ui.TextInput(
            label="NUMAバイオ（%）", default=str(round(weights.get("numa", 0) * 100)), max_length=3
        )
        self.gold = discord.ui.TextInput(
            label="GOLD地金（%）※残りは自動で現金",
            default=str(round(weights.get("gold", 0) * 100)),
            max_length=3,
        )
        self.comment = discord.ui.TextInput(
            label="社長コメント（任意・120字まで）",
            default=comment[: fund_mod.COMMENT_MAX],
            required=False,
            max_length=fund_mod.COMMENT_MAX,
        )
        for item in (self.cs, self.teio, self.numa, self.gold, self.comment):
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        vals: dict[str, int] = {}
        for key, field in (("cs", self.cs), ("teio", self.teio), ("numa", self.numa), ("gold", self.gold)):
            raw = field.value.strip()
            if not raw.isdigit():
                return await ui.reply_error(interaction, "比率は 0〜100 の半角整数で入力してください。")
            vals[key] = int(raw)
        stock_sum = sum(vals.values())
        if stock_sum > 100:
            return await ui.reply_error(
                interaction, f"4銘柄の合計が {stock_sum}% です。100% 以下にしてください（残りが現金になります）。"
            )
        vals["cash"] = 100 - stock_sum
        await self._panel.execute_rebalance(interaction, vals, self.comment.value)


class FundFeeModal(discord.ui.Modal):
    """社長用: 信託報酬・成功報酬の変更フォーム。"""

    def __init__(self, owner_panel: "FundOwnerPanel", mgmt_fee: float, perf_fee: float) -> None:
        super().__init__(title="ファンド報酬設定")
        self._panel = owner_panel
        self.mgmt = discord.ui.TextInput(
            label=f"信託報酬（%/日・上限 {fund_mod.MGMT_FEE_MAX * 100:.2f}）",
            default=f"{mgmt_fee * 100:.2f}",
            max_length=6,
        )
        self.perf = discord.ui.TextInput(
            label=f"成功報酬（%・上限 {fund_mod.PERF_FEE_MAX * 100:.0f}）",
            default=f"{perf_fee * 100:.0f}",
            max_length=6,
        )
        self.add_item(self.mgmt)
        self.add_item(self.perf)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            mgmt_pct = float(self.mgmt.value.strip())
            perf_pct = float(self.perf.value.strip())
        except ValueError:
            return await ui.reply_error(interaction, "数値で入力してください。")
        await self._panel.execute_fee_update(interaction, mgmt_pct, perf_pct)


class FundPanel(ui.OwnerView):
    """投資家向け `/証券 ファンド` の1画面完結パネル（ephemeral）。"""

    def __init__(
        self,
        fund_svc: FundService,
        economy_svc: EconomyService,
        user_id: int,
        guild: discord.Guild | None,
        funds: list[FundSummary],
        owner_id: int,
        tz_hours: float = 9.0,
        period_key: str = "24h",
    ) -> None:
        super().__init__(user_id, timeout=600, owner_message="他の人のパネルです。`/証券 ファンド` で開けます。")
        self._fund = fund_svc
        self._economy = economy_svc
        self._guild = guild
        self._guild_id = guild.id if guild else 0
        self._funds = funds
        self._owner_id = owner_id
        self._tz_hours = tz_hours
        self._period = period_key
        self._build()

    def render(self) -> tuple[discord.Embed, discord.File] | None:
        detail = self._fund.detail(self._guild_id, self._owner_id, self._owner_id_viewer(), self._period)
        if detail is None:
            return None
        return (
            fund_embed(detail, guild=self._guild, period_key=self._period, include_personal=True),
            _chart_file(detail, self._guild, self._period, self._tz_hours),
        )

    def _owner_id_viewer(self) -> int:
        return self.owner_id

    def _build(self) -> None:
        self.clear_items()
        if self._funds:
            opts = [
                discord.SelectOption(
                    label=f["name"][:100],
                    value=str(f["owner_id"]),
                    description=f"基準価額 {f['nav']:,.0f}P ({f['change_24h_pct']:+.1f}%)・AUM {f['aum']:,}P"[:100],
                    default=f["owner_id"] == self._owner_id,
                )
                for f in self._funds[:25]
            ]
            sel = discord.ui.Select(placeholder="ファンドを切り替える", options=opts, row=0)
            sel.callback = self._on_select
            self.add_item(sel)

        for key, (label, _) in fund_mod.PERIODS.items():
            style = discord.ButtonStyle.primary if key == self._period else discord.ButtonStyle.secondary
            b = discord.ui.Button(label=label, style=style, row=1)

            async def _p_cb(interaction: discord.Interaction, k: str = key) -> None:
                self._period = k
                self._build()
                await self._redraw(interaction)

            b.callback = _p_cb
            self.add_item(b)

        actions = [
            ("🟢 買う", discord.ButtonStyle.success, self._on_buy),
            ("🔴 売る", discord.ButtonStyle.danger, self._on_sell),
            ("📅 積立設定", discord.ButtonStyle.primary, self._on_sip),
            ("📦 構成詳細", discord.ButtonStyle.secondary, self._on_breakdown),
            ("📢 貼る", discord.ButtonStyle.secondary, self._on_share),
        ]
        for label, style, cb in actions:
            b = discord.ui.Button(label=label, style=style, row=2)
            b.callback = cb
            self.add_item(b)

    async def _redraw(self, interaction: discord.Interaction) -> None:
        rendered = self.render()
        if rendered is None:
            return await ui.reply_error(interaction, format_failure(Failure("fund_not_found")))
        embed, chart = rendered
        await interaction.response.edit_message(embed=embed, attachments=[chart], view=self)

    async def _on_select(self, interaction: discord.Interaction) -> None:
        values = (interaction.data or {}).get("values") or []
        if values:
            self._owner_id = int(values[0])
        self._funds = self._fund.list_funds(self._guild_id)
        self._build()
        await self._redraw(interaction)

    async def _on_buy(self, interaction: discord.Interaction) -> None:
        bal = self._economy.balance_of(self._guild_id, interaction.user.id)
        view = FundQuickBuyView(self, interaction.user.id, bal)
        await ui.send_pre_edited(
            interaction,
            embed=ui.embed("🟢 ファンドを購入", f"手元残高: **{bal:,} P**\n購入する金額を選んでください。"),
            view=view,
            ephemeral=True,
        )

    async def _on_sell(self, interaction: discord.Interaction) -> None:
        view = FundQuickSellView(self, interaction.user.id)
        await ui.send_pre_edited(
            interaction,
            embed=ui.embed("🔴 ファンドを解約", "解約する割合を選んでください。"),
            view=view,
            ephemeral=True,
        )

    async def _on_sip(self, interaction: discord.Interaction) -> None:
        detail = self._fund.detail(self._guild_id, self._owner_id, interaction.user.id, self._period)
        cur = detail["viewer_sip_amount"] if detail is not None else 0
        await interaction.response.send_modal(FundSipModal(self, cur))

    async def execute_sip(self, interaction: discord.Interaction, amount: int) -> None:
        ok, res = self._fund.set_sip(self._guild_id, self._owner_id, interaction.user.id, amount)
        if not ok:
            assert isinstance(res, Failure)
            return await ui.reply_error(interaction, format_failure(res), title="積立設定できません")
        rendered = self.render()
        if rendered is not None:
            embed, chart = rendered
            await interaction.response.edit_message(embed=embed, attachments=[chart], view=self)
            return
        msg = (
            "毎日積立を解除しました。"
            if amount == 0
            else f"毎日 **{amount:,} P** の自動積立（スプレッド無料）を設定しました。"
        )
        await interaction.response.send_message(embed=ui.ok_embed("📅 積立設定を更新しました", msg), ephemeral=True)

    async def _on_breakdown(self, interaction: discord.Interaction) -> None:
        detail = self._fund.detail(self._guild_id, self._owner_id, interaction.user.id, self._period)
        if detail is None:
            return await ui.reply_error(interaction, format_failure(Failure("fund_not_found")))
        s = detail["summary"]
        aum = max(1, s["aum"])
        lines = [
            f"・**{fund_mod.ASSET_LABELS[k]}**: `{int(aum * s['weights'].get(k, 0)):,} P`（{s['weights'].get(k, 0) * 100:.1f}%）"
            for k in fund_mod.ASSET_KEYS
        ]
        embed = ui.embed(f"📦 {s['name']} の構成", "\n".join(lines))
        if s["comment"]:
            embed.add_field(name="💬 社長コメント", value=s["comment"], inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    async def _on_share(self, interaction: discord.Interaction) -> None:
        detail = self._fund.detail(self._guild_id, self._owner_id, interaction.user.id, self._period)
        if detail is None:
            return await ui.reply_error(interaction, format_failure(Failure("fund_not_found")))
        pub = _detail_for_public(detail)
        embed = fund_embed(pub, guild=self._guild, period_key=self._period, include_personal=False)
        chart = _chart_file(pub, self._guild, self._period, self._tz_hours)
        await interaction.response.send_message(embed=embed, file=chart, allowed_mentions=NONE)

    async def execute_buy(self, interaction: discord.Interaction, amount: int) -> None:
        ok, res = self._fund.buy(self._guild_id, self._owner_id, interaction.user.id, amount)
        if not ok:
            assert isinstance(res, Failure)
            return await ui.reply_error(interaction, format_failure(res), title="購入できません")
        assert not isinstance(res, Failure)
        embed = ui.ok_embed(
            "🟢 ファンドを購入しました",
            f"**{res['name']}** を **{res['amount']:,} P** 購入（`{res['units']:.2f}口`・基準価額 `{res['nav']:,.1f} P`）",
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    async def execute_sell(self, interaction: discord.Interaction, ratio: float) -> None:
        ok, res = self._fund.sell(self._guild_id, self._owner_id, interaction.user.id, ratio)
        if not ok:
            assert isinstance(res, Failure)
            return await ui.reply_error(interaction, format_failure(res), title="解約できません")
        assert not isinstance(res, Failure)
        embed = ui.ok_embed(
            "🔴 ファンドを解約しました",
            f"**{res['name']}** を `{res['units']:.2f}口` 解約 → **{res['amount']:,} P** を受け取りました（基準価額 `{res['nav']:,.1f} P`）",
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)


class FundAssetTradeModal(discord.ui.Modal):
    """社長用: ファンド内の現金で指定銘柄を具体的な金額（ペリカ）で売買するフォーム。"""

    def __init__(self, owner_panel: "FundOwnerPanel", symbol: str, side: str, avail: int) -> None:
        sym_name = fund_mod.ASSET_LABELS[symbol]
        verb = "購入" if side == "buy" else "売却"
        super().__init__(title=f"{sym_name} を{verb}")
        self._panel = owner_panel
        self._symbol = symbol
        self._side = side
        lbl = (
            f"購入額（ペリカ / ファンド現金 {avail:,}P）"
            if side == "buy"
            else f"売却額（ペリカ / 保有約 {avail:,}P・0で全売却）"
        )
        self.amount = discord.ui.TextInput(
            label=lbl[:45],
            placeholder=f"最低 {fund_mod.MIN_BUY:,}P" if side == "buy" else "例: 10000（0で全売却）",
            max_length=12,
        )
        self.add_item(self.amount)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        raw = self.amount.value.replace(",", "").strip()
        if not raw.isdigit():
            return await ui.reply_error(interaction, "半角の数字で金額を入力してください。")
        await self._panel.execute_asset_trade(interaction, self._symbol, self._side, int(raw))


class FundAssetPickView(ui.OwnerView):
    """社長用: 売買する銘柄を選んで金額入力モーダルを開く View。"""

    def __init__(self, owner_panel: "FundOwnerPanel", user_id: int, side: str, detail: FundDetail) -> None:
        super().__init__(user_id, timeout=120)
        self._panel = owner_panel
        self._side = side
        self._detail = detail
        aum = max(1, detail["summary"]["aum"])
        opts = []
        for sym in fund_mod.SYMBOLS:
            held_val = int(aum * detail["summary"]["weights"].get(sym, 0.0))
            if side == "sell" and held_val < 1:
                continue
            desc = f"現在保有: 約 {held_val:,} P" if side == "sell" else f"現在保有: 約 {held_val:,} P"
            opts.append(discord.SelectOption(label=fund_mod.ASSET_LABELS[sym], value=sym, description=desc))
        if opts:
            sel = discord.ui.Select(
                placeholder="購入する銘柄を選ぶ" if side == "buy" else "売却する銘柄を選ぶ",
                options=opts,
                row=0,
            )
            sel.callback = self._on_pick
            self.add_item(sel)

    async def _on_pick(self, interaction: discord.Interaction) -> None:
        vals = ui.selected_values(interaction)
        if not vals:
            return
        sym = vals[0]
        aum = max(1, self._detail["summary"]["aum"])
        avail = (
            int(self._detail["cash"])
            if self._side == "buy"
            else int(aum * self._detail["summary"]["weights"].get(sym, 0.0))
        )
        await interaction.response.send_modal(FundAssetTradeModal(self._panel, sym, self._side, avail))


class FundCommentModal(discord.ui.Modal):
    """社長用: ファンドの一言コメントを更新するフォーム。"""

    def __init__(self, owner_panel: "FundOwnerPanel", current: str) -> None:
        super().__init__(title="💬 社長コメントを更新")
        self._panel = owner_panel
        self.comment = discord.ui.TextInput(
            label=f"コメント（{fund_mod.COMMENT_MAX}文字まで・空で消去）",
            default=current[: fund_mod.COMMENT_MAX],
            required=False,
            max_length=fund_mod.COMMENT_MAX,
        )
        self.add_item(self.comment)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self._panel.execute_comment(interaction, self.comment.value)


class FundOwnerDepositModal(discord.ui.Modal):
    """社長用: 個人残高から自分のファンドへ自己資金を追加投入するフォーム。"""

    def __init__(self, owner_panel: "FundOwnerPanel", balance: int | None) -> None:
        super().__init__(title="💴 ファンドへ資金を投入")
        self._panel = owner_panel
        bal_hint = f" / 手元 {balance:,}P" if balance is not None else ""
        self.amount = discord.ui.TextInput(
            label=f"投入額（ペリカ{bal_hint}）",
            placeholder=f"最低 {fund_mod.MIN_BUY:,}P（例: 50000）",
            max_length=12,
        )
        self.add_item(self.amount)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        raw = self.amount.value.replace(",", "").strip()
        if not raw.isdigit():
            return await ui.reply_error(interaction, "半角の数字で金額を入力してください。", title="投入できません")
        await self._panel.execute_deposit(interaction, int(raw))


class FundOwnerWithdrawView(ui.OwnerView):
    """社長用: ロック分を除く持ち分から引き出す（解約する）。"""

    def __init__(self, owner_panel: "FundOwnerPanel", user_id: int) -> None:
        super().__init__(user_id, timeout=120)
        self._panel = owner_panel
        for label, ratio in (("25% 引出", 0.25), ("50% 引出", 0.50), ("引出可能全額", 1.0)):
            btn = discord.ui.Button(label=label, style=discord.ButtonStyle.danger, row=0)

            async def _cb(interaction: discord.Interaction, r: float = ratio) -> None:
                await self._panel.execute_withdraw(interaction, r)

            btn.callback = _cb
            self.add_item(btn)


class FundOwnerPanel(ui.OwnerView):
    """社長用 `/会社 状況` のファンド運用パネル（リバランス・資金投入/引出・報酬設定・チャート共有）。"""

    def __init__(
        self,
        fund_svc: FundService,
        owner_id: int,
        guild: discord.Guild | None,
        tz_hours: float = 9.0,
        period_key: str = "24h",
        company_svc: CompanyService | None = None,
        economy_svc: EconomyService | None = None,
    ) -> None:
        super().__init__(owner_id, timeout=600, owner_message="社長本人だけが操作できます。")
        self._fund = fund_svc
        self._company = company_svc
        self._economy = economy_svc
        self._guild = guild
        self._guild_id = guild.id if guild else 0
        self._tz_hours = tz_hours
        self._period = period_key
        self._build()

    def render(self) -> tuple[discord.Embed, discord.File] | None:
        detail = self._fund.detail(self._guild_id, self.owner_id, self.owner_id, self._period)
        if detail is None:
            return None
        return (
            fund_embed(detail, guild=self._guild, period_key=self._period, include_personal=True, show_portfolio=True),
            _chart_file(detail, self._guild, self._period, self._tz_hours),
        )

    def _build(self) -> None:
        self.clear_items()
        for key, (label, _) in fund_mod.PERIODS.items():
            style = discord.ButtonStyle.primary if key == self._period else discord.ButtonStyle.secondary
            b = discord.ui.Button(label=label, style=style, row=0)

            async def _p_cb(interaction: discord.Interaction, k: str = key) -> None:
                self._period = k
                self._build()
                await self._redraw(interaction)

            b.callback = _p_cb
            self.add_item(b)

        row1 = [
            ("🟢 銘柄を買う", discord.ButtonStyle.success, self._on_buy_asset),
            ("🔴 銘柄を売る", discord.ButtonStyle.danger, self._on_sell_asset),
            ("💴 資金投入", discord.ButtonStyle.primary, self._on_deposit),
            ("💸 資金引出", discord.ButtonStyle.secondary, self._on_withdraw),
        ]
        for label, style, cb in row1:
            b = discord.ui.Button(label=label, style=style, row=1)
            b.callback = cb
            self.add_item(b)

        row2 = [
            ("💬 コメント", discord.ButtonStyle.secondary, self._on_comment),
            ("💰 報酬設定", discord.ButtonStyle.secondary, self._on_fees),
            ("📢 貼る", discord.ButtonStyle.secondary, self._on_share),
        ]
        if self._company is not None:
            row2.append(("🔄 事業変更", discord.ButtonStyle.secondary, self._on_change_kind))
        for label, style, cb in row2:
            b = discord.ui.Button(label=label, style=style, row=2)
            b.callback = cb
            self.add_item(b)

    async def _redraw(self, interaction: discord.Interaction) -> None:
        rendered = self.render()
        if rendered is None:
            return await ui.reply_error(interaction, format_failure(Failure("fund_not_found")))
        embed, chart = rendered
        await interaction.response.edit_message(embed=embed, attachments=[chart], view=self)

    async def _on_buy_asset(self, interaction: discord.Interaction) -> None:
        detail = self._fund.detail(self._guild_id, self.owner_id, self.owner_id, self._period)
        if detail is None:
            return await ui.reply_error(interaction, format_failure(Failure("fund_not_found")))
        view = FundAssetPickView(self, interaction.user.id, "buy", detail)
        await ui.send_pre_edited(
            interaction,
            embed=ui.embed(
                "🟢 銘柄を買う",
                f"ファンド内の現金: **{int(detail['cash']):,} P**\n購入する銘柄を選んで金額（ペリカ）を指定してください。",
            ),
            view=view,
            ephemeral=True,
        )

    async def _on_sell_asset(self, interaction: discord.Interaction) -> None:
        detail = self._fund.detail(self._guild_id, self.owner_id, self.owner_id, self._period)
        if detail is None:
            return await ui.reply_error(interaction, format_failure(Failure("fund_not_found")))
        view = FundAssetPickView(self, interaction.user.id, "sell", detail)
        if not view.children:
            return await ui.reply_warn(interaction, "現在売却できる保有銘柄がありません。", title="🔴 銘柄を売る")
        await ui.send_pre_edited(
            interaction,
            embed=ui.embed("🔴 銘柄を売る", "売却してファンド現金へ戻す銘柄を選んでください。"),
            view=view,
            ephemeral=True,
        )

    async def _on_comment(self, interaction: discord.Interaction) -> None:
        detail = self._fund.detail(self._guild_id, self.owner_id, self.owner_id, self._period)
        if detail is None:
            return await ui.reply_error(interaction, format_failure(Failure("fund_not_found")))
        await interaction.response.send_modal(FundCommentModal(self, detail["summary"]["comment"]))

    async def execute_asset_trade(self, interaction: discord.Interaction, symbol: str, side: str, amount: int) -> None:
        ok, res = self._fund.trade_asset(self._guild_id, self.owner_id, symbol, side, amount)
        if not ok:
            assert isinstance(res, Failure)
            return await ui.reply_error(interaction, format_failure(res), title="取引できません")
        assert not isinstance(res, Failure)
        verb = "購入" if side == "buy" else "売却"
        sym_name = fund_mod.ASSET_LABELS[symbol]
        amt_txt = "全額" if (side == "sell" and amount == 0) else f"{amount:,} P"
        await interaction.response.send_message(
            embed=ui.ok_embed(
                f"{'🟢' if side == 'buy' else '🔴'} {sym_name} を{verb}しました",
                f"指定額: **{amt_txt}**\n現在の純資産総額: **{res['aum']:,} P**（基準価額 `{res['nav']:,.1f} P`）",
            ),
            ephemeral=True,
        )

    async def execute_comment(self, interaction: discord.Interaction, comment: str) -> None:
        ok, res = self._fund.set_comment(self._guild_id, self.owner_id, comment)
        if not ok:
            assert isinstance(res, Failure)
            return await ui.reply_error(interaction, format_failure(res), title="更新できません")
        rendered = self.render()
        if rendered is not None:
            embed, chart = rendered
            await interaction.response.edit_message(embed=embed, attachments=[chart], view=self)
            return
        await interaction.response.send_message(
            embed=ui.ok_embed("💬 コメントを更新しました", comment or "（消去）"), ephemeral=True
        )

    async def _on_rebalance(self, interaction: discord.Interaction) -> None:
        detail = self._fund.detail(self._guild_id, self.owner_id, self.owner_id, self._period)
        if detail is None:
            return await ui.reply_error(interaction, format_failure(Failure("fund_not_found")))
        s = detail["summary"]
        await interaction.response.send_modal(FundRebalanceModal(self, s["target_weights"], s["comment"]))

    async def _on_deposit(self, interaction: discord.Interaction) -> None:
        bal = self._economy.balance_of(self._guild_id, self.owner_id) if self._economy is not None else None
        await interaction.response.send_modal(FundOwnerDepositModal(self, bal))

    async def _on_withdraw(self, interaction: discord.Interaction) -> None:
        view = FundOwnerWithdrawView(self, interaction.user.id)
        await ui.send_pre_edited(
            interaction,
            embed=ui.embed(
                "💸 ファンドから引き出す", "引き出す割合を選んでください（社長の最低保有ロック分は残ります）。"
            ),
            view=view,
            ephemeral=True,
        )

    async def execute_deposit(self, interaction: discord.Interaction, amount: int) -> None:
        ok, res = self._fund.buy(self._guild_id, self.owner_id, self.owner_id, amount)
        if not ok:
            assert isinstance(res, Failure)
            return await ui.reply_error(interaction, format_failure(res), title="資金投入できません")
        rendered = self.render()
        if rendered is not None:
            embed, chart = rendered
            await interaction.response.edit_message(embed=embed, attachments=[chart], view=self)
            return
        assert not isinstance(res, Failure)
        await interaction.response.send_message(
            embed=ui.ok_embed("💴 資金を投入しました", f"**{res['amount']:,} P** をファンドへ投入しました。"),
            ephemeral=True,
        )

    async def execute_withdraw(self, interaction: discord.Interaction, ratio: float) -> None:
        ok, res = self._fund.sell(self._guild_id, self.owner_id, self.owner_id, ratio)
        if not ok:
            assert isinstance(res, Failure)
            return await ui.reply_error(interaction, format_failure(res), title="引き出せません")
        assert not isinstance(res, Failure)
        await interaction.response.send_message(
            embed=ui.ok_embed(
                "💸 資金を引き出しました",
                f"`{res['units']:.2f}口` を解約し、**{res['amount']:,} P** を個人残高へ戻しました。",
            ),
            ephemeral=True,
        )

    async def _on_fees(self, interaction: discord.Interaction) -> None:
        detail = self._fund.detail(self._guild_id, self.owner_id, self.owner_id, self._period)
        if detail is None:
            return await ui.reply_error(interaction, format_failure(Failure("fund_not_found")))
        s = detail["summary"]
        await interaction.response.send_modal(FundFeeModal(self, s["mgmt_fee"], s["perf_fee"]))

    async def _on_share(self, interaction: discord.Interaction) -> None:
        detail = self._fund.detail(self._guild_id, self.owner_id, self.owner_id, self._period)
        if detail is None:
            return await ui.reply_error(interaction, format_failure(Failure("fund_not_found")))
        pub = _detail_for_public(detail)
        embed = fund_embed(pub, guild=self._guild, period_key=self._period, include_personal=False)
        chart = _chart_file(pub, self._guild, self._period, self._tz_hours)
        await interaction.response.send_message(embed=embed, file=chart, allowed_mentions=NONE)

    async def _on_change_kind(self, interaction: discord.Interaction) -> None:
        if self._company is None:
            return await ui.reply_error(interaction, "事業変更が利用できません。")
        from cogs.company.views import KindView

        view = KindView(self._company, interaction.user.id, fund_mod.FUND_KIND)
        await ui.send_pre_edited(interaction, embed=view.embed(), view=view, ephemeral=True)

    async def execute_rebalance(self, interaction: discord.Interaction, weights: dict[str, int], comment: str) -> None:
        ok, res = self._fund.rebalance(self._guild_id, self.owner_id, weights, comment)
        if not ok:
            assert isinstance(res, Failure)
            return await ui.reply_error(interaction, format_failure(res), title="リバランスできません")
        rendered = self.render()
        if rendered is None:
            return await ui.reply_error(interaction, format_failure(Failure("fund_not_found")))
        embed, chart = rendered
        await interaction.response.edit_message(embed=embed, attachments=[chart], view=self)

    async def execute_fee_update(self, interaction: discord.Interaction, mgmt_pct: float, perf_pct: float) -> None:
        ok, res = self._fund.update_fees(self._guild_id, self.owner_id, mgmt_pct, perf_pct)
        if not ok:
            assert isinstance(res, Failure)
            return await ui.reply_error(interaction, format_failure(res), title="設定できません")
        rendered = self.render()
        if rendered is None:
            return await ui.reply_error(interaction, format_failure(Failure("fund_not_found")))
        embed, chart = rendered
        await interaction.response.edit_message(embed=embed, attachments=[chart], view=self)
