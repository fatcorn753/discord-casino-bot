"""共済の状態の表示用まとめ（kyosai_status）。

クエリ定義は infra/db/sql/kyosai/status.sql にある。
"""

from domain import kyosai
from domain.ports.contracts import KyosaiStatus
from infra.db.sql_loader import sql

from .base import DAY
from .motions import KyosaiRepo as Base


class KyosaiRepo(Base):
    def kyosai_status(self, user_id: int, now: float) -> KyosaiStatus:
        with self._db.tx():
            gid = self._g()
            self.bank_sync(gid, now)
            holdings = self._holdings_for(gid)
            total = sum(u for _, u in holdings)
            row = self._one(sql("kyosai/status", "get_state_summary"), (gid,))
            assert row is not None  # bank_sync で共済状態の行を作っている
            available, core_liabilities, net_worth, unseasoned, core_ratio = self._bank.kyosai_reserve_snapshot_for(
                gid, now
            )
            motions = []
            for m in self._open_motions_for(gid):
                yes, no = self._tally_for(gid, m["id"])
                motions.append({**m, "yes": yes, "no": no})
            auction = self._open_auction_for(gid)
            return {
                "units": self.units_of_for(gid, user_id),
                "total": total,
                "holders": len([1 for uid, _ in holdings if uid != kyosai.HOUSE]),
                "house": self.units_of_for(gid, kyosai.HOUSE),
                "auction": auction,
                "paid": row["paid"],
                "charged": row["charged"],
                "next_dividend": (row["div_ts"] + DAY) if row["div_ts"] else None,
                "pool": kyosai.solvency_dividend_pool(
                    available,
                    core_liabilities,
                    net_worth,
                    unseasoned_deposits=unseasoned,
                ),
                "theta": core_ratio,
                "locked": self._gate_locked_for(gid, now),
                "premium": self._bank.trust_premium_for(gid),
                "circulating": self._circulating_for(gid),
                "motions": motions,
                "balance": self._account.raw_balance(gid, user_id),
                # #239: 譲渡ロック中の口数と譲渡可能口数（ロック中は所有権・配当・投票権は本人のまま）
                "locked_units": self.locked_units_of_for(gid, user_id),
                "transferable": self.transferable_units_of_for(gid, user_id),
            }
