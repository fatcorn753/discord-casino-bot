"""毎日の配当と休眠口座の回収。

クエリ定義は infra/db/sql/kyosai/daily.sql にある。
"""

from domain import kyosai
from domain import market as market_mod
from domain.ports.contracts import KyosaiDaily
from infra.db.sql_loader import sql

from .base import DAY
from .excess import KyosaiRepo as Base


class KyosaiRepo(Base):
    def kyosai_daily(self, now: float) -> KyosaiDaily | None:
        """1日に1回: 休眠の人の口を回収し、余剰から配当を配る。配ったときだけ {pool, paid, recovered} を返す。"""
        with self._db.tx():
            gid = self._g()
            self.bank_sync(gid, now)
            last = self._scalar(sql("kyosai/daily", "select_div_ts"), (gid,))
            if not last:
                self._conn.execute(
                    sql("kyosai/daily", "upsert_div_ts"),
                    (gid, now),
                )
                return None
            if now - last < DAY:
                return None
            self._conn.execute(sql("kyosai/daily", "set_div_ts"), (now, gid))
            recovered = self._recover_dormant_for(gid, now)
            available, core_liabilities, net_worth, unseasoned, _ = self._bank.kyosai_reserve_snapshot_for(gid, now)
            holdings = self._holdings_for(gid)
            pool = kyosai.solvency_dividend_pool(
                available,
                core_liabilities,
                net_worth,
                unseasoned_deposits=unseasoned,
            )
            shares = kyosai.split(pool, holdings)
            paid = 0
            to_users = sum(s for uid, s in shares.items() if uid != kyosai.HOUSE)  # 帝愛の持ち口の分は、銀行に残す
            if to_users > 0:
                # 配当は余剰の分配で損失ではないため、サーモスタットに通さない（L < 0 のときに熱浴の現金が湧かないように）
                self._bank.bank_pay_for(gid, to_users, now, thermo=False)
                paid = 0
                payouts = [(uid, s) for uid, s in shares.items() if uid != kyosai.HOUSE and s > 0]
                for user_id, share in payouts:  # 帝愛の持ち口の分は、銀行に残す
                    self._account.ensure(gid, user_id)
                    self._account.apply(
                        gid,
                        user_id,
                        share,
                        "共済:配当",
                        income=share,
                        kind="kyosai_dividend",
                        taxable=market_mod.is_taxable_category("kyosai_dividend"),
                    )
                    paid += share
                self._conn.execute(sql("kyosai/daily", "add_paid"), (paid, gid))
            result: KyosaiDaily = {"pool": pool, "paid": paid, "recovered": recovered}
            return result

    def _recover_dormant_for(self, guild_id: int, now: float) -> int:
        """DORMANT_DAYS 日、口座が動いていない人の口を回収する。

        本人が何もしなくても起きる動き（共済の配当・超過損失の負担、信託の利息）は数えない。
        口の売買や競りの入札のような、本人の操作は数える。
        """
        since = now - kyosai.DORMANT_DAYS * DAY
        recovered = 0
        users = {user_id for user_id, _units in self._holdings_for(guild_id, with_house=False)}
        # 口を持たずに買いオファーだけ出している人も、休眠なら枠を取り消す（#234）
        users.update(
            int(r["seller"])
            for r in self._all(
                "SELECT DISTINCT seller FROM kyosai_offer_frames WHERE guild_id=? AND status='active'", (guild_id,)
            )
        )
        for user_id in sorted(users):
            last = self._scalar(sql("kyosai/daily", "select_last_activity_ts"), (guild_id, user_id))
            if last is None:
                row = self._one(sql("kyosai/daily", "select_created_at"), (guild_id, user_id))
                last = row["created_at"] if row and row["created_at"] else None
            if last is not None and last < since:
                recovered += self.recover_units_for(guild_id, user_id, now)
        return recovered
