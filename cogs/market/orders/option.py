"""オプション（コール/プット/ペア）の買い・オプション売り（旧「裸売り」）・途中決済。"""

import math
from collections.abc import Callable
from typing import TYPE_CHECKING

import discord

from cogs.market import orders
from cogs.market.bond_embeds import due_text
from cogs.market.embeds import option_line, option_target_text
from cogs.shared import ui
from cogs.shared.messages import format_failure
from domain import market
from domain import options as opt
from domain.errors import Failure, fail

from .common import CONFIRM_FROM, run_trade

if TYPE_CHECKING:
    from cogs.market.cog import MarketCog

_ELEVATED_MARGIN_NOTE = {
    "earnings": "\n⚠️ 決算前の急変動に備え、必要証拠金が上がっています。",
    "volatility": "\n⚠️ 値動きの大きさに備え、必要証拠金が上がっています。",
}


def _pct_label(sign: int, move: float) -> str:
    return "0%" if move == 0 else f"{round(sign * move * 100, 2):+g}%"


async def option_buy(
    cog: "MarketCog",
    interaction: discord.Interaction,
    kind: str,
    symbol: str,
    amount: int,
    symbol2: str | None = None,
    target: float | None = None,
    *,
    confirm_fn: Callable | None = None,
) -> None:
    """爆騰コール・暴落プット・ペア・ワラントを買う。満期は6時間後。損失は掛け金だけ。"""
    sym, (name, emoji, _hint) = market.BY_KEY[symbol], opt.KINDS[kind]
    pair = kind == opt.PAIR
    if pair and (symbol2 is None or symbol2 == symbol or symbol2 not in market.BY_KEY):
        await ui.reply_error(
            interaction,
            "「銘柄」と、ちがう銘柄を「相手」に選んでください。",
            title="ペア・ワラントは、2つの銘柄が必要です",
        )
        return
    strike_pct = target / 100 if target is not None else opt.default_strike_pct(symbol)
    if not pair and not opt.is_valid_strike_pct(strike_pct):
        await ui.reply_error(
            interaction,
            format_failure(fail("option_target_pct_range", max_pct=opt.MAX_TARGET_PCT)),
            title=f"{name}を買えません",
        )
        return
    other = market.BY_KEY[symbol2] if pair and symbol2 is not None else None
    title_sym = f"{sym.name} vs {other.name}" if other is not None else sym.name
    seconds = opt.OPTION_HOURS * 3600
    fn = orders.default_confirmed_reply if confirm_fn is None else confirm_fn

    def quote(gid: int, price: float) -> tuple[Failure | None, float, int, int]:
        now = cog._market_svc.clock.now_ts()
        events = cog._market_svc.option_events(now)
        rf = cog._market_svc.risk_free_per_day(gid)
        if pair and symbol2 is not None:
            per = opt.pair_ask_rate(sym.key, symbol2, seconds, now, events, risk_free_per_day=rf)
            strike = price
        else:
            strike = opt.strike_for(kind, price, strike_pct)
            if strike <= 0:
                return fail("option_target_pct_range", max_pct=opt.MAX_TARGET_PCT), strike, 0, 0
            if not opt.is_reachable_strike(kind, strike):
                return (
                    fail("option_strike_unreachable", min_price=market.MIN_PRICE, max_price=market.MAX_PRICE),
                    strike,
                    0,
                    0,
                )
            per = opt.ask_per_unit(kind, sym.key, price, strike, seconds, now, events, risk_free_per_day=rf)
        ok_units, quoted = opt.units_for_budget(amount, per)
        if not ok_units:
            assert isinstance(quoted, Failure)
            return quoted, strike, 0, 0
        assert isinstance(quoted, int)
        return None, strike, quoted, math.ceil(round(quoted * per, 6))

    def target_text(price: float, strike: float, units: int, cost: int) -> str:
        return option_target_text(kind, sym, other, strike_pct, price, strike, units, cost)

    async def run(uid: int) -> None:
        gid = ui.guild_id_of(interaction)
        price = cog._market_svc.latest_price(sym.key)
        err, strike, units, cost = quote(gid, price)
        if err is not None:
            await ui.reply_error(interaction, format_failure(err), title=f"{name}を買えません")
            return
        if units < 1:
            await ui.reply_error(
                interaction, "その掛け金では 1口も買えません。掛け金を増やしてください。", title=f"{name}を買えません"
            )
            return
        reply = await fn(
            interaction,
            cost >= CONFIRM_FROM,
            f"{name}を買いますか？",
            f"{emoji} **{title_sym}**（{opt.OPTION_HOURS}時間満期）\n掛け金 **{ui.pelica(cost)}**（途中のロスカットはなく、最大の損失はこの掛け金だけ）\n"
            + target_text(price, strike, units, cost),
            f"{name}を買う",
        )
        if reply is None:
            return
        res_ok, res = cog._market_svc.option_buy(
            gid, uid, kind, sym.key, amount, symbol2=symbol2, strike_pct=None if pair else strike_pct
        )
        if not res_ok:
            await ui.reply_error(interaction, format_failure(res), title=f"{name}を買えませんでした")
            return
        assert not isinstance(res, Failure)
        await reply(
            embed=ui.ok_embed(
                f"{emoji} {interaction.user.display_name} が【{name}】{title_sym}を買いました（{opt.OPTION_HOURS}時間満期）",
                f"掛け金: **{ui.pelica(res['cost'])}**（★途中ロスカットなし・最大損失はこの掛け金のみ）\n"
                + target_text(res["spot"], res["strike"], res["units"], res["cost"])
                + f"\n満期: {due_text(res['expiry'])}（満期の価格で自動で決済されます）\n"
                "満期の前でも、`/証券 保有` のパネルか `/証券 決済` で、いまの値段で売れます。",
            )
        )

    await run_trade(cog._sessions, interaction, run)


