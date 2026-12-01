"""domain/financials.py（ledger.kind 語彙・C/F・P/L 集計・reason フォールバック）のテスト。"""

import datetime
from typing import Any

import pytest

from domain import financials as fin


def _row(delta: int, kind: str = "", reason: str = "") -> dict[str, Any]:
    return {"delta": delta, "kind": kind, "reason": reason}


# ------------------------------------------------------------------ #
# 語彙の構造                                                          #
# ------------------------------------------------------------------ #


def test_cf_sections_partition_all_kinds():
    """全 kind が C/F の 3 区分のちょうど 1 つに属する（恒等式の前提）。"""
    counted = [fin.cf_section(k) for k in fin.ALL_KINDS]
    assert set(counted) == set(fin.CF_SECTIONS)
    for kind in fin.ALL_KINDS:
        assert fin.pl_role(kind) in (fin.PL_REVENUE, fin.PL_EXPENSE, fin.PL_EXCLUDED)


def test_known_kind_passes_through_resolve():
    assert fin.resolve_kind("game_bet", "なんでも") == "game_bet"
    assert fin.resolve_kind("trust_deposit", "") == "trust_deposit"


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        ("初期支給", "initial_grant"),
        ("賭け:ルーレット", "game_bet"),
        ("追加の賭け:ルーレット", "game_bet_add"),
        ("払い戻し:ルーレット", "game_payout"),
        ("保険券で半額返金:ルーレット", "game_insurance"),
        ("追加の支払い:チンチロ", "game_penalty"),
        ("返金:スロット", "game_refund"),
        ("返金:抽選", "raffle_refund"),
        ("返金:債券売却", "bond_sell"),
        ("ジャックポット", "jackpot"),
        ("送金（送）→123", "transfer_out"),
        ("送金（受）←123", "transfer_in"),
        ("送金手数料", "transfer_fee"),
        ("闘技場:炎の戦士に賭け", "arena_bet"),
        ("闘技場:勝利の配当", "arena_payout"),
        ("競馬:馬券（単勝・ルナ）", "race_bet"),
        ("競馬:払い戻し", "race_payout"),
        ("競馬:出走料（ルナ）", "race_entry_fee"),
        ("競馬:出走料の返金", "race_entry_refund"),
        ("競馬賞金:ルナ（1着）", "horse_prize"),
        ("競馬:引退金（ルナ）", "horse_retire"),
        ("競馬:定年引退費用（ルナ）", "horse_retire"),
        ("競売:競走馬（ルナ）", "horse_buy"),
        ("競売:王家の黄金冠", "auction_buy"),
        ("帝愛の出品:王家の黄金冠", "teiai_market_buy"),
        ("CDS の掛け金（対象 42・3.0倍）", "cds_stake"),
        ("CDS の配当（対象 42 が強制破産）", "cds_payout"),
        ("帝愛への預金", "trust_deposit"),
        ("帝愛からの引き出し", "trust_withdraw"),
        ("帝愛からの引き出し（信託財産留保額 100ペリカ）", "trust_withdraw"),
        ("帝愛信託:利息", "trust_interest"),
        ("債券購入:安全な社債", "bond_buy"),
        ("債券償還:安全な社債", "bond_redemption"),
        ("購入:裏情報メモ（帝愛市）", "memo_purchase"),
        ("購入:噂メモ（帝愛市）", "memo_purchase"),
        ("CSトークン購入:10口@1,000", "crypto_buy"),
        ("CSトークン売却:10口@1,200", "crypto_sell"),
        ("爆騰コール購入:CSトークン", "option_buy"),
        ("コール売りの証拠金:CSトークン", "option_margin"),
        ("コール売りのプレミアム:CSトークン", "option_premium"),
        ("爆騰コール売却:CSトークン", "option_sell"),
        ("コール売りの買い戻し（証拠金の戻り）", "option_buyback"),
        ("爆騰コールの満期（証拠金の戻り）", "option_expiry"),
        ("爆騰コールの配当:CSトークン", "option_payout"),
        ("CSトークン信用買い担保:10口@1,000（3倍）", "margin_deposit"),
        ("CSトークン信用買いの売買スプレッド", "margin_spread"),
        ("信用買い決済:10口@1,100", "margin_close"),
        ("空売りロスカット:10口@900", "margin_close"),
        ("購入:デイリー2倍券×2", "shop_purchase"),
        ("貸付→42（#7）", "loan_lend"),
        ("借入←42（#7）", "loan_borrow"),
        ("貸付の返済→42（#7）", "loan_repay"),
        ("貸付の回収←42（#7）", "loan_collect"),
        ("貸付の配当（借り手の自己破産）←42（#7）", "loan_bankrupt_dividend"),
        ("帝愛の種銭貸付", "seed_loan"),
        ("帝愛への返済", "debt_repay"),
        ("帝愛への返済（収入から天引き）", "debt_withhold"),
        ("帝愛への返済（債券の元本:安全な社債）", "debt_repay"),
        ("借金:強制執行の残り（1,000ペリカ）", "debt_incurrence_memo"),
        ("帝愛の利息（トイチ・日利10%・3日分）+100", "debt_interest_memo"),
        ("強制回収:帝愛の利息超過", "seizure_cash"),
        ("強制執行:預金の差し押さえ", "seizure_cash"),
        ("破産:預金の差し押さえ", "bankrupt_deposit_return"),
        ("破産:会社資金の差し押さえ", "bankrupt_company_return"),
        ("破産の整理のあまり", "bankrupt_residual"),
        ("会社設立:ホゲ商会（設立費・建設費）", "company_found"),
        ("会社へ出資:ホゲ商会", "company_invest"),
        ("出資:ホゲ商会", "company_invest"),
        ("会社から引き出し:ホゲ商会", "company_withdraw"),
        ("配当:ホゲ商会", "company_dividend"),
        ("地下作業:稼ぎ", "labor_earn"),
        ("地下作業:ピッケルの強化", "labor_tool_upgrade"),
        ("地下作業:寮の強化", "labor_dorm_upgrade"),
        ("地下作業:考古学者の給料と契約", "labor_contract"),
        ("地下作業:契約の更新", "labor_renew"),
        ("慈善団体への寄付（地下作業のピンハネ 100ペリカ）", "pinhane_memo"),
        ("デイリー（3日連続）", "daily"),
        ("帝愛のピンハネ（デイリー 100ペリカ）", "pinhane_memo"),
        ("ミッション報酬:デイリー勝利", "mission_reward"),
        ("ミッション全達成ボーナス", "mission_bonus"),
        ("クイズ報酬", "quiz_reward"),
        ("クイズ報酬の支払い", "quiz_reward_pay"),
        ("クイズ出題報酬", "quiz_author_reward"),
        ("クイズ出題報酬（調整）", "quiz_author_reward"),
        ("抽選参加費", "raffle_fee"),
        ("抽選当選", "raffle_prize"),
        ("投票:票の書き換え", "poll_rig"),
        ("配信の賭け（#12）", "stream_bet"),
        ("配信の賭けの配当（#12）", "stream_payout"),
        ("配信の賭けの返金（#12）", "stream_payout"),
        ("取引:売却（馬）", "p2p_sell"),
        ("取引:購入（馬）", "p2p_buy"),
        ("取引:入札（馬）", "p2p_bid"),
        ("取引:入札の返金（馬）", "p2p_bid_refund"),
        ("共済:競りの入札（預かり）", "kyosai_auction_bid"),
        ("共済:競りの入札の返金", "kyosai_auction_refund"),
        ("共済:口の購入", "kyosai_unit_buy"),
        ("共済:口の売却", "kyosai_unit_sell"),
        ("共済:配当", "kyosai_dividend"),
        ("共済:超過損失の負担", "kyosai_excess_charge"),
        ("帝愛のキャピタルゲイン税（売却 利益1,000 → 税100）", "gains_tax_memo"),
        ("帝愛の信用金利（信用買い CSトークン）担保から-100", "margin_interest_memo"),
        ("帝愛の空売りリベート（CSトークン）担保へ+100", "margin_rebate_memo"),
        ("海外逃亡に失敗（罰金 1,000ペリカが借金に加わる）", "escape_fine_memo"),
    ],
)
def test_reason_fallback_for_legacy_empty_kind_rows(reason: str, expected: str):
    """旧行（kind=''）は reason からフォールバック分類される。"""
    assert fin.resolve_kind("", reason) == expected


