"""チンチロ（チンチロリン）のルールと勝敗計算。Discord に依存しない純粋なロジック。

サイコロ3個を振り、出目の「役」で勝負する。目が出なければ最大3回まで振り直せる。

役の強さ（強い順）:
  ピンゾロ(1-1-1) > 嵐(2〜6のゾロ目) > シゴロ(4-5-6) > 目(ペア＋1つ。1つの数が目) > 目なし > ヒフミ(1-2-3)
倍率（勝ったときに受け取る倍率。賭け金に対して）:
  ピンゾロ 5倍 / 嵐 3倍 / シゴロ 2倍 / 目 1倍
  ヒフミは負け役で、負けると相手の役の倍率がさらに2倍になる（例: シゴロ対ヒフミは 2×2=4倍）。3回振って目が出なければ「目なし」で最弱（ヒフミよりは強い）
"""

import itertools
import random
from collections import defaultdict
from dataclasses import dataclass
from functools import cache

from domain.ports import get_catalogs

_CFG = get_catalogs().games().chinchiro

PINZORO, ARASHI, SHIGORO, ME, MENASHI, HIFUMI = "pinzoro", "arashi", "shigoro", "me", "menashi", "hifumi"

MAX_ROLLS = _CFG.max_rolls

# 役ごとの表示名と、役の倍率
ROLE_NAME = {k: v.name for k, v in _CFG.roles.items()}
ROLE_MULT = {k: v.mult for k, v in _CFG.roles.items()}
HIFUMI_FACTOR = _CFG.hifumi_factor  # ヒフミが負けたとき、相手の役の倍率にかかる倍率
MAX_MULT = ROLE_MULT[PINZORO] * HIFUMI_FACTOR  # 1回で負ける最大の倍率（ピンゾロ対ヒフミ）


@dataclass(frozen=True)
class Hand:
    kind: str
    value: int = 0  # 目の数（kind が me のとき）／嵐の数字

    @property
    def strength(self) -> int:
        """大きいほど強い。同じ値なら引き分け。"""
        match self.kind:
            case "hifumi":  # HIFUMI
                return 0
            case "menashi":  # MENASHI
                return 1
            case "me":  # ME
                return 10 + self.value
            case "shigoro":  # SHIGORO
                return 30
            case "arashi":  # ARASHI
                return 40 + self.value
            case _:  # PINZORO（デフォルト）
                return 100

    @property
    def name(self) -> str:
        if self.kind == ME:
            return f"{self.value}の目"
        if self.kind == ARASHI:
            return f"嵐（{self.value}のゾロ目）"
        return ROLE_NAME[self.kind]


def classify(dice) -> Hand:
    """3つの出目から役を決める。"""
    a, b, c = sorted(dice)
    if a == b == c:
        return Hand(PINZORO) if a == 1 else Hand(ARASHI, a)
    if (a, b, c) == (4, 5, 6):
        return Hand(SHIGORO)
    if (a, b, c) == (1, 2, 3):
        return Hand(HIFUMI)
    if a == b:
        return Hand(ME, c)
    if b == c:
        return Hand(ME, a)
    return Hand(MENASHI)


def roll_dice(rng: random.Random) -> tuple[int, ...]:
    return tuple(rng.randint(1, 6) for _ in range(3))


def play_hand(rng: random.Random) -> list[tuple[tuple[int, ...], Hand]]:
    """目が出る（またはヒフミ・3回）まで振る。[(出目, 役), ...] を返す。最後の要素が確定した役。"""
    rolls = []
    for _ in range(MAX_ROLLS):
        dice = roll_dice(rng)
        hand = classify(dice)
        rolls.append((dice, hand))
        if hand.kind != MENASHI:
            break
    return rolls


@dataclass(frozen=True)
class Outcome:
    result: str  # "win" / "lose" / "draw"
    multiplier: int  # 賭け金に対する倍率（勝ち・負けの大きさ）。引き分けは 0


