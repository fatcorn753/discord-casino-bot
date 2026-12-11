"""経済の蛇口と吐き口の集計（`manage.py flows`）。Discord と DB に依存しない純粋なロジック。

お金の総量 M は「プレイヤーの現金（負は 0）＋帝愛の預金＋会社の資金」。
帝愛銀行・ジャックポット・帝愛物産プールなどの機関の残高は M に含めない。
台帳（ledger）の kind を、M への効き方で 3 つに分ける。

- 蛇口（FAUCET）: 機関 → プレイヤー。M が増える
- 吐き口（DRAIN）: プレイヤー → 機関。M が減る
- 内側（INTERNAL）: M の構成要素どうしの移動、またはメモ行（delta=0）。M は変わらない

語彙の正本は `domain/financials.py` の `ALL_KINDS`。ここは同じ語彙を M への効き方で分け直したもの。
"""

from collections.abc import Iterable
from dataclasses import dataclass

from domain import financials as fin

FAUCET = "faucet"
DRAIN = "drain"
INTERNAL = "internal"

# 蛇口: 機関 → プレイヤー
_FAUCET_KINDS = (
    "initial_grant",
    "seed_loan",  # 帝愛が貸した元本。返済は debt_repay / debt_withhold（吐き口）で戻る
    "daily",
    "labor_earn",  # 地下作業のポット（M の外にある稼ぎ）から現金へ。ポットは M に入っていないので蛇口
    "mission_reward",
    "mission_bonus",
    "quiz_reward",  # 出題者が払う分は quiz_reward_pay（吐き口）と相殺される。持ち主の問題はそのまま蛇口
    "quiz_author_reward",  # 負の調整行もある。種類ごとの純額で見る
    "raffle_prize",
    "raffle_refund",  # 参加費（吐き口）の返金。くじの積み立ては機関の側
    "game_payout",
    "game_insurance",
    "game_refund",
    "jackpot",
    "arena_payout",
    "race_payout",
    "race_entry_refund",
    "horse_prize",
    "horse_retire",  # 引退金（正）が主。引退費用の負の行は種類内の純額に含める
    "stream_payout",
    "cds_payout",
    "cdx_sell",
    "cdx_payout",
    "trust_interest",
    "kyosai_dividend",  # 共済の運営元は機関とみなす（配当は機関から出る）
    "crypto_sell",
    "option_sell",
    "option_buyback",
    "option_expiry",
    "option_payout",
    "option_premium",  # 売り手に帝愛銀行が払うプレミアム
    "bond_redemption",  # 元本＋利息が 1 行。元本分も機関から戻るのでまとめて蛇口
    "bond_sell",
    "bond_seizure",
    "margin_close",
    "loan_bankrupt_dividend",  # 破産の整理で機関が預かった資産から出る。差し押さえ（seizure_cash）の裏返し
    "bankrupt_residual",
    "admin_credit",
    "admin_adjust",  # 増減どちらもある。種類内の純額で見る
)

# 吐き口: プレイヤー → 機関
_DRAIN_KINDS = (
    "shop_purchase",
    "auction_buy",  # 帝愛の競売（差し押さえ品）。代金は帝愛銀行へ入る
    "teiai_market_buy",
    "memo_purchase",
    "horse_buy",  # 競走馬の競売。代金は帝愛銀行へ入る
    "labor_contract",
    "labor_renew",
    "labor_tool_upgrade",
    "labor_dorm_upgrade",
    "company_found",  # 資本金は会社資金に入るが、台帳は 1 行で内訳が無い。全額を吐き口にするので過大側に出る
    "pinhane",
    "transfer_fee",
    "gains_tax",
    "living_cost",
    "margin_spread",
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
    "raffle_fee",
    "kyosai_excess_charge",
    "quiz_reward_pay",  # 出題者が払う報酬。受け取り側の quiz_reward（蛇口）と相殺される
    "crypto_buy",
    "option_buy",
    "option_margin",
    "bond_buy",
    "margin_deposit",
    "debt_repay",
    "debt_withhold",
    "seizure_cash",
    "admin_debit",
)