def test_reason_fallback_unknown_reason_is_other():
    assert fin.resolve_kind("", "謎の理由") == fin.KIND_OTHER
    assert fin.resolve_kind("未知のkind", "賭け:ルーレット") == "game_bet"  # kind が語彙になければ reason へ


# ------------------------------------------------------------------ #
# C/F 集計                                                            #
# ------------------------------------------------------------------ #


def test_cash_flow_identity_holds_for_any_rows():
    """営業+投資+財務 == 期間内の現金増減（全行の delta の和）。"""
    rows = [
        _row(-100, "game_bet", "賭け:ルーレット"),
        _row(300, "game_payout", "払い戻し:ルーレット"),
        _row(-500, "trust_deposit", "帝愛への預金"),
        _row(500, "trust_withdraw", "帝愛からの引き出し"),
        _row(-50, "transfer_out", "送金（送）→2"),
        _row(50, "transfer_in", "送金（受）←1"),
        _row(-10, "transfer_fee", "送金手数料"),
        _row(1000, "initial_grant", "初期支給"),
        _row(200, "seed_loan", "帝愛の種銭貸付"),
        _row(-200, "debt_repay", "帝愛への返済"),
        _row(-30, "loan_lend", "貸付→2（#1）"),
        _row(30, "loan_borrow", "借入←1（#1）"),
        _row(-40, "loan_repay", "貸付の返済→1（#1）"),
        _row(40, "loan_collect", "貸付の回収←2（#1）"),
        _row(0, "pinhane_memo", "帝愛のピンハネ（デイリー 10ペリカ）"),
    ]
    cf = fin.aggregate_cash_flow(rows)
    assert cf.net == sum(int(r["delta"]) for r in rows)
    assert cf.net == cf.operating.total + cf.investing.total + cf.financing.total
    # 区分ごとの細目
    assert cf.operating.by_kind["game_bet"] == -100
    assert cf.operating.by_kind["game_payout"] == 300
    assert cf.investing.by_kind["trust_deposit"] == -500
    assert cf.financing.by_kind["initial_grant"] == 1000
    assert cf.financing.by_kind["seed_loan"] == 200


