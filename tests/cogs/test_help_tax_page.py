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
