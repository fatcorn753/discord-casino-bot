"""盛り上がる結果は公開（ephemeral でない）、戦略が見える・失敗の結果は本人だけ。"""

import asyncio
import time

import pytest

from cogs.economy.cog import EconomyCog
from cogs.teiai.panel import TeiaiPanel
from domain import bonds, teiai
from tests.domain.test_market import It
from tests.fakes import as_interaction, invoke
from tests.support import make_economy_cog, make_market_cog, make_test_bot

pytestmark = pytest.mark.real_scope

G, U, T = 10, 1, 9


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def bot(tmp_path):
    return make_test_bot(db_path=str(tmp_path / "t.db"), strict=True)


def make_panel(bot, uid):
    return TeiaiPanel(bot.services.teiai, uid)


def public(it) -> bool:
    return not it.sent[-1].get("ephemeral", False)


def test_seed_borrow_is_public_on_success_and_private_on_failure(bot, monkeypatch):
    from cogs.teiai import panel as panel_mod

    asked, answer = [], [False]

    async def confirm(interaction, title, description, label):
        asked.append(description)
        return answer[0]

    monkeypatch.setattr(panel_mod, "confirm_action", confirm)
    eco = bot.repos.for_guild(G)
    eco.wallet.debit_up_to(U, eco.wallet.balance(U) - 100, "テスト")  # 手元 100 → 借りられる
    panel = make_panel(bot, U)
    it = It()
    run(invoke(panel.seed, it))  # 確認でやめたら、借りない
    assert eco.debt.debt(U) == 0 and not it.sent
    assert "1日1%の利息" in asked[0] and "30%が返済" in asked[0]  # 条件を、借りる前に見せる
    answer[0] = True
    it = It()
    run(invoke(panel.seed, it))
    assert public(it) and "種銭を借りました" in it.sent[-1]["embed"].title and "テスト" in it.sent[-1]["embed"].title
    it = It()
    run(invoke(panel.seed, it))  # もう枠まで借りた
    assert not public(it) and "❌" in it.sent[-1]["embed"].title


def test_cdx_buy_is_public_and_sell_or_failure_is_private(bot):
    eco = bot.repos.for_guild(G)
    eco.wallet.credit(U, 10_000, "テスト")
    panel = make_panel(bot, U)
    it = It()
    run(panel._cdx_buy(as_interaction(it), 2_000))
    assert public(it) and "CDX トランチを購入しました" in it.sent[-1]["embed"].title
    it = It()
    run(invoke(panel.cdx_sell, it))
    assert not public(it) and "CDX を売却しました" in it.sent[-1]["embed"].title
    it = It()
    run(panel._cdx_buy(as_interaction(it), 10))  # 最低額に満たない
    assert not public(it) and "❌" in it.sent[-1]["embed"].title


def test_bond_sale_is_public_on_success_and_private_on_failure(bot):
    from cogs.market import orders

    cog = make_market_cog(bot)
    cog._market_svc.latest_prices()
    eco = bot.repos.for_guild(G)
    assert eco.bonds.bond_buy(U, "normal", 1_000, time.time())[0]
    bond_id = eco.bonds.bond_list(U)["active"][0]["id"]
    it = It()
    run(orders.bond_cancel(cog, as_interaction(it), bond_id))
    assert public(it) and "債券を売りました" in it.sent[-1]["embed"].title
    it = It()
    run(orders.bond_cancel(cog, as_interaction(it), 999))
    assert not public(it) and "❌" in it.sent[-1]["embed"].title
    assert bonds.NORMAL


def test_self_bankruptcy_result_is_public(bot, monkeypatch):
    eco = bot.repos.for_guild(G)
    eco.wallet.balance(U)
    with eco.db.tx():
        eco.debt.owe_for(G, U, 10_000, "テスト")  # 借金を作る

    async def agree(interaction, title, description, label):
        return True

    monkeypatch.setitem(EconomyCog.bankrupt.callback.__globals__, "confirm_action", agree)
    it = It()
    it.guild.get_member = lambda uid: None
    cog = make_economy_cog(bot)
    run(invoke(EconomyCog.bankrupt, cog, it))
    assert public(it) and "自己破産しました" in it.sent[-1]["embed"].title and "テスト" in it.sent[-1]["embed"].title
    assert eco.debt.status(U) == teiai.BANKRUPT


def test_market_order_completion_embeds_include_display_name(bot):
    """#277: 証券取引の約定・完了メッセージすべてに注文者名が表示される。"""
    from cogs.market import orders

    cog = make_market_cog(bot)
    cog._market_svc.latest_prices()
    eco = bot.repos.for_guild(G)
    eco.wallet.credit(U, 100_000, "テスト")
    eco.wallet.credit(T, 500_000, "テスト")
    eco.bank.bank_deposit(T, 500_000, time.time())

    async def always_confirm(interaction, needs, title, description, label):
        return interaction.followup.send if needs else interaction.response.send_message

    def check_title(it, expected_part: str) -> None:
        embed = it.sent[-1]["embed"]
        assert public(it) and "テスト" in embed.title and expected_part in embed.title, (
            f"unexpected: {embed.title} / {embed.description}"
        )

    # 現物買い（確認なし・確認あり）と売り
    it = It()
    run(orders.buy_spot(cog, as_interaction(it), "cs", 1_000, confirm_fn=always_confirm))
    check_title(it, "を買いました")
    it = It()
    run(orders.buy_spot(cog, as_interaction(it), "cs", 15_000, confirm_fn=always_confirm))
    check_title(it, "を買いました")
    it = It()
    run(orders.sell_spot(cog, as_interaction(it), "cs", 50, confirm_fn=always_confirm))
    check_title(it, "を売りました")

    # 信用買い・空売りの建てと決済
    for side, open_word, close_word in (
        ("long", "信用買いしました", "売り戻しました"),
        ("short", "空売りしました", "買い戻しました"),
    ):
        it = It()
        run(orders.margin_order(cog, as_interaction(it), side, "cs", 2_000, 2, confirm_fn=always_confirm))
        check_title(it, open_word)
        it = It()
        run(orders.margin_close(cog, as_interaction(it), side, "cs", 100, confirm_fn=always_confirm))
        check_title(it, close_word)

    # オプション買い・売り（途中決済含む）
    it = It()
    run(orders.option_buy(cog, as_interaction(it), "call", "cs", 1_000, confirm_fn=always_confirm))
    check_title(it, "爆騰コール")
    buy_oid = cog._market_svc.active_options(G, U)[0]["id"]
    it = It()
    run(orders.option_sell(cog, as_interaction(it), buy_oid, confirm_fn=always_confirm))
    check_title(it, "オプションを売りました")

    it = It()
    run(orders.option_write(cog, as_interaction(it), "call", "cs", 2_000, confirm_fn=always_confirm))
    check_title(it, "コール売り")
    write_oid = cog._market_svc.active_options(G, U)[0]["id"]
    it = It()
    run(orders.option_sell(cog, as_interaction(it), write_oid, confirm_fn=always_confirm))
    check_title(it, "買い戻しました")

    # 債券購入・売却
    it = It()
    run(orders.bond_buy(cog, as_interaction(it), "normal", 1_000))
    check_title(it, "を買いました")
    bond_id = eco.bonds.bond_list(U)["active"][0]["id"]
    it = It()
    run(orders.bond_cancel(cog, as_interaction(it), bond_id))
    check_title(it, "債券を売りました")
