"""テキサスホールデム（`/カジノ ポーカー`）の純粋なルール・役判定・ポット計算・帝愛ディーラー AI。

Discord にも DB にも触らない。2〜6人の対人戦と、1人時の帝愛ディーラー（DEALER_UID = -1）戦の両方を扱う。
"""

import random
from dataclasses import dataclass, field
from itertools import combinations

from domain.ports import get_catalogs

_CFG = get_catalogs().games().poker

MIN_SEATS = _CFG.min_seats
MAX_SEATS = _CFG.max_seats
DEALER_UID = -1
DEALER_NAME = "🕶️ 帝愛ディーラー"
DEALER_MAX_BUYIN = _CFG.dealer_max_buyin  # 対運営戦のインフレ防止上限
TABLE_RAKE = _CFG.table_rake  # ポット合計の 2%（チンチロ卓・黒服狙撃と揃える）

JOIN_SECONDS = _CFG.join_seconds
JOIN_CHOICES = _CFG.join_choices
HAND_CHOICES = _CFG.hand_choices
DEFAULT_HANDS = _CFG.default_hands
TURN_SECONDS = _CFG.turn_seconds

# カードは (rank: 2..14, suit: 0..3) のタプル
Card = tuple[int, int]

SUITS = ("♠️", "♥️", "♦️", "♣️")
RANK_LABEL = {
    2: "2",
    3: "3",
    4: "4",
    5: "5",
    6: "6",
    7: "7",
    8: "8",
    9: "9",
    10: "10",
    11: "J",
    12: "Q",
    13: "K",
    14: "A",
}

HAND_NAMES = (
    "ハイカード",
    "ワンペア",
    "ツーペア",
    "スリーカード",
    "ストレート",
    "フラッシュ",
    "フルハウス",
    "フォーカード",
    "ストレートフラッシュ",
)

STREETS = ("preflop", "flop", "turn", "river", "showdown")
STREET_LABEL = {
    "preflop": "プリフロップ",
    "flop": "フロップ",
    "turn": "ターン",
    "river": "リバー",
    "showdown": "ショーダウン",
}


def full_deck() -> list[Card]:
    return [(r, s) for s in range(4) for r in range(2, 15)]


def card_text(card: Card) -> str:
    return f"{RANK_LABEL[card[0]]}{SUITS[card[1]]}"


def cards_text(cards: list[Card] | tuple[Card, ...]) -> str:
    return " ".join(f"`{card_text(c)}`" for c in cards)


def _straight_high(ranks_desc: list[int]) -> int | None:
    uniq = sorted(set(ranks_desc), reverse=True)
    if len(uniq) != 5:
        return None
    if uniq[0] - uniq[4] == 4:
        return uniq[0]
    if uniq == [14, 5, 4, 3, 2]:
        return 5  # A-2-3-4-5 ホイールストレート
    return None


def evaluate_5(cards: tuple[Card, ...]) -> tuple[int, tuple[int, ...]]:
    """5枚の役を (カテゴリ 0..8, タイブレークのタプル) で返す。大きいほど強い。"""
    ranks = sorted((c[0] for c in cards), reverse=True)
    is_flush = len({c[1] for c in cards}) == 1
    st_high = _straight_high(ranks)
    if is_flush and st_high is not None:
        return 8, (st_high,)
    counts: dict[int, int] = {}
    for r in ranks:
        counts[r] = counts.get(r, 0) + 1
    groups = sorted(counts.items(), key=lambda kv: (-kv[1], -kv[0]))
    pattern = tuple(c for _, c in groups)
    ordered = tuple(r for r, _ in groups)
    if pattern == (4, 1):
        return 7, ordered
    if pattern == (3, 2):
        return 6, ordered
    if is_flush:
        return 5, tuple(ranks)
    if st_high is not None:
        return 4, (st_high,)
    if pattern == (3, 1, 1):
        return 3, ordered
    if pattern == (2, 2, 1):
        return 2, ordered
    if pattern == (2, 1, 1, 1):
        return 1, ordered
    return 0, tuple(ranks)


def hand_name(rank_key: tuple[int, tuple[int, ...]]) -> str:
    cat, tb = rank_key
    if cat == 8 and tb == (14,):
        return "ロイヤルフラッシュ"
    return HAND_NAMES[cat]