def test_cash_flow_fallback_rows_also_satisfy_identity():
    """kind='' の旧行だけでもフォールバック分類で恒等式が成り立つ。"""
    rows = [
        _row(-100, "", "賭け:ルーレット"),
        _row(250, "", "払い戻し:ルーレット"),
        _row(-500, "", "帝愛への預金"),
        _row(-10, "", "送金手数料"),
        _row(1000, "", "初期支給"),
    ]
    cf = fin.aggregate_cash_flow(rows)
    assert cf.net == 640
    assert cf.operating.total == 140
    assert cf.investing.total == -500
    assert cf.financing.total == 1000


# ------------------------------------------------------------------ #
# P/L 集計                                                            #
# ------------------------------------------------------------------ #


def test_profit_loss_excludes_asset_liability_transfers():
    """信託の預入/引出・借入/返済・証券/債券元本の売買・送金は P/L から除外される。"""
    transfer_rows = [
        _row(-500, "trust_deposit"),
        _row(500, "trust_withdraw"),
        _row(-1000, "bond_buy"),
        _row(1100, "bond_redemption"),
        _row(-300, "crypto_buy"),
        _row(320, "crypto_sell"),
        _row(-200, "margin_deposit"),
        _row(210, "margin_close"),
        _row(-50, "transfer_out"),
        _row(50, "transfer_in"),
        _row(200, "seed_loan"),
        _row(-200, "debt_repay"),
        _row(-30, "loan_lend"),
        _row(30, "loan_borrow"),
        _row(-40, "loan_repay"),
        _row(40, "loan_collect"),
        _row(-100, "horse_buy"),
        _row(1000, "initial_grant"),
        _row(-60, "company_invest"),
        _row(60, "company_withdraw"),
        _row(-20, "p2p_buy"),
        _row(20, "p2p_sell"),
        _row(0, "debt_interest_memo"),
    ]
    pl = fin.aggregate_profit_loss(transfer_rows)
    assert pl.revenue.total == 0
    assert pl.expense.total == 0
    assert pl.net == 0


