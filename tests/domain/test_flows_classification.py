"""経済の蛇口・吐き口の分類と集計（domain/flows.py）のテスト。"""

from domain import financials as fin
from domain import flows
from domain.flows import FlowRow


def test_every_known_kind_is_classified():
    """語彙（ALL_KINDS）の kind が、分類表のどれかにちょうど 1 つ入っている。分類できない行の受け皿 other だけは表に無い。"""
    assert set(flows.FLOW_CLASS) == fin.ALL_KINDS - {fin.KIND_OTHER}
    kinds = [*flows._FAUCET_KINDS, *flows._DRAIN_KINDS, *flows._INTERNAL_KINDS]
    assert len(kinds) == len(set(kinds)), "同じ kind が 2 つの分類に入っている"


def test_pair_groups_use_known_kinds():
    for _, kinds in flows.PAIR_GROUPS:
        assert set(kinds) <= set(flows.FLOW_CLASS)
    assert flows.GAME_KINDS <= set(flows.FLOW_CLASS)


def test_summarize_splits_faucet_drain_internal_unknown():
    rows = [
        FlowRow("daily", "", 1000, 0, 10),
        FlowRow("labor_earn", "", 500, 0, 5),
        FlowRow("pinhane", "", 0, -100, 5),
        FlowRow("shop_purchase", "", 0, -300, 3),
        FlowRow("transfer_out", "", 0, -50, 1),
        FlowRow("transfer_in", "", 50, 0, 1),
        FlowRow("trust_deposit", "", 0, -400, 2),
        FlowRow("mystery_kind", "", 70, -20, 2),
    ]
    s = flows.summarize(rows)
    assert s.faucet_total == 1500
    assert s.drain_total == 400
    assert s.net == 1100
    assert s.internal_net == -400
    assert s.internal_gross == 50 + 50 + 400
    assert [t.kind for t in s.unclassified] == ["mystery_kind"]
    assert (s.unclassified[0].pos, s.unclassified[0].neg, s.unclassified[0].count) == (70, -20, 2)
    assert s.net == s.faucet_total - s.drain_total  # 未分類・内側は差し引きに入らない


def test_negative_rows_inside_faucet_kind_are_netted():
    s = flows.summarize([FlowRow("admin_adjust", "", 300, -500, 2)])
    assert s.faucet_total == -200
    assert (s.faucets[0].pos, s.faucets[0].neg) == (300, -500)


def test_legacy_rows_fall_back_to_reason():
    rows = [FlowRow("", "デイリー（3日連続）", 800, 0, 1), FlowRow("", "謎の理由", 0, -9, 1)]
    s = flows.summarize(rows)
    assert [t.kind for t in s.faucets] == ["daily"]
    assert [t.kind for t in s.unclassified] == ["other"]  # 理由からも分類できない行は未分類


def test_game_and_pair_nets():
    rows = [
        FlowRow("game_bet", "賭け:スロット", 0, -1000, 10),
        FlowRow("game_payout", "払い戻し:スロット", 700, 0, 4),
        FlowRow("game_bet", "賭け:ルーレット", 0, -200, 2),
        FlowRow("game_payout", "払い戻し:ルーレット", 500, 0, 1),
        FlowRow("race_bet", "", 0, -300, 3),
        FlowRow("race_payout", "", 100, 0, 1),
    ]
    s = flows.summarize(rows)
    assert dict(s.game_nets) == {"スロット": -300, "ルーレット": 300}
    assert dict(s.group_nets) == {"競馬": -200}
    assert s.net == -300 + 300 - 200


def test_money_supply_and_start_estimate():
    supply = flows.MoneySupply(cash=600, deposits=300, company_funds=100)
    assert supply.total == 1000
    start = flows.start_supply_estimate(supply, 250)
    assert start == 750
    assert flows.growth_rate(start, 250) == 250 / 750
    assert flows.growth_rate(0, 100) is None


def test_house_grant_is_extra_faucet():
    s = flows.summarize([FlowRow("daily", "", 100, 0, 1), FlowRow("shop_purchase", "", 0, -30, 1)], house_grant=500)
    assert s.faucet_total == 600
    assert s.net == 570
    assert flows.HOUSE_GRANT_KIND in [t.kind for t in s.faucets]
    assert flows.HOUSE_GRANT_KIND not in flows.FLOW_CLASS  # 台帳の kind ではない
    assert flows.summarize([], house_grant=0).faucets == ()


def test_labor_earn_and_contracts_are_netted_as_one_group():
    rows = [
        FlowRow("labor_earn", "地下作業:稼ぎ", 64_705, 0, 20),
        FlowRow("labor_renew", "地下作業:契約の更新", 0, -38_209, 10),
        FlowRow("labor_contract", "", 0, -1_160, 1),
    ]
    s = flows.summarize(rows)
    assert dict(s.group_nets) == {"地下作業（稼ぎ−契約料）": 64_705 - 38_209 - 1_160}
