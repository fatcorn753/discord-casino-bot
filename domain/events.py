"""突発イベント。1日に1回、1つのゲームで30分だけ、勝ち分増幅と負け分軽減がかかる（#337, #449）。

いつ・どのゲームかは、日付とサーバーIDから決める（保存しなくても、再起動後に同じ結果になる）。
開始は日本時間の12時〜23:30の間で、5分刻み。イベント中の合計上限（user_cap）は設けず、
全ゲーム共通の有効賭け金上限 B_max（bet_cap）と相対テール上限 c_tail（tail_cap_mult * b_eff）のもとで、
各ゲーム・賭け種別の実リターン分布 P(R) から目標 RTP 増分 (ΔRTP_+^*, ΔRTP_-^*) に一致する倍率 (α, β) を逆算する。
"""

import datetime
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from typing import Any

from domain.games import blackjack, chinchiro, pachinko, roulette, rtplevel, slot
from domain.ports import get_catalogs

_CFG = get_catalogs().events()
DURATION_MIN = _CFG.duration_min
EARLIEST_MIN = _CFG.earliest_hour * 60  # 開始の最も早い時刻（12:00）
LATEST_MIN = 24 * 60 - DURATION_MIN  # 開始の最も遅い時刻（23:30。0時をまたがない）
RTP_BOOST_POS = _CFG.rtp_boost_pos  # 目標 勝ち側 RTP 増分 ΔRTP_+^*
RTP_BOOST_NEG = _CFG.rtp_boost_neg  # 目標 負け側 RTP 増分 ΔRTP_-^*
BET_CAP = _CFG.bet_cap  # 有効賭け金上限 B_max（ペリカ）
TAIL_CAP_MULT = _CFG.tail_cap_mult  # 相対テール上限 c_tail（b_eff に対する最大ボーナス倍率）
EV_CAP_POS = RTP_BOOST_POS * BET_CAP  # 1回あたりの勝ち側期待上乗せ上限（ペリカ）
EV_CAP_NEG = RTP_BOOST_NEG * BET_CAP  # 1回あたりの負け側期待軽減上限（ペリカ）
KEEP_DAYS = 7

GAMES = tuple(_CFG.games)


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


@cache
def outcome_dist(game: str, rtp_kind: str | None = None) -> tuple[tuple[float, float], ...]:
    """ゲーム・賭け種別の実リターン分布 ((確率, 単位賭け金あたり純損益 R), ...) を返す。"""
    if game == "ルーレット":
        kind = rtp_kind if rtp_kind in roulette.BETS else rtplevel.ROULETTE_DEFAULT_KIND
        mult = float(roulette.BETS[kind][1])
        p_win = sum(1 for n in range(37) if roulette.wins(kind, n, 17)) / 37.0
        return ((p_win, mult - 1.0), (1.0 - p_win, -1.0))
    if game == "パチンコ":
        return tuple((p, float(m - 1)) for m, p in enumerate(pachinko._set_distribution()) if p > 0)
    if game == "スロット":
        return tuple((p, float(m - 1.0)) for m, p in sorted(slot.distribution().items()) if p > 0)
    if game == "チンチロ":
        return tuple(
            (p, float(r)) for r, p in sorted(chinchiro.return_distribution(include_penalty=True).items()) if p > 0
        )
    if game == "ブラックジャック":
        return tuple((p, float(r)) for r, p in sorted(blackjack.return_distribution().items()) if p > 0)
    # 未知のゲームは安全側（勝率 50% / 敗率 50%）
    return ((0.5, 1.0), (0.5, -1.0))


