"""`/共済 板` の P2P 売買・入札モーダル群（cogs/kyosai/board_panel.py から利用・再エクスポート）。"""

from typing import TYPE_CHECKING

import discord

from cogs.shared.amount import optional_amount, reject_bad_amount, typed_amount
from domain.ports.contracts import KyosaiBuyableOffer, KyosaiSellableOffer

if TYPE_CHECKING:
    from cogs.kyosai.board_panel import BoardPanel


class BuyOfferModal(discord.ui.Modal):
    """オファー枠からの分割購入口数の入力。"""

    def __init__(self, panel: "BoardPanel", offer: KyosaiBuyableOffer):
        super().__init__(title=f"🛒 オファー #{offer['id']} を購入")
        self.panel = panel
        self.offer = offer
        self.units: discord.ui.TextInput[BuyOfferModal] = discord.ui.TextInput(
            label=f"購入口数（1〜{offer['effective_units']:,}口）",
            default=str(offer["effective_units"]),
            required=False,
            max_length=10,
        )
        self.add_item(self.units)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        ok, units = optional_amount(self.units.value or "")
        if not ok:
            await reject_bad_amount(interaction)
            return
        qty = self.offer["effective_units"] if units is None else units
        await self.panel.do_buy(interaction, self.offer["id"], qty)


class SellOfferModal(discord.ui.Modal):
    """買いオファーへ売る口数の入力。"""

    def __init__(self, panel: "BoardPanel", offer: KyosaiSellableOffer, max_units: int):
        super().__init__(title=f"🏷️ 買いオファー #{offer['id']} に売る")
        self.panel = panel
        self.offer = offer
        self.max_units = max_units
        self.units: discord.ui.TextInput[SellOfferModal] = discord.ui.TextInput(
            label=f"売る口数（1〜{max_units:,}口）",
            default=str(max_units),
            required=False,
            max_length=10,
        )
        self.add_item(self.units)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        ok, units = optional_amount(self.units.value or "")
        if not ok:
            await reject_bad_amount(interaction)
            return
        qty = self.max_units if units is None else units
        await self.panel.do_sell(interaction, self.offer["id"], qty)


class BidOfferModal(discord.ui.Modal):
    """競りオファー枠への（単価 × 希望口数）入札入力。"""

    def __init__(self, panel: "BoardPanel", offer: KyosaiBuyableOffer):
        super().__init__(title=f"🔨 競りオファー #{offer['id']} に入札")
        self.panel = panel
        self.offer = offer
        self.unit_price: discord.ui.TextInput[BidOfferModal] = discord.ui.TextInput(
            label=f"入札単価（{offer['min_bid_unit_price']:,}ペリカ/口 以上）",
            default=str(offer["min_bid_unit_price"]),
            required=True,
            max_length=12,
        )
        self.units: discord.ui.TextInput[BidOfferModal] = discord.ui.TextInput(
            label=f"希望口数（1〜{offer['effective_units']:,}口）",
            default=str(offer["effective_units"]),
            required=False,
            max_length=10,
        )
        self.add_item(self.unit_price)
        self.add_item(self.units)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        unit_price = typed_amount(self.unit_price.value)
        ok_u, units = optional_amount(self.units.value or "")
        if unit_price is None or not ok_u:
            await reject_bad_amount(interaction)
            return
        qty = self.offer["effective_units"] if units is None else units
        await self.panel.do_bid_offer(interaction, self.offer["id"], unit_price, qty)


class AskOfferModal(discord.ui.Modal):
    """逆競り枠（買いオファーの競り）への売り入札（希望売却単価 × 希望口数）の入力（#239）。

    希望売却単価は 0 〜 min(買い上限単価, いま入札できる上限) ペリカ/口。安い単価ほど締切時に優先して約定される。
    """

    def __init__(self, panel: "BoardPanel", offer: KyosaiSellableOffer, max_units: int):
        ceiling = offer["unit_price"]
        max_ask = offer["max_ask_unit_price"]
        top = min(ceiling, max_ask) if max_ask is not None else ceiling
        super().__init__(title=f"🔨 逆競りオファー #{offer['id']} に売り入札")
        self.panel = panel
        self.offer = offer
        self.max_units = max_units
        self.unit_price: discord.ui.TextInput[AskOfferModal] = discord.ui.TextInput(
            label=f"希望売却単価（0〜{top:,}ペリカ/口）",
            default=str(top),
            required=True,
            max_length=12,
        )
        self.units: discord.ui.TextInput[AskOfferModal] = discord.ui.TextInput(
            label=f"希望口数（1〜{max_units:,}口）",
            default=str(max_units),
            required=False,
            max_length=10,
        )
        self.add_item(self.unit_price)
        self.add_item(self.units)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        unit_price = typed_amount(self.unit_price.value)
        ok_u, units = optional_amount(self.units.value or "")
        if unit_price is None or not ok_u:
            await reject_bad_amount(interaction)
            return
        qty = self.max_units if units is None else units
        await self.panel.do_ask(interaction, self.offer["id"], unit_price, qty)
