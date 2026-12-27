"""共有ジャックポット（サーバーごと）。Discord と DB に依存しない純粋なロジック。

負けた額の一部（SHARE）を積み立て、ゲームを精算するたびに抽選する。当たる確率は賭け金で決まる
指数飽和型 p = MAX_CHANCE * (1 - exp(-bet / SCALE))（C^∞ で角がなく、小さい賭け金ではほぼ線形に
立ち上がり、大きい賭け金では MAX_CHANCE に滑らかに漸近する）。
積み立ては負けて消える分から回すので、新しくペリカは作らない。設定は catalogs/games.yaml の jackpot。
"""

import math
import random

from domain.ports import get_catalogs

_CFG = get_catalogs().games().jackpot
SHARE = _CFG.share
SCALE = _CFG.scale
MAX_CHANCE = _CFG.max_chance
MIN_POOL = _CFG.min_pool
PVP_RETURN = _CFG.pvp_return


def contribution(lost: int) -> int:
    """負けた額 lost から、積み立てに回す額。"""
    return int(max(0, lost) * SHARE)


def chance(bet: int, pool: int, *, pvp: bool = False) -> float:
    """賭け金 bet で、いまの積み立て pool を当てる確率。

    対人戦（pvp）は、参加者が組めば賭け金を失わずに場代だけで何度も抽選できる。
    抽選の期待値（p × pool）を賭け金の PVP_RETURN までに抑え、場代より得にならないようにする。
    """
    if bet <= 0 or pool < MIN_POOL:
        return 0.0
    p = MAX_CHANCE * (1.0 - math.exp(-bet / SCALE))
    return min(p, PVP_RETURN * bet / pool) if pvp else p


def draw(rng: random.Random, bet: int, pool: int, *, pvp: bool = False) -> bool:
    """当たったか。"""
    p = chance(bet, pool, pvp=pvp)
    return p > 0 and rng.random() < p
