"""/証券（注文・保有・市況・決済）— 4銘柄（CSトークン・TEIO重工・NUMAバイオ・GOLD地金）と債券の売買、価格のチャート。"""

import io
import logging
import random
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from cogs.market import feed, orders
from cogs.market.bond_embeds import KIND_CHOICES
from cogs.market.embeds import (
    CORRELATION_MINUTES,
    HOLDER_ROWS,
    LIVE_MINUTES,
    TICK_MINUTES,
    chart_embed,
    holdings_embed,
    summary_embed,
)
from cogs.market.fund_views import FundPanel
from cogs.market.market_chart import render_market_chart, render_market_summary_chart
from cogs.market.views import HoldingsView, MarketView
from cogs.market.views import OptionAmountModal as OptionAmountModal
from cogs.shared import logthrottle, ui
from cogs.shared.amount import balance_choices, own_balance, typed_amount
from cogs.shared.announce import announce_channel
from cogs.shared.messages import format_failure
from domain import bonds, market, market_events
from domain import options as opt
from domain import schedule_order as sched_mod
from domain.errors import Failure
from domain.ports import get_catalogs
from domain.ports.repos import IGuildRepo
from domain.ports.session import ISessionGuard
from services.economy import EconomyService
from services.fund import FundService
from services.market import MarketService
from services.teiai import TeiaiService

_log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from cogs.shared.bot import CasinoBot

RNG = random.SystemRandom()
KEEP_DAYS = get_catalogs().market().market.keep_days  # 価格の履歴を残す日数
CONFIRM_FROM = orders.CONFIRM_FROM
PERIOD_CHOICES = [app_commands.Choice(name=label, value=key) for key, (label, _) in market.PERIODS.items()]
SYMBOL_CHOICES = [app_commands.Choice(name=f"{s.emoji} {s.name}", value=s.key) for s in market.SYMBOLS]
STOCK_LEVERAGE_CHOICES = [  # 株のレバレッジ。買いの1倍は現物買いになる
    app_commands.Choice(name="1倍（買いなら現物）", value=1),
    *[app_commands.Choice(name=f"{n}倍", value=n) for n in market.SHORT_LEVERAGES if n != 1],
]
STOCK_SIDE_CHOICES = [
    app_commands.Choice(name="買い（上がると利益）", value="long"),
    app_commands.Choice(name="空売り（下がると利益）", value="short"),
]
OPTION_KIND_CHOICES = [
    app_commands.Choice(name="🚀 コール（上がると当たり／売りは上がると損）", value=opt.CALL),
    app_commands.Choice(name="📉 プット（下がると当たり／売りは下がると損）", value=opt.PUT),
]
OPTION_SIDE_CHOICES = [
    app_commands.Choice(name="買い（損失は掛け金のみ）", value="buy"),
    app_commands.Choice(name="売り（証拠金を超えた損失は借金）", value="sell"),
]
ORDER_MIN = 10  # 株（現物・信用）の金額の欄の下限（信用の担保の下限 market.SHORT_MIN_MARGIN と同じ額）
PERCENT_STEPS = (25, 50, 75, 100)  # 金額・割合の候補に出す %


