"""財務 3 表（P/L・C/F）の集計ルールと `ledger.kind` の語彙。Discord と DB に依存しない純粋なロジック。

台帳（ledger）の各行は `kind` で取引の種類を持つ。`kind` が空の旧行は `reason` 文字列から
フォールバック分類する（過去データでも集計が壊れないように）。

- **C/F（キャッシュフロー計算書）**: 全行を営業・投資・財務の 3 区分に分類して `delta` を集計する。
  不変条件: `営業 CF + 投資 CF + 財務 CF == 期間内の現金増減（期末残高 - 期首残高）`。
  3 区分は全 kind をちょうど 1 つずつ含むので、この恒等式は常に成り立つ。
- **P/L（損益計算書）**: 資産・負債の単なる振替（信託の預入/引出・借入/返済・証券/債券の元本売買・
  送金など、投資・財務区分の行）を除外し、実現ベースの収益・費用だけを集計する。
"""

import datetime
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

# ------------------------------------------------------------------ #
# C/F の 3 区分と P/L の 2 区分                                          #
# ------------------------------------------------------------------ #

CF_OPERATING = "operating"  # 営業キャッシュフロー
CF_INVESTING = "investing"  # 投資キャッシュフロー
CF_FINANCING = "financing"  # 財務キャッシュフロー
CF_SECTIONS = (CF_OPERATING, CF_INVESTING, CF_FINANCING)

PL_REVENUE = "revenue"  # 収益（P/L に計上する行のうち、プラス方向のもの）
PL_EXPENSE = "expense"  # 費用（P/L に計上する行のうち、マイナス方向のもの）
PL_EXCLUDED = "excluded"  # 振替（P/L から除外する行）

KIND_OTHER = "other"  # フォールバックでも分類できなかった行

# ------------------------------------------------------------------ #
# kind -> C/F 区分                                                    #
# ------------------------------------------------------------------ #

_CF_SECTION: dict[str, str] = {
    # 営業: ゲームの賭け/払戻・各種収入・費用
    **dict.fromkeys(
        (
            "game_bet",
            "game_bet_add",
            "game_penalty",
            "game_payout",
            "game_insurance",
            "game_refund",
            "jackpot",
            "arena_bet",
            "arena_payout",
            "race_bet",
            "race_payout",
            "race_entry_fee",
            "race_entry_refund",
            "horse_prize",
            "horse_retire",
            "stream_bet",
            "stream_payout",
            "cds_stake",
            "cds_payout",
            "cdx_buy",
            "cdx_sell",
            "cdx_payout",
            "poll_rig",
            "daily",
            "labor_earn",
            "labor_contract",
            "labor_renew",
            "mission_reward",
            "mission_bonus",
            "quiz_reward",
            "quiz_author_reward",
            "quiz_reward_pay",
            "raffle_fee",
            "raffle_prize",
            "raffle_refund",
            "company_dividend",
            "company_bond_interest",
            "trust_interest",
            "kyosai_dividend",
            "kyosai_excess_charge",
            "transfer_fee",
            "living_cost",
            "margin_spread",
            "shop_purchase",
            "auction_buy",
            "teiai_market_buy",
            "memo_purchase",
            "pinhane",
            "pinhane_memo",
            "margin_interest_memo",
            "margin_rebate_memo",
            "gains_tax",
            "gains_tax_memo",
            "debt_withhold",
            KIND_OTHER,
        ),
        CF_OPERATING,
    ),
    # 投資: 資産の取得/売却（信託・証券・債券・オプション・馬・工具/寮・会社・P2P など）
    **dict.fromkeys(
        (
            "trust_deposit",
            "trust_withdraw",
            "bond_buy",
            "bond_sell",
            "bond_redemption",
            "bond_seizure",
            "crypto_buy",
            "crypto_sell",
            "margin_deposit",
            "margin_close",
            "option_buy",
            "option_margin",
            "option_premium",
            "option_sell",
            "option_buyback",
            "option_expiry",
            "option_payout",
            "horse_buy",
            "labor_tool_upgrade",
            "labor_dorm_upgrade",
            "company_found",
            "company_invest",
            "company_withdraw",
            "company_bond_buy",
            "company_bond_repay",
            "company_bond_default_dividend",
            "p2p_buy",
            "p2p_sell",
            "p2p_bid",
            "p2p_bid_refund",
            "kyosai_unit_buy",
            "kyosai_unit_sell",
            "kyosai_auction_bid",
            "kyosai_auction_refund",
            "bankrupt_deposit_return",
            "bankrupt_company_return",
        ),
        CF_INVESTING,
    ),
    # 財務: 借入/返済・個人間貸借・送金・差し押さえ・運営操作など
    **dict.fromkeys(
        (
            "initial_grant",
            "seed_loan",
            "debt_repay",
            "loan_borrow",
            "loan_lend",
            "loan_repay",
            "loan_collect",
            "loan_bankrupt_dividend",
            "transfer_out",
            "transfer_in",
            "seizure_cash",
            "seizure_memo",
            "debt_incurrence_memo",
            "debt_interest_memo",
            "escape_fine_memo",
            "admin_credit",
            "admin_debit",
            "admin_adjust",
            "admin_debt_set_memo",
            "bankrupt_residual",
        ),
        CF_FINANCING,
    ),
}

