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

FAUCET = fin.FLOW_FAUCET
DRAIN = fin.FLOW_DRAIN
INTERNAL = fin.FLOW_INTERNAL

# マクロフロー区分は domain/financials.py の KIND_SPECS（SSOT）から導出する（#350）
FLOW_CLASS: dict[str, str] = fin.FLOW_CLASS
_FAUCET_KINDS: tuple[str, ...] = tuple(k for k, v in FLOW_CLASS.items() if v == FAUCET)
_DRAIN_KINDS: tuple[str, ...] = tuple(k for k, v in FLOW_CLASS.items() if v == DRAIN)
_INTERNAL_KINDS: tuple[str, ...] = tuple(k for k, v in FLOW_CLASS.items() if v == INTERNAL)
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


def game_name(reason: str) -> str:
    """「ラベル:ゲーム名」の形の reason から、ゲーム名を取る。"""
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
            name = game_name(row.reason)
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