# 内側: 現金 ↔ 預金・会社資金、プレイヤー間の移動、delta=0 のメモ行
_INTERNAL_KINDS = (
    "transfer_out",
    "transfer_in",
    "p2p_buy",  # 手数料・帝愛の出品の代金は機関へ出るが、台帳の行だけでは分けられない（内側の純額が負になる）
    "p2p_sell",
    "p2p_bid",
    "p2p_bid_refund",
    "kyosai_unit_buy",
    "kyosai_unit_sell",
    "kyosai_auction_bid",  # 入札の預かりは落札で売り手へ、外れで返金へ回る
    "kyosai_auction_refund",
    "loan_borrow",
    "loan_lend",
    "loan_repay",
    "loan_collect",
    "trust_deposit",  # 現金 ↔ 帝愛の預金
    "trust_withdraw",
    "company_invest",  # 現金 ↔ 会社資金
    "company_withdraw",
    "company_dividend",  # 会社資金 → 出資者の現金
    "company_bond_buy",
    "company_bond_repay",
    "company_bond_interest",  # 会社資金から払われる
    "company_bond_default_dividend",
    "bankrupt_deposit_return",  # 預金・会社資金 → 現金（差し押さえの原資にするための移し替え）
    "bankrupt_company_return",
    # メモ行（delta=0。現金は動かない）
    "seizure_memo",
    "debt_incurrence_memo",
    "debt_interest_memo",
    "escape_fine_memo",
    "admin_debt_set_memo",
    "margin_interest_memo",
    "margin_rebate_memo",
    "gains_tax_memo",
    "pinhane_memo",
)

FLOW_CLASS: dict[str, str] = {
    **dict.fromkeys(_FAUCET_KINDS, FAUCET),
    **dict.fromkeys(_DRAIN_KINDS, DRAIN),
    **dict.fromkeys(_INTERNAL_KINDS, INTERNAL),
}
"""kind → 蛇口・吐き口・内側。`fin.KIND_OTHER`（分類できなかった行）は意図して入れない（未分類に出す）。"""

# 対になる kind をまとめた純額の見出し。賭け金と払戻のように、片側だけでは意味が薄いもの
PAIR_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("競馬", ("race_bet", "race_entry_fee", "race_entry_refund", "race_payout", "horse_prize", "horse_retire")),
    ("配信の賭け", ("stream_bet", "stream_payout")),
    ("闘技場", ("arena_bet", "arena_payout")),
    ("CDS", ("cds_stake", "cds_payout")),
    ("CDX", ("cdx_buy", "cdx_sell", "cdx_payout")),
    ("くじ・ビンゴ", ("raffle_fee", "raffle_prize", "raffle_refund")),
    ("ジャックポット", ("jackpot",)),
    # 地下作業の稼ぎ（受け取り）と契約料。ポットから払った更新料は台帳に出ないが、受け取る額がその分減るので、純額は合う（#365）
    ("地下作業（稼ぎ−契約料）", ("labor_earn", "labor_contract", "labor_renew")),
)

# reason が「ラベル:ゲーム名」の形で残る、カジノのゲームの kind
GAME_KINDS = frozenset(("game_bet", "game_bet_add", "game_penalty", "game_payout", "game_insurance", "game_refund"))

UNKNOWN_GAME = "（不明）"

HOUSE_GRANT_KIND = "house_grant"
"""台帳に出ない蛇口: 会社の出荷で、帝愛が新しく出した買取代金（teiai_house_grants）。台帳の kind ではない。"""


def classify(kind: str) -> str | None:
    """kind の分類。表に無ければ None（未分類）。"""
    return FLOW_CLASS.get(kind)


@dataclass(frozen=True)
class FlowRow:
    """台帳を kind（と、旧行・ゲームの reason）で束ねた 1 行。pos は正の delta の和、neg は負の delta の和（負の値）。"""

    kind: str
    reason: str
    pos: int
    neg: int
    count: int


@dataclass(frozen=True)
class KindTotal:
    kind: str
    pos: int
    neg: int
    count: int

    @property
    def net(self) -> int:
        return self.pos + self.neg