# ------------------------------------------------------------------ #
# kind -> P/L 区分（収益/費用/除外）                                   #
# ------------------------------------------------------------------ #

_PL_ROLE: dict[str, str] = {
    **dict.fromkeys(
        (
            "game_payout",
            "game_insurance",
            "game_refund",
            "jackpot",
            "arena_payout",
            "race_payout",
            "race_entry_refund",
            "horse_prize",
            "horse_retire",
            "stream_payout",
            "cds_payout",
            "cdx_sell",
            "cdx_payout",
            "daily",
            "labor_earn",
            "mission_reward",
            "mission_bonus",
            "quiz_reward",
            "quiz_author_reward",
            "raffle_prize",
            "raffle_refund",
            "company_dividend",
            "company_bond_interest",
            "trust_interest",
            "kyosai_dividend",
            "margin_rebate_memo",
        ),
        PL_REVENUE,
    ),
    **dict.fromkeys(
        (
            "game_bet",
            "game_bet_add",
            "game_penalty",
            "arena_bet",
            "race_bet",
            "race_entry_fee",
            "stream_bet",
            "cds_stake",
            "cdx_buy",
            "poll_rig",
            "quiz_reward_pay",
            "raffle_fee",
            "kyosai_excess_charge",
            "transfer_fee",
            "living_cost",
            "margin_spread",
            "shop_purchase",
            "auction_buy",
            "teiai_market_buy",
            "memo_purchase",
            "labor_contract",
            "labor_renew",
            "pinhane",
            "pinhane_memo",
            "margin_interest_memo",
            "gains_tax",
            "gains_tax_memo",
        ),
        PL_EXPENSE,
    ),
}

ALL_KINDS = frozenset(_CF_SECTION)
"""既知の kind 語彙（C/F の 3 区分のどれかに必ず属する）。"""


def cf_section(kind: str) -> str:
    """kind の C/F 区分。未知の kind は営業に倒す（3 区分のどれかに必ず入る）。"""
    return _CF_SECTION.get(kind, CF_OPERATING)


def pl_role(kind: str) -> str:
    """kind の P/L 区分。未知の kind は除外に倒す（振替とみなす）。"""
    return _PL_ROLE.get(kind, PL_EXCLUDED)


# ------------------------------------------------------------------ #
# 旧行（kind=''）の reason フォールバック分類                            #
# ------------------------------------------------------------------ #

_OPT_LABEL = r"(爆騰コール|暴落プット|ペア・ワラント|コール売り|プット売り)"

