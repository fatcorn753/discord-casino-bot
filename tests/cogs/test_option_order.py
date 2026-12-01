"""オプション注文コマンド・確認UI・精度ガード・決算前証拠金メッセージのテスト。"""

import asyncio
from types import SimpleNamespace

import pytest

from cogs.market import orders
from cogs.market.cog import MarketCog
from domain import market
from domain import options as opt
from infra.db.repositories import open_repositories
from tests.domain.test_market import It
from tests.fakes import as_interaction, invoke
from tests.support import make_market_cog, make_test_bot

pytestmark = pytest.mark.real_scope

G, U, A = 10, 1, 2


def choice(value):
    return SimpleNamespace(value=value)


@pytest.fixture
def cog(tmp_path):
    root = open_repositories(str(tmp_path / "c.db"), strict=True)
    eco = root.for_guild(G)
    eco.wallet.credit(U, 50_000, "テスト")
    eco.wallet.credit(A, 500_000, "テスト")
    eco.bank.bank_deposit(A, 500_000, 1.0)
    bot = make_test_bot(repos=root)
    c = make_market_cog(bot)
    c._market_svc.latest_prices()
    return c


def test_order_option_accepts_float_zero_and_negative_targets(cog):
    eco = cog.bot.repos.for_guild(G)

    # 小数（1.5%）・0%（ATM、falsy な 0.0 で既定値にフォールバックしない）・負（-10.5% ITM）
    for target, kind, symbol, factor in (
        (1.5, opt.CALL, "gold", 1.015),
        (0.0, opt.PUT, "cs", 1.0),
        (-10.5, opt.CALL, "cs", 0.895),
    ):
        it = It()
        asyncio.run(invoke(MarketCog.order_option, cog, it, choice(symbol), choice(kind), 1_000, choice("buy"), target))
        row = eco.options.option_list(U)["active"][-1]
        assert row["strike"] == round(market.BY_KEY[symbol].start * factor, 2)


def test_order_option_buy_rejects_underflow_and_overflow_before_confirmation(cog):
    asked: list[str] = []

    async def capture(interaction, needed, title, text, label):
        asked.append(text)
        return interaction.response.send_message

    # ask == 0 (cs +50% コール) と units > MAX_UNITS (numa +30% プット) は確認ダイアログを出さずに日本語で弾く
    for symbol, kind, target in (("cs", opt.CALL, 50.0), ("numa", opt.PUT, 30.0)):
        it = It()
        asyncio.run(orders.option_buy(cog, as_interaction(it), kind, symbol, 10_000, target=target, confirm_fn=capture))
        assert not asked
        embed = it.sent[-1]["embed"]
        assert it.sent[-1]["ephemeral"]
        assert "計算限界を下回るため購入できません" in embed.description
        assert "近づけてください" in embed.description


def test_order_option_write_ui_for_atm_itm_and_pre_earnings(cog):
    eco = cog.bot.repos.for_guild(G)
    prompts: list[str] = []

    async def agree(interaction, needed, title, text, label):
        prompts.append(text)
        return interaction.response.send_message

    # 0% (ATM): -0.0% が出ず、通常の「相場が動かなければ〜」が出る
    asyncio.run(orders.option_write(cog, as_interaction(It()), opt.PUT, "cs", 2_000, target=0.0, confirm_fn=agree))
    assert "現在の0.0%" in prompts[-1] and "-0.0%" not in prompts[-1]
    assert "相場が動かなければ、プレミアムが丸ごと利益です" in prompts[-1]
    assert "必要証拠金が上がっています" not in prompts[-1]

    # 負 (ITM -20%): 0% 変動での損失試算があり、「相場が動かなければ丸ごと利益」を出さない
    asyncio.run(orders.option_write(cog, as_interaction(It()), opt.CALL, "cs", 2_000, target=-20.0, confirm_fn=agree))
    assert "価格が0%で損失 約" in prompts[-1]
    assert "約0ペリカ" not in prompts[-1]
    assert "相場が動かなければ、プレミアムが丸ごと利益です" not in prompts[-1]

    # 決算前: 1行の日本語説明が出て、裏の数理用語（total_variance / VaR / PIN 等）を露出しない
    now = cog._market_svc.clock.now_ts()
    with eco.db.tx():
        eco.db.conn.execute(
            "INSERT INTO earnings (symbol, announce_at, release_at, direction, size, released) VALUES (?, ?, ?, 1, 0.25, 0)",
            ("teio", now - 60, now + 3600),
        )
    asyncio.run(orders.option_write(cog, as_interaction(It()), opt.CALL, "teio", 5_000, confirm_fn=agree))
    prompt = prompts[-1]
    assert "⚠️ 決算前の急変動に備え、必要証拠金が上がっています。" in prompt
    for jargon in ("total_variance", "VaR", "PIN", "jump_var", "sigma"):
        assert jargon not in prompt
