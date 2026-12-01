"""パチンコの記録。設計した数字と、実際の結果を比べて、数字を調整するため。

- pachinko_spins … 1回転ごと（予告の色・リーチの格・当たったか）
- pachinko_sets  … 1セットごと（賭け金・打った玉・スタート入賞の数・大当たりの数・連チャンの数・払い戻しの倍数）
表の定義は infra/db/schema/tables.py、クエリ定義は infra/db/sql/pachinko.sql にある。
記録は統計のためだけで、ゲームの結果には影響しない。
"""

from domain.games.pachinko import SetResult
from domain.ports.contracts import PachinkoStats
from domain.ports.repos import IPachinkoRepo
from infra.db.base import EcoDb, ScopedRepo
from infra.db.sql_loader import sql


class PachinkoRepo(ScopedRepo, IPachinkoRepo):
    """パチンコの1セットの記録と、集計。"""

    def __init__(self, db: EcoDb, guild_id: int = 0, strict: bool = False) -> None:
        super().__init__(db, guild_id, strict)

    def pachinko_record_set(
        self, user_id: int, bet: int, balls: int, result: SetResult, now: float | None = None
    ) -> None:
        """1セット（SetResult）を記録する。bet はそのセットの賭け金。"""
        ts = now if now is not None else self._now()
        with self._db.tx():
            gid = self._g()
            self._conn.execute(
                sql("pachinko", "insert_set"),
                {
                    "guild_id": gid,
                    "user_id": user_id,
                    "ts": ts,
                    "bet": bet,
                    "balls": balls,
                    "starts": result.starts,
                    "hits": result.hits,
                    "chains": result.chains,
                    "chain_max": result.max_chain,
                    "mult": result.mult,
                },
            )
            self._conn.executemany(
                sql("pachinko", "insert_spin"),
                [
                    {
                        "guild_id": gid,
                        "user_id": user_id,
                        "ts": ts,
                        "omen": s.omen,
                        "tier": s.tier,
                        "hit": int(s.hit),
                    }
                    for s in result.spins
                ],
            )

    def pachinko_stats(self, guild_id: int | None = None, since: float | None = None) -> PachinkoStats:
        """予告の色・リーチの格ごとの（回転数, 当たり数）と、セット全体の集計。"""
        params = {"guild_id": guild_id, "since": since or 0}
        with self._lock:
            omen = {r["k"]: (r["n"], r["h"]) for r in self._all(sql("pachinko", "stats_by_omen"), params)}
            tier = {r["k"]: (r["n"], r["h"]) for r in self._all(sql("pachinko", "stats_by_tier"), params)}
            sets = self._conn.execute(sql("pachinko", "stats_sets"), params).fetchone()
            spins = self._conn.execute(sql("pachinko", "stats_spins"), params).fetchone()
            return {"omen": omen, "tier": tier, "spins": tuple(spins), "sets": tuple(sets)}