_REASON_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^送金（送）→\d+$"), "transfer_out"),
    (re.compile(r"^送金（受）←\d+$"), "transfer_in"),
    (re.compile(r"^送金手数料$"), "transfer_fee"),
    (re.compile(r"^初期支給$"), "initial_grant"),
    (re.compile(r"^追加の賭け:"), "game_bet_add"),
    (re.compile(r"^賭け:"), "game_bet"),
    (re.compile(r"^払い戻し:"), "game_payout"),
    (re.compile(r"^保険券で半額返金:"), "game_insurance"),
    (re.compile(r"^追加の支払い:"), "game_penalty"),
    (re.compile(r"^返金:抽選$"), "raffle_refund"),
    (re.compile(r"^返金:債券売却$"), "bond_sell"),
    (re.compile(r"^返金:"), "game_refund"),
    (re.compile(r"^ジャックポット$"), "jackpot"),
    (re.compile(r"^闘技場:.*に賭け$"), "arena_bet"),
    (re.compile(r"^闘技場:勝利の配当$"), "arena_payout"),
    (re.compile(r"^競馬:馬券"), "race_bet"),
    (re.compile(r"^競馬:払い戻し$"), "race_payout"),
    (re.compile(r"^競馬:出走料の返金$"), "race_entry_refund"),
    (re.compile(r"^競馬:出走料"), "race_entry_fee"),
    (re.compile(r"^競馬賞金:"), "horse_prize"),
    (re.compile(r"^競馬:(定年)?引退"), "horse_retire"),
    (re.compile(r"^競売:競走馬"), "horse_buy"),
    (re.compile(r"^競売:"), "auction_buy"),
    (re.compile(r"^帝愛の出品:"), "teiai_market_buy"),
    (re.compile(r"^CDS の掛け金"), "cds_stake"),
    (re.compile(r"^CDS の配当"), "cds_payout"),
    (re.compile(r"^帝愛への預金$"), "trust_deposit"),
    (re.compile(r"^帝愛からの引き出し"), "trust_withdraw"),
    (re.compile(r"^帝愛信託:利息$"), "trust_interest"),
    (re.compile(r"^債券購入:"), "bond_buy"),
    (re.compile(r"^債券償還:"), "bond_redemption"),
    (re.compile(r"^購入:裏情報メモ"), "memo_purchase"),
    (re.compile(r"^購入:噂メモ"), "memo_purchase"),
    (re.compile(r"購入:.*@"), "crypto_buy"),
    (re.compile(r"売却:.*@"), "crypto_sell"),
    (re.compile(rf"{_OPT_LABEL}.*購入:"), "option_buy"),
    (re.compile(rf"{_OPT_LABEL}の証拠金:"), "option_margin"),
    (re.compile(rf"{_OPT_LABEL}のプレミアム:"), "option_premium"),
    (re.compile(rf"{_OPT_LABEL}.*売却:"), "option_sell"),
    (re.compile(rf"{_OPT_LABEL}の買い戻し"), "option_buyback"),
    (re.compile(rf"{_OPT_LABEL}の満期"), "option_expiry"),
    (re.compile(rf"{_OPT_LABEL}の配当:"), "option_payout"),
    (re.compile(r"担保:.*@"), "margin_deposit"),
    (re.compile(r"の売買スプレッド$"), "margin_spread"),
    (re.compile(r"^(信用買い|空売り).*[:：].*@"), "margin_close"),
    (re.compile(r"^購入:"), "shop_purchase"),
    (re.compile(r"^貸付の返済→"), "loan_repay"),
    (re.compile(r"^貸付の回収←"), "loan_collect"),
    (re.compile(r"^貸付の配当（借り手の自己破産）"), "loan_bankrupt_dividend"),
    (re.compile(r"^貸付→"), "loan_lend"),
    (re.compile(r"^借入←"), "loan_borrow"),
    (re.compile(r"^帝愛の種銭貸付$"), "seed_loan"),
    (re.compile(r"^帝愛への返済（収入から天引き）"), "debt_withhold"),
    (re.compile(r"^帝愛への返済"), "debt_repay"),
    (re.compile(r"^借金:"), "debt_incurrence_memo"),
    (re.compile(r"^帝愛の利息（トイチ"), "debt_interest_memo"),
    (re.compile(r"^強制回収:"), "seizure_cash"),
    (re.compile(r"^強制執行:"), "seizure_cash"),
    (re.compile(r"^破産:預金の差し押さえ$"), "bankrupt_deposit_return"),
    (re.compile(r"^破産:会社資金の差し押さえ$"), "bankrupt_company_return"),
    (re.compile(r"^破産の整理のあまり$"), "bankrupt_residual"),
    (re.compile(r"^会社設立:"), "company_found"),
    (re.compile(r"^会社へ出資:"), "company_invest"),
    (re.compile(r"^出資:"), "company_invest"),
    (re.compile(r"^会社から引き出し:"), "company_withdraw"),
    (re.compile(r"^配当:"), "company_dividend"),
    (re.compile(r"^地下作業:稼ぎ$"), "labor_earn"),
    (re.compile(r"^地下作業:.*寮の強化$"), "labor_dorm_upgrade"),
    (re.compile(r"^地下作業:.*の強化$"), "labor_tool_upgrade"),
    (re.compile(r"^地下作業:.*と契約$"), "labor_contract"),
    (re.compile(r"^地下作業:契約の更新$"), "labor_renew"),
    (re.compile(r"^慈善団体への寄付"), "pinhane_memo"),
    (re.compile(r"^デイリー"), "daily"),
    (re.compile(r"^帝愛のピンハネ"), "pinhane_memo"),
    (re.compile(r"^ミッション報酬:"), "mission_reward"),
    (re.compile(r"^ミッション全達成ボーナス$"), "mission_bonus"),
    (re.compile(r"^クイズ報酬の支払い$"), "quiz_reward_pay"),
    (re.compile(r"^クイズ出題報酬"), "quiz_author_reward"),
    (re.compile(r"^クイズ報酬$"), "quiz_reward"),
    (re.compile(r"^抽選参加費$"), "raffle_fee"),
    (re.compile(r"^抽選当選$"), "raffle_prize"),
    (re.compile(r"^投票:票の書き換え$"), "poll_rig"),
    (re.compile(r"^配信の賭けの(返金|配当)"), "stream_payout"),
    (re.compile(r"^配信の賭け（"), "stream_bet"),
    (re.compile(r"^取引:売却"), "p2p_sell"),
    (re.compile(r"^取引:購入"), "p2p_buy"),
    (re.compile(r"^取引:入札の返金"), "p2p_bid_refund"),
    (re.compile(r"^取引:入札"), "p2p_bid"),
    (re.compile(r"^共済:競りの入札の返金"), "kyosai_auction_refund"),
    (re.compile(r"^共済:競りの入札（預かり）"), "kyosai_auction_bid"),
    (re.compile(r"^共済:口の購入$"), "kyosai_unit_buy"),
    (re.compile(r"^共済:口の売却$"), "kyosai_unit_sell"),
    (re.compile(r"^共済:配当$"), "kyosai_dividend"),
    (re.compile(r"^共済:超過損失の負担$"), "kyosai_excess_charge"),
    (re.compile(r"^帝愛のキャピタルゲイン税"), "gains_tax_memo"),
    (re.compile(r"^帝愛の信用金利"), "margin_interest_memo"),
    (re.compile(r"^帝愛の空売りリベート"), "margin_rebate_memo"),
    (re.compile(r"^海外逃亡に失敗"), "escape_fine_memo"),
)


