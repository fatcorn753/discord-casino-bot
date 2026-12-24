"""黒札（`/カジノ 黒札`）の純粋なルール・状態機械。Discord と DB に依存しない。

全10種・18枚（1〜8 各2枚、9・10 各1枚）による 2〜4 人 序列心理カードゲーム。
開始時に各プレイヤーへ1枚配り、裏向きに1枚を「再起札」として除外し、残りを山札とする。
"""

import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from domain.ports import get_catalogs
from domain.ports.catalog_types.games import KurofudaCardContract

_CFG = get_catalogs().games().kurofuda

RAKE: float = _CFG.rake
MIN_PLAYERS: int = _CFG.min_players
MAX_PLAYERS: int = _CFG.max_players
DEFAULT_PLAYERS: int = _CFG.default_players
PLAYER_CHOICES: tuple[int, ...] = _CFG.player_choices
JOIN_SECONDS: int = _CFG.join_seconds
JOIN_CHOICES: tuple[int, ...] = _CFG.join_choices
TURN_SECONDS: int = _CFG.turn_seconds

CARD_DEFS: dict[int, KurofudaCardContract] = {c.rank: c for c in _CFG.cards}
ALL_RANKS: tuple[int, ...] = tuple(sorted(CARD_DEFS))

RANK_DEBTOR = 1
RANK_BLACKSUIT = 2
RANK_SPY = 3
RANK_BODYGUARD = 4
RANK_COLLECTOR = 5
RANK_FOREMAN = 6
RANK_STRATEGIST = 7
RANK_INFORMANT = 8
RANK_CHAIRMAN = 9
RANK_REBEL = 10

PHASE_TURN = "turn"
PHASE_TARGET_PICK = "target_pick"
PHASE_INTERROGATION = "interrogation"
PHASE_COLLECT_PICK = "collect_pick"
PHASE_PURGE_PICK = "purge_pick"
PHASE_STRATEGIST_PICK = "strategist_pick"
PHASE_DONE = "done"

CAUSE_CHAIRMAN = "chairman"
CAUSE_DEBTOR = "debtor"
CAUSE_COLLECTOR = "collector"
CAUSE_BLACKSUIT = "blacksuit"

END_ELIMINATION = "elimination"
END_SHOWDOWN = "showdown"
END_FOREMAN_TIE = "foreman_tie"
END_TIMEOUT = "timeout"
END_FORFEIT = "forfeit"

PRIVATE_NOTE_LIMIT = 8
PUBLIC_LOG_LIMIT = 14


def card_label(rank: int) -> str:
    """カードの短い表示表記（例: `⛓️ 1:債務者`）。"""
    c = CARD_DEFS[rank]
    return f"{c.emoji} {c.rank}:{c.name}"


def card_short(rank: int) -> str:
    """捨て札履歴向けの短い表記（例: `1債務者`）。"""
    c = CARD_DEFS[rank]
    return f"{c.rank}{c.name}"


def card_effect(rank: int) -> str:
    """カード効果の短い説明。"""
    return CARD_DEFS[rank].short_effect


def build_deck(rng: random.Random) -> list[int]:
    """全18枚のシャッフル済み山札を返す。"""
    deck: list[int] = []
    for rank in ALL_RANKS:
        deck.extend([rank] * CARD_DEFS[rank].count)
    rng.shuffle(deck)
    return deck


def pvp_payout(bet: int) -> int:
    """1on1 勝者の総受取額（総ポット 2 * bet から場代を差し引く）。"""
    return int(bet * 2 * (1.0 - RAKE))


def split_pot(bet: int, player_count: int, winners: Sequence[int]) -> dict[int, int]:
    """総ポットから場代を差し引き、勝者間で均等分配した受取額マップを返す。"""
    if not winners:
        return {}
    pool = int(bet * player_count * (1.0 - RAKE))
    base, rem = divmod(pool, len(winners))
    return {uid: base + (1 if idx < rem else 0) for idx, uid in enumerate(winners)}


@dataclass(frozen=True)
class KurofudaActionResult:
    """1 回の操作結果（UI の応答やログ表示に使う）。"""

    ok: bool
    message: str = ""
    private_message: str = ""
    error: str = ""


