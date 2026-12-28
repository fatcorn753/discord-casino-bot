"""からくり（自動運営）のはかり・見張り・日誌の計算。Discord と DB に依存しない純粋なロジック。

はかりは、お金の総量 M（`domain/flows.py`）の増え方を 3 つに分ける。

- 地力: 仕組みから決まる増え方。ゲーム以外の営業の入出金の実績 ＋ ゲームの理論値（賭けた額 ×（還元率 − 1））
- 運: ゲームとジャックポットの、実績と理論値の差
- その他: 投資・貸し借り・運営の操作など、後で戻るか 1 度きりのもの

週の賭けは数百回しかなく、勝敗の振れは還元率を 1 段階動かした効き目の数倍ある。
実績をそのまま見て調整すると運に反応するので、判断には地力だけを使う。
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from domain import financials as fin
from domain import flows
from domain.games import jackpot, rtplevel
from domain.ports import get_catalogs

_CFG = get_catalogs().economy().karakuri
FEATURE = "karakuri"  # /運営 機能 で止めるときのキー（domain/features.py）
CHECK_MINUTES = _CFG.check_minutes
TARGET_GROWTH = _CFG.target_growth
TOLERANCE = _CFG.tolerance
PUBLIC_MIN_PLAYS = _CFG.public_min_plays
PLAYED_RTP: Mapping[str, float] = _CFG.played_rtp
SPIKE_WEEKS = _CFG.spike_weeks

JACKPOT_KIND = "jackpot"
BET_KIND = "game_bet"
_BASE_BET_KINDS = frozenset((BET_KIND, "game_refund"))  # ダブルなどの追加の賭けは、理論値の側に含まれる
_ITEM_KINDS = frozenset(("game_insurance",))  # 保険券の払い戻しは、勝敗でなく持ち物の効き目


@dataclass(frozen=True)
class GameLine:
    """1 つのゲームの集計。expected は理論値、actual は実績（どちらもプレイヤーから見た増減）。"""

    game: str
    plays: int
    bets: int
    expected: int
    actual: int


@dataclass(frozen=True)
class Source:
    """ゲーム以外の営業の入出金 1 種類。"""

    kind: str
    net: int


@dataclass(frozen=True)
class Measure:
    """ある期間のはかりの結果。net == structural + luck + other。"""

    net: int
    structural: int
    luck: int
    other: int
    games: tuple[GameLine, ...]
    sources: tuple[Source, ...]
    unclassified: tuple[str, ...]

    @property
    def plays(self) -> int:
        return sum(g.plays for g in self.games)


@dataclass(frozen=True)
class WeekRecord:
    """1 週間分の記録（karakuri_weeks の 1 行）。"""

    week: str
    supply_start: int
    supply_end: int
    net: int
    structural: int
    luck: int
    other: int
    players: int
    plays: int

    @property
    def growth(self) -> float | None:
        """地力で見た 1 週間の増加率。"""
        return flows.growth_rate(self.supply_start, self.structural)


def expected_net(game: str, level: int, bets: int) -> int | None:
    """賭けた額 bets に対する、ジャックポットを除いた理論上の増減。還元率の理論値が無いゲームは None。"""
    if game not in rtplevel.GAMES:
        return None
    base = PLAYED_RTP.get(game)
    shift = (level - rtplevel.DEFAULT_LEVEL) * rtplevel.STEP
    rtp = rtplevel.approx_rtp(game, level) if base is None else base + shift
    return round(bets * (rtp - 1))


def expected_jackpot(game: str, bets: int) -> float:
    """負けた額から積み立てに回る額の理論値。積み立ては全額いつか払い戻すので、長い目ではこの分だけ増える。"""
    if game not in rtplevel.GAMES:
        return 0.0
    rtp, win = rtplevel.base_stats(game)
    return bets * (1 + win - rtp) * jackpot.SHARE


def measure(rows: Iterable[flows.FlowRow], house_grant: int, levels: Mapping[str, int]) -> Measure:
    """台帳の束ねた行から、M の増え方を地力・運・その他に分ける。"""
    plays: dict[str, int] = {}
    bets: dict[str, int] = {}
    actual: dict[str, int] = {}
    sources: dict[str, int] = {}
    unclassified: set[str] = set()
    jackpot_net = other = 0
    for row in rows:
        kind = row.kind or fin.resolve_kind("", row.reason)
        flow, delta = flows.classify(kind), row.pos + row.neg
        if flow is None:
            unclassified.add(kind)
        elif flow == flows.INTERNAL:
            continue
        elif kind == JACKPOT_KIND:
            jackpot_net += delta
        elif kind in flows.GAME_KINDS and kind not in _ITEM_KINDS:
            game = flows.game_name(row.reason)
            actual[game] = actual.get(game, 0) + delta
            if kind in _BASE_BET_KINDS:
                bets[game] = bets.get(game, 0) - delta
            if kind == BET_KIND:
                plays[game] = plays.get(game, 0) + row.count
        elif fin.KIND_SPECS[kind].cf == fin.CF_OPERATING:
            sources[kind] = sources.get(kind, 0) + delta
        else:
            other += delta
    if house_grant:
        sources[flows.HOUSE_GRANT_KIND] = house_grant

    games: list[GameLine] = []
    for game, net in actual.items():
        staked = max(0, bets.get(game, 0))
        theory = expected_net(game, levels.get(game, rtplevel.DEFAULT_LEVEL), staked)
        # 対人戦などは、参加者どうしで動くだけで運の偏りが残らないので、実績をそのまま使う
        games.append(GameLine(game, plays.get(game, 0), staked, net if theory is None else theory, net))
    games.sort(key=lambda g: (-g.plays, g.game))
    expected_pool = round(sum(expected_jackpot(g.game, g.bets) for g in games))
    game_actual = sum(g.actual for g in games)
    game_expected = sum(g.expected for g in games)
    source_net = sum(sources.values())
    return Measure(
        net=source_net + game_actual + jackpot_net + other,
        structural=source_net + game_expected + expected_pool,
        luck=game_actual - game_expected + jackpot_net - expected_pool,
        other=other,
        games=tuple(games),
        sources=tuple(Source(k, v) for k, v in sorted(sources.items(), key=lambda kv: (-abs(kv[1]), kv[0])) if v),
        unclassified=tuple(sorted(unclassified)),
    )


def verdict(growth: float | None) -> str:
    """地力の増加率を目標と比べた一言（持ち主向け）。"""
    if growth is None:
        return "期間の初めのお金の総量が無いので、判断しません。"
    if growth > TARGET_GROWTH + TOLERANCE:
        return "目標より増えすぎています。"
    if growth < TARGET_GROWTH - TOLERANCE:
        return "目標より増え方が足りません。"
    return "目標の範囲です。"


# ------------------------------ 見張り ------------------------------ #
@dataclass(frozen=True)
class DayWatch:
    """見張りが見る材料。gains は直近 1 日に、営業の入出金で各自が増やした額（ゲームの勝ちを含む）。"""

    supply: int
    day_net: int
    holdings: Mapping[int, int]
    gains: Mapping[int, int]
    sources_now: Mapping[str, int]  # 直近 7 日の、ゲーム以外の種類別の増減
    sources_past: Mapping[str, int]  # その前の spike_weeks 週間の合計
    past_weeks: int  # sources_past のうち、台帳に記録がある週の数
    unclassified: tuple[str, ...]


@dataclass(frozen=True)
class Alert:
    """持ち主への知らせ。key は同じ週に 2 度送らないための名前。"""

    key: str
    text: str


def is_income(kind: str) -> bool:
    """個人の稼ぎに数える kind か（投資の売り買い・貸し借り・預け替えは数えない）。"""
    spec = fin.KIND_SPECS.get(kind)
    return spec is not None and spec.cf == fin.CF_OPERATING and spec.flow in (flows.FAUCET, flows.DRAIN)


def source_label(kind: str) -> str:
    return "会社の買取（帝愛が新しく出した分）" if kind == flows.HOUSE_GRANT_KIND else fin.KIND_LABELS.get(kind, kind)


def watch(data: DayWatch) -> list[Alert]:
    """気になる動きを挙げる。お金の総量が小さいサーバーは、割合が意味を持たないので見ない。"""
    alerts = [
        Alert(f"unclassified:{kind}", f"分類表に無い入出金があります: `{kind}`（はかりに入っていません）")
        for kind in data.unclassified
    ]
    if data.supply < _CFG.watch_min_supply:
        return alerts
    if data.day_net > data.supply * _CFG.surge_share:
        alerts.append(
            Alert(
                "surge", f"直近1日でお金の総量が {data.day_net:+,}（今の {data.day_net / data.supply:.0%}）増えました。"
            )
        )
    if data.holdings:
        uid, held = max(data.holdings.items(), key=lambda kv: (kv[1], -kv[0]))
        if held > data.supply * _CFG.holder_share:
            alerts.append(
                Alert(
                    f"holder:{uid}", f"<@{uid}> が、お金の総量の {held / data.supply:.0%}（{held:,}）を持っています。"
                )
            )
    for uid, gain in sorted(data.gains.items()):
        if gain > data.supply * _CFG.gain_share:
            alerts.append(
                Alert(
                    f"gain:{uid}",
                    f"<@{uid}> が直近1日で {gain:+,} 稼ぎました（お金の総量の {gain / data.supply:.0%}）。",
                )
            )
    if data.past_weeks >= _CFG.spike_weeks:
        for kind, net in sorted(data.sources_now.items()):
            usual = max(0.0, data.sources_past.get(kind, 0) / data.past_weeks)
            if net > data.supply * _CFG.spike_min_share and net > usual * _CFG.spike_ratio:
                alerts.append(
                    Alert(
                        f"spike:{kind}",
                        f"「{source_label(kind)}」が直近7日で {net:+,}。いつもの週（{usual:+,.0f}）より大きく増えています。",
                    )
                )
    return alerts