async def option_write(
    cog: "MarketCog",
    interaction: discord.Interaction,
    kind: str,
    symbol: str,
    amount: int,
    target: float | None = None,
    *,
    confirm_fn: Callable | None = None,
) -> None:
    """コール・プットのオプション売り。帝愛に売って、プレミアムを先にもらう。必要証拠金を預け、満期に損失を払う。"""
    sym, label = market.BY_KEY[symbol], opt.SHORT_NAMES[kind]
    strike_pct = target / 100 if target is not None else opt.default_strike_pct(symbol)
    if not opt.is_valid_strike_pct(strike_pct):
        await ui.reply_error(
            interaction,
            format_failure(fail("option_target_pct_range", max_pct=opt.MAX_TARGET_PCT)),
            title=f"{label}できません",
        )
        return
    sign = 1 if kind == opt.CALL else -1
    seconds = opt.OPTION_HOURS * 3600
    fn = orders.default_confirmed_reply if confirm_fn is None else confirm_fn

    def quote(gid: int, price: float) -> tuple[Failure | None, float, int, int, int, str | None]:
        now = cog._market_svc.clock.now_ts()
        events = cog._market_svc.option_events(now)
        rf = cog._market_svc.risk_free_per_day(gid)
        strike = opt.strike_for(kind, price, strike_pct)
        if strike <= 0:
            return fail("option_target_pct_range", max_pct=opt.MAX_TARGET_PCT), strike, 0, 0, 0, None
        if not opt.is_reachable_strike(kind, strike):
            return (
                fail("option_strike_unreachable", min_price=market.MIN_PRICE, max_price=market.MAX_PRICE),
                strike,
                0,
                0,
                0,
                None,
            )
        per_margin = opt.margin_per_unit(kind, sym.key, price, strike, seconds, now, events)
        ok_units, quoted = opt.units_for_budget(amount, per_margin)
        if not ok_units:
            assert isinstance(quoted, Failure)
            return quoted, strike, 0, 0, 0, None
        assert isinstance(quoted, int)
        bid = opt.bid_per_unit(kind, sym.key, price, strike, seconds, now, events, risk_free_per_day=rf)
        elevation = opt.margin_elevation_kind(kind, sym.key, price, strike, seconds, now, events)
        return (
            None,
            strike,
            quoted,
            math.ceil(round(quoted * per_margin, 6)),
            max(0, int(bid * quoted)),
            elevation,
        )

    async def run(uid: int) -> None:
        gid = ui.guild_id_of(interaction)
        price = cog._market_svc.latest_price(sym.key)
        err, strike, units, margin, premium, elevation = quote(gid, price)
        if err is not None:
            await ui.reply_error(interaction, format_failure(err), title=f"{label}できません")
            return
        if units < 1:
            await ui.reply_error(
                interaction, "その証拠金では 1口も売れません。証拠金を増やしてください。", title=f"{label}できません"
            )
            return
        m1, m2 = opt.preview_moves(kind, strike_pct)
        loss1 = opt.intrinsic(kind, units, price * (1 + sign * m1), strike)
        loss2 = opt.intrinsic(kind, units, price * (1 + sign * m2), strike)
        cond = "を超えて上がる" if kind == opt.CALL else "を下回る"
        pct_text = "0.0%" if strike_pct == 0 else f"{sign * strike_pct * 100:+.1f}%"
        elevation_line = _ELEVATED_MARGIN_NOTE[elevation] if elevation else ""
        no_loss_cond = "下回れば" if kind == opt.CALL else "上回れば"
        idle_note = (
            f"いまより有利な基準のため、動かなくても損失が出ます（満期に基準を{no_loss_cond}損失なし）。"
            if strike_pct < 0
            else "相場が動かなければ、プレミアムが丸ごと利益です。"
        )
        reply = await fn(
            interaction,
            True,
            f"{label}しますか？（損失が証拠金を超えると借金になります）",
            f"**{sym.name}** の{'コール' if kind == opt.CALL else 'プット'}を、帝愛に売ります（{opt.OPTION_HOURS}時間満期）。\n"
            f"今すぐ受け取る **プレミアム {ui.pelica(premium)}**　預ける **証拠金 {ui.pelica(margin)}**{elevation_line}\n"
            f"**{market.fmt(strike)}**（現在の{pct_text}）{cond}と、その差が**あなたの損失**です。"
            f"価格が{_pct_label(sign, m1)}で損失 約{loss1:,}ペリカ、{_pct_label(sign, m2)}で約{loss2:,}ペリカ。"
            f"**証拠金を超えた分は、帝愛の借金になります。**{idle_note}"
            "途中で買い戻して閉じることもできます。",
            f"{label}する",
        )
        if reply is None:
            return
        ok, res = cog._market_svc.option_write(gid, uid, kind, sym.key, amount, strike_pct=strike_pct)
        if not ok:
            await ui.reply_error(interaction, format_failure(res), title=f"{label}できませんでした")
            return
        assert not isinstance(res, Failure)
        await reply(
            embed=ui.ok_embed(
                f"🎰 {interaction.user.display_name} が【{label}】{sym.name}を建てました（{opt.OPTION_HOURS}時間満期）",
                f"プレミアム **{ui.pelica(res['premium'])}** を受け取りました。証拠金 **{ui.pelica(res['margin'])}** を預けています。\n"
                f"満期の価格が **{market.fmt(res['strike'])}** を{'超えない' if kind == opt.CALL else '下回らない'}かぎり、損失はありません。\n"
                f"満期: {due_text(res['expiry'])}（自動で決済。損失は証拠金から払い、超えた分は借金）\n"
                "満期の前でも、`/証券 保有` のパネルか `/証券 決済` で、買い戻して閉じられます。",
            )
        )

    await run_trade(cog._sessions, interaction, run)