class KurofudaGame:
    """黒札（2〜4人）の純粋な状態機械。"""

    def __init__(
        self,
        players: Sequence[int],
        *,
        names: Mapping[int, str] | None = None,
        rng: random.Random | None = None,
        deck: list[int] | None = None,
        first_uid: int | None = None,
    ) -> None:
        unique_players = tuple(dict.fromkeys(players))
        if not (MIN_PLAYERS <= len(unique_players) <= MAX_PLAYERS):
            raise ValueError(f"Kurofuda requires {MIN_PLAYERS}..{MAX_PLAYERS} unique players")
        self._rng = rng or random.Random()
        self.players: tuple[int, ...] = unique_players
        self._names: dict[int, str] = {uid: (names.get(uid) if names else None) or f"P{uid}" for uid in self.players}
        initial_deck = list(deck) if deck is not None else build_deck(self._rng)
        if len(initial_deck) != 18:
            raise ValueError("Kurofuda deck must contain exactly 18 cards")

        self.comeback: int | None = initial_deck.pop()
        self.hands: dict[int, list[int]] = {uid: [initial_deck.pop()] for uid in self.players}
        self.discards: dict[int, list[int]] = {uid: [] for uid in self.players}
        self.alive: dict[int, bool] = dict.fromkeys(self.players, True)
        self.protected: dict[int, bool] = dict.fromkeys(self.players, False)
        self.strategist_pending: dict[int, bool] = dict.fromkeys(self.players, False)
        self.private_notes: dict[int, list[str]] = {uid: [] for uid in self.players}
        self.interrogation_hits: set[int] = set()  # 尋問を当てた人（ミッション用）
        self.deck: list[int] = initial_deck

        self.turn: int = 0
        self.active_uid: int = first_uid if first_uid in self.players else self._rng.choice(list(self.players))
        self.phase: str = PHASE_TURN
        self.pending_rank: int | None = None
        self.target_uid: int | None = None
        self.purge_cause: str = ""
        self.pending_target_cards: list[int] = []
        self.strategist_choices: list[int] = []
        self.logs: list[str] = []

        self.winner_uids: tuple[int, ...] = ()
        self.winner_uid: int | None = None
        self.end_reason: str = ""

        self._begin_turn(self.active_uid)

    def _name(self, uid: int) -> str:
        return self._names.get(uid, f"P{uid}")

    def alive_players(self) -> list[int]:
        return [uid for uid in self.players if self.alive.get(uid, False)]

    def valid_targets_for(self, uid: int) -> list[int]:
        return [u for u in self.players if u != uid and self.alive.get(u, False) and not self.protected.get(u, False)]

    def next_alive_after(self, uid: int) -> int:
        idx = self.players.index(uid)
        n = len(self.players)
        for step in range(1, n + 1):
            cand = self.players[(idx + step) % n]
            if self.alive.get(cand, False):
                return cand
        return uid

    def total_debtor_discards(self) -> int:
        return sum(card == RANK_DEBTOR for ds in self.discards.values() for card in ds)

    def is_finished(self) -> bool:
        return self.phase == PHASE_DONE

    def can_play_index(self, uid: int, idx: int) -> bool:
        if self.phase != PHASE_TURN or uid != self.active_uid or not self.alive.get(uid, False):
            return False
        hand = self.hands.get(uid)
        if hand is None or not (0 <= idx < len(hand)):
            return False
        return hand[idx] != RANK_REBEL

    def _add_log(self, text: str) -> None:
        self.logs.append(f"T{self.turn}: {text}")
        if len(self.logs) > PUBLIC_LOG_LIMIT:
            del self.logs[:-PUBLIC_LOG_LIMIT]

    def _add_private(self, uid: int, text: str) -> None:
        notes = self.private_notes[uid]
        notes.append(f"T{self.turn}: {text}")
        if len(notes) > PRIVATE_NOTE_LIMIT:
            del notes[:-PRIVATE_NOTE_LIMIT]

    def _clear_pending(self) -> None:
        self.pending_rank = None
        self.target_uid = None
        self.purge_cause = ""
        self.pending_target_cards = []
        self.strategist_choices = []

    def _finish(self, winners: Sequence[int], reason: str, text: str) -> None:
        self._clear_pending()
        self.phase = PHASE_DONE
        # 全員同時脱落／全員同数引き分けは全額返金扱い
        if not winners or len(winners) == len(self.players):
            self.winner_uids = ()
            self.winner_uid = None
        else:
            self.winner_uids = tuple(winners)
            self.winner_uid = self.winner_uids[0] if len(self.winner_uids) == 1 else None
        self.end_reason = reason
        self._add_log(text)

    def _eliminate(self, target_uid: int) -> list[int]:
        self.alive[target_uid] = False
        self.protected[target_uid] = False
        self.strategist_pending[target_uid] = False
        hand = self.hands[target_uid]
        dropped: list[int] = []
        while hand:
            card = hand.pop()
            self.discards[target_uid].append(card)
            dropped.append(card)
        return dropped

    def _check_last_standing(self, reason: str, summary: str) -> bool:
        survivors = self.alive_players()
        if len(survivors) == 1:
            self._finish(survivors, reason, summary)
            return True
        if len(survivors) == 0:
            self._finish((), END_FOREMAN_TIE, summary)
            return True
        return False

    def _finish_showdown(self) -> None:
        survivors = self.alive_players()
        if not survivors:
            self._finish((), END_SHOWDOWN, "山札切れ！生存者なしのため引き分け")
            return
        values = {uid: self.hands[uid][0] if self.hands[uid] else 0 for uid in survivors}
        best = max(values.values())
        winners = [uid for uid in survivors if values[uid] == best]
        if len(winners) == len(self.players):
            self._finish((), END_SHOWDOWN, "山札切れ！全員同数で引き分け！")
            return
        if len(winners) == 1:
            self._finish(winners, END_SHOWDOWN, "山札切れ！手札比べで決着！")
            return
        self._finish(winners, END_SHOWDOWN, "山札切れ！最高数同数で山分け！")

    def _begin_turn(self, uid: int) -> None:
        self.active_uid = uid
        self.turn += 1
        self.protected[uid] = False
        self._clear_pending()
        if not self.deck:
            self._finish_showdown()
            return
        if self.strategist_pending[uid]:
            self.strategist_pending[uid] = False
            draw_count = min(3, len(self.deck))
            drawn = [self.deck.pop() for _ in range(draw_count)]
            if len(drawn) == 1:
                self.hands[uid].append(drawn[0])
                self.phase = PHASE_TURN
                self._add_log("策士の先読み発動（山札残り1枚をそのまま取得）")
                return
            self.strategist_choices = drawn
            self.phase = PHASE_STRATEGIST_PICK
            return
        self.hands[uid].append(self.deck.pop())
        self.phase = PHASE_TURN

    def _advance_after_action(self) -> None:
        if self.phase == PHASE_DONE:
            return
        if self._check_last_standing(END_ELIMINATION, "最後の生存者が決定し決着！"):
            return
        if not self.deck:
            self._finish_showdown()
            return
        self._begin_turn(self.next_alive_after(self.active_uid))

    def _discard_target_card(self, target_uid: int, chosen_rank: int, cause: str, *, actor_uid: int) -> str:
        """相手の効果で手札を1枚捨てさせ、反逆者なら再起・それ以外は脱落判定を行う。"""
        actor = self._name(actor_uid)
        target = self._name(target_uid)
        hand = self.hands[target_uid]
        hand.remove(chosen_rank)
        self.discards[target_uid].append(chosen_rank)
        if chosen_rank != RANK_REBEL:
            return "normal"
        if cause == CAUSE_CHAIRMAN:
            dropped = self._eliminate(target_uid)
            extra = f"（公開破棄: {' / '.join(card_label(c) for c in dropped)}）" if dropped else ""
            msg = f"{actor} → {target}：会長の公開粛清で {card_label(RANK_REBEL)} を破棄！再起不可で即脱落！{extra}"
            if not self._check_last_standing(END_ELIMINATION, msg):
                self._add_log(msg)
            return "eliminated"
        if self.comeback is None:
            dropped = self._eliminate(target_uid)
            extra = f"（公開破棄: {' / '.join(card_label(c) for c in dropped)}）" if dropped else ""
            msg = f"{actor} → {target}：{card_label(RANK_REBEL)} が捨てさせられたが、再起札がなく脱落！{extra}"
            if not self._check_last_standing(END_ELIMINATION, msg):
                self._add_log(msg)
            return "eliminated"
        cause_labels = {
            CAUSE_BLACKSUIT: card_label(RANK_BLACKSUIT),
            CAUSE_COLLECTOR: card_label(RANK_COLLECTOR),
            CAUSE_DEBTOR: "下剋上",
        }
        cause_txt = cause_labels.get(cause, "効果")
        # 反逆者が会長以外に捨てさせられたら、一度脱落扱いとして残り手札を公開破棄し、再起札で復活する
        dropped: list[int] = []
        while hand:
            card = hand.pop()
            self.discards[target_uid].append(card)
            dropped.append(card)
        extra = f"（公開破棄: {' / '.join(card_label(c) for c in dropped)}）" if dropped else ""
        self._add_log(
            f"{actor} → {target}：{cause_txt}で {card_label(RANK_REBEL)} が破棄され一度脱落！{extra} → 再起札で復活！"
        )
        hand.append(self.comeback)
        self.comeback = None
        return "revived"

    def play_card(self, uid: int, hand_index: int) -> KurofudaActionResult:
        """手番プレイヤーが hand_index のカードを1枚場に出す。"""
        if self.phase != PHASE_TURN:
            return KurofudaActionResult(False, error="いまはカードを出すタイミングではありません。")
        if uid != self.active_uid:
            return KurofudaActionResult(False, error="あなたの手番ではありません。")
        if not self.alive.get(uid, False):
            return KurofudaActionResult(False, error="すでに脱落しています。")
        hand = self.hands[uid]
        if not (0 <= hand_index < len(hand)):
            return KurofudaActionResult(False, error="手札の指定が不正です。")
        rank = hand[hand_index]
        if rank == RANK_REBEL:
            return KurofudaActionResult(False, error=f"{card_label(RANK_REBEL)} は自分から場に出せません。")

        hand.pop(hand_index)
        self.discards[uid].append(rank)
        return self._dispatch_card(uid, rank)

    def _dispatch_card(self, uid: int, rank: int) -> KurofudaActionResult:
        actor = self._name(uid)
        if rank == RANK_BODYGUARD:
            self.protected[uid] = True
            msg = f"{actor} が {card_label(RANK_BODYGUARD)} を発動！次の手番まで相手の効果を無効化。"
            self._add_log(msg)
            self._advance_after_action()
            return KurofudaActionResult(True, message=msg)

        if rank == RANK_STRATEGIST:
            self.strategist_pending[uid] = True
            msg = f"{actor} が {card_label(RANK_STRATEGIST)} を発動！次の手番で最大3枚から1枚を選択。"
            self._add_log(msg)
            self._advance_after_action()
            return KurofudaActionResult(True, message=msg)

        if rank == RANK_DEBTOR and self.total_debtor_discards() == 1:
            msg = f"{actor} が {card_label(RANK_DEBTOR)}（1枚目）を場に出した（効果なし）。"
            self._add_log(msg)
            self._advance_after_action()
            return KurofudaActionResult(True, message=msg)

        targets = self.valid_targets_for(uid)
        if not targets:
            label = f"{card_label(RANK_DEBTOR)}（2枚目）" if rank == RANK_DEBTOR else card_label(rank)
            msg = f"{actor} が {label} を出したが、対象全員が 🛡️ 用心棒の鉄壁中のため効果無効！"
            self._add_log(msg)
            self._advance_after_action()
            return KurofudaActionResult(True, message=msg)

        if len(targets) == 1:
            return self._dispatch_target_card(uid, targets[0], rank)

        self.pending_rank = rank
        self.phase = PHASE_TARGET_PICK
        label = f"{card_label(RANK_DEBTOR)}（下剋上・2枚目）" if rank == RANK_DEBTOR else card_label(rank)
        return KurofudaActionResult(True, message=f"{actor} が {label} を発動！対象プレイヤーを選んでください。")

    def pick_target(self, uid: int, target_uid: int) -> KurofudaActionResult:
        """3〜4人戦で、攻撃系カードの対象プレイヤーを選ぶ。"""
        if self.phase != PHASE_TARGET_PICK or uid != self.active_uid:
            return KurofudaActionResult(False, error="いまは対象を選ぶタイミングではありません。")
        if self.pending_rank is None:
            return KurofudaActionResult(False, error="対象選択中のカードがありません。")
        if target_uid not in self.valid_targets_for(uid):
            return KurofudaActionResult(False, error="そのプレイヤーは対象にできません。")
        rank = self.pending_rank
        self.pending_rank = None
        return self._dispatch_target_card(uid, target_uid, rank)

    def _dispatch_target_card(self, uid: int, opp: int, rank: int) -> KurofudaActionResult:
        self.target_uid = opp
        actor = self._name(uid)
        target = self._name(opp)
        if rank == RANK_BLACKSUIT:
            self.phase = PHASE_INTERROGATION
            return KurofudaActionResult(
                True, message=f"{actor} → {target}：{card_label(RANK_BLACKSUIT)} を発動！指名する番号を選んでください。"
            )

        if rank == RANK_SPY:
            opp_card = self.hands[opp][0]
            priv = f"👁️ 覗き見結果：{target} の手札は **{card_label(opp_card)}**"
            msg = f"{actor} が {card_label(RANK_SPY)} で {target} の手札を覗き見た。"
            self._add_private(uid, priv)
            self._add_log(msg)
            self._advance_after_action()
            return KurofudaActionResult(True, message=msg, private_message=priv)

        if rank == RANK_FOREMAN:
            return self._resolve_foreman(uid, opp)

        if rank == RANK_INFORMANT:
            return self._resolve_informant(uid, opp)

        if rank == RANK_COLLECTOR:
            return self._start_collector(uid, opp)

        # rank == RANK_CHAIRMAN or second RANK_DEBTOR
        cause = CAUSE_CHAIRMAN if rank == RANK_CHAIRMAN else CAUSE_DEBTOR
        return self._start_purge(uid, opp, cause)

    def _resolve_foreman(self, uid: int, opp: int) -> KurofudaActionResult:
        actor = self._name(uid)
        target = self._name(opp)
        my_card = self.hands[uid][0]
        opp_card = self.hands[opp][0]
        self._add_private(uid, f"🎲 サシ勝負：自分 {card_label(my_card)} vs {target} {card_label(opp_card)}")
        self._add_private(opp, f"🎲 サシ勝負：自分 {card_label(opp_card)} vs {actor} {card_label(my_card)}")
        priv = f"🎲 サシ勝負結果：あなた **{card_label(my_card)}** vs {target} **{card_label(opp_card)}**"
        if my_card > opp_card:
            dropped = self._eliminate(opp)
            shown = " / ".join(card_label(c) for c in dropped)
            msg = f"{actor} → {target}：{card_label(RANK_FOREMAN)} のサシ勝負で {target} 脱落（公開: {shown}）！"
            if not self._check_last_standing(END_ELIMINATION, msg):
                self._add_log(msg)
                self._advance_after_action()
            return KurofudaActionResult(True, message=msg, private_message=priv)
        if opp_card > my_card:
            dropped = self._eliminate(uid)
            shown = " / ".join(card_label(c) for c in dropped)
            msg = f"{actor} → {target}：{card_label(RANK_FOREMAN)} のサシ勝負で {actor} 脱落（公開: {shown}）！"
            if not self._check_last_standing(END_ELIMINATION, msg):
                self._add_log(msg)
                self._advance_after_action()
            return KurofudaActionResult(True, message=msg, private_message=priv)
        dropped_a = self._eliminate(uid)
        dropped_b = self._eliminate(opp)
        shown = " / ".join(card_label(c) for c in [*dropped_a, *dropped_b])
        msg = f"{actor} → {target}：{card_label(RANK_FOREMAN)} のサシ勝負が同数！両者脱落（公開: {shown}）！"
        if not self._check_last_standing(END_FOREMAN_TIE, msg):
            self._add_log(msg)
            self._advance_after_action()
        return KurofudaActionResult(True, message=msg, private_message=priv)

    def _resolve_informant(self, uid: int, opp: int) -> KurofudaActionResult:
        actor = self._name(uid)
        target = self._name(opp)
        my_old = self.hands[uid][0]
        opp_old = self.hands[opp][0]
        self.hands[uid], self.hands[opp] = self.hands[opp], self.hands[uid]
        priv = f"💴 寝返り完了：{target} へ渡した **{card_label(my_old)}** ↔ 受け取った **{card_label(opp_old)}**"
        self._add_private(uid, priv)
        self._add_private(
            opp, f"💴 寝返り発生：{actor} へ渡した **{card_label(opp_old)}** ↔ 受け取った **{card_label(my_old)}**"
        )
        msg = f"{actor} が {card_label(RANK_INFORMANT)} で {target} と手札を入れ替えた！"
        self._add_log(msg)
        self._advance_after_action()
        return KurofudaActionResult(True, message=msg, private_message=priv)

    def _start_collector(self, uid: int, opp: int) -> KurofudaActionResult:
        actor = self._name(uid)
        target = self._name(opp)
        if not self.deck:
            msg = f"{actor} → {target}：{card_label(RANK_COLLECTOR)} を出したが山札がないため不発！"
            self._add_log(msg)
            self._advance_after_action()
            return KurofudaActionResult(True, message=msg)
        self.hands[opp].append(self.deck.pop())
        shuffled = list(self.hands[opp])
        self._rng.shuffle(shuffled)
        self.target_uid = opp
        self.pending_target_cards = shuffled
        self.phase = PHASE_COLLECT_PICK
        return KurofudaActionResult(
            True,
            message=f"{actor} → {target}：{card_label(RANK_COLLECTOR)} を発動！{target} が1枚引きました（非公開で1枚選択中）。",
        )

    def _start_purge(self, uid: int, opp: int, cause: str) -> KurofudaActionResult:
        actor = self._name(uid)
        target = self._name(opp)
        label = card_label(RANK_CHAIRMAN) if cause == CAUSE_CHAIRMAN else f"{card_label(RANK_DEBTOR)}（下剋上・2枚目）"
        if not self.deck:
            msg = f"{actor} → {target}：{label} を出したが山札がないため不発！"
            self._add_log(msg)
            self._advance_after_action()
            return KurofudaActionResult(True, message=msg)
        self.hands[opp].append(self.deck.pop())
        self.target_uid = opp
        self.purge_cause = cause
        self.pending_target_cards = list(self.hands[opp])
        self.phase = PHASE_PURGE_PICK
        shown = " / ".join(card_label(c) for c in self.pending_target_cards)
        msg = f"{actor} → {target}：{label} で公開粛清！手札公開: {shown}"
        self._add_log(msg)
        return KurofudaActionResult(True, message=msg)

    def guess_blacksuit(self, uid: int, guessed_rank: int) -> KurofudaActionResult:
        """黒服の尋問対象ランク（1〜10）を指名する。"""
        if self.phase != PHASE_INTERROGATION or uid != self.active_uid or self.target_uid is None:
            return KurofudaActionResult(False, error="いまは黒服の尋問はできません。")
        if guessed_rank not in CARD_DEFS:
            return KurofudaActionResult(False, error="1〜10 の番号を指定してください。")
        opp = self.target_uid
        actor = self._name(uid)
        target = self._name(opp)
        opp_card = self.hands[opp][0]
        if opp_card != guessed_rank:
            msg = f"{actor} → {target}：{card_label(RANK_BLACKSUIT)} の尋問「{card_label(guessed_rank)}」はハズレ！"
            self._add_log(msg)
            self._advance_after_action()
            return KurofudaActionResult(True, message=msg)
        self.interrogation_hits.add(uid)
        if guessed_rank == RANK_REBEL:
            self._discard_target_card(opp, opp_card, CAUSE_BLACKSUIT, actor_uid=uid)
            if self.phase != PHASE_DONE:
                self._advance_after_action()
            return KurofudaActionResult(True, message=self.logs[-1])
        self._eliminate(opp)
        msg = f"{actor} → {target}：{card_label(RANK_BLACKSUIT)} の尋問「{card_label(guessed_rank)}」が的中！{target} が脱落！"
        if not self._check_last_standing(END_ELIMINATION, msg):
            self._add_log(msg)
            self._advance_after_action()
        return KurofudaActionResult(True, message=msg)

    def pick_collector_target(self, uid: int, choice_index: int) -> KurofudaActionResult:
        """取り立て屋（強制徴収）で、非公開の対象手札2枚のうち捨てる1枚（0 or 1）を選ぶ。"""
        if self.phase != PHASE_COLLECT_PICK or uid != self.active_uid or self.target_uid is None:
            return KurofudaActionResult(False, error="いまは取り立て屋の選択はできません。")
        if choice_index not in (0, 1) or len(self.pending_target_cards) != 2:
            return KurofudaActionResult(False, error="選択が不正です。")
        opp = self.target_uid
        actor = self._name(uid)
        target = self._name(opp)
        chosen = self.pending_target_cards[choice_index]
        self._clear_pending()
        outcome = self._discard_target_card(opp, chosen, CAUSE_COLLECTOR, actor_uid=uid)
        if outcome in ("eliminated", "revived"):
            if self.phase != PHASE_DONE:
                self._advance_after_action()
            return KurofudaActionResult(True, message=self.logs[-1])
        msg = f"{actor} → {target}：{card_label(RANK_COLLECTOR)} で {card_label(chosen)} を捨てさせた！"
        self._add_log(msg)
        self._advance_after_action()
        return KurofudaActionResult(True, message=msg)

    def pick_purge_target(self, uid: int, choice_index: int) -> KurofudaActionResult:
        """会長／債務者（2枚目）の公開粛清で、破棄する1枚（0 or 1）を選ぶ。"""
        if self.phase != PHASE_PURGE_PICK or uid != self.active_uid or self.target_uid is None:
            return KurofudaActionResult(False, error="いまは公開粛清の選択はできません。")
        if choice_index not in (0, 1) or len(self.pending_target_cards) != 2:
            return KurofudaActionResult(False, error="選択が不正です。")
        opp = self.target_uid
        actor = self._name(uid)
        target = self._name(opp)
        chosen = self.pending_target_cards[choice_index]
        cause = self.purge_cause
        self._clear_pending()
        outcome = self._discard_target_card(opp, chosen, cause, actor_uid=uid)
        if outcome in ("eliminated", "revived"):
            if self.phase != PHASE_DONE:
                self._advance_after_action()
            return KurofudaActionResult(True, message=self.logs[-1])
        label = "会長" if cause == CAUSE_CHAIRMAN else "下剋上"
        msg = f"{actor} → {target}：{label}の公開粛清で {card_label(chosen)} を破棄させた！"
        self._add_log(msg)
        self._advance_after_action()
        return KurofudaActionResult(True, message=msg)

    def pick_strategist_card(self, uid: int, choice_index: int) -> KurofudaActionResult:
        """策士（先読み）で引いた最大3枚から手札に加える1枚を選ぶ。残りは山札に戻してシャッフル。"""
        if self.phase != PHASE_STRATEGIST_PICK or uid != self.active_uid:
            return KurofudaActionResult(False, error="いまは策士の選択はできません。")
        if not (0 <= choice_index < len(self.strategist_choices)):
            return KurofudaActionResult(False, error="選択が不正です。")
        chosen = self.strategist_choices.pop(choice_index)
        rest = self.strategist_choices
        self.strategist_choices = []
        self.hands[uid].append(chosen)
        self.deck.extend(rest)
        self._rng.shuffle(self.deck)
        self.phase = PHASE_TURN
        msg = f"🦉 策士の先読みで1枚を手札に加え、残り{len(rest)}枚を山札へ戻した。"
        self._add_log(msg)
        return KurofudaActionResult(
            True,
            message=msg,
            private_message=f"🦉 **{card_label(chosen)}** を手札に加えました。続けて1枚場に出してください。",
        )

    def forfeit(self, loser_uid: int, *, reason: str = END_FORFEIT, label: str = "降参") -> None:
        """降参・時間切れによる脱落処理（手札は公開破棄し、2人残っていればそのまま続行）。"""
        if self.phase == PHASE_DONE or not self.alive.get(loser_uid, False):
            return
        dropped = self._eliminate(loser_uid)
        shown = " / ".join(card_label(c) for c in dropped)
        suffix = f"（公開: {shown}）" if shown else ""
        msg = f"{label}により脱落！{suffix}"
        if self._check_last_standing(reason, f"{label}により決着！{suffix}"):
            return
        self._add_log(msg)
        # 手番の本人が抜けた場合に加え、狙っている相手が抜けた・狙える相手がいなくなった場合も効果を取り消して次の手番へ
        target_lost = self.phase != PHASE_TURN and self.target_uid == loser_uid
        no_target = self.phase == PHASE_TARGET_PICK and not self.valid_targets_for(self.active_uid)
        if loser_uid == self.active_uid or target_lost or no_target:
            self._clear_pending()
            self.phase = PHASE_TURN
            self._advance_after_action()