@dataclass(frozen=True)
class FlowSummary:
    """分類ごとの kind 別合計。net は M への効き（蛇口は増える方向が正、吐き口は減る方向が負）。"""

    faucets: tuple[KindTotal, ...]
    drains: tuple[KindTotal, ...]
    internals: tuple[KindTotal, ...]
    unclassified: tuple[KindTotal, ...]
    group_nets: tuple[tuple[str, int], ...]
    game_nets: tuple[tuple[str, int], ...]

    @property
    def faucet_total(self) -> int:
        return sum(t.net for t in self.faucets)

    @property
    def drain_total(self) -> int:
        """吐き口の合計。減った額を正の数で返す。"""
        return -sum(t.net for t in self.drains)

    @property
    def net(self) -> int:
        """差し引き（蛇口 − 吐き口）。正なら M が増えている。"""
        return self.faucet_total + sum(t.net for t in self.drains)

    @property
    def internal_net(self) -> int:
        return sum(t.net for t in self.internals)

    @property
    def internal_gross(self) -> int:
        return sum(t.pos - t.neg for t in self.internals)


@dataclass(frozen=True)
class MoneySupply:
    """お金の総量 M の内訳。"""

    cash: int
    deposits: int
    company_funds: int

    @property
    def total(self) -> int:
        return self.cash + self.deposits + self.company_funds


def _by_net_desc(totals: dict[str, list[int]]) -> tuple[KindTotal, ...]:
    rows = [KindTotal(k, v[0], v[1], v[2]) for k, v in totals.items()]
    return tuple(sorted(rows, key=lambda t: (-abs(t.net), t.kind)))


def _game_name(reason: str) -> str:
    _, sep, game = reason.partition(":")
    return (game.strip() or UNKNOWN_GAME) if sep else UNKNOWN_GAME


def summarize(rows: Iterable[FlowRow], house_grant: int = 0) -> FlowSummary:
    """台帳の束ねた行を、蛇口・吐き口・内側・未分類に振り分けて kind ごとに合計する。

    kind が空の旧行は reason から `fin.resolve_kind` で kind を補う。
    house_grant は台帳に出ない蛇口（帝愛が新しく出した会社の買取代金）で、あれば蛇口に 1 行足す。
    """
    buckets: dict[str, dict[str, list[int]]] = {FAUCET: {}, DRAIN: {}, INTERNAL: {}, "unknown": {}}
    nets_by_kind: dict[str, int] = {}
    games: dict[str, int] = {}
    for row in rows:
        kind = row.kind or fin.resolve_kind("", row.reason)
        flow = classify(kind) or "unknown"
        acc = buckets[flow].setdefault(kind, [0, 0, 0])
        acc[0] += row.pos
        acc[1] += row.neg
        acc[2] += row.count
        nets_by_kind[kind] = nets_by_kind.get(kind, 0) + row.pos + row.neg
        if kind in GAME_KINDS:
            name = _game_name(row.reason)
            games[name] = games.get(name, 0) + row.pos + row.neg
    group_nets = tuple(
        (label, sum(nets_by_kind.get(k, 0) for k in kinds))
        for label, kinds in PAIR_GROUPS
        if any(k in nets_by_kind for k in kinds)
    )
    game_nets = tuple(sorted(games.items(), key=lambda kv: (kv[1], kv[0])))
    if house_grant:
        buckets[FAUCET][HOUSE_GRANT_KIND] = [house_grant, 0, 0]
    return FlowSummary(
        faucets=_by_net_desc(buckets[FAUCET]),
        drains=_by_net_desc(buckets[DRAIN]),
        internals=_by_net_desc(buckets[INTERNAL]),
        unclassified=_by_net_desc(buckets["unknown"]),
        group_nets=group_nets,
        game_nets=game_nets,
    )


def start_supply_estimate(supply: MoneySupply, net: int) -> int:
    """期間の初めの M の推定（いまの M − 差し引き）。"""
    return supply.total - net


def growth_rate(start: int, net: int) -> float | None:
    """期間の初めの M に対する増加率。初めが 0 以下なら None。"""
    return net / start if start > 0 else None