async def option_sell(
    cog: "MarketCog",
    interaction: discord.Interaction,
    option_id: int,
    *,
    confirm_fn: Callable | None = None,
) -> None:
    """オプションを、満期の前に手放す。買いはいまの値段（売値）で売り、売りポジションは買値で買い戻す。"""
    fn = orders.default_confirmed_reply if confirm_fn is None else confirm_fn

    async def run(uid: int) -> None:
        gid = ui.guild_id_of(interaction)
        cog._market_svc.option_settle(gid, cog._market_svc.clock.now_ts())
        row = next((r for r in cog._market_svc.active_options(gid, uid) if r["id"] == option_id), None)
        if row is None:
            await ui.reply_error(interaction, "その番号のオプションは持っていません。", title="売れません")
            return
        short, prices, now = row["side"] == "short", cog._market_svc.latest_prices(), cog._market_svc.clock.now_ts()
        if short:
            cost = cog._market_svc.option_close_cost(gid, row, now, prices)
            text = (
                f"{option_line(row, prices)}\n買い戻しの費用 **{ui.pelica(cost)}**（預けた証拠金 {ui.pelica(row['margin'])}）。"
                + (
                    f"\n⚠️ 費用が証拠金を **{cost - row['margin']:,}ペリカ** 超えるので、その分は借金になります。"
                    if cost > row["margin"]
                    else f"証拠金から払って、**{ui.pelica(row['margin'] - cost)}** が戻ります。"
                )
            )
            needs = cost >= CONFIRM_FROM or cost > row["margin"]
        else:
            value = cog._market_svc.option_value(gid, row, now, prices)
            text = f"{option_line(row, prices)}\nいま売ると **{ui.pelica(value)}** です（掛け金 {ui.pelica(row['premium'])}）。"
            needs = value >= CONFIRM_FROM
        reply = await fn(
            interaction,
            needs,
            "オプションを買い戻しますか？" if short else "オプションを売りますか？",
            text,
            "買い戻す" if short else "売る",
        )
        if reply is None:
            return
        ok, got = cog._market_svc.option_sell(gid, uid, option_id)
        if not ok:
            await ui.reply_error(interaction, format_failure(got), title="できませんでした")
            return
        assert not isinstance(got, Failure)
        if short:
            pnl = row["premium"] + got - row["margin"]  # got は、証拠金の戻り（マイナスなら、借金にした額）
            body = f"買い戻しました。証拠金の戻り: **{ui.pelica(max(0, got))}**" + (
                f"\n借金にした額: **{ui.pelica(-got)}**" if got < 0 else ""
            )
            body += f"\n受け取ったプレミアム {ui.pelica(row['premium'])} と合わせた損益: **{pnl:+,}ペリカ**"
            good = pnl >= 0
        else:
            body = f"受け取り: **{ui.pelica(got)}**（掛け金との差 {got - row['premium']:+,}ペリカ）"
            good = got >= row["premium"]
        body += f"\n残高: **{ui.pelica(cog._economy_svc.balance_of(gid, uid))}**"
        title = (
            f"{interaction.user.display_name} が買い戻しました"
            if short
            else f"{interaction.user.display_name} がオプションを売りました"
        )
        await reply(embed=ui.embed(title, body, ui.OK if good else ui.ERROR))

    await run_trade(cog._sessions, interaction, run)