def hand_label(rank_key: tuple[int, tuple[int, ...]]) -> str:
    """結果に出す役名。同じ役どうしの勝負が分かるように、役を作る数字を添える（例: ワンペア・K / ツーペア・K と 3）。"""
    cat, tb = rank_key
    name = hand_name(rank_key)
    if name == "ロイヤルフラッシュ":
        return name
    ranks = tb[:2] if cat in (2, 6) else tb[:1]  # ツーペアとフルハウスは、数字が2つ
    return f"{name}・{' と '.join(RANK_LABEL[r] for r in ranks)}"


HAND_HINTS = (
    "役なし（いちばん大きい数字で勝負）",
    "同じ数字が2枚",
    "同じ数字のペアが2組",
    "同じ数字が3枚",
    "連続した数字が5枚",
    "同じマークが5枚",
    "同じ数字3枚＋2枚",
    "同じ数字が4枚",
    "同じマークで連続した数字が5枚",
)


def hand_hint(rank_key: tuple[int, tuple[int, ...]]) -> str:
    cat, tb = rank_key
    if cat == 8 and tb == (14,):
        return "最強の役！（10〜Aの同じマーク）"
    return HAND_HINTS[cat]


def preflop_hint(hole: tuple[Card, Card]) -> str:
    """場札が出る前の手札2枚に対する初心者向けメモ。"""
    (r1, s1), (r2, s2) = hole
    if r1 == r2:
        return f"**ポケットペア（{RANK_LABEL[r1]}のペア）** — すでにワンペア成立中！"
    suited = s1 == s2
    connected = abs(r1 - r2) == 1 or {r1, r2} == {14, 2}
    if suited and connected:
        return "**スーテッド・コネクター** — フラッシュもストレートも狙いやすい！"
    if suited:
        return "**スーテッド（同じマーク）** — フラッシュを狙いやすい"
    if connected:
        return "**コネクター（連番）** — ストレートを狙いやすい"
    hi = max(r1, r2)
    return f"**{RANK_LABEL[hi]}ハイ** — 場札が開くと役が見えてきます"


def best_hand_with_cards(cards: list[Card] | tuple[Card, ...]) -> tuple[tuple[int, tuple[int, ...]], tuple[Card, ...]]:
    """5〜7枚から最強の5枚役と、その構成カード5枚（見やすい並び）を返す。"""
    best_sc: tuple[int, tuple[int, ...]] = (-1, ())
    best_five: tuple[Card, ...] = ()
    for comb in combinations(cards, 5):
        score = evaluate_5(comb)
        if score > best_sc:
            best_sc = score
            best_five = comb
    # 役の主役（枚数が多い数字→数字が大きい順）に並べて見やすくする
    counts: dict[int, int] = {}
    for r, _ in best_five:
        counts[r] = counts.get(r, 0) + 1
    ordered = tuple(sorted(best_five, key=lambda c: (-counts[c[0]], -c[0], c[1])))
    return best_sc, ordered


def best_hand(cards: list[Card] | tuple[Card, ...]) -> tuple[int, tuple[int, ...]]:
    """5〜7枚から最強の5枚役を返す。"""
    sc, _ = best_hand_with_cards(cards)
    return sc


@dataclass
class PlayerState:
    uid: int
    name: str
    stack: int
    hole: tuple[Card, Card]
    street_bet: int = 0
    total_bet: int = 0
    folded: bool = False
    all_in: bool = False
    acted: bool = False


@dataclass
class HandSummary:
    payouts: dict[int, int]  # uid -> この局終了後のスタック（未使用スタック + 獲得ポット）
    net: dict[int, int]  # uid -> この局の純損益（payout - 開始時スタック）
    winners: list[int]
    hand_labels: dict[int, str]
    rake: int
    showdown: bool