class MarketCog(commands.Cog):
    def __init__(
        self,
        bot: commands.Bot,
        config: dict[str, Any],
        market_svc: MarketService,
        economy_svc: EconomyService,
        teiai_svc: TeiaiService,
        guild_repo: IGuildRepo,
        sessions: ISessionGuard,
        fund_svc: FundService | None = None,
    ):
        self.bot = bot
        self._config = config
        self._market_svc = market_svc
        self._economy_svc = economy_svc
        self._teiai = teiai_svc
        self._guild_repo = guild_repo
        self._sessions = sessions
        self._fund_svc = fund_svc
        self._earnings_results = []  # 発表した決算（チャンネルへの投稿待ち）

    group = app_commands.Group(
        name="証券", description="📈 注文・保有・市況・決済（4銘柄と債券。ゲーム内の通貨・現実のお金とは無関係）"
    )
    # 株は 売買×レバレッジ の1本に、オプションは 種類×売買 の1本に統合し、ペア・債券だけ別のまま(#157, #79)
    order_group = app_commands.Group(
        name="注文",
        description="株（現物買い・信用買い・空売り）・オプション（コール・プットの買い・売り）・ペア・債券を注文する",
        parent=group,
    )

    # ------------------------------ 価格の更新（MarketService へ委譲） ------------------------------ #
    def step_prices(self) -> tuple:
        return self._market_svc.step_prices(self._earnings_results, RNG)

    async def cog_load(self):
        self._market_svc.latest_prices()  # 初回は開始価格を入れる（起動直後でもコマンドが使えるように）
        self.tick.start()

    async def cog_unload(self) -> None:
        self.tick.cancel()

    @tasks.loop(minutes=TICK_MINUTES)
    async def tick(self):
        try:
            prices, _event = self.step_prices()
            for guild_id, user_id, symbol, side, loss in self._market_svc.accrue_and_losscut(
                self._market_svc.clock.now_ts(), prices
            ):
                _log.info(
                    f"{market.SIDE_NAME[side]}をロスカット: guild={guild_id} user={user_id} {symbol} 損失={loss:,}"
                )
            self._market_svc.prune(self._market_svc.clock.now_ts() - KEEP_DAYS * 86400)
        except Exception as exc:
            _log.warning(f"価格の更新に失敗: {exc!r}")
            return
        try:
            await self._run_scheduled_orders(self._market_svc.clock.now_ts(), prices)
        except Exception as exc:
            _log.warning(f"予約注文の実行に失敗: {exc!r}")
        try:
            await self._earnings_posts()
        except Exception as exc:
            _log.warning(f"決算の告知に失敗: {exc!r}")
        now, cache = self._market_svc.clock.now_ts(), {}
        for post in self._market_svc.live_chart_posts():
            try:
                await feed.refresh_post(self.bot, self._market_svc, self, post, now, cache)
            except Exception as exc:
                _log.warning(f"チャートの更新に失敗: {post}: {exc!r}")

    async def _run_scheduled_orders(self, now: float, prices: dict[str, float]) -> None:
        for order, ok, msg in self._market_svc.execute_due_scheduled_orders(now, prices):
            sym_name = market.BY_KEY[order["symbol"]].name if order["symbol"] in market.BY_KEY else order["symbol"]
            act_lbl = sched_mod.ACTION_LABELS.get(order["action"], order["action"])
            title = "⏰ 予約注文が約定しました" if ok else "⏰ 予約注文が不成立でした"
            color = ui.OK if ok else ui.WARN
            desc = f"**{sym_name}**（{act_lbl} / 予約 #{order['id']}）\n{msg}"
            try:
                user = self.bot.get_user(order["user_id"]) or await self.bot.fetch_user(order["user_id"])
                await user.send(embed=ui.embed(title, desc, color), allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                pass

    async def _earnings_posts(self) -> None:
        await feed.earnings_posts(
            self.bot,
            self._config,
            self._market_svc,
            self._guild_repo,
            self._earnings_results,
            announce_fn=announce_channel,
        )

    @tick.before_loop
    async def _before_tick(self):
        await self.bot.wait_until_ready()
        try:
            await feed.retire_old_boards(self.bot, self._market_svc)
        except Exception as exc:
            _log.warning(f"古いチャート掲示の後始末に失敗: {exc!r}")

    # ------------------------------ 表示 ------------------------------ #
    def chart_payload(
        self,
        period: str = "24h",
        title_prefix: str = "",
        guild_id: int | None = None,
        live_until: float | None = None,
        ended: bool = False,
        symbol: str = market.DEFAULT,
    ) -> tuple[discord.Embed, bytes | None]:
        now = self._market_svc.clock.now_ts()
        _label, seconds = market.PERIODS[period]
        hist = self._market_svc.market_history(now - seconds, symbol)
        pin = self._market_svc.market_pin(symbol)
        hist_24h = self._market_svc.histories(CORRELATION_MINUTES, now)
        holders = self._market_svc.crypto_holders(guild_id, HOLDER_ROWS, symbol) if guild_id is not None else ()
        shorts = self._market_svc.short_holders(guild_id, HOLDER_ROWS, symbol) if guild_id is not None else ()
        tz = float(self._config.get("utc_offset_hours", 9.0))
        png = render_market_chart(symbol, period, hist, tz_hours=tz)
        embed = chart_embed(
            symbol,
            period,
            hist,
            pin,
            hist_24h,
            holders=holders,
            shorts=shorts,
            title_prefix=title_prefix,
            live_until=live_until,
            ended=ended,
            now=now,
            use_image=png is not None,
        )
        return embed, png

    def chart_embed(
        self,
        period: str = "24h",
        title_prefix: str = "",
        guild_id: int | None = None,
        live_until: float | None = None,
        ended: bool = False,
        symbol: str = market.DEFAULT,
    ) -> discord.Embed:
        embed, _ = self.chart_payload(
            period, title_prefix=title_prefix, guild_id=guild_id, live_until=live_until, ended=ended, symbol=symbol
        )
        return embed

    def summary_payload(self, guild_id: int | None = None) -> tuple[discord.Embed, bytes | None]:
        now = self._market_svc.clock.now_ts()
        hist_24h = self._market_svc.histories(CORRELATION_MINUTES, now)
        latest = self._market_svc.latest_prices()
        upcoming = self._market_svc.earnings_upcoming(now)
        ev_rows = self._market_svc.market_events(now)
        since_alert = now - (market_events.ALERT_WINDOW + 5) * 60
        alert_histories = {
            s.key: [p for _, p, _ in self._market_svc.market_history(since_alert, s.key)] for s in market.SYMBOLS
        }
        cut_rows = self._market_svc.margin_cut_map(guild_id, latest) if guild_id else []
        margin_rates = self._market_svc.margin_rates_info(guild_id, now) if guild_id else None
        rumor_rows = self._market_svc.rumors(now)  # #155: 流れている噂
        pin_map = self._market_svc.pin_map(now)
        png = render_market_summary_chart(hist_24h, latest)
        embed = summary_embed(
            hist_24h,
            latest,
            upcoming,
            ev_rows,
            alert_histories,
            cut_rows,
            now,
            margin_rates,
            rumor_rows,
            pin_map,
            use_image=png is not None,
        )
        return embed, png

    def summary_embed(self, guild_id: int | None = None) -> discord.Embed:
        embed, _ = self.summary_payload(guild_id)
        return embed

    @group.command(
        name="市況", description=f"価格・連動・チャート。銘柄を選ぶと、{LIVE_MINUTES}分間、自動で更新するチャートを出す"
    )
    @app_commands.rename(symbol="銘柄", period="期間")
    @app_commands.describe(
        symbol="チャートを出す銘柄（省略すると、全銘柄の価格と連動の一覧）", period="どの期間を見るか（省略時: 24時間）"
    )
    @app_commands.choices(symbol=SYMBOL_CHOICES, period=PERIOD_CHOICES)
    async def board(
        self,
        interaction: discord.Interaction,
        symbol: app_commands.Choice[str] | None = None,
        period: app_commands.Choice[str] | None = None,
    ):
        gid = ui.guild_id_of(interaction)
        if symbol is None:
            view = MarketView(self, interaction.user.id, gid, period.value if period else "24h")
            embed, png = self.summary_payload(gid)
            if png is not None:
                chart = discord.File(io.BytesIO(png), filename="market_summary.png")
                return await ui.send_pre_edited(interaction, embed=embed, file=chart, view=view, ephemeral=True)
            return await ui.send_pre_edited(interaction, embed=embed, view=view, ephemeral=True)
        await self._post_chart(interaction, symbol.value, period.value if period else "24h")

    async def _post_chart(self, interaction: discord.Interaction, sym: str, key: str) -> None:
        now = self._market_svc.clock.now_ts()
        gid = ui.guild_id_of(interaction)
        embed, png = self.chart_payload(key, guild_id=gid, live_until=now + LIVE_MINUTES * 60, symbol=sym)
        if png is not None:
            chart = discord.File(io.BytesIO(png), filename="market_chart.png")
            await interaction.response.send_message(
                embed=embed, file=chart, allowed_mentions=discord.AllowedMentions.none()
            )
        else:
            await interaction.response.send_message(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        try:
            message = await interaction.original_response()
            prev = self._market_svc.swap_chart_post(message.channel.id, message.id, gid, key, now, sym)
            if prev is not None and prev != message.id:
                await ui.partial_message(message.channel, prev).delete()
        except discord.HTTPException as exc:
            logthrottle.warn(("chart-swap", gid), f"前のチャートを消せません: guild={gid}: {exc!r}")

    # ------------------------------ 金額・割合の候補 ------------------------------ #
    def _amount_choices(self, interaction: discord.Interaction, current: str, minimum: int) -> list:
        """何も打っていないときは、残高の25/50/75/100%（minimum 以上の額）だけを候補に出す。

        最小額未満で割合の候補が1件も出ない場合は、先頭に「残高 ...（選ぶと minimum になります）」の1行を足す。
        数字を打ち始めたら、その数字の1行だけ出す（balance_choices と同じ）。
        """
        choices = balance_choices(self._economy_svc, interaction, current, minimum)
        balance = own_balance(self._economy_svc, interaction.guild_id, interaction.user.id)
        if balance is None or typed_amount(current) is not None:
            return choices[:25]
        shares = [
            app_commands.Choice(name=f"{pct}%（{value:,}ペリカ）", value=value)
            for pct in PERCENT_STEPS
            if (value := balance * pct // 100) >= minimum
        ]
        if shares:
            return shares[:25]
        return choices[:25]

    async def _stock_amount_autocomplete(self, interaction: discord.Interaction, current: str):
        return self._amount_choices(interaction, current, ORDER_MIN)

    async def _option_amount_autocomplete(self, interaction: discord.Interaction, current: str):
        return self._amount_choices(interaction, current, opt.MIN_PREMIUM)

    async def _bond_amount_autocomplete(self, interaction: discord.Interaction, current: str):
        return self._amount_choices(interaction, current, bonds.MIN_AMOUNT)

    # ------------------------------ 注文 ------------------------------ #
    @order_group.command(name="株", description="株を買う（1倍は現物買い・2倍以上は信用買い）か、空売りする")
    @app_commands.rename(symbol="銘柄", side="売買", amount="金額", leverage="レバレッジ", schedule="予約時刻")
    @app_commands.describe(
        symbol="売買する銘柄",
        side="買い（上がると利益）か空売り（下がると利益）",
        amount=(
            "買いの1倍（現物買い）なら購入額。"
            "買いの2倍以上と空売りは、預ける証拠金で、建てる総額は 証拠金 × レバレッジ（価格で割り切れない分は切り捨て）"
        ),
        leverage="倍率（省略で1倍）。買いの1倍は現物買い（金利なし・担保にもなる）になり、2・3・5倍は信用買い。空売りは1〜5倍のどれでも建てられる",
        schedule="時間指定で予約注文（例: +30m / 2時間 / 21:30 / 12/16 09:00。省略時は即時注文）",
    )
    @app_commands.choices(symbol=SYMBOL_CHOICES, side=STOCK_SIDE_CHOICES)
    @app_commands.choices(leverage=STOCK_LEVERAGE_CHOICES)
    @app_commands.autocomplete(amount=_stock_amount_autocomplete)
    async def order_stock(
        self,
        interaction: discord.Interaction,
        symbol: app_commands.Choice[str],
        side: app_commands.Choice[str],
        amount: app_commands.Range[int, ORDER_MIN],
        leverage: app_commands.Choice[int] | None = None,
        schedule: str | None = None,
    ):
        lev = leverage.value if leverage else 1
        if schedule:
            action = (
                "buy_spot"
                if (side.value == "long" and lev == 1)
                else ("margin_short" if side.value == "short" else "margin_long")
            )
            return await self._register_scheduled(interaction, action, symbol.value, amount, lev, schedule)
        if side.value == "long" and lev == 1:  # 買い×1倍は現物買い(#157)
            return await orders.buy_spot(self, interaction, symbol.value, amount)
        await orders.margin_order(self, interaction, side.value, symbol.value, amount, lev)

    async def _register_scheduled(
        self,
        interaction: discord.Interaction,
        action: str,
        symbol: str,
        amount: int,
        leverage: int,
        schedule: str,
    ) -> None:
        gid = ui.guild_id_of(interaction)
        cid = interaction.channel_id or 0
        ok, res = self._market_svc.schedule_order(
            gid, interaction.user.id, cid, action, symbol, amount, leverage, schedule
        )
        if not ok:
            assert isinstance(res, Failure)
            return await ui.reply_error(interaction, format_failure(res), title="予約できません")
        assert not isinstance(res, Failure)
        sym = market.BY_KEY[symbol]
        act_lbl = sched_mod.ACTION_LABELS.get(action, action)
        detail = (
            f"{amount}%"
            if action in ("sell_spot", "margin_close_long", "margin_close_short")
            else f"{amount:,}ペリカ（{leverage}倍）"
        )
        embed = ui.ok_embed(
            "⏰ 証券の予約注文を受け付けました",
            f"予約 **#{res['id']}**: {sym.emoji} **{sym.name}** / {act_lbl} / {detail}\n"
            f"予定時刻: <t:{int(res['execute_at'])}:F>（<t:{int(res['execute_at'])}:R>）\n"
            "※時刻になった時点の成行価格で約定します（残高・保有不足なら不成立）。\n"
            "一覧の確認・取消は `/証券 保有` の「⏰ 予約注文」ボタンからできます。",
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @order_group.command(
        name="オプション",
        description="コール・プットを買う（6時間後の当たりに賭ける。損失は掛け金だけ）か、売る（借金リスクあり）",
    )
    @app_commands.rename(symbol="銘柄", kind="種類", amount="金額", side="売買", target="目標割合")
    @app_commands.describe(
        symbol="売買する銘柄",
        kind="コール（上がると当たり／売りは上がると損）かプット（下がると当たり／売りは下がると損）",
        amount=(
            f"買いは払う掛け金（{opt.MIN_PREMIUM:,}ペリカ以上。最大の損失はこの額だけ）、"
            f"売りは預ける証拠金（{opt.MIN_PREMIUM:,}ペリカ以上）"
        ),
        side="買いか売り（省略で買い）。売りは帝愛に売って、プレミアムを先にもらう（コール売り・プット売り）",
        target="当たりの基準（-99.9〜+99.9%。0%=現在値、負=達成済みの基準。省略時は銘柄ごとの既定値）",
    )
    @app_commands.choices(symbol=SYMBOL_CHOICES, kind=OPTION_KIND_CHOICES, side=OPTION_SIDE_CHOICES)
    @app_commands.autocomplete(amount=_option_amount_autocomplete)
    async def order_option(
        self,
        interaction: discord.Interaction,
        symbol: app_commands.Choice[str],
        kind: app_commands.Choice[str],
        amount: app_commands.Range[int, opt.MIN_PREMIUM],
        side: app_commands.Choice[str] | None = None,
        target: app_commands.Range[float, -opt.MAX_TARGET_PCT, opt.MAX_TARGET_PCT] | None = None,
    ):
        if side is not None and side.value == "sell":  # 売り＝オプション売り（旧「裸売り」）
            return await orders.option_write(self, interaction, kind.value, symbol.value, amount, target=target)
        await orders.option_buy(self, interaction, kind.value, symbol.value, amount, target=target)

    @order_group.command(name="ペア", description="ペア・ワラント（6時間後に、銘柄の上昇率が相手を上回れば当たり）")
    @app_commands.rename(symbol="銘柄", counterpart="相手", amount="掛け金")
    @app_commands.describe(
        symbol="相手より上がると思う銘柄",
        counterpart="比べる相手の銘柄（銘柄とちがうもの）",
        amount=f"払う掛け金（{opt.MIN_PREMIUM:,}ペリカ以上。最大の損失はこの額だけ）",
    )
    @app_commands.choices(symbol=SYMBOL_CHOICES, counterpart=SYMBOL_CHOICES)
    @app_commands.autocomplete(amount=_option_amount_autocomplete)
    async def order_pair(
        self,
        interaction: discord.Interaction,
        symbol: app_commands.Choice[str],
        counterpart: app_commands.Choice[str],
        amount: app_commands.Range[int, opt.MIN_PREMIUM],
    ):
        await orders.option_buy(self, interaction, opt.PAIR, symbol.value, amount, symbol2=counterpart.value)

    @order_group.command(name="債券", description="通常債（元本保証）かジャンク債（高利回り・倒産あり）を買う")
    @app_commands.rename(kind="種類", amount="金額")
    @app_commands.describe(kind="債券の種類", amount=f"預ける元本（{bonds.MIN_AMOUNT:,}ペリカ以上）")
    @app_commands.choices(kind=KIND_CHOICES)
    @app_commands.autocomplete(amount=_bond_amount_autocomplete)
    async def order_bond(
        self,
        interaction: discord.Interaction,
        kind: app_commands.Choice[str],
        amount: app_commands.Range[int, bonds.MIN_AMOUNT],
    ):
        await orders.bond_buy(self, interaction, kind.value, amount)

    # ------------------------------ 保有・決済 ------------------------------ #
    def positions(self, uid: int, guild_id: int) -> list:
        return self._market_svc.positions(guild_id, uid)

    async def settle_position(self, interaction: discord.Interaction, code: str, percent: int | None = None) -> None:
        """持ち物（code）を、percent（1〜100。省略で全部）だけ決済する。債券・オプションは全部だけ。"""
        kind, _, target = code.partition(":")
        match kind:
            case "spot" if target in market.BY_KEY:
                return await orders.sell_spot(self, interaction, target, percent)
            case "short" | "long" if target in market.BY_KEY:
                return await orders.margin_close(self, interaction, kind, target, percent)
            case "opt" | "bond" if target.isdigit():
                if percent is not None and percent < 100:  # 黙って全部を決済しない(#80)
                    await ui.reply_error(
                        interaction,
                        "割合を省略するか、100%にしてください。",
                        title="債券・オプションは全部だけです",
                    )
                    return
                if kind == "opt":
                    return await orders.option_sell(self, interaction, int(target))
                return await orders.bond_cancel(self, interaction, int(target))
            case _:
                await ui.reply_error(interaction, "決済する持ち物を、候補から選んでください。", title="決済できません")

    def holdings_embed(self, uid: int, guild_id: int) -> discord.Embed:
        snap = self._market_svc.holdings_snapshot(guild_id, uid, RNG)
        return holdings_embed(
            snap["prices"],
            snap["spots"],
            snap["margins"],
            snap["options"],
            snap["bond_data"],
            snap["option_quotes"],
            snap["bond_quotes"],
            snap["margin_status"],
            snap.get("margin_unpaid"),
            snap.get("margin_rates"),
            snap.get("exec_prices"),
            snap.get("spreads"),
        )

    async def open_holdings(self, interaction: discord.Interaction) -> None:
        """本人にだけ、保有パネルを出す（/証券 保有 と、市況の「保有を見る」ボタンから）。"""
        uid, gid = interaction.user.id, ui.guild_id_of(interaction)
        view = HoldingsView(self, uid, gid, origin=interaction)
        await ui.send_pre_edited(interaction, embed=view.embed(), view=view, ephemeral=True)

    async def open_market(self, interaction: discord.Interaction) -> None:
        """本人にだけ、全銘柄の市況（チャートの切り替えつき）を出す。"""
        gid = ui.guild_id_of(interaction)
        view = MarketView(self, interaction.user.id, gid)
        embed, png = self.summary_payload(gid)
        if png is not None:
            chart = discord.File(io.BytesIO(png), filename="market_summary.png")
            await ui.send_pre_edited(interaction, embed=embed, file=chart, view=view, ephemeral=True)
            return
        await ui.send_pre_edited(interaction, embed=embed, view=view, ephemeral=True)

    @group.command(
        name="保有", description="現物・信用取引・オプション・債券をまとめて見る（パネルから、すぐ決済できる）"
    )
    async def holdings(self, interaction: discord.Interaction):
        await self.open_holdings(interaction)

    async def _position_autocomplete(self, interaction: discord.Interaction, current: str):
        found = [
            app_commands.Choice(name=label, value=code)
            for code, label in self.positions(interaction.user.id, ui.guild_id_of(interaction))
            if current.lower() in label.lower()
        ]
        return found[:25]

    async def _percent_autocomplete(self, interaction: discord.Interaction, current: str):
        return [app_commands.Choice(name="全部（100%）" if p == 100 else f"{p}%", value=p) for p in PERCENT_STEPS]

    @group.command(name="決済", description="持っている現物・信用取引・オプション・債券を、割合（%）を決めて手放す")
    @app_commands.rename(position="ポジション", percent="割合", schedule="予約時刻")
    @app_commands.describe(
        position="決済する持ち物（候補から選ぶ）",
        percent="手放す割合（1〜100%。省略で全部。債券・オプションは全部だけ）",
        schedule="時間指定で予約決済（現物・信用のみ。例: +30m / 21:30 / 12/16 09:00）",
    )
    @app_commands.autocomplete(position=_position_autocomplete, percent=_percent_autocomplete)
    async def settle(
        self,
        interaction: discord.Interaction,
        position: str,
        percent: app_commands.Range[int, 1, 100] | None = None,
        schedule: str | None = None,
    ):
        if schedule:
            kind, _, target = position.partition(":")
            act_map = {"spot": "sell_spot", "long": "margin_close_long", "short": "margin_close_short"}
            if kind not in act_map or target not in market.BY_KEY:
                return await ui.reply_error(
                    interaction, "時間指定決済は現物・信用ポジションのみ対応しています。", title="予約できません"
                )
            return await self._register_scheduled(
                interaction, act_map[kind], target, percent if percent is not None else 100, 1, schedule
            )
        await self.settle_position(interaction, position, percent)

    async def _fund_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        if interaction.guild_id is None or self._fund_svc is None:
            return []
        q = current.strip().lower()
        funds = self._fund_svc.list_funds(interaction.guild_id)
        out: list[app_commands.Choice[str]] = []
        for f in funds:
            if q and q not in f["name"].lower() and q not in str(f["owner_id"]):
                continue
            label = f"{f['name']}（{f['nav']:,.0f}P / {f['change_24h_pct']:+.1f}%）"[:100]
            out.append(app_commands.Choice(name=label, value=str(f["owner_id"])))
            if len(out) >= 25:
                break
        return out

    @group.command(name="ファンド", description="投資信託ファンドの専用チャート閲覧・ワンタップ購入/解約")
    @app_commands.rename(fund="ファンド")
    @app_commands.describe(fund="開くファンド（省略すると人気順トップを開きます）")
    @app_commands.autocomplete(fund=_fund_autocomplete)
    async def fund_panel(self, interaction: discord.Interaction, fund: str | None = None) -> None:
        if self._fund_svc is None:
            return await ui.reply_error(interaction, "ファンド機能が利用できません。")
        gid = ui.guild_id_of(interaction)
        funds = self._fund_svc.list_funds(gid)
        if not funds:
            return await ui.reply_warn(
                interaction,
                "まだファンド運用会社がありません。`/会社 設立` または `/会社 状況` の業種変更で最初のファンドを立ち上げられます！",
                title="📈 ファンド",
            )
        target_owner = int(fund) if fund and fund.isdigit() else funds[0]["owner_id"]
        if not any(f["owner_id"] == target_owner for f in funds):
            target_owner = funds[0]["owner_id"]
        tz = float(self._config.get("utc_offset_hours", 9.0))
        panel = FundPanel(
            self._fund_svc,
            self._economy_svc,
            interaction.user.id,
            interaction.guild,
            funds,
            target_owner,
            tz_hours=tz,
        )
        rendered = panel.render()
        if rendered is None:
            return await ui.reply_error(interaction, "ファンドが見つかりませんでした。")
        embed, chart = rendered
        await ui.send_pre_edited(interaction, embed=embed, file=chart, view=panel, ephemeral=True)

    @commands.Cog.listener()
    async def on_guild_remove(self, guild: discord.Guild):
        self._market_svc.delete_guild_chart_posts(guild.id)


async def setup(bot: "CasinoBot"):
    await bot.add_cog(
        MarketCog(
            bot,
            config=bot.config,
            market_svc=bot.services.market,
            economy_svc=bot.services.economy,
            teiai_svc=bot.services.teiai,
            guild_repo=bot.repos.guild,
            sessions=bot.sessions,
            fund_svc=bot.services.fund,
        )
    )
