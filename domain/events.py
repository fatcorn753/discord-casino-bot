"""突発イベント。1日に1回、1つのゲームで30分だけ、勝ち分増幅と負け分軽減がかかる（#337）。

いつ・どのゲームかは、日付とサーバーIDから決める（保存しなくても、再起動後に同じ結果になる）。
開始は日本時間の12時〜23:30の間で、5分刻み。イベント中の合計上限（user_cap）は設けず、
各ゲーム・賭け種別の収益確率分布 P(R) から導いた 1 回絶対上限 (C_+, C_-) で時間単価を制御する。
"""

import datetime
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from domain.games import pachinko, roulette, rtplevel, slot
from domain.ports import get_catalogs

_CFG = get_catalogs().events()
DURATION_MIN = _CFG.duration_min
EARLIEST_MIN = _CFG.earliest_hour * 60  # 開始の最も早い時刻（12:00）
LATEST_MIN = 24 * 60 - DURATION_MIN  # 開始の最も遅い時刻（23:30。0時をまたがない）
BOOST = _CFG.boost  # 勝ち分増幅率 α（純利益に上乗せする割合）
LOSS_CUT = _CFG.loss_cut  # 負け分圧縮率 β（損失を軽減返還する割合）
EV_CAP_POS = _CFG.ev_cap_pos  # 1回あたりの勝ち側期待上乗せ上限 E_+
EV_CAP_NEG = _CFG.ev_cap_neg  # 1回あたりの負け側期待軽減上限 E_-
KEEP_DAYS = 7

GAMES = tuple(_CFG.games)

# チンチロ・ブラックジャックの代表勝率・引き分け率（RTP レベル Lv1〜6 で勝敗区分は不変）
_CHINCHIRO_P_WIN = 0.456
_CHINCHIRO_P_PUSH = 0.088
_BLACKJACK_P_WIN = 0.4222
_BLACKJACK_P_PUSH = 0.0848


@dataclass(frozen=True)
class Event:
    game: str
    start_min: int  # その日の0時からの分
    day: datetime.date

    @property
    def end_min(self) -> int:
        return self.start_min + DURATION_MIN

    def clock(self, minutes: int) -> str:
        return f"{minutes // 60}:{minutes % 60:02d}"


def schedule(guild_id: int, day: datetime.date) -> Event:
    """そのサーバーの、その日の突発イベント。"""
    rng = random.Random(f"event:{guild_id}:{day.isoformat()}")
    game = rng.choice(sorted(GAMES))
    start = rng.randrange(EARLIEST_MIN, LATEST_MIN + 1, 5)
    return Event(game, start, day)


def active(guild_id: int, now: datetime.datetime) -> Event | None:
    """いま開催中のイベント（なければ None）。now は日本時間などの現地時刻。"""
    ev = schedule(guild_id, now.date())
    minutes = now.hour * 60 + now.minute
    return ev if ev.start_min <= minutes < ev.end_min else None


def outcome_dist(game: str, rtp_kind: str | None = None) -> tuple[tuple[float, float], ...]:
    """ゲーム・賭け種別の離散収益分布 ((確率, 単位賭け金あたり純損益 R), ...) を返す。"""
    if game == "ルーレット":
        kind = rtp_kind if rtp_kind in roulette.BETS else rtplevel.ROULETTE_DEFAULT_KIND
        mult = float(roulette.BETS[kind][1])
        p_win = sum(1 for n in range(37) if roulette.wins(kind, n, 17)) / 37.0
        return ((p_win, mult - 1.0), (1.0 - p_win, -1.0))
    if game == "パチンコ":
        p_win = pachinko.hit_rate()
        r_win = (pachinko.rtp() - p_win) / p_win if p_win > 0 else 1.0
        return ((p_win, r_win), (1.0 - p_win, -1.0))
    if game == "スロット":
        p_line = sum(slot.line_probability(s) for s in slot.SYMBOLS if slot.LINE[s] > 1.0)
        p_win = 1.0 - (1.0 - min(1.0, p_line)) ** len(slot.LINES)
        r_win = rtplevel.SLOT_W / p_win if p_win > 0 else 1.0
        return ((p_win, r_win), (1.0 - p_win, -1.0))
    if game == "チンチロ":
        p_loss = max(0.0, 1.0 - _CHINCHIRO_P_WIN - _CHINCHIRO_P_PUSH)
        r_win = rtplevel.CHINCHIRO_W / _CHINCHIRO_P_WIN
        return ((_CHINCHIRO_P_WIN, r_win), (_CHINCHIRO_P_PUSH, 0.0), (p_loss, -1.0))
    if game == "ブラックジャック":
        p_loss = max(0.0, 1.0 - _BLACKJACK_P_WIN - _BLACKJACK_P_PUSH)
        r_win = rtplevel.BLACKJACK_W / _BLACKJACK_P_WIN
        return ((_BLACKJACK_P_WIN, r_win), (_BLACKJACK_P_PUSH, 0.0), (p_loss, -1.0))
    # 未知のゲームは安全側（勝率 50% / 敗率 50%）
    return ((0.5, 1.0), (0.5, -1.0))


