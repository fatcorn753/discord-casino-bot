"""注文フロー共通の部品: 確認ダイアログ・セッション・口数/金額の計算と定数。"""

import math
import random
from typing import TYPE_CHECKING

import discord

from cogs.shared.confirm import confirm_action, confirmed_reply, user_session
from domain import market
from domain.ports import get_catalogs
from domain.ports.session import ISessionGuard

if TYPE_CHECKING:
    from cogs.market.cog import MarketCog

RNG = random.SystemRandom()
CONFIRM_FROM = get_catalogs().market().market.confirm_from  # この額以上の売買は確認ボタンを挟む


def margin_quote(collateral: int, leverage: int, price: float, spread: float = 0.0) -> tuple[int, float, int, int]:
    """証拠金予算（預かり総額。うちスプレッドは担保から差し引かれる）とレバレッジで建てられる最大の (口数, 実際の総額, 預かり額, スプレッド)。

    預かり額・スプレッドの式は repo（infra/db/margin/trading.py）と同じ。預かり額 <= collateral を満たす最大口数を返す。
    実質担保は 預かり額 − スプレッド。
    """
    if collateral <= 0 or leverage <= 0 or price <= 0:
        return 0, 0.0, 0, 0
    spread = max(0.0, spread)
    units = int(collateral * leverage * market.UNIT // price)
    while units > 0:
        notional = units * price / market.UNIT
        margin = math.ceil(round(notional / leverage, 6))
        fee = math.ceil(round(notional * spread, 6))
        if margin <= collateral:
            return units, notional, margin, fee
        units -= 1
    return 0, 0.0, 0, 0


async def default_confirmed_reply(interaction: discord.Interaction, needed: bool, title: str, text: str, label: str):
    """大きな取引は、確認ボタンを出す。進んでよければ「返信に使う関数」を返し、やめたなら None を返す。"""
    return await confirmed_reply(interaction, needed, title, text, label, confirm_fn=confirm_action)


def units_from(have: int, percent: int | None) -> int | None:
    """売る・買い戻す口数。percent（1〜100）ならその割合（端数でも最低1口）、省略か100以上なら None（全部）。"""
    if percent is not None and 0 < percent < 100:
        return max(1, have * percent // 100)
    return None


def worth(have: int, units: int | None, price: float) -> float:
    """売買する分（units が None なら全部）の、いまの価格での金額。確認を挟むかの判定に使う。"""
    return (have if units is None else min(units, have)) * price // market.UNIT


def spread_note(cog: "MarketCog", symbol: str) -> str:
    """#155: 情報漏洩度（噂・決算告知）が高い銘柄の、スプレッド注意書き。ほぼ0なら空文字（専門用語は出さない）。"""
    pct = cog._market_svc.trade_spread_pct(symbol)
    if pct < 0.05:
        return ""
    return f"\n⚠️ 不穏な噂（または決算の告知）により、この銘柄は売買のスプレッドが約 **{pct:.1f}%** 上乗せされています。"


def margin_jump_note(cog: "MarketCog", symbol: str) -> str:
    """#155: 告知後の決算対象銘柄は、発表前の急変動に備えて必要証拠金が上がっていることの注意書き。"""
    now = cog._market_svc.clock.now_ts()
    if symbol in cog._market_svc.earnings_margin_jump(now):
        return "\n⚠️ 決算前の急変動に備え、この銘柄を建てるときの必要証拠金が上がっています。"
    return ""


async def run_trade(sessions: ISessionGuard, interaction: discord.Interaction, action) -> None:
    """売買（action(uid)）の間は「プレイ中」にして、ゲームの最中に残高を動かせないようにする。"""
    async with user_session(sessions, interaction, "いまは取引できません") as ok:
        if ok:
            await action(interaction.user.id)