def rates_from_dist(
    dist: Sequence[tuple[float, float]],
    rtp_boost_pos: float = RTP_BOOST_POS,
    rtp_boost_neg: float = RTP_BOOST_NEG,
    tail_cap_mult: float = TAIL_CAP_MULT,
) -> tuple[float, float]:
    """実リターン分布 [(prob, R), ...] から目標 (ΔRTP_+^*, ΔRTP_-^*) を満たす (勝ち増幅率 α, 負け軽減率 β) を逆算する。

    勝ち側は相対テール上限 tail_cap_mult を織り込んだ E[min(α * R^+, tail_cap_mult)] = rtp_boost_pos を解く。
    """
    pos_terms = [(p, r) for p, r in dist if p > 0 and r > 0]
    p_pos = sum(p for p, _ in pos_terms)
    l_neg = sum(p * (-r) for p, r in dist if p > 0 and r < 0)

    if rtp_boost_pos <= 0 or not pos_terms:
        alpha = 0.0
    else:
        if p_pos * tail_cap_mult <= rtp_boost_pos:
            raise ValueError(
                f"tail_cap_mult={tail_cap_mult} では目標 rtp_boost_pos={rtp_boost_pos} を満たせません (最大 {p_pos * tail_cap_mult:.4f})"
            )
        lo, hi = 0.0, 1.0
        while sum(p * min(hi * r, tail_cap_mult) for p, r in pos_terms) < rtp_boost_pos:
            hi *= 2.0
        for _ in range(60):
            mid = 0.5 * (lo + hi)
            if sum(p * min(mid * r, tail_cap_mult) for p, r in pos_terms) < rtp_boost_pos:
                lo = mid
            else:
                hi = mid
        alpha = 0.5 * (lo + hi)

    beta = rtp_boost_neg / l_neg if l_neg > 0 and rtp_boost_neg > 0 else 0.0
    return alpha, beta


@cache
def _cached_rates(game: str, rtp_kind: str | None) -> tuple[float, float]:
    return rates_from_dist(outcome_dist(game, rtp_kind))


def rates_for(
    game: str,
    rtp_kind: str | None = None,
    rtp_boost_pos: float = RTP_BOOST_POS,
    rtp_boost_neg: float = RTP_BOOST_NEG,
    tail_cap_mult: float = TAIL_CAP_MULT,
) -> tuple[float, float]:
    """対象ゲーム・賭け種別の定例倍率 (α, β) を返す。"""
    if rtp_boost_pos == RTP_BOOST_POS and rtp_boost_neg == RTP_BOOST_NEG and tail_cap_mult == TAIL_CAP_MULT:
        return _cached_rates(game, rtp_kind)
    return rates_from_dist(outcome_dist(game, rtp_kind), rtp_boost_pos, rtp_boost_neg, tail_cap_mult)


def caps_from_dist(
    dist: Sequence[tuple[float, float]],
    *,
    boost: float | None = None,
    loss_cut: float | None = None,
    bet_cap: int = BET_CAP,
    tail_cap_mult: float = TAIL_CAP_MULT,
    rtp_boost_pos: float = RTP_BOOST_POS,
    rtp_boost_neg: float = RTP_BOOST_NEG,
) -> tuple[int, int]:
    """分布と有効賭け金上限 bet_cap から 1 回あたりの最大支給目安 (C_+, C_-) を返す（表示・テスト用）。"""
    alpha_default, beta_default = rates_from_dist(dist, rtp_boost_pos, rtp_boost_neg, tail_cap_mult)
    alpha = alpha_default if boost is None else boost
    beta = beta_default if loss_cut is None else loss_cut
    max_r_pos = max((r for p, r in dist if p > 0 and r > 0), default=0.0)
    max_r_neg = max((-r for p, r in dist if p > 0 and r < 0), default=0.0)
    c_pos = min(int(bet_cap * alpha * max_r_pos), int(bet_cap * tail_cap_mult)) if alpha > 0 and max_r_pos > 0 else 0
    c_neg = int(bet_cap * beta * max_r_neg) if beta > 0 and max_r_neg > 0 else 0
    return c_pos, c_neg


def caps_for(
    game: str,
    rtp_kind: str | None = None,
    *,
    boost: float | None = None,
    loss_cut: float | None = None,
    bet_cap: int = BET_CAP,
    tail_cap_mult: float = TAIL_CAP_MULT,
) -> tuple[int, int]:
    """対象ゲーム・賭け種別の 1 回あたりの最大支給目安 (C_+, C_-) を返す。"""
    return caps_from_dist(
        outcome_dist(game, rtp_kind),
        boost=boost,
        loss_cut=loss_cut,
        bet_cap=bet_cap,
        tail_cap_mult=tail_cap_mult,
    )