def caps_from_dist(
    dist: Sequence[tuple[float, float]],
    ev_cap_pos: float = EV_CAP_POS,
    ev_cap_neg: float = EV_CAP_NEG,
) -> tuple[int, int]:
    """離散収益分布 [(prob, R), ...] から 1 回絶対上限 (C_+, C_-) を導出する（#337）。

    P(R > 0) * C_+ <= ev_cap_pos、P(R < 0) * C_- <= ev_cap_neg を保証する。
    """
    p_pos = sum(p for p, r in dist if p > 0 and r > 0)
    p_neg = sum(p for p, r in dist if p > 0 and r < 0)
    c_pos = int(ev_cap_pos / p_pos) if p_pos > 0 and ev_cap_pos > 0 else 0
    c_neg = int(ev_cap_neg / p_neg) if p_neg > 0 and ev_cap_neg > 0 else 0
    return c_pos, c_neg


def caps_for(
    game: str,
    rtp_kind: str | None = None,
    ev_cap_pos: float = EV_CAP_POS,
    ev_cap_neg: float = EV_CAP_NEG,
) -> tuple[int, int]:
    """対象ゲーム・賭け種別の 1 回絶対上限 (C_+, C_-) を返す。"""
    return caps_from_dist(outcome_dist(game, rtp_kind), ev_cap_pos, ev_cap_neg)


def apply_event_adjustment(
    bet: int,
    payout: int,
    dist: Sequence[tuple[float, float]],
    *,
    boost: float = BOOST,
    loss_cut: float = LOSS_CUT,
    ev_cap_pos: float = EV_CAP_POS,
    ev_cap_neg: float = EV_CAP_NEG,
) -> tuple[int, int, int, int]:
    """分布由来の 1 回絶対上限 (C_+, C_-) でクリップしたイベント補正を返す。

    戻り値: (合計補正額, 勝ち増幅額, 負け軽減額, 適用された 1 回上限)
    """
    c_pos, c_neg = caps_from_dist(dist, ev_cap_pos, ev_cap_neg)
    if payout > bet and boost > 0 and c_pos > 0:
        win_bonus = min(int((payout - bet) * boost), c_pos)
        return win_bonus, win_bonus, 0, c_pos
    if payout < bet and loss_cut > 0 and c_neg > 0:
        loss_refund = min(int((bet - payout) * loss_cut), c_neg)
        return loss_refund, 0, loss_refund, c_neg
    return 0, 0, 0, 0


def event_adjustment(
    game: str,
    bet: int,
    payout: int,
    *,
    boost: float = BOOST,
    loss_cut: float = LOSS_CUT,
    rtp_kind: str | None = None,
    ev_cap_pos: float = EV_CAP_POS,
    ev_cap_neg: float = EV_CAP_NEG,
) -> tuple[int, int, int, int]:
    """ゲーム名と賭け種別から (合計補正額, 勝ち増幅額, 負け軽減額, 適用された 1 回上限) を計算する。"""
    return apply_event_adjustment(
        bet,
        payout,
        outcome_dist(game, rtp_kind),
        boost=boost,
        loss_cut=loss_cut,
        ev_cap_pos=ev_cap_pos,
        ev_cap_neg=ev_cap_neg,
    )


def scheduled_key(ev: Event) -> str:
    """定例の突発イベントを数えるキー（サーバーは表の別の列にあるので、日付だけ）。"""
    return f"d:{ev.day.isoformat()}"


def manual_key(manual: Mapping[str, Any]) -> str:
    """持ち主が開いた特別イベントを数えるキー。開き直すと開始時刻が変わるので、別のイベントになる。"""
    return f"m:{int(manual['starts'])}"


def best_event(game: str, scheduled: Event | None, manual: Mapping[str, Any] | None) -> tuple[float, str]:
    """そのゲームに今かかる (勝ち分増幅率 α, 数えるキー)。かからなければ (0.0, "")。
    定例の突発イベントと、持ち主が開いた特別イベントは重ねず、大きいほうだけ使う（同じなら定例）。"""
    best, key = 0.0, ""
    if scheduled is not None and scheduled.game == game:
        best, key = BOOST, scheduled_key(scheduled)
    if manual is not None and manual["game"] == game and manual["boost"] / 100 > best:
        best, key = manual["boost"] / 100, manual_key(manual)
    return best, key


def best_boost(game: str, scheduled: Event | None, manual: Mapping[str, Any] | None) -> float:
    """そのゲームに今かかる上乗せの割合（best_event の割合だけ）。"""
    return best_event(game, scheduled, manual)[0]
