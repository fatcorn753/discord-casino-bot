"""Eカード（`/カジノ Eカード`）の純粋なルール・ナッシュ均衡 利根川AI・状態機械。Discord と DB に依存しない。

ルール（カイジ原作準拠）:
- 皇帝側: 👑 皇帝 ×1、👤 市民 ×4（計5枚）
- 奴隷側: ⛓️ 奴隷 ×1、👤 市民 ×4（計5枚）
- 三すくみ: 皇帝 ＞ 市民 ＞ 奴隷 ＞ 皇帝（市民 vs 市民 は引き分けで次ターンへ）
- 理論勝率: 皇帝側 80%（4/5） / 奴隷側 20%（1/5）
- 利根川AI戦（1戦勝負・期待値 0.96）: 奴隷勝利 ×4.8 / 皇帝勝利 ×1.20
- PvP 対戦（2戦交代マッチ・場代 2%）: 第1戦（A=皇帝/B=奴隷）＋第2戦（A=奴隷/B=皇帝）。2勝0敗で勝利、1勝1敗は引き分け全額返金。
"""

import random
from dataclasses import dataclass, field

EMPEROR = "emperor"
CITIZEN = "citizen"
SLAVE = "slave"

SIDE_EMPEROR = "emperor"
SIDE_SLAVE = "slave"

TONEGAWA_UID = -2
TONEGAWA_NAME = "🕴️ 利根川（帝愛幹部AI）"

SLAVE_MULT = 4.8  # 奴隷側勝利の倍率（時計未使用: 0.20 × 4.8 = 0.96）
SLAVE_WATCH_MULT = 2.4  # 奴隷側勝利の倍率（利根川の時計使用: 0.40 × 2.4 = 0.96）
EMPEROR_MULT = 1.2  # 皇帝側勝利の倍率（0.80 × 1.2 = 0.96）
AI_MAX_BET = 20_000  # 利根川AI戦の賭け金上限
PVP_RAKE = 0.02  # PvP ポット合計の場代 2%
LOBBY_SECONDS = 45

CARD_LABEL: dict[str, str] = {
    EMPEROR: "👑 皇帝",
    CITIZEN: "👤 市民",
    SLAVE: "⛓️ 奴隷",
}
SIDE_LABEL: dict[str, str] = {
    SIDE_EMPEROR: "👑 皇帝側",
    SIDE_SLAVE: "⛓️ 奴隷側",
}

TONEGAWA_LINES: dict[str, tuple[str, ...]] = {
    "ai_first": (
        "「私は先に置いた。君はそれを知ったうえで迷える。贅沢な身分だ」",
        "「置いたぞ。考える時間はやる。考えれば分かる、とは言わんがね」",
    ),
    "player_first": (
        "「先に置くのは君だ。置いた瞬間から、顔を見させてもらう」",
        "「どうぞ。急かしはしない。時計は、あそこに掛かっている」",
    ),
    "draw": (
        "「市民と市民。何も起きなかった、と思うかね。お互い、1枚減ったのだよ」",
        "「引き分けだ。次は先と後が入れ替わる。残りが減るほど、嘘は高くつく」",
    ),
    "ai_win": (
        "「覚えておくといい。負けの値段は、賭ける前に決まっている」",
        "「運が悪かった、と言って帰る者は多い。そして、また来る。歓迎しよう」",
    ),
    "timeout": ("「返事がない。帝愛では、沈黙は署名と同じに扱う」",),
    "ai_lose": (
        "「…待て。いまの1枚、なぜ選べた。いや、いい。答えなくていい」",
        "「…払え。聞こえなかったのか、払えと言っている。この客に、だ」",
    ),
}


def resolve_cards(emp_card: str, slv_card: str) -> str:
    """(皇帝側のカード, 奴隷側のカード) → 'emperor' | 'slave' | 'draw'。"""
    if emp_card == CITIZEN and slv_card == CITIZEN:
        return "draw"
    if emp_card == EMPEROR and slv_card == SLAVE:
        return SIDE_SLAVE  # 下剋上！
    return SIDE_EMPEROR  # 皇帝 vs 市民、または 市民 vs 奴隷


def tonegawa_pick(side: str, citizens_left: int, has_trump: bool, rng: random.Random) -> str:
    """ナッシュ均衡に基づくフェアな利根川 AI のカード選択（相手の手札は一切見ない）。"""
    trump = EMPEROR if side == SIDE_EMPEROR else SLAVE
    if not has_trump:
        return CITIZEN
    if citizens_left <= 0:
        return trump
    remaining = citizens_left + 1
    return trump if rng.randrange(remaining) == 0 else CITIZEN


def ai_payout(bet: int, player_side: str, won: bool, *, used_watch: bool = False) -> int:
    """利根川 AI 戦の払い戻し額。"""
    if not won:
        return 0
    if player_side == SIDE_SLAVE:
        mult = SLAVE_WATCH_MULT if used_watch else SLAVE_MULT
    else:
        mult = EMPEROR_MULT
    return int(round(bet * mult))


def pvp_payout(bet: int) -> int:
    """PvP 勝者の総受取額（総ポット 2*bet から場代 2% を差し引く）。"""
    return int(bet * 2 * (1.0 - PVP_RAKE))


