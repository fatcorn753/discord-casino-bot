"""ファンド UI・共通金額パース・reply_text の回帰テスト（#474）。"""

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import discord
import pytest

from cogs.market.fund_views import (
    FundAssetTradeModal,
    FundBuyModal,
    FundOwnerDepositModal,
    FundOwnerWithdrawView,
    FundQuickBuyView,
    FundQuickSellView,
    FundSipModal,
)
from cogs.poll.views import parse_count
from cogs.shared import ui
from tests.fakes import as_interaction


def _fake_interaction(user_id: int = 1, *, done: bool = False):
    sent: list[dict[str, Any]] = []
    followed: list[dict[str, Any]] = []

    class Resp:
        def is_done(self) -> bool:
            return done

        async def send_message(self, content: Any = None, *, embed: Any = None, ephemeral: bool = False, **_kw: Any):
            sent.append({"content": content, "embed": embed, "ephemeral": ephemeral})

    class Follow:
        async def send(self, content: Any = None, *, embed: Any = None, ephemeral: bool = False, **_kw: Any):
            followed.append({"content": content, "embed": embed, "ephemeral": ephemeral})

    it = SimpleNamespace(user=SimpleNamespace(id=user_id), response=Resp(), followup=Follow())
    return it, sent, followed


def test_parse_count_accepts_fullwidth_and_commas():
    assert parse_count("１，２３４") == 1234
    assert parse_count("0") == 0
    with pytest.raises(ValueError):
        parse_count("-5")
    with pytest.raises(ValueError):
        parse_count("abc")


def test_reply_text_routes_by_is_done():
    async def run():
        it1, sent1, fol1 = _fake_interaction(done=False)
        await ui.reply_text(as_interaction(it1), "初回")
        assert sent1 == [{"content": "初回", "embed": None, "ephemeral": True}] and fol1 == []

        it2, sent2, fol2 = _fake_interaction(done=True)
        await ui.reply_text(as_interaction(it2), "追加", ephemeral=False)
        assert sent2 == [] and fol2 == [{"content": "追加", "embed": None, "ephemeral": False}]

    asyncio.run(run())


def test_fund_modals_accept_fullwidth_digits_and_reject_invalid():
    async def run():
        calls: list[tuple[Any, ...]] = []

        class StubPanel:
            async def execute_buy(self, _it: Any, amount: int) -> None:
                calls.append(("buy", amount))

            async def execute_sip(self, _it: Any, amount: int) -> None:
                calls.append(("sip", amount))

            async def execute_asset_trade(self, _it: Any, sym: str, side: str, amount: int) -> None:
                calls.append(("trade", sym, side, amount))

            async def execute_deposit(self, _it: Any, amount: int) -> None:
                calls.append(("deposit", amount))

        panel = cast(Any, StubPanel())
        it, sent, _ = _fake_interaction()

        m_buy = FundBuyModal(panel, 50_000)
        m_buy.amount._value = "１０，０００"
        await m_buy.on_submit(as_interaction(it))

        m_sip = FundSipModal(panel, 0)
        m_sip.amount._value = "２０００"
        await m_sip.on_submit(as_interaction(it))

        m_trade = FundAssetTradeModal(panel, "cs", "buy", 50_000)
        m_trade.amount._value = "５,０００"
        await m_trade.on_submit(as_interaction(it))

        m_dep = FundOwnerDepositModal(panel, 50_000)
        m_dep.amount._value = "３０，０００"
        await m_dep.on_submit(as_interaction(it))

        assert calls == [
            ("buy", 10_000),
            ("sip", 2_000),
            ("trade", "cs", "buy", 5_000),
            ("deposit", 30_000),
        ]

        m_bad = FundBuyModal(panel, 50_000)
        m_bad.amount._value = "一万円"
        await m_bad.on_submit(as_interaction(it))
        assert len(sent) == 1 and sent[0]["ephemeral"] is True

    asyncio.run(run())


def test_fund_quick_views_prevent_double_click():
    async def run():
        calls: list[tuple[Any, ...]] = []

        class StubPanel:
            async def execute_buy(self, _it: Any, amount: int) -> None:
                calls.append(("buy", amount))

            async def execute_sell(self, _it: Any, ratio: float) -> None:
                calls.append(("sell", ratio))

            async def execute_withdraw(self, _it: Any, ratio: float) -> None:
                calls.append(("withdraw", ratio))

        panel = cast(Any, StubPanel())

        buy_view = FundQuickBuyView(panel, user_id=1, balance=100_000)
        buy_btn = cast(discord.ui.Button[Any], buy_view.children[0])
        it1, sent1, _ = _fake_interaction(1)
        await buy_btn.callback(as_interaction(it1))
        await buy_btn.callback(as_interaction(it1))
        assert calls == [("buy", 10_000)] and len(sent1) == 1

        sell_view = FundQuickSellView(panel, user_id=1)
        sell_btn = cast(discord.ui.Button[Any], sell_view.children[0])
        it2, sent2, _ = _fake_interaction(1)
        await sell_btn.callback(as_interaction(it2))
        await sell_btn.callback(as_interaction(it2))
        assert calls[-1] == ("sell", 0.25) and len(calls) == 2 and len(sent2) == 1

        wd_view = FundOwnerWithdrawView(panel, user_id=1)
        wd_btn = cast(discord.ui.Button[Any], wd_view.children[0])
        it3, sent3, _ = _fake_interaction(1)
        await wd_btn.callback(as_interaction(it3))
        await wd_btn.callback(as_interaction(it3))
        assert calls[-1] == ("withdraw", 0.25) and len(calls) == 3 and len(sent3) == 1

    asyncio.run(run())