def test_profit_loss_counts_realized_revenue_and_expense():
    """ゲーム純勝敗・収入・費用だけが P/L に計上される。"""
    rows = [
        _row(-100, "game_bet"),
        _row(300, "game_payout"),  # 払戻 300 - 賭け 100 = 純利益 200
        _row(50, "daily"),
        _row(120, "labor_earn"),
        _row(-30, "shop_purchase"),
        _row(-10, "transfer_fee"),
        _row(80, "trust_interest"),
        _row(25, "kyosai_dividend"),
        _row(40, "company_dividend"),
        _row(-15, "margin_spread"),
        _row(200, "raffle_prize"),
        _row(-20, "raffle_fee"),
        _row(-500, "trust_deposit"),  # 振替なので無視される
    ]
    pl = fin.aggregate_profit_loss(rows)
    assert pl.revenue.total == 300 + 50 + 120 + 80 + 25 + 40 + 200
    assert pl.expense.total == 100 + 30 + 10 + 15 + 20
    assert pl.net == pl.revenue.total - pl.expense.total == 640
    assert pl.revenue.by_kind["game_payout"] == 300
    assert pl.expense.by_kind["game_bet"] == 100


def test_profit_loss_with_legacy_empty_kind_rows_uses_fallback():
    """旧行（kind=''）でも reason フォールバックで収益・費用が分類され、振替は除外される。"""
    rows = [
        _row(-100, "", "賭け:ルーレット"),
        _row(250, "", "払い戻し:ルーレット"),
        _row(50, "", "デイリー（2日連続）"),
        _row(-500, "", "帝愛への預金"),
        _row(500, "", "帝愛からの引き出し"),
        _row(-10, "", "送金手数料"),
    ]
    pl = fin.aggregate_profit_loss(rows)
    assert pl.revenue.total == 250 + 50
    assert pl.expense.total == 100 + 10
    assert pl.net == 190


# ------------------------------------------------------------------ #
# 期間                                                                #
# ------------------------------------------------------------------ #


def test_period_bounds_today_and_week_and_all():
    now = datetime.datetime(2025, 6, 4, 15, 30, tzinfo=datetime.timezone(datetime.timedelta(hours=9)))  # 水曜
    since, until = fin.period_bounds(fin.PERIOD_ALL, now)
    assert since == 0.0
    assert until == now.timestamp() + 1.0
    since, _ = fin.period_bounds(fin.PERIOD_TODAY, now)
    assert since == datetime.datetime(2025, 6, 4, 0, 0, tzinfo=now.tzinfo).timestamp()
    since, _ = fin.period_bounds(fin.PERIOD_WEEK, now)
    assert since == datetime.datetime(2025, 6, 2, 0, 0, tzinfo=now.tzinfo).timestamp()  # 月曜
    assert set(fin.PERIODS) == {fin.PERIOD_TODAY, fin.PERIOD_WEEK, fin.PERIOD_ALL}


def test_period_bounds_rejects_unknown_period():
    now = datetime.datetime(2025, 6, 4, tzinfo=datetime.UTC)
    with pytest.raises(ValueError):
        fin.period_bounds("year", now)