@dataclass
class ECardRound:
    """Eカード 1戦（最大5ターン）の状態。"""

    emperor_uid: int
    slave_uid: int
    emp_citizens: int = 4
    slv_citizens: int = 4
    emp_has_trump: bool = True
    slv_has_trump: bool = True
    turn: int = 1
    picks: dict[int, str] = field(default_factory=dict)
    history: list[tuple[int, str, str, str]] = field(default_factory=list)  # (turn, emp_card, slv_card, outcome)
    winner_side: str | None = None
    watch_used: bool = False

    def side_of(self, uid: int) -> str | None:
        if uid == self.emperor_uid:
            return SIDE_EMPEROR
        if uid == self.slave_uid:
            return SIDE_SLAVE
        return None

    def trump_of(self, uid: int) -> str:
        return EMPEROR if uid == self.emperor_uid else SLAVE

    def citizens_left(self, uid: int) -> int:
        return self.emp_citizens if uid == self.emperor_uid else self.slv_citizens

    def has_trump(self, uid: int) -> bool:
        return self.emp_has_trump if uid == self.emperor_uid else self.slv_has_trump

    @property
    def first_uid(self) -> int:
        """このターンで先にカードを伏せる先攻プレイヤー（奇数T=皇帝側、偶数T=奴隷側）。"""
        return self.emperor_uid if self.turn % 2 == 1 else self.slave_uid

    @property
    def second_uid(self) -> int:
        """このターンで後にカードを伏せる後攻プレイヤー。"""
        return self.slave_uid if self.turn % 2 == 1 else self.emperor_uid

    @property
    def expected_uid(self) -> int | None:
        """いまカードを伏せる番のプレイヤー（決着済みなら None）。"""
        if self.winner_side is not None:
            return None
        return self.first_uid if self.first_uid not in self.picks else self.second_uid

    def can_use_watch(self, uid: int) -> bool:
        """奴隷側が「利根川の時計」で皇帝側の伏せ札を覗き見できるか（1ラウンド1回・皇帝先攻の奇数T後攻時のみ）。"""
        return (
            self.winner_side is None
            and not self.watch_used
            and uid == self.slave_uid
            and self.expected_uid == self.slave_uid
            and self.emperor_uid in self.picks
            and self.emp_citizens > 0
        )

    def use_watch(self, uid: int) -> str | None:
        """利根川の時計を発動し、皇帝側が今ターンに伏せたカードを返す（使えない場合は None）。"""
        if not self.can_use_watch(uid):
            return None
        self.watch_used = True
        return self.picks[self.emperor_uid]

    def can_play(self, uid: int, card: str) -> bool:
        if self.winner_side is not None or uid != self.expected_uid or uid in self.picks:
            return False
        side = self.side_of(uid)
        if side is None:
            return False
        if card == CITIZEN:
            return self.citizens_left(uid) > 0
        return card == self.trump_of(uid) and self.has_trump(uid)

    def submit(self, uid: int, card: str) -> tuple[bool, tuple[int, str, str, str] | None]:
        """カードを伏せる。(受理されたか, 両者揃って解決したターン結果 or None)。"""
        if not self.can_play(uid, card):
            return False, None
        self.picks[uid] = card
        if self.emperor_uid in self.picks and self.slave_uid in self.picks:
            return True, self._resolve_turn()
        return True, None

    def _resolve_turn(self) -> tuple[int, str, str, str]:
        emp_card = self.picks.pop(self.emperor_uid)
        slv_card = self.picks.pop(self.slave_uid)
        if emp_card == CITIZEN:
            self.emp_citizens -= 1
        else:
            self.emp_has_trump = False
        if slv_card == CITIZEN:
            self.slv_citizens -= 1
        else:
            self.slv_has_trump = False
        outcome = resolve_cards(emp_card, slv_card)
        rec = (self.turn, emp_card, slv_card, outcome)
        self.history.append(rec)
        if outcome in (SIDE_EMPEROR, SIDE_SLAVE):
            self.winner_side = outcome
        else:
            self.turn += 1
        return rec

    @property
    def winner_uid(self) -> int | None:
        if self.winner_side == SIDE_EMPEROR:
            return self.emperor_uid
        if self.winner_side == SIDE_SLAVE:
            return self.slave_uid
        return None


@dataclass
class ECardMatch:
    """Eカードマッチ（AI 1戦勝負 / PvP 2戦交代制）。"""

    host_uid: int
    guest_uid: int
    vs_ai: bool
    host_initial_side: str = SIDE_SLAVE
    round_num: int = 1
    scores: dict[int, int] = field(default_factory=dict)
    round_results: list[str] = field(default_factory=list)
    current: ECardRound = field(init=False)
    finished: bool = False
    winner_uid: int | None = None  # None かつ finished=True なら引き分け

    def __post_init__(self) -> None:
        self.scores = {self.host_uid: 0, self.guest_uid: 0}
        self._start_round()

    @property
    def total_rounds(self) -> int:
        return 1 if self.vs_ai else 2

    def _start_round(self) -> None:
        if self.vs_ai:
            emp = self.host_uid if self.host_initial_side == SIDE_EMPEROR else self.guest_uid
            slv = self.guest_uid if self.host_initial_side == SIDE_EMPEROR else self.host_uid
        elif self.round_num == 1:
            emp, slv = self.host_uid, self.guest_uid
        else:
            emp, slv = self.guest_uid, self.host_uid
        self.current = ECardRound(emperor_uid=emp, slave_uid=slv)

    def advance_after_round(self, summary_line: str) -> None:
        """現在のラウンド決着後にスコアを加算し、次ラウンドへ進むかマッチを終了する。"""
        win_uid = self.current.winner_uid
        if win_uid is not None:
            self.scores[win_uid] = self.scores.get(win_uid, 0) + 1
        self.round_results.append(summary_line)
        if self.round_num < self.total_rounds:
            self.round_num += 1
            self._start_round()
            return
        self.finished = True
        hs, gs = self.scores[self.host_uid], self.scores[self.guest_uid]
        if hs > gs:
            self.winner_uid = self.host_uid
        elif gs > hs:
            self.winner_uid = self.guest_uid
        else:
            self.winner_uid = None
