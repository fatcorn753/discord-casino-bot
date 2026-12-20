"""投資信託ファンドの投資家パネル（/証券 ファンド）および社長運用パネル（/会社 状況）。"""

import discord

from cogs.market.fund_embeds import chart_file as _chart_file
from cogs.market.fund_embeds import detail_for_public as _detail_for_public
from cogs.market.fund_embeds import fund_embed as fund_embed
from cogs.market.fund_modals import (
    FundAssetTradeModal as FundAssetTradeModal,
)
from cogs.market.fund_modals import (
    FundBuyModal as FundBuyModal,
)
from cogs.market.fund_modals import (
    FundCommentModal as FundCommentModal,
)
from cogs.market.fund_modals import (
    FundFeeModal as FundFeeModal,
)
from cogs.market.fund_modals import (
    FundOwnerDepositModal as FundOwnerDepositModal,
)
from cogs.market.fund_modals import (
    FundSipModal as FundSipModal,
)
from cogs.shared import ui
from cogs.shared.messages import format_failure
from domain import fund as fund_mod
from domain.errors import Failure
from domain.ports.contracts import FundDetail, FundSummary
from services.company import CompanyService
from services.economy import EconomyService
from services.fund import FundService

NONE = discord.AllowedMentions.none()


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


class FundOwnerWithdrawView(ui.OwnerView):
    """社長用: ロック分を除く持ち分から引き出す（解約する）。"""

    def __init__(self, owner_panel: "FundOwnerPanel", user_id: int) -> None:
        super().__init__(user_id, timeout=120)
        self._panel = owner_panel
        self._done = False
        for label, ratio in (("25% 引出", 0.25), ("50% 引出", 0.50), ("引出可能全額", 1.0)):
            btn = discord.ui.Button(label=label, style=discord.ButtonStyle.danger, row=0)

            async def _cb(interaction: discord.Interaction, r: float = ratio) -> None:
                if self._done:
                    await ui.reply_error(interaction, "すでに引き出し処理を実行済みです。", title="処理済み")
                    return
                self._done = True
                self.stop()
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
