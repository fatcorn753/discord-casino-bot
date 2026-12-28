"""デイリーミッションと連勝・大勝ちの演出。Discord に依存しない純粋なロジック。

ミッションは毎日、日付から、サーバーの全員に共通の6つが決まる。達成すると自動でペリカがもらえ、全部そろえるとボーナス。
難度ごとに「どのゲームでも進むもの」と「ゲーム指定」を1つずつ出すので、1日の合計は毎日同じになる。
"""

import datetime
import random
from collections.abc import Mapping
from dataclasses import dataclass

from domain.ports import get_catalogs

_CFG = get_catalogs().missions()
GAMES = list(_CFG.games)
HUMAN_ONLY = frozenset(_CFG.human_only)
MIN_BET = _CFG.min_bet  # これ未満の賭けは、ミッションの進み具合に数えない（小さい賭けの量産で報酬を稼がせない）
COMPLETE_BONUS = _CFG.complete_bonus  # 全部達成したときの追加ボーナス
PER_DAY = _CFG.per_day


@dataclass(frozen=True)
class Mission:
    id: str
    name: str
    kind: str  # play / win / wager / streak / big_win / play_game / game_win / tag
    target: int
    reward: int
    game: str | None = None
    tag: str | None = None  # kind が tag のとき、ゲームが付ける印（例: ブラックジャックのダブル勝ち）


TIERS = tuple(
    [Mission(m.id, m.name, m.kind, m.target, m.reward, m.game, m.tag) for m in tier]
    for tier in (_CFG.easy, _CFG.normal, _CFG.hard)
)
BY_ID = {m.id: m for tier in TIERS for m in tier}


def _pick_games(order: list[str], count: int, human_used: int = 0) -> list[str]:
    """並び順の前からゲームを選ぶ。相手が必要なゲームは、合わせて1つまで。"""
    picked: list[str] = []
    for game in order:
        if len(picked) == count:
            break
        if game in HUMAN_ONLY:
            if human_used:
                continue
            human_used += 1
        picked.append(game)
    return picked


def _weighted_order(rng: random.Random, games: list[str], weights: Mapping[str, int]) -> list[str]:
    """重みの大きいゲームほど前に来やすい、並べ替え（重みつきの非復元抽出）。重みの無いゲームは 100。"""
    keys = {g: rng.random() ** (100 / weights.get(g, 100)) for g in games}
    return sorted(games, key=lambda g: -keys[g])


def today_missions(day: datetime.date, weights: Mapping[str, int] | None = None) -> list[Mission]:
    """その日のミッション（全員共通）。引数が同じなら何度呼んでも同じ。難度順に「共通・ゲーム指定」の組で返す。

    weights は、ゲームの出やすさ（100 がふつう。domain/promo.py が週ごとに決める）。
    """
    rng = random.Random(f"mission:{day.isoformat()}")
    order = _weighted_order(rng, GAMES, weights) if weights else rng.sample(GAMES, len(GAMES))
    games = _pick_games(order, len(TIERS))
    out: list[Mission] = []
    for tier, game in zip(TIERS, games, strict=True):
        out.append(rng.choice([m for m in tier if m.game is None]))
        out.append(next(m for m in tier if m.game == game))
    return out


def replace_stopped(base: list[Mission], day: datetime.date, stopped: set[str]) -> list[Mission]:
    """そのサーバーで止まっているゲームのお題を、同じ難度の別のゲームに差し替える。ほかの枠は動かさない。"""
    out = list(base)
    for i, m in enumerate(base):
        if m.game is None or m.game not in stopped:
            continue
        used = {x.game for x in out if x.game}
        human_used = sum(1 for x in out if x.game in HUMAN_ONLY and x is not out[i])
        candidates = [g for g in GAMES if g not in stopped and g not in used]
        rng = random.Random(f"mission:{day.isoformat()}:{m.game}")
        picked = _pick_games(rng.sample(candidates, len(candidates)), 1, human_used)
        if picked:
            tier = next(t for t in TIERS if any(x.id == m.id for x in t))
            out[i] = next(x for x in tier if x.game == picked[0])
    return out


def progress_after(m: Mission, current: int, game: str, bet: int, net: int, streak: int, tags=()) -> int:
    """1回遊んだあとの、そのミッションの進み具合。"""
    match m.kind:
        case "play":
            return current + 1
        case "win":
            return current + (1 if net > 0 else 0)
        case "wager":
            return current + bet
        case "streak":
            return max(current, streak)
        case "big_win":
            return max(current, net // bet if net > 0 and bet > 0 else 0)
        case "play_game":
            return current + (1 if game == m.game else 0)
        case "game_win":
            return current + (1 if game == m.game and net > 0 else 0)
        case "tag":
            return current + (1 if m.tag in tags and m.game in (None, game) else 0)
        case _:
            return current


def is_jackpot(bet: int, net: int) -> bool:
    """賭け金の50倍以上の利益。たまにしか出ないので、特別な演出を付ける。"""
    return bet > 0 and net >= bet * _CFG.jackpot_multiplier