@dataclass
class PokerHand:
    """1ハンド分のテキサスホールデム状態機械。"""

    seats: list[int]
    names: dict[int, str]
    buyin: int
    start_stacks: dict[int, int]
    sb: int
    bb: int
    deck: list[Card]
    board: list[Card] = field(default_factory=list)
    players: dict[int, PlayerState] = field(default_factory=dict)
    street_idx: int = 0  # 0=preflop, 1=flop, 2=turn, 3=river, 4=showdown
    current_bet: int = 0
    min_raise: int = 0
    turn_idx: int | None = None
    logs: list[str] = field(default_factory=list)
    summary: HandSummary | None = None
    runout_from: int | None = (
        None  # オールインで残りの場札を一気に開いたとき、その前に出ていた場札の枚数（1枚ずつ見せるのに使う）
    )

    @property
    def street(self) -> str:
        return STREETS[self.street_idx]

    @property
    def pot(self) -> int:
        return sum(p.total_bet for p in self.players.values())

    @property
    def finished(self) -> bool:
        return self.summary is not None

    @property
    def current_uid(self) -> int | None:
        if self.finished or self.turn_idx is None:
            return None
        return self.seats[self.turn_idx]

    def _put_chips(self, p: PlayerState, amount: int) -> int:
        paid = min(p.stack, max(0, amount))
        p.stack -= paid
        p.street_bet += paid
        p.total_bet += paid
        if p.stack == 0:
            p.all_in = True
        return paid

    def _post_blinds(self) -> None:
        n = len(self.seats)
        # 2人戦: seats[0]=SB/BTN, seats[1]=BB / 3人以上: seats[0]=SB, seats[1]=BB
        sb_idx = 0
        bb_idx = 1 % n
        p_sb = self.players[self.seats[sb_idx]]
        p_bb = self.players[self.seats[bb_idx]]
        paid_sb = self._put_chips(p_sb, self.sb)
        paid_bb = self._put_chips(p_bb, self.bb)
        self.current_bet = max(paid_sb, paid_bb)
        self.min_raise = self.bb
        self.logs.append(f"SB {p_sb.name} ({paid_sb:,}) / BB {p_bb.name} ({paid_bb:,})")
        first_idx = 0 if n == 2 else (2 % n)
        self.turn_idx = self._next_actor_from(first_idx)
        if self.turn_idx is None:
            self._runout_to_showdown()

    def _active_players(self) -> list[PlayerState]:
        return [self.players[u] for u in self.seats if not self.players[u].folded]

    def _can_act(self, p: PlayerState) -> bool:
        return not p.folded and not p.all_in

    def _next_actor_from(self, start_idx: int) -> int | None:
        n = len(self.seats)
        for offset in range(n):
            idx = (start_idx + offset) % n
            p = self.players[self.seats[idx]]
            if self._can_act(p) and (not p.acted or p.street_bet < self.current_bet):
                return idx
        return None

    def to_call(self, uid: int) -> int:
        p = self.players[uid]
        return max(0, self.current_bet - p.street_bet)

    def can_raise(self, uid: int) -> bool:
        p = self.players[uid]
        return self._can_act(p) and p.stack > self.to_call(uid)

    def suggested_raise_to(self, uid: int) -> int:
        """ボタン1発で押しやすいレイズ額（ハーフポット相当、最低でもミニマムレイズ、最大でオールイン）。"""
        p = self.players[uid]
        max_to = p.street_bet + p.stack
        min_to = max(self.current_bet + self.min_raise, self.bb)
        half_pot_to = self.current_bet + max(self.min_raise, self.pot // 2)
        return min(max_to, max(min_to, half_pot_to))

    def _bump_current_bet(self, uid: int, new_bet: int) -> None:
        if new_bet <= self.current_bet:
            return
        self.min_raise = max(self.min_raise, new_bet - self.current_bet)
        self.current_bet = new_bet
        for other in self.players.values():
            if other.uid != uid and self._can_act(other):
                other.acted = False

    def act(self, uid: int, action: str, raise_to: int | None = None) -> str | None:
        """行動を適用する。失敗時は理由文字列、成功時は None を返す。"""
        if self.finished:
            return "すでに決着しています。"
        if self.current_uid != uid:
            return "いまはあなたの番ではありません。"
        p = self.players[uid]
        need = self.to_call(uid)
        match action:
            case "fold":
                p.folded = True
                p.acted = True
                self.logs.append(f"🏳️ {p.name} がフォールド")
            case "check_call":
                paid = self._put_chips(p, need)
                p.acted = True
                if paid == 0:
                    self.logs.append(f"✅ {p.name} がチェック")
                elif p.all_in:
                    self.logs.append(f"💥 {p.name} がコール（オールイン {paid:,}）")
                else:
                    self.logs.append(f"✅ {p.name} がコール（{paid:,}）")
            case "raise":
                target = self.suggested_raise_to(uid) if raise_to is None else raise_to
                max_to = p.street_bet + p.stack
                min_to = min(max_to, max(self.current_bet + self.min_raise, self.bb))
                target = max(min_to, min(max_to, target))
                paid = self._put_chips(p, target - p.street_bet)
                self._bump_current_bet(uid, p.street_bet)
                p.acted = True
                label = (
                    f"💥 {p.name} がオールイン（計 {p.street_bet:,}）"
                    if p.all_in
                    else f"📈 {p.name} が {p.street_bet:,} へレイズ（+{paid:,}）"
                )
                self.logs.append(label)
            case "all_in":
                paid = self._put_chips(p, p.stack)
                self._bump_current_bet(uid, p.street_bet)
                p.acted = True
                self.logs.append(f"💥 {p.name} がオールイン（+{paid:,}）")
            case _:
                return "不明な行動です。"
        self._advance_turn()
        return None

    def _advance_turn(self) -> None:
        active = self._active_players()
        if len(active) == 1:
            self._finish(showdown=False)
            return
        assert self.turn_idx is not None
        nxt = self._next_actor_from((self.turn_idx + 1) % len(self.seats))
        if nxt is not None:
            self.turn_idx = nxt
            return
        self._advance_street()

    def _advance_street(self) -> None:
        if self.street_idx >= 3:
            self._finish(showdown=True)
            return
        before = len(self.board)
        self.street_idx += 1
        deal_count = 3 if self.street_idx == 1 else 1
        for _ in range(deal_count):
            self.board.append(self.deck.pop())
        for p in self.players.values():
            p.street_bet = 0
            p.acted = False
        self.current_bet = 0
        self.min_raise = self.bb
        # 2人以上がまだ行動可能ならベッティング続行、1人以下ならランアウト
        can_act = [p for p in self._active_players() if not p.all_in]
        if len(can_act) <= 1:
            self._runout_to_showdown(before)
            return
        self.turn_idx = self._next_actor_from(0)
        if self.turn_idx is None:
            self._runout_to_showdown(before)

    def _runout_to_showdown(self, before: int = 0) -> None:
        self.runout_from = before
        while len(self.board) < 5:
            self.board.append(self.deck.pop())
        self.street_idx = 4
        self._finish(showdown=True)

    def _finish(self, *, showdown: bool) -> None:
        self.street_idx = 4
        self.turn_idx = None
        payouts = {uid: p.stack for uid, p in self.players.items()}
        active = self._active_players()
        scores: dict[int, tuple[int, tuple[int, ...]]] = {}
        hand_labels: dict[int, str] = {}
        if showdown:
            for p in active:
                sc = best_hand(list(p.hole) + self.board)
                scores[p.uid] = sc
                hand_labels[p.uid] = hand_label(sc)
        pot_won, total_rake, all_winners = _distribute_pots(self.seats, self.players, scores, showdown)
        for uid, won in pot_won.items():
            payouts[uid] += won
        net = {uid: payouts[uid] - self.start_stacks[uid] for uid in self.seats}
        self.summary = HandSummary(
            payouts=payouts,
            net=net,
            winners=all_winners,
            hand_labels=hand_labels,
            rake=total_rake,
            showdown=showdown,
        )


def start_hand(
    seats: list[int],
    names: dict[int, str],
    buyin: int,
    rng: random.Random | None = None,
    *,
    stacks: dict[int, int] | None = None,
) -> PokerHand:
    """新しい1ハンドを開始してブラインドを徴収する。stacks 省略時は全員 buyin で開始。"""
    r = rng or random.Random()
    deck = full_deck()
    r.shuffle(deck)
    sb = max(1, buyin // 20)
    bb = max(2, buyin // 10)
    init_stacks = {uid: (stacks[uid] if stacks is not None else buyin) for uid in seats}
    hand = PokerHand(
        seats=list(seats),
        names=dict(names),
        buyin=buyin,
        start_stacks=init_stacks,
        sb=sb,
        bb=bb,
        deck=deck,
        min_raise=bb,
    )
    for uid in hand.seats:
        c1, c2 = hand.deck.pop(), hand.deck.pop()
        hand.players[uid] = PlayerState(uid=uid, name=hand.names[uid], stack=init_stacks[uid], hole=(c1, c2))
    hand._post_blinds()
    return hand


def _distribute_pots(
    seats: list[int],
    players: dict[int, PlayerState],
    scores: dict[int, tuple[int, tuple[int, ...]]],
    showdown: bool,
) -> tuple[dict[int, int], int, list[int]]:
    """サイドポットを考慮してポットを分配し、(uid->獲得額, 場代合計, 勝者リスト) を返す。"""
    won = dict.fromkeys(seats, 0)
    levels = sorted({p.total_bet for p in players.values() if p.total_bet > 0})
    prev = 0
    total_rake = 0
    winners_seen: list[int] = []
    for lv in levels:
        contributors = [u for u in seats if players[u].total_bet >= lv]
        layer_pot = (lv - prev) * len(contributors)
        prev = lv
        eligible = [u for u in contributors if not players[u].folded]
        if not eligible:
            continue
        if len(contributors) == 1:
            # 誰にもコールされなかった超過ベットは場代なしでそのまま返還
            won[eligible[0]] += layer_pot
            continue
        if not showdown or len(eligible) == 1:
            layer_winners = [eligible[0]]
        else:
            best_sc = max(scores[u] for u in eligible)
            layer_winners = [u for u in eligible if scores[u] == best_sc]
        rake = int(layer_pot * TABLE_RAKE)
        total_rake += rake
        distributable = layer_pot - rake
        share, rem = divmod(distributable, len(layer_winners))
        for i, w in enumerate(layer_winners):
            won[w] += share + (1 if i < rem else 0)
            if w not in winners_seen:
                winners_seen.append(w)
    return won, total_rake, winners_seen


# --------------------------- 帝愛ディーラー AI（完全フェア・相手手札の参照なし） --------------------------- #
def _preflop_strength(hole: tuple[Card, Card]) -> float:
    """ヘッズアップ向けのプリフロップ強度（0.25〜0.88）。相手の手札は一切見ない。"""
    (r1, s1), (r2, s2) = hole
    hi, lo = max(r1, r2), min(r1, r2)
    suited = s1 == s2
    if hi == lo:
        # 22 (~0.50) 〜 AA (~0.86)
        return min(0.86, 0.50 + (hi - 2) * 0.030)
    gap = hi - lo
    # ハイカードの価値（A/K/Q/J を厚めに評価）
    hi_score = (hi - 2) * 0.025 + (0.06 if hi == 14 else (0.03 if hi == 13 else 0.0))
    lo_score = (lo - 2) * 0.013
    base = 0.27 + hi_score + lo_score
    if suited:
        base += 0.045
    if gap == 1:
        base += 0.035
    elif gap == 2:
        base += 0.020
    elif gap >= 5 and lo <= 7:
        base -= 0.035  # 離れたゴミ札（K3o, Q4o 等）を減点
    return max(0.25, min(0.76, base))


def _has_draw(hole: tuple[Card, Card], board: list[Card]) -> bool:
    """自分の2枚＋場札だけでフラッシュドローまたはオープンエンド/ガットショット気味のドローを判定。"""
    if len(board) not in (3, 4):
        return False
    cards = list(hole) + board
    suit_counts: dict[int, int] = {}
    for _, s in cards:
        suit_counts[s] = suit_counts.get(s, 0) + 1
    if max(suit_counts.values()) == 4:
        return True
    ranks = sorted({r for r, _ in cards})
    if 14 in ranks:
        ranks = [1, *ranks]
    for i in range(len(ranks) - 3):
        if ranks[i + 3] - ranks[i] <= 4:
            return True
    return False


def _sample_opp_hand(remaining: list[Card], board: list[Card], tighten: int, rng: random.Random) -> tuple[Card, Card]:
    """相手のベット強度に応じてレンジを絞った仮想相手手札をサンプルする（実際の手札は一切見ない）。"""
    best_pair = tuple(rng.sample(remaining, 2))
    if tighten <= 1:
        return best_pair[0], best_pair[1]
    best_val = _preflop_strength((best_pair[0], best_pair[1]))
    if len(board) >= 3:
        best_val += best_hand([best_pair[0], best_pair[1], *board])[0] * 0.25
    for _ in range(tighten - 1):
        cand = rng.sample(remaining, 2)
        val = _preflop_strength((cand[0], cand[1]))
        if len(board) >= 3:
            val += best_hand([cand[0], cand[1], *board])[0] * 0.25
        if val > best_val:
            best_val = val
            best_pair = (cand[0], cand[1])
    return best_pair[0], best_pair[1]


def _estimate_equity(
    hole: tuple[Card, Card],
    board: list[Card],
    rng: random.Random,
    *,
    tighten: int = 1,
    trials: int = 120,
) -> float:
    """レンジ条件付きモンテカルロ勝率推定（完全フェア：自分の2枚と場札のみ使用）。"""
    if not board:
        raw = _preflop_strength(hole)
        # 相手のプリフロップレイズ/オールイン時は強いレンジ想定で控えめに補正
        return max(0.15, raw - 0.055 * (tighten - 1))
    known = set(hole) | set(board)
    remaining = [c for c in full_deck() if c not in known]
    need_board = 5 - len(board)
    wins = 0.0
    for _ in range(trials):
        # 15% はブラフ（完全ランダムレンジ）、残りはレンジ絞り込み
        use_tight = 1 if rng.random() < 0.15 else tighten
        opp1, opp2 = _sample_opp_hand(remaining, board, use_tight, rng)
        pool = [c for c in remaining if c != opp1 and c != opp2]
        runout = rng.sample(pool, need_board) if need_board > 0 else []
        full_board = board + runout
        my_sc = best_hand([hole[0], hole[1], *full_board])
        opp_sc = best_hand([opp1, opp2, *full_board])
        if my_sc > opp_sc:
            wins += 1.0
        elif my_sc == opp_sc:
            wins += 0.5
    return wins / trials


def _choose_raise_size(hand: PokerHand, uid: int, equity: float, is_bluff: bool) -> tuple[str, int | None]:
    p = hand.players[uid]
    max_to = p.street_bet + p.stack
    # ショートスタック（SPR <= 1.2）で強い手ならオールインでプレッシャーをかける
    if not is_bluff and equity >= 0.72 and p.stack <= int(hand.pot * 1.2):
        return "all_in", None
    mult = 0.75 if (equity >= 0.78 or is_bluff) else 0.50
    target = hand.current_bet + max(hand.min_raise, int(hand.pot * mult))
    if target >= max_to:
        return "all_in", None
    return "raise", target


def dealer_action(hand: PokerHand, rng: random.Random | None = None) -> tuple[str, int | None]:
    """帝愛ディーラーの行動 (action, raise_to) を決める。相手の手札は一切見ない完全フェア設計。"""
    r = rng or random.Random()
    uid = DEALER_UID
    p = hand.players[uid]
    need = hand.to_call(uid)
    pot_ratio = need / max(1, hand.pot)

    # 相手のベットサイズからレンジの硬さを推定（大きいベットほど強いレンジ想定）
    if need == 0:
        tighten = 1
    elif pot_ratio >= 0.75 or need >= p.stack:
        tighten = 3
    elif pot_ratio >= 0.30:
        tighten = 2
    else:
        tighten = 1

    equity = _estimate_equity(p.hole, hand.board, r, tighten=tighten)
    pot_odds = need / (hand.pot + need) if need > 0 else 0.0
    has_draw = _has_draw(p.hole, hand.board)
    is_river = hand.street_idx == 3

    # 1) チェック可能な場面（先手 or リンプチェック）
    if need == 0:
        if not hand.can_raise(uid):
            return "check_call", None
        # バリューベット（強い手は積極的に打つ）
        if equity >= (0.66 if is_river else 0.60):
            return _choose_raise_size(hand, uid, equity, is_bluff=False)
        # セミブラフ（ドローあり）またはリバーのポラライズブラフ
        if has_draw and r.random() < 0.32:
            return _choose_raise_size(hand, uid, equity, is_bluff=True)
        if is_river and equity < 0.32 and r.random() < 0.20:
            return _choose_raise_size(hand, uid, equity, is_bluff=True)
        if not hand.board and equity >= 0.50 and r.random() < 0.65:
            return _choose_raise_size(hand, uid, equity, is_bluff=False)
        return "check_call", None

    # 2) ベット／レイズに直面している場面
    # 非常に強い手はリレイズ／オールインでバリューを取る
    if hand.can_raise(uid) and equity >= max(0.70, pot_odds + 0.22):
        return _choose_raise_size(hand, uid, equity, is_bluff=False)
    # 強いドローへのセミブラフレイズ（フロップ・ターン、かつ大ベット以外）
    if hand.can_raise(uid) and has_draw and pot_ratio < 0.65 and r.random() < 0.18:
        return _choose_raise_size(hand, uid, equity, is_bluff=True)
    # ポットオッズに明確に見合うならコール（リバーは大ベットに甘いコールをしない）
    margin = -0.02 if is_river and pot_ratio >= 0.6 else (0.04 if has_draw else 0.01)
    if equity + margin >= pot_odds:
        return "check_call", None
    # プリフロップの極小ベット（SB→BB 補完など）だけ広めに守る
    if not hand.board and need <= hand.bb and equity >= 0.34:
        return "check_call", None
    return "fold", None
