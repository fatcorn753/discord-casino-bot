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

FLOW_FAUCET = "faucet"  # 蛇口: 機関 → プレイヤー（M が増える）
FLOW_DRAIN = "drain"  # 吐き口: プレイヤー → 機関（M が減る）
FLOW_INTERNAL = "internal"  # 内側: M の構成要素どうしの移動・メモ行（M は変わらない）


@dataclass(frozen=True)
class KindSpec:
    """ledger.kind 1 件の単一定義（SSOT: C/F・P/L・マクロフロー・表示名。#350）。"""

    cf: str
    pl: str
    flow: str | None
    label: str


# ------------------------------------------------------------------ #
# kind 語彙の単一定義テーブル（SSOT）                                   #
# ------------------------------------------------------------------ #

KIND_SPECS: dict[str, KindSpec] = {
    "admin_adjust": KindSpec(CF_FINANCING, PL_EXCLUDED, FLOW_FAUCET, "運営の調整"),
    "admin_credit": KindSpec(CF_FINANCING, PL_EXCLUDED, FLOW_FAUCET, "運営からの付与"),
    "admin_debit": KindSpec(CF_FINANCING, PL_EXCLUDED, FLOW_DRAIN, "運営による没収"),
    "admin_debt_set_memo": KindSpec(CF_FINANCING, PL_EXCLUDED, FLOW_INTERNAL, "運営による借金の設定（メモ）"),
    "arena_bet": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_DRAIN, "闘技場の賭け"),
    "arena_payout": KindSpec(CF_OPERATING, PL_REVENUE, FLOW_FAUCET, "闘技場の配当"),
    "auction_buy": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_DRAIN, "競売での購入"),
    "bankrupt_company_return": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_INTERNAL, "破産で戻った会社資金"),
    "bankrupt_deposit_return": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_INTERNAL, "破産で戻った預金"),
    "bankrupt_residual": KindSpec(CF_FINANCING, PL_EXCLUDED, FLOW_FAUCET, "破産整理のあまり"),
    "bond_buy": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_DRAIN, "債券の購入"),
    "bond_redemption": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_FAUCET, "債券の償還"),
    "bond_seizure": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_FAUCET, "債券の差し押さえ"),
    "bond_sell": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_FAUCET, "債券の売却"),
    "cds_payout": KindSpec(CF_OPERATING, PL_REVENUE, FLOW_FAUCET, "CDS の配当"),
    "cds_stake": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_DRAIN, "CDS の掛け金"),
    "cdx_buy": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_DRAIN, "CDX トランチの購入"),
    "cdx_payout": KindSpec(CF_OPERATING, PL_REVENUE, FLOW_FAUCET, "CDX トランチの配当"),
    "cdx_sell": KindSpec(CF_OPERATING, PL_REVENUE, FLOW_FAUCET, "CDX トランチの売却"),
    "company_bond_buy": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_INTERNAL, "会社債の引受"),
    "company_bond_default_dividend": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_INTERNAL, "会社債の倒産配当"),
    "company_bond_interest": KindSpec(CF_OPERATING, PL_REVENUE, FLOW_INTERNAL, "会社債の利息ボーナス"),
    "company_bond_repay": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_INTERNAL, "会社債の元本償還"),
    "company_dividend": KindSpec(CF_OPERATING, PL_REVENUE, FLOW_INTERNAL, "会社の配当"),
    "company_found": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_DRAIN, "会社の設立"),
    "company_invest": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_INTERNAL, "会社への出資"),
    "company_withdraw": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_INTERNAL, "会社からの引き出し"),
    "crypto_buy": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_DRAIN, "証券の購入"),
    "crypto_sell": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_FAUCET, "証券の売却"),
    "fund_buy": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_DRAIN, "ファンドの購入"),
    "fund_sell": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_FAUCET, "ファンドの解約"),
    "daily": KindSpec(CF_OPERATING, PL_REVENUE, FLOW_FAUCET, "デイリーボーナス"),
    "debt_incurrence_memo": KindSpec(CF_FINANCING, PL_EXCLUDED, FLOW_INTERNAL, "借金の発生（メモ）"),
    "debt_interest_memo": KindSpec(CF_FINANCING, PL_EXCLUDED, FLOW_INTERNAL, "帝愛の利息（メモ）"),
    "debt_repay": KindSpec(CF_FINANCING, PL_EXCLUDED, FLOW_DRAIN, "帝愛への返済"),
    "debt_withhold": KindSpec(CF_OPERATING, PL_EXCLUDED, FLOW_DRAIN, "収入からの天引き返済"),
    "escape_fine_memo": KindSpec(CF_FINANCING, PL_EXCLUDED, FLOW_INTERNAL, "海外逃亡の罰金（メモ）"),
    "teiai_bribe": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_DRAIN, "帝愛への賄賂（BL揉み消し）"),
    "gains_tax": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_DRAIN, "キャピタルゲイン税"),
    "gains_tax_memo": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_INTERNAL, "源泉徴収（メモ）"),
    "game_bet": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_DRAIN, "ゲームの賭け金"),
    "casino_comp": KindSpec(CF_OPERATING, PL_REVENUE, FLOW_FAUCET, "遊んだお礼"),
    "game_bet_add": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_DRAIN, "追加の賭け"),
    "game_insurance": KindSpec(CF_OPERATING, PL_REVENUE, FLOW_FAUCET, "保険券の払戻"),
    "game_payout": KindSpec(CF_OPERATING, PL_REVENUE, FLOW_FAUCET, "ゲームの払戻"),
    "game_penalty": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_DRAIN, "ゲームの追加支払い"),
    "game_refund": KindSpec(CF_OPERATING, PL_REVENUE, FLOW_FAUCET, "ゲームの返金"),
    "horse_buy": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_DRAIN, "競走馬の購入"),
    "horse_prize": KindSpec(CF_OPERATING, PL_REVENUE, FLOW_FAUCET, "競馬の賞金"),
    "horse_retire": KindSpec(CF_OPERATING, PL_REVENUE, FLOW_FAUCET, "馬の引退金"),
    "initial_grant": KindSpec(CF_FINANCING, PL_EXCLUDED, FLOW_FAUCET, "初期支給"),
    "jackpot": KindSpec(CF_OPERATING, PL_REVENUE, FLOW_FAUCET, "ジャックポット"),
    "kyosai_auction_bid": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_INTERNAL, "共済口の競り入札"),
    "kyosai_auction_refund": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_INTERNAL, "共済口の競りの返金"),
    "kyosai_dividend": KindSpec(CF_OPERATING, PL_REVENUE, FLOW_FAUCET, "共済の配当"),
    "kyosai_excess_charge": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_DRAIN, "共済の超過損失の負担"),
    "kyosai_unit_buy": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_INTERNAL, "共済口の購入"),
    "kyosai_unit_sell": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_INTERNAL, "共済口の売却"),
    "labor_contract": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_DRAIN, "作業員の契約"),
    "labor_dorm_upgrade": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_DRAIN, "寮の強化"),
    "labor_earn": KindSpec(CF_OPERATING, PL_REVENUE, FLOW_FAUCET, "地下作業の稼ぎ"),
    "labor_renew": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_DRAIN, "作業員の契約更新"),
    "labor_tool_upgrade": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_DRAIN, "工具の強化"),
    "living_cost": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_DRAIN, "生活費"),
    "loan_bankrupt_dividend": KindSpec(CF_FINANCING, PL_EXCLUDED, FLOW_FAUCET, "貸付の配当（借り手の破産）"),
    "loan_borrow": KindSpec(CF_FINANCING, PL_EXCLUDED, FLOW_INTERNAL, "個人からの借入"),
    "loan_collect": KindSpec(CF_FINANCING, PL_EXCLUDED, FLOW_INTERNAL, "貸付の回収"),
    "loan_lend": KindSpec(CF_FINANCING, PL_EXCLUDED, FLOW_INTERNAL, "個人への貸付"),
    "loan_repay": KindSpec(CF_FINANCING, PL_EXCLUDED, FLOW_INTERNAL, "貸付の返済"),
    "margin_close": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_FAUCET, "信用取引の決済"),
    "margin_deposit": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_DRAIN, "信用取引の担保"),
    "margin_interest_memo": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_INTERNAL, "信用金利（メモ）"),
    "margin_rebate_memo": KindSpec(CF_OPERATING, PL_REVENUE, FLOW_INTERNAL, "リベート（メモ）"),
    "margin_spread": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_DRAIN, "売買スプレッド"),
    "memo_purchase": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_DRAIN, "裏情報メモの購入"),
    "mission_bonus": KindSpec(CF_OPERATING, PL_REVENUE, FLOW_FAUCET, "ミッション全達成ボーナス"),
    "mission_reward": KindSpec(CF_OPERATING, PL_REVENUE, FLOW_FAUCET, "ミッション報酬"),
    "option_buy": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_DRAIN, "オプションの購入"),
    "option_buyback": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_FAUCET, "オプションの買い戻し"),
    "option_expiry": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_FAUCET, "オプションの満期"),
    "option_margin": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_DRAIN, "オプションの証拠金"),
    "option_payout": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_FAUCET, "オプションの配当"),
    "option_premium": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_FAUCET, "オプションのプレミアム"),
    "option_sell": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_FAUCET, "オプションの売却"),
    KIND_OTHER: KindSpec(CF_OPERATING, PL_EXCLUDED, None, "その他"),
    "p2p_bid": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_INTERNAL, "P2P の入札"),
    "p2p_bid_refund": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_INTERNAL, "P2P の入札の返金"),
    "p2p_buy": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_INTERNAL, "P2P での購入"),
    "p2p_sell": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_INTERNAL, "P2P での売却"),
    "pinhane": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_DRAIN, "帝愛のピンハネ"),
    "pinhane_memo": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_INTERNAL, "帝愛のピンハネ（メモ）"),
    "poll_rig": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_DRAIN, "投票の書き換え"),
    "quiz_author_reward": KindSpec(CF_OPERATING, PL_REVENUE, FLOW_FAUCET, "クイズ出題報酬"),
    "quiz_reward": KindSpec(CF_OPERATING, PL_REVENUE, FLOW_FAUCET, "クイズ報酬"),
    "quiz_reward_pay": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_DRAIN, "クイズ報酬の支払い"),
    "race_bet": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_DRAIN, "馬券"),
    "race_entry_fee": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_DRAIN, "出走料"),
    "race_entry_refund": KindSpec(CF_OPERATING, PL_REVENUE, FLOW_FAUCET, "出走料の返金"),
    "race_payout": KindSpec(CF_OPERATING, PL_REVENUE, FLOW_FAUCET, "競馬の払戻"),
    "raffle_fee": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_DRAIN, "抽選参加費"),
    "raffle_prize": KindSpec(CF_OPERATING, PL_REVENUE, FLOW_FAUCET, "抽選当選"),
    "raffle_refund": KindSpec(CF_OPERATING, PL_REVENUE, FLOW_FAUCET, "抽選の返金"),
    "recall": KindSpec(CF_FINANCING, PL_EXCLUDED, FLOW_DRAIN, "資産回収"),
    "santa_fee": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_DRAIN, "サンタの箱の追加"),
    "santa_gift": KindSpec(CF_OPERATING, PL_REVENUE, FLOW_FAUCET, "サンタの箱"),
    "seed_loan": KindSpec(CF_FINANCING, PL_EXCLUDED, FLOW_FAUCET, "帝愛の種銭貸付"),
    "seizure_cash": KindSpec(CF_FINANCING, PL_EXCLUDED, FLOW_DRAIN, "強制回収"),
    "seizure_memo": KindSpec(CF_FINANCING, PL_EXCLUDED, FLOW_INTERNAL, "差し押さえ（メモ）"),
    "shop_purchase": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_DRAIN, "ショップでの購入"),
    "stream_bet": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_DRAIN, "配信への賭け"),
    "stream_payout": KindSpec(CF_OPERATING, PL_REVENUE, FLOW_FAUCET, "配信の配当"),
    "teiai_market_buy": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_DRAIN, "帝愛市での購入"),
    "transfer_fee": KindSpec(CF_OPERATING, PL_EXPENSE, FLOW_DRAIN, "送金手数料"),
    "transfer_in": KindSpec(CF_FINANCING, PL_EXCLUDED, FLOW_INTERNAL, "送金の受け取り"),
    "transfer_out": KindSpec(CF_FINANCING, PL_EXCLUDED, FLOW_INTERNAL, "送金"),
    "trust_deposit": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_INTERNAL, "帝愛信託への預入"),
    "trust_interest": KindSpec(CF_OPERATING, PL_REVENUE, FLOW_FAUCET, "帝愛信託の利息"),
    "trust_withdraw": KindSpec(CF_INVESTING, PL_EXCLUDED, FLOW_INTERNAL, "帝愛信託からの引出"),
}