def apply_event_adjustment(
    bet: int,
    payout: int,
    dist: Sequence[tuple[float, float]],
    *,
    penalty: int = 0,
    boost: float | None = None,
    loss_cut: float | None = None,
    bet_cap: int = BET_CAP,
    tail_cap_mult: float = TAIL_CAP_MULT,
    rtp_boost_pos: float = RTP_BOOST_POS,
    rtp_boost_neg: float = RTP_BOOST_NEG,
) -> tuple[int, int, int, int]:
    """有効賭け金クリッピング b_eff = min(b, bet_cap) と相対テール上限でイベント補正を計算する。

    戻り値: (合計補正額, 勝ち増幅額, 負け軽減額, 適用された 1 回最大支給目安)
    """
    if bet <= 0:
        return 0, 0, 0, 0
    alpha_default, beta_default = rates_from_dist(dist, rtp_boost_pos, rtp_boost_neg, tail_cap_mult)
    alpha = alpha_default if boost is None else boost
    beta = beta_default if loss_cut is None else loss_cut
    c_pos, c_neg = caps_from_dist(
        dist,
        boost=alpha,
        loss_cut=beta,
        bet_cap=bet_cap,
        tail_cap_mult=tail_cap_mult,
        rtp_boost_pos=rtp_boost_pos,
        rtp_boost_neg=rtp_boost_neg,
    )
    b_eff = min(bet, bet_cap)
    scale = b_eff / bet
    if payout > bet and alpha > 0 and c_pos > 0:
        raw_win = int((payout - bet) * alpha * scale)
        tail_cap = int(b_eff * tail_cap_mult)
        win_bonus = min(raw_win, tail_cap)
        return win_bonus, win_bonus, 0, c_pos
    loss = max(0, bet - payout) + max(0, penalty)
    if loss > 0 and beta > 0 and c_neg > 0:
        loss_refund = min(int(loss * beta * scale), c_neg)
        return loss_refund, 0, loss_refund, c_neg
    return 0, 0, 0, 0


def event_adjustment(
    game: str,
    bet: int,
    payout: int,
    *,
    penalty: int = 0,
    boost: float | None = None,
    loss_cut: float | None = None,
    rtp_kind: str | None = None,
    bet_cap: int = BET_CAP,
    tail_cap_mult: float = TAIL_CAP_MULT,
    rtp_boost_pos: float = RTP_BOOST_POS,
    rtp_boost_neg: float = RTP_BOOST_NEG,
) -> tuple[int, int, int, int]:
    """ゲーム名と賭け種別から (合計補正額, 勝ち増幅額, 負け軽減額, 適用された 1 回最大支給目安) を計算する。"""
    return apply_event_adjustment(
        bet,
        payout,
        outcome_dist(game, rtp_kind),
        penalty=penalty,
        boost=boost,
        loss_cut=loss_cut,
        bet_cap=bet_cap,
        tail_cap_mult=tail_cap_mult,
        rtp_boost_pos=rtp_boost_pos,
        rtp_boost_neg=rtp_boost_neg,
    )


def scheduled_key(ev: Event) -> str:
    """定例の突発イベントを数えるキー（サーバーは表の別の列にあるので、日付だけ）。"""
    return f"d:{ev.day.isoformat()}"


def manual_key(manual: Mapping[str, Any]) -> str:
    """持ち主が開いた特別イベントを数えるキー。開き直すと開始時刻が変わるので、別のイベントになる。"""
    return f"m:{int(manual['starts'])}"


def manual_alpha(game: str, manual: Mapping[str, Any], rtp_kind: str | None = None) -> float:
    """特別イベントの勝ち分増幅率。boost は「定例の何％か」（100 = 定例と同じ、200 = 2 倍）。
    ゲームごとの定例 α に掛けるので、ゲームによる公平さと相対テール上限がそのまま効く（#451）。"""
    return rates_for(game, rtp_kind)[0] * manual["boost"] / 100


def best_event(
    game: str,
    scheduled: Event | None,
    manual: Mapping[str, Any] | None,
    *,
    rtp_kind: str | None = None,
) -> tuple[float, str]:
    """そのゲームに今かかる (勝ち分増幅率 α, 数えるキー)。かからなければ (0.0, "")。
    定例の突発イベントと、持ち主が開いた特別イベントは重ねず、大きいほうだけ使う（同じなら定例）。"""
    best, key = 0.0, ""
    if scheduled is not None and scheduled.game == game:
        best, key = rates_for(game, rtp_kind)[0], scheduled_key(scheduled)
    if manual is not None and manual["game"] == game and manual_alpha(game, manual, rtp_kind) > best:
        best, key = manual_alpha(game, manual, rtp_kind), manual_key(manual)
    return best, key


def best_boost(
    game: str,
    scheduled: Event | None,
    manual: Mapping[str, Any] | None,
    *,
    rtp_kind: str | None = None,
) -> float:
    """そのゲームに今かかる上乗せの割合（best_event の割合だけ）。"""
    return best_event(game, scheduled, manual, rtp_kind=rtp_kind)[0]