def resolve_kind(kind: str, reason: str) -> str:
    """台帳行の kind を決める。語彙にある kind ならそれを採用し、空・不明なら reason からフォールバック分類する。"""
    if kind in _CF_SECTION:
        return kind
    for pattern, fallback in _REASON_RULES:
        if pattern.search(reason):
            return fallback
    return KIND_OTHER


# ------------------------------------------------------------------ #
# 集計（純粋ロジック）                                                #
# ------------------------------------------------------------------ #


@dataclass
class SectionTotal:
    """区分の合計と kind ごとの細目。total は符号付き（C/F は delta の和、P/L の費用は正が費用）。

    集計中は可変アキュムレータとして使い、完成した Statement は frozen で包む。
    """

    total: int = 0
    by_kind: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class CashFlowStatement:
    """C/F（キャッシュフロー計算書）。各区分の total の和が期間内の現金増減に一致する。"""

    operating: SectionTotal
    investing: SectionTotal
    financing: SectionTotal

    @property
    def net(self) -> int:
        return self.operating.total + self.investing.total + self.financing.total


@dataclass(frozen=True)
class ProfitLossStatement:
    """P/L（損益計算書）。収益 - 費用 が当期純損益。振替（投資・財務区分など）は含まない。"""

    revenue: SectionTotal
    expense: SectionTotal

    @property
    def net(self) -> int:
        return self.revenue.total - self.expense.total


