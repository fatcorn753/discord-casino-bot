"""投資信託ファンドの入力モーダル群（cogs/market/fund_views.py から利用・再エクスポート）。"""

from typing import TYPE_CHECKING

import discord

from cogs.shared import ui
from cogs.shared.amount import typed_amount
from domain import fund as fund_mod

if TYPE_CHECKING:
    from cogs.market.fund_views import FundOwnerPanel, FundPanel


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
        amount = typed_amount(self.amount.value)
        if amount is None:
            return await ui.reply_error(interaction, "数字で金額を入力してください。", title="設定できません")
        await self._panel.execute_sip(interaction, amount)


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
        amount = typed_amount(self.amount.value)
        if amount is None:
            return await ui.reply_error(interaction, "数字で金額を入力してください。", title="購入できません")
        await self._panel.execute_buy(interaction, amount)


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
        amount = typed_amount(self.amount.value)
        if amount is None:
            return await ui.reply_error(interaction, "数字で金額を入力してください。")
        await self._panel.execute_asset_trade(interaction, self._symbol, self._side, amount)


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
        amount = typed_amount(self.amount.value)
        if amount is None:
            return await ui.reply_error(interaction, "数字で金額を入力してください。", title="投入できません")
        await self._panel.execute_deposit(interaction, amount)
