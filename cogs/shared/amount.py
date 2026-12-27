"""金額の入力欄に、自分の現在の残高を見せる。

金額の欄は、押すと候補の枠が開く。そこに残高を1行だけ出す。カジノの賭け金は、半額・全額の候補も出す（`bet_choices`）。
数字を打ち始めると、その数字に残高を添えた1行になり、そのまま選べる。
`_` で始まるファイルは部品で、Bot は読み込まない。コマンドの `amount` / `bet` などの欄に
`@app_commands.autocomplete(bet=...)` でつなぐ。
"""

import unicodedata
from collections.abc import Awaitable, Callable

import discord
from discord import app_commands

from cogs.shared import ui
from services.economy import EconomyService


def own_balance(economy: EconomyService, guild_id: int | None, user_id: int) -> int | None:
    """いまの残高。口座を作らずに読む（初めての人は、最初に遊ぶときに初期支給が入る額を返す）。DM などサーバー外は None。"""
    if guild_id is None:
        return None
    return economy.peek_balance(guild_id, user_id)


def typed_amount(current: str) -> int | None:
    """入力途中の文字列を整数にする（全角・カンマ可）。数字でなければ None。"""
    text = unicodedata.normalize("NFKC", current).replace(",", "").strip()
    return int(text) if text.isascii() and text.isdigit() else None


def optional_amount(raw: str) -> tuple[bool, int | None]:
    """空欄にできる金額の欄を読む。空欄なら (True, None)、数字なら (True, 値)、それ以外は (False, None)。"""
    if not unicodedata.normalize("NFKC", raw).replace(",", "").strip():
        return True, None
    amount = typed_amount(raw)
    return amount is not None, amount


def optional_signed_int(raw: str) -> tuple[bool, int | None]:
    """符号付き整数の欄を読む（バンドの下限 L・上限 U など負数を許す。#255）。

    空欄なら (True, None)、`+20` / `-20` / `0` などの符号付き整数なら (True, 値)、それ以外は (False, None)。
    """
    text = unicodedata.normalize("NFKC", raw).replace(",", "").strip()
    if not text:
        return True, None
    body = text[1:] if text[0] in "+-" else text
    if body.isascii() and body.isdigit():
        return True, int(text)
    return False, None


async def reject_bad_amount(interaction: discord.Interaction) -> None:
    """金額の欄に数字以外が入っていたときの返事（Modal 共通）。"""
    await ui.reply_error(interaction, "半角の数字で入れてください。", title="金額が正しくありません")


class AmountModal(discord.ui.Modal):
    """金額を1つ入れる Modal。空欄を許すとき（required=False）は、空欄を None として on_amount に渡す。"""

    def __init__(
        self,
        *,
        title: str,
        label: str,
        required: bool,
        on_amount: Callable[[discord.Interaction, int | None], Awaitable[None]],
        max_length: int = 12,
    ) -> None:
        super().__init__(title=title)
        self._on_amount = on_amount
        self.amount: discord.ui.TextInput[AmountModal] = discord.ui.TextInput(
            label=label, required=required, max_length=max_length
        )
        self.add_item(self.amount)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        ok, amount = optional_amount(self.amount.value)
        if not ok:
            await reject_bad_amount(interaction)
            return
        await self._on_amount(interaction, amount)


def balance_choices(
    economy: EconomyService,
    interaction: discord.Interaction,
    current: str,
    minimum: int,
    maximum: int | None = None,
) -> list[app_commands.Choice[int]]:
    """残高を見せる、1行だけの候補。

    - 範囲（minimum 以上、maximum があればそれ以下）内の数字を入力中なら「500（残高 8,000ペリカ）」。選ぶと、その数字になる。
    - それ以外（空・範囲外）は「残高 8,000ペリカ」。選ぶと minimum になるので、見るだけなら選ばずに数字を打つ。
    DM では候補を出さない。
    """
    balance = own_balance(economy, interaction.guild_id, interaction.user.id)
    if balance is None:
        return []
    typed = typed_amount(current)
    if typed is not None and typed >= minimum and (maximum is None or typed <= maximum):
        return [app_commands.Choice(name=f"{typed:,}（残高 {balance:,}ペリカ）", value=typed)]
    return [app_commands.Choice(name=f"残高 {balance:,}ペリカ（選ぶと {minimum:,} になります）", value=minimum)]


def bet_choices(
    economy: EconomyService, interaction: discord.Interaction, current: str, minimum: int, times: int = 1
) -> list[app_commands.Choice[int]]:
    """賭け金の候補。何も打っていないときは、残高の行の下に、半額と全額を実際の額で出す。

    先頭は残高の行（選んでも最小の額）のままにする。うっかり先頭を選んで、全額を賭けることがないように。
    times は同じ額を続けて賭ける回数（パチンコの連続）。合計が残高に収まるように、1回分に割る。
    """
    choices = balance_choices(economy, interaction, current, minimum)
    balance = own_balance(economy, interaction.guild_id, interaction.user.id)
    if balance is None or current.strip():
        return choices
    suffix = f" × {times}回" if times > 1 else ""
    for label, total in (("半額", balance // 2), ("全額", balance)):
        if (value := total // times) >= minimum:
            choices.append(app_commands.Choice(name=f"{label} {value:,}ペリカ{suffix}", value=value))
    return choices
