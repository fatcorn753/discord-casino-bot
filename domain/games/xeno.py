"""XENO（`/カジノ xeno`）の純粋なルール・状態機械。Discord と DB に依存しない。

全10種・18枚（1〜8 各2枚、9・10 各1枚）による 1on1 心理カードゲーム。
開始時に各プレイヤーへ1枚配り、裏向きに1枚を「転生札」として除外し、残り15枚を山札とする。
"""

import random
from dataclasses import dataclass

from domain.ports import get_catalogs
from domain.ports.catalog_types.games import XenoCardContract

_CFG = get_catalogs().games().xeno

RAKE: float = _CFG.rake
JOIN_SECONDS: int = _CFG.join_seconds
JOIN_CHOICES: tuple[int, ...] = _CFG.join_choices
TURN_SECONDS: int = _CFG.turn_seconds

CARD_DEFS: dict[int, XenoCardContract] = {c.rank: c for c in _CFG.cards}
ALL_RANKS: tuple[int, ...] = tuple(sorted(CARD_DEFS))

RANK_BOY = 1
RANK_SOLDIER = 2
RANK_FORTUNE = 3
RANK_MAIDEN = 4
RANK_REAPER = 5
RANK_NOBLE = 6
RANK_SAGE = 7
RANK_SPIRIT = 8
RANK_EMPEROR = 9
RANK_HERO = 10

PHASE_TURN = "turn"
PHASE_SOLDIER_GUESS = "soldier_guess"
PHASE_REAPER_PICK = "reaper_pick"
PHASE_EXECUTION_PICK = "execution_pick"
PHASE_SAGE_PICK = "sage_pick"
PHASE_DONE = "done"

CAUSE_EMPEROR = "emperor"
CAUSE_BOY = "boy"
CAUSE_REAPER = "reaper"
CAUSE_SOLDIER = "soldier"

END_ELIMINATION = "elimination"
END_SHOWDOWN = "showdown"
END_NOBLE_TIE = "noble_tie"
END_TIMEOUT = "timeout"
END_FORFEIT = "forfeit"

PRIVATE_NOTE_LIMIT = 8
PUBLIC_LOG_LIMIT = 14


def card_label(rank: int) -> str:
    """カードの短い表示表記（例: `🧒 1:少年`）。"""
    c = CARD_DEFS[rank]
    return f"{c.emoji} {c.rank}:{c.name}"


def card_short(rank: int) -> str:
    """捨て札履歴向けの短い表記（例: `1少年`）。"""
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


@dataclass(frozen=True)
class XenoActionResult:
    """1 回の操作結果（UI の応答やログ表示に使う）。"""

    ok: bool
    message: str = ""
    private_message: str = ""
    error: str = ""