_CF_SECTION: dict[str, str] = {k: s.cf for k, s in KIND_SPECS.items()}
_PL_ROLE: dict[str, str] = {k: s.pl for k, s in KIND_SPECS.items()}
FLOW_CLASS: dict[str, str] = {k: s.flow for k, s in KIND_SPECS.items() if s.flow is not None}

# realized_pnl_entries 専用の実現損益 kind 表示名（現金台帳 ledger には出現しない P/L 細目。#307）
PNL_KIND_LABELS: dict[str, str] = {
    "bond_interest": "債券の満期利息",
    "bond_sell_pnl": "債券の売却損益",
    "bond_default_loss": "債券の倒産・失効損失",
    "crypto_sell_pnl": "証券の売却損益",
    "margin_close_pnl": "信用取引の決済損益",
    "margin_interest": "信用金利",
    "margin_rebate": "空売りリベート",
    "option_pnl": "オプションの実現損益",
    "debt_interest": "帝愛の借金利息",
    "legacy_tax_pnl": "投資の実現損益（移行分）",
}
KIND_LABELS: dict[str, str] = {**{k: s.label for k, s in KIND_SPECS.items()}, **PNL_KIND_LABELS}

ALL_KINDS = frozenset(KIND_SPECS)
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
    (re.compile(r"^ファンド購入:"), "fund_buy"),
    (re.compile(r"^ファンド(?:解約|解散返金):"), "fund_sell"),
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


def aggregate_realized_pnl(rows: Iterable[Mapping[str, Any]]) -> ProfitLossStatement:
    """実現損益明細（realized_pnl_entries）を P/L の収益・費用に集計する（#307）。

    各行は符号付き amount（+ 収益 / - 費用・損失）と kind を持つ。
    """
    revenue = SectionTotal()
    expense = SectionTotal()
    for row in rows:
        amount = int(row["amount"])
        if amount == 0:
            continue
        kind = str(row.get("kind") or KIND_OTHER)
        if amount > 0:
            revenue.total += amount
            revenue.by_kind[kind] = revenue.by_kind.get(kind, 0) + amount
        else:
            loss = -amount
            expense.total += loss
            expense.by_kind[kind] = expense.by_kind.get(kind, 0) + loss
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