def _row_kind(row: Mapping[str, Any]) -> tuple[str, int]:
    kind = resolve_kind(str(row.get("kind") or ""), str(row.get("reason") or ""))
    return kind, int(row["delta"])


def aggregate_cash_flow(rows: Iterable[Mapping[str, Any]]) -> CashFlowStatement:
    """台帳行（delta/kind/reason を持つ辞書の列）を C/F の 3 区分＋細目に集計する。"""
    sections = {section: SectionTotal() for section in CF_SECTIONS}
    for row in rows:
        kind, delta = _row_kind(row)
        section = sections[cf_section(kind)]
        section.total += delta
        section.by_kind[kind] = section.by_kind.get(kind, 0) + delta
    return CashFlowStatement(
        operating=sections[CF_OPERATING],
        investing=sections[CF_INVESTING],
        financing=sections[CF_FINANCING],
    )


def aggregate_profit_loss(rows: Iterable[Mapping[str, Any]]) -> ProfitLossStatement:
    """台帳行を P/L の収益・費用に集計する。振替（pl_role が excluded の行）は計上しない。"""
    revenue = SectionTotal()
    expense = SectionTotal()
    for row in rows:
        kind, delta = _row_kind(row)
        role = pl_role(kind)
        if role == PL_REVENUE:
            revenue.total += delta
            revenue.by_kind[kind] = revenue.by_kind.get(kind, 0) + delta
        elif role == PL_EXPENSE:
            expense.total -= delta
            expense.by_kind[kind] = expense.by_kind.get(kind, 0) - delta
    return ProfitLossStatement(revenue=revenue, expense=expense)


# ------------------------------------------------------------------ #
# 期間（今日・今週・通算・任意期間 [since, until)）                     #
# ------------------------------------------------------------------ #

PERIOD_TODAY = "today"
PERIOD_WEEK = "week"
PERIOD_ALL = "all"
PERIODS = (PERIOD_TODAY, PERIOD_WEEK, PERIOD_ALL)


def period_bounds(period: str, now: datetime.datetime) -> tuple[float, float]:
    """期間名から [since, until) を返す。until は半開区間の上端で、現在時刻の行も含めるため now+1 とする。

    today=今日 0 時〜、week=今週の月曜 0 時〜（いずれもサーバーのタイムゾーン基準）、all=最初から。
    """
    until = now.timestamp() + 1.0
    if period == PERIOD_ALL:
        return 0.0, until
    day_start = datetime.datetime.combine(now.date(), datetime.time(), tzinfo=now.tzinfo)
    if period == PERIOD_TODAY:
        return day_start.timestamp(), until
    if period == PERIOD_WEEK:
        monday = day_start - datetime.timedelta(days=now.weekday())
        return monday.timestamp(), until
    raise ValueError(f"unknown period: {period}")