class XenoGame:
    """XENO 1on1 の純粋な状態機械。"""

    def __init__(
        self,
        player_a: int,
        player_b: int,
        *,
        rng: random.Random | None = None,
        deck: list[int] | None = None,
        first_uid: int | None = None,
    ) -> None:
        self._rng = rng or random.Random()
        self.players: tuple[int, int] = (player_a, player_b)
        initial_deck = list(deck) if deck is not None else build_deck(self._rng)
        if len(initial_deck) != 18:
            raise ValueError("XENO deck must contain exactly 18 cards")

        self.reincarnation: int | None = initial_deck.pop()
        self.hands: dict[int, list[int]] = {
            player_a: [initial_deck.pop()],
            player_b: [initial_deck.pop()],
        }
        self.discards: dict[int, list[int]] = {player_a: [], player_b: []}
        self.protected: dict[int, bool] = {player_a: False, player_b: False}
        self.sage_pending: dict[int, bool] = {player_a: False, player_b: False}
        self.private_notes: dict[int, list[str]] = {player_a: [], player_b: []}
        self.deck: list[int] = initial_deck

        self.turn: int = 0
        self.active_uid: int = first_uid if first_uid in self.players else self._rng.choice(list(self.players))
        self.phase: str = PHASE_TURN
        self.execution_cause: str = ""
        self.pending_target_cards: list[int] = []
        self.sage_choices: list[int] = []
        self.logs: list[str] = []

        self.winner_uid: int | None = None
        self.end_reason: str = ""

        self._begin_turn(self.active_uid)

    def opponent_of(self, uid: int) -> int:
        return self.players[1] if uid == self.players[0] else self.players[0]

    def total_boy_discards(self) -> int:
        return sum(card == RANK_BOY for ds in self.discards.values() for card in ds)

    def is_finished(self) -> bool:
        return self.phase == PHASE_DONE

    def can_play_index(self, uid: int, idx: int) -> bool:
        if self.phase != PHASE_TURN or uid != self.active_uid:
            return False
        hand = self.hands.get(uid)
        if hand is None or not (0 <= idx < len(hand)):
            return False
        return hand[idx] != RANK_HERO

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
        self.execution_cause = ""
        self.pending_target_cards = []
        self.sage_choices = []

    def _finish(self, winner_uid: int | None, reason: str, text: str) -> None:
        self._clear_pending()
        self.phase = PHASE_DONE
        self.winner_uid = winner_uid
        self.end_reason = reason
        self._add_log(text)

    def _finish_showdown(self) -> None:
        p0, p1 = self.players
        c0 = self.hands[p0][0] if self.hands[p0] else 0
        c1 = self.hands[p1][0] if self.hands[p1] else 0
        if c0 > c1:
            self._finish(p0, END_SHOWDOWN, f"山札切れ！手札比べで決着（{card_short(c0)} vs {card_short(c1)}）")
            return
        if c1 > c0:
            self._finish(p1, END_SHOWDOWN, f"山札切れ！手札比べで決着（{card_short(c0)} vs {card_short(c1)}）")
            return
        self._finish(None, END_SHOWDOWN, f"山札切れ！同数（{card_short(c0)} vs {card_short(c1)}）で引き分け")

    def _begin_turn(self, uid: int) -> None:
        self.active_uid = uid
        self.turn += 1
        self.protected[uid] = False
        self._clear_pending()
        if not self.deck:
            self._finish_showdown()
            return
        if self.sage_pending[uid]:
            self.sage_pending[uid] = False
            draw_count = min(3, len(self.deck))
            drawn = [self.deck.pop() for _ in range(draw_count)]
            if len(drawn) == 1:
                self.hands[uid].append(drawn[0])
                self.phase = PHASE_TURN
                self._add_log("賢者の効果発動（山札残り1枚をそのまま取得）")
                return
            self.sage_choices = drawn
            self.phase = PHASE_SAGE_PICK
            return
        self.hands[uid].append(self.deck.pop())
        self.phase = PHASE_TURN

    def _advance_after_action(self) -> None:
        if self.phase == PHASE_DONE:
            return
        if not self.deck:
            self._finish_showdown()
            return
        self._begin_turn(self.opponent_of(self.active_uid))

    def _discard_target_card(self, target_uid: int, chosen_rank: int, cause: str) -> str:
        """相手の効果で手札を1枚捨てさせ、英雄なら転生・それ以外は脱落判定を行う。"""
        hand = self.hands[target_uid]
        hand.remove(chosen_rank)
        self.discards[target_uid].append(chosen_rank)
        if chosen_rank != RANK_HERO:
            return "normal"
        if cause == CAUSE_EMPEROR:
            self._finish(
                self.opponent_of(target_uid),
                END_ELIMINATION,
                f"皇帝の公開処刑で {card_label(RANK_HERO)} を処刑！転生不可で即脱落！",
            )
            return "eliminated"
        if self.reincarnation is None:
            self._finish(
                self.opponent_of(target_uid),
                END_ELIMINATION,
                f"{card_label(RANK_HERO)} が捨てさせられたが、転生札がなく脱落！",
            )
            return "eliminated"
        # 公式ルール: 英雄が皇帝以外に捨てさせられたら、残り手札も捨てて転生札と入れ替える
        while hand:
            self.discards[target_uid].append(hand.pop())
        hand.append(self.reincarnation)
        self.reincarnation = None
        return "reincarnated"

    def play_card(self, uid: int, hand_index: int) -> XenoActionResult:
        """手番プレイヤーが hand_index のカードを1枚場に出す。"""
        if self.phase != PHASE_TURN:
            return XenoActionResult(False, error="いまはカードを出すタイミングではありません。")
        if uid != self.active_uid:
            return XenoActionResult(False, error="あなたの手番ではありません。")
        hand = self.hands[uid]
        if not (0 <= hand_index < len(hand)):
            return XenoActionResult(False, error="手札の指定が不正です。")
        rank = hand[hand_index]
        if rank == RANK_HERO:
            return XenoActionResult(False, error=f"{card_label(RANK_HERO)} は自分から場に出せません。")

        hand.pop(hand_index)
        self.discards[uid].append(rank)
        opp = self.opponent_of(uid)
        return self._dispatch_card(uid, opp, rank)

    def _dispatch_card(self, uid: int, opp: int, rank: int) -> XenoActionResult:
        if rank == RANK_MAIDEN:
            self.protected[uid] = True
            msg = f"{card_label(RANK_MAIDEN)} を発動！次の手番まで相手の効果を無効化。"
            self._add_log(msg)
            self._advance_after_action()
            return XenoActionResult(True, message=msg)

        if rank == RANK_SAGE:
            self.sage_pending[uid] = True
            msg = f"{card_label(RANK_SAGE)} を発動！次の手番で最大3枚から1枚を選択。"
            self._add_log(msg)
            self._advance_after_action()
            return XenoActionResult(True, message=msg)

        if rank == RANK_BOY and self.total_boy_discards() == 1:
            msg = f"{card_label(RANK_BOY)}（1枚目）を場に出した（効果なし）。"
            self._add_log(msg)
            self._advance_after_action()
            return XenoActionResult(True, message=msg)

        if self.protected[opp]:
            label = f"{card_label(RANK_BOY)}（2枚目）" if rank == RANK_BOY else card_label(rank)
            msg = f"{label} を出したが、🛡️ 乙女の守護により効果無効！"
            self._add_log(msg)
            self._advance_after_action()
            return XenoActionResult(True, message=msg)

        return self._dispatch_target_card(uid, opp, rank)

    def _dispatch_target_card(self, uid: int, opp: int, rank: int) -> XenoActionResult:
        if rank == RANK_SOLDIER:
            self.phase = PHASE_SOLDIER_GUESS
            return XenoActionResult(True, message=f"{card_label(RANK_SOLDIER)} を発動！宣言する番号を選んでください。")

        if rank == RANK_FORTUNE:
            opp_card = self.hands[opp][0]
            priv = f"🔮 透視結果：相手の手札は **{card_label(opp_card)}**"
            msg = f"{card_label(RANK_FORTUNE)} で相手の手札を透視した。"
            self._add_private(uid, priv)
            self._add_log(msg)
            self._advance_after_action()
            return XenoActionResult(True, message=msg, private_message=priv)

        if rank == RANK_NOBLE:
            return self._resolve_noble(uid, opp)

        if rank == RANK_SPIRIT:
            return self._resolve_spirit(uid, opp)

        if rank == RANK_REAPER:
            return self._start_reaper(opp)

        # rank == RANK_EMPEROR or second RANK_BOY
        cause = CAUSE_EMPEROR if rank == RANK_EMPEROR else CAUSE_BOY
        return self._start_execution(opp, cause)

    def _resolve_noble(self, uid: int, opp: int) -> XenoActionResult:
        my_card = self.hands[uid][0]
        opp_card = self.hands[opp][0]
        self._add_private(uid, f"👑 対決：自分 {card_label(my_card)} vs 相手 {card_label(opp_card)}")
        self._add_private(opp, f"👑 対決：自分 {card_label(opp_card)} vs 相手 {card_label(my_card)}")
        priv = f"👑 対決結果：あなた **{card_label(my_card)}** vs 相手 **{card_label(opp_card)}**"
        if my_card > opp_card:
            msg = f"{card_label(RANK_NOBLE)} の対決で勝利！相手が脱落！"
            self._finish(uid, END_ELIMINATION, msg)
            return XenoActionResult(True, message=msg, private_message=priv)
        if opp_card > my_card:
            msg = f"{card_label(RANK_NOBLE)} の対決で敗北！自分が脱落！"
            self._finish(opp, END_ELIMINATION, msg)
            return XenoActionResult(True, message=msg, private_message=priv)
        msg = f"{card_label(RANK_NOBLE)} の対決が同数！両者脱落（引き分け）！"
        self._finish(None, END_NOBLE_TIE, msg)
        return XenoActionResult(True, message=msg, private_message=priv)

    def _resolve_spirit(self, uid: int, opp: int) -> XenoActionResult:
        my_old = self.hands[uid][0]
        opp_old = self.hands[opp][0]
        self.hands[uid], self.hands[opp] = self.hands[opp], self.hands[uid]
        priv = f"✨ 交換完了：渡した **{card_label(my_old)}** ↔ 受け取った **{card_label(opp_old)}**"
        self._add_private(uid, priv)
        self._add_private(opp, f"✨ 交換発生：渡した **{card_label(opp_old)}** ↔ 受け取った **{card_label(my_old)}**")
        msg = f"{card_label(RANK_SPIRIT)} でお互いの手札を交換した！"
        self._add_log(msg)
        self._advance_after_action()
        return XenoActionResult(True, message=msg, private_message=priv)

    def _start_reaper(self, opp: int) -> XenoActionResult:
        if not self.deck:
            msg = f"{card_label(RANK_REAPER)} を出したが山札がないため不発！"
            self._add_log(msg)
            self._advance_after_action()
            return XenoActionResult(True, message=msg)
        self.hands[opp].append(self.deck.pop())
        # 元の手札か新しく引いた札かをボタン位置から推測できないよう並べ替える
        shuffled = list(self.hands[opp])
        self._rng.shuffle(shuffled)
        self.pending_target_cards = shuffled
        self.phase = PHASE_REAPER_PICK
        return XenoActionResult(
            True,
            message=f"{card_label(RANK_REAPER)} を発動！相手が1枚引きました（非公開で1枚選択中）。",
        )

    def _start_execution(self, opp: int, cause: str) -> XenoActionResult:
        label = card_label(RANK_EMPEROR) if cause == CAUSE_EMPEROR else f"{card_label(RANK_BOY)}（革命・2枚目）"
        if not self.deck:
            msg = f"{label} を出したが山札がないため不発！"
            self._add_log(msg)
            self._advance_after_action()
            return XenoActionResult(True, message=msg)
        self.hands[opp].append(self.deck.pop())
        self.execution_cause = cause
        self.pending_target_cards = list(self.hands[opp])
        self.phase = PHASE_EXECUTION_PICK
        shown = " / ".join(card_label(c) for c in self.pending_target_cards)
        msg = f"{label} で公開処刑！相手の手札が公開: {shown}"
        self._add_log(msg)
        return XenoActionResult(True, message=msg)

    def guess_soldier(self, uid: int, guessed_rank: int) -> XenoActionResult:
        """兵士の捜査対象ランク（1〜10）を宣言する。"""
        if self.phase != PHASE_SOLDIER_GUESS or uid != self.active_uid:
            return XenoActionResult(False, error="いまは兵士の宣言はできません。")
        if guessed_rank not in CARD_DEFS:
            return XenoActionResult(False, error="1〜10 の番号を指定してください。")
        opp = self.opponent_of(uid)
        opp_card = self.hands[opp][0]
        if opp_card != guessed_rank:
            msg = f"{card_label(RANK_SOLDIER)} の捜査「{card_label(guessed_rank)}」はハズレ！"
            self._add_log(msg)
            self._advance_after_action()
            return XenoActionResult(True, message=msg)
        if guessed_rank == RANK_HERO:
            outcome = self._discard_target_card(opp, opp_card, CAUSE_SOLDIER)
            if outcome == "reincarnated":
                msg = f"{card_label(RANK_SOLDIER)} で {card_label(RANK_HERO)} を的中！しかし転生札で復活！"
                self._add_log(msg)
                self._advance_after_action()
                return XenoActionResult(True, message=msg)
            return XenoActionResult(True, message=self.logs[-1])
        msg = f"{card_label(RANK_SOLDIER)} の捜査「{card_label(guessed_rank)}」が的中！相手が脱落！"
        self._finish(uid, END_ELIMINATION, msg)
        return XenoActionResult(True, message=msg)

    def pick_reaper_target(self, uid: int, choice_index: int) -> XenoActionResult:
        """死神（疫病）で、非公開の相手手札2枚のうち捨てる1枚（0 or 1）を選ぶ。"""
        if self.phase != PHASE_REAPER_PICK or uid != self.active_uid:
            return XenoActionResult(False, error="いまは死神の選択はできません。")
        if choice_index not in (0, 1) or len(self.pending_target_cards) != 2:
            return XenoActionResult(False, error="選択が不正です。")
        opp = self.opponent_of(uid)
        chosen = self.pending_target_cards[choice_index]
        self._clear_pending()
        outcome = self._discard_target_card(opp, chosen, CAUSE_REAPER)
        if outcome == "eliminated":
            return XenoActionResult(True, message=self.logs[-1])
        if outcome == "reincarnated":
            msg = f"{card_label(RANK_REAPER)} で {card_label(RANK_HERO)} を捨てさせたが、転生札で復活！"
            self._add_log(msg)
            self._advance_after_action()
            return XenoActionResult(True, message=msg)
        msg = f"{card_label(RANK_REAPER)} で相手から {card_label(chosen)} を捨てさせた！"
        self._add_log(msg)
        self._advance_after_action()
        return XenoActionResult(True, message=msg)

    def pick_execution_target(self, uid: int, choice_index: int) -> XenoActionResult:
        """皇帝／少年（2枚目）の公開処刑で、捨てる1枚（0 or 1）を選ぶ。"""
        if self.phase != PHASE_EXECUTION_PICK or uid != self.active_uid:
            return XenoActionResult(False, error="いまは公開処刑の選択はできません。")
        if choice_index not in (0, 1) or len(self.pending_target_cards) != 2:
            return XenoActionResult(False, error="選択が不正です。")
        opp = self.opponent_of(uid)
        chosen = self.pending_target_cards[choice_index]
        cause = self.execution_cause
        self._clear_pending()
        outcome = self._discard_target_card(opp, chosen, cause)
        if outcome == "eliminated":
            return XenoActionResult(True, message=self.logs[-1])
        if outcome == "reincarnated":
            msg = f"革命の公開処刑で {card_label(RANK_HERO)} を捨てさせたが、転生札で復活！"
            self._add_log(msg)
            self._advance_after_action()
            return XenoActionResult(True, message=msg)
        label = "皇帝" if cause == CAUSE_EMPEROR else "革命"
        msg = f"{label}の公開処刑で {card_label(chosen)} を捨てさせた！"
        self._add_log(msg)
        self._advance_after_action()
        return XenoActionResult(True, message=msg)

    def pick_sage_card(self, uid: int, choice_index: int) -> XenoActionResult:
        """賢者（選択）で引いた最大3枚から手札に加える1枚を選ぶ。残りは山札に戻してシャッフル。"""
        if self.phase != PHASE_SAGE_PICK or uid != self.active_uid:
            return XenoActionResult(False, error="いまは賢者の選択はできません。")
        if not (0 <= choice_index < len(self.sage_choices)):
            return XenoActionResult(False, error="選択が不正です。")
        chosen = self.sage_choices.pop(choice_index)
        rest = self.sage_choices
        self.sage_choices = []
        self.hands[uid].append(chosen)
        self.deck.extend(rest)
        self._rng.shuffle(self.deck)
        self.phase = PHASE_TURN
        msg = f"🦉 賢者の選択で1枚を手札に加え、残り{len(rest)}枚を山札へ戻した。"
        self._add_log(msg)
        return XenoActionResult(
            True,
            message=msg,
            private_message=f"🦉 **{card_label(chosen)}** を手札に加えました。続けて1枚場に出してください。",
        )

    def forfeit(self, loser_uid: int, *, reason: str = END_FORFEIT, label: str = "降参") -> None:
        """降参・時間切れによる敗北処理。"""
        if self.phase == PHASE_DONE or loser_uid not in self.players:
            return
        winner_uid = self.opponent_of(loser_uid)
        self._finish(winner_uid, reason, f"{label}により決着！")