def compare(player: Hand, dealer: Hand) -> Outcome:
    """子（プレイヤー）と親（ディーラー）の役を比べる。

    勝った側の役の倍率が適用される。負けた側がヒフミなら、その倍率がさらに2倍になる（シゴロ対ヒフミは4倍）。
    同じ強さは引き分け（返金）。ただし目なし同士は親の勝ち。
    """
    if player.strength == dealer.strength:
        # 目なし同士（どちらも3回振って目が出なかった）の引き分けは親の勝ち。これが胴元の取り分になる
        if player.kind == MENASHI:
            return Outcome("lose", 1)
        return Outcome("draw", 0)
    if player.strength > dealer.strength:
        mult = ROLE_MULT[player.kind] * (HIFUMI_FACTOR if dealer.kind == HIFUMI else 1)
        return Outcome("win", mult)
    mult = ROLE_MULT[dealer.kind] * (HIFUMI_FACTOR if player.kind == HIFUMI else 1)
    return Outcome("lose", mult)


def payout(bet: int, outcome: Outcome) -> tuple[int, int]:
    """(預かり金から払い戻す総額, 預かり金以外から追加で引く額) を返す。

    - 勝ち: 賭け金 + 賭け金×倍率 を受け取る
    - 引き分け: 賭け金を返す
    - 負け: 賭け金は没収。倍率が2以上なら、その分（倍率-1）×賭け金を残高から追加で引く（残高の範囲まで）
    """
    if outcome.result == "win":
        return bet + bet * outcome.multiplier, 0
    if outcome.result == "draw":
        return bet, 0
    return 0, bet * (outcome.multiplier - 1)


def expected_value(trials: int = 200_000, seed: int = 1) -> float:
    """シミュレーションで、1ペリカ賭けたときの損益の平均を求める（親に有利な差がないかの確認用）。"""
    rng = random.Random(seed)
    total = 0.0
    for _ in range(trials):
        player = play_hand(rng)[-1][1]
        dealer = play_hand(rng)[-1][1]
        out = compare(player, dealer)
        total += {"win": out.multiplier, "lose": -out.multiplier, "draw": 0}[out.result]
    return total / trials


@cache
def hand_distribution() -> dict[Hand, float]:
    """1 人分の確定役の厳密確率分布（216 通り × MAX_ROLLS 振り直し）。"""
    single: dict[Hand, float] = defaultdict(float)
    for dice in itertools.product(range(1, 7), repeat=3):
        single[classify(dice)] += 1.0 / 216.0
    p_menashi = single.get(Hand(MENASHI), 0.0)
    retry_factor = sum(p_menashi**k for k in range(MAX_ROLLS))
    return {
        hand: (p_menashi**MAX_ROLLS if hand.kind == MENASHI else prob * retry_factor) for hand, prob in single.items()
    }


@cache
def return_distribution(*, include_penalty: bool = True) -> dict[int, float]:
    """単位賭け金あたり純損益 R の厳密分布 {R: 確率}。

    include_penalty=False の場合は預かり金ベース（bet 超過の倍払いを除き負けは R = -1）を返す。
    """
    hands = hand_distribution()
    dist: dict[int, float] = defaultdict(float)
    for hp, pp in hands.items():
        for hd, pd in hands.items():
            pay, extra = payout(1, compare(hp, hd))
            r = (pay - extra - 1) if include_penalty else (pay - 1)
            dist[r] += pp * pd
    return dict(dist)


# ----------------------------- 卓（総取り） ----------------------------- #
TABLE_RAKE = 0.02  # 卓の場代。総ポット（全員の賭け金合計）のうち、帝愛が取る割合（全員引き分け時は 0）


def pot_payouts(hands: dict[int, Hand], bet: int, rake: float = TABLE_RAKE) -> dict[int, int]:
    """卓の総取り。いちばん強い役の人が、負けた人の賭け金から場代（総ポットの rake）を引いた分を分け合う。

    返すのは、席ごとの「預かり金から払い戻す総額」（自分の賭け金を含む。負けは 0）。
    同じ強さの人が並べば山分け（割り切れない端数は場代に回る）。全員が同じ強さなら、全員に賭け金を返す。
    ヒフミも倍払いはなく、いちばん弱い役として扱う。
    """
    best = max(h.strength for h in hands.values())
    winners = [uid for uid, h in hands.items() if h.strength == best]
    losers = len(hands) - len(winners)
    if losers == 0:
        return dict.fromkeys(hands, bet)
    fee = min(bet * losers, int(bet * len(hands) * rake))
    share = (bet * losers - fee) // len(winners)
    return {uid: (bet + share if uid in winners else 0) for uid in hands}
