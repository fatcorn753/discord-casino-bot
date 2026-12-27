"""ヘルプの「税」ページの数字が、実際の税の計算と食い違わないことを確かめる。"""

from cogs.help import texts
from domain import market


def test_tax_help_page_matches_the_real_brackets():
    page = texts.PAGES["tax"]
    body = "\n".join(line for _, lines in page.sections for line in lines)
    assert market.capital_gains_tax(150_000) == 6_200 and "6,200" in body  # ページの計算例
    rates = dict(market.GAINS_TAX_BRACKETS)
    assert rates[10_000] == 0.0 and rates[100_000] == 0.03 and rates[1_000_000] == 0.07 and rates[None] == 0.12
    assert "最大4週間" in body and market.GAINS_TAX_CARRYOVER_WEEKS == 4


def test_rules_page_matches_the_real_games():
    """配当とルールのページに手で書いた数字が、実際の計算とずれないことを確かめる。"""
    from domain.games import blackjack, chinchiro, roulette

    body = "\n".join(line for _, lines in texts.PAGES["rules"].sections for line in lines)
    assert "2.5倍" in body and blackjack.payout("blackjack", 100) == 250 and blackjack.payout("win", 100) == 200
    pinzoro, me, menashi, hifumi = (chinchiro.classify(d) for d in ((1, 1, 1), (2, 2, 6), (1, 3, 5), (1, 2, 3)))

    def net(player, dealer):
        refund, extra = chinchiro.payout(100, chinchiro.compare(player, dealer))
        return refund - 100 - extra

    assert "最大10倍" in body and net(hifumi, pinzoro) == -1_000
    assert "ピンゾロ5倍" in body and net(pinzoro, me) == 500
    assert "目なし同士は親の勝ち" in body and net(menashi, menashi) == -100 and net(me, me) == 0
    assert "1〜12・13〜24・25〜36: 3倍" in body and roulette.BETS["dozen1"][1] == 3
