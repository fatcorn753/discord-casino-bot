"""ファンドの毎日自動積立（積立NISA枠）・定期見回り・B/S 集計。"""

from typing import Any

from domain import company as company_mod
from domain import fund as fund_mod
from domain import teiai
from domain.errors import Outcome, fail
from domain.ports.bridges import AddAssetPart, AssetCollector

from .trading import FundRepo as Base


class FundRepo(Base):
    def set_sip_for(self, guild_id: int, owner_id: int, investor_id: int, amount: int, now: float) -> Outcome[int]:
        """毎日自動積立（NISA枠・スプレッド無料）を設定または解除（amount=0）する。"""
        if amount < 0 or (0 < amount < fund_mod.SIP_MIN) or amount > fund_mod.SIP_MAX:
            return False, fail("fund_sip_range", min=fund_mod.SIP_MIN, max=fund_mod.SIP_MAX)
        with self._db.tx():
            if amount == 0:
                self._conn.execute(
                    "DELETE FROM fund_sip_plans WHERE guild_id=? AND owner_id=? AND investor_id=?",
                    (guild_id, owner_id, investor_id),
                )
                return True, 0
            if self._load_fund(guild_id, owner_id) is None:
                return False, fail("fund_not_found")
            self._account.ensure(guild_id, investor_id)
            self._conn.execute(
                "INSERT INTO fund_sip_plans (guild_id, owner_id, investor_id, amount, last_day, created) "
                "VALUES (?, ?, ?, ?, '', ?) "
                "ON CONFLICT(guild_id, owner_id, investor_id) DO UPDATE SET amount=excluded.amount",
                (guild_id, owner_id, investor_id, amount, now),
            )
            return True, amount

    def _run_sip_in_tx(
        self, guild_id: int, plan: dict[str, Any], prices: dict[str, float], today: str, now: float
    ) -> None:
        oid, uid, amount = int(plan["owner_id"]), int(plan["investor_id"]), int(plan["amount"])
        self._conn.execute(
            "UPDATE fund_sip_plans SET last_day=? WHERE guild_id=? AND owner_id=? AND investor_id=?",
            (today, guild_id, oid, uid),
        )
        if self._status_reader.status_for(guild_id, uid, now) != teiai.KATAGI:
            return
        if self._account.raw_balance(guild_id, uid) < amount:
            return
        f = self._load_fund(guild_id, oid)
        if f is None:
            return
        self._mint_buy_locked(
            guild_id,
            dict(f),
            uid,
            amount,
            prices,
            now,
            f"ファンド購入:積立NISA({f['company_name']})",
        )

    def tick_guild(self, guild_id: int, now: float) -> int:
        """定期見回り: 毎日積立（NISA枠）実行・報酬精算・10分ごとのNAV履歴記録・古い履歴の整理。"""
        recorded = 0
        today = company_mod.day_of(now, self._tz_hours)
        with self._db.tx():
            prices = self._prices()
            for plan in self._all(
                "SELECT owner_id, investor_id, amount FROM fund_sip_plans WHERE guild_id=? AND last_day < ?",
                (guild_id, today),
            ):
                self._run_sip_in_tx(guild_id, dict(plan), prices, today, now)
            rows = self._all(
                "SELECT f.*, c.name AS company_name FROM funds f "
                "JOIN companies c ON c.guild_id=f.guild_id AND c.user_id=f.owner_id "
                "WHERE f.guild_id=?",
                (guild_id,),
            )
            for r in rows:
                f = self._settle_fees_locked(dict(r), prices, now)
                oid = int(f["owner_id"])
                last_ts = self._scalar(
                    "SELECT MAX(ts) FROM fund_nav_history WHERE guild_id=? AND owner_id=?",
                    (guild_id, oid),
                )
                if last_ts is None or (now - float(last_ts)) >= fund_mod.NAV_SNAPSHOT_INTERVAL_SEC:
                    holdings = self._holdings(guild_id, oid)
                    aum = fund_mod.aum_of(float(f["cash"]), holdings, prices)
                    nav = fund_mod.nav_per_unit(aum, float(f["total_units"]))
                    self._record_nav(guild_id, oid, now, nav, aum)
                    recorded += 1
            self._conn.execute(
                "DELETE FROM fund_nav_history WHERE guild_id=? AND ts < ?",
                (guild_id, now - fund_mod.NAV_HISTORY_RETENTION_SEC),
            )
        return recorded

    def collect_fund_assets(self, guild_id: int, add: AddAssetPart) -> None:
        """各投資家（社長含む）の保有ファンド時価評価を B/S の流動資産（stocks）へ加算する。"""
        prices = self._prices()
        for f in self._all("SELECT owner_id, cash, total_units FROM funds WHERE guild_id=?", (guild_id,)):
            oid = int(f["owner_id"])
            total_units = float(f["total_units"])
            if total_units <= 1e-9:
                continue
            holdings = self._holdings(guild_id, oid)
            aum = fund_mod.aum_of(float(f["cash"]), holdings, prices)
            nav = fund_mod.nav_per_unit(aum, total_units)
            for pos in self._all(
                "SELECT investor_id, units FROM fund_positions WHERE guild_id=? AND owner_id=? AND units > 1e-6",
                (guild_id, oid),
            ):
                val = int(float(pos["units"]) * nav)
                if val > 0:
                    add(int(pos["investor_id"]), "crypto", val)


def fund_asset_collector(fund: FundRepo) -> AssetCollector:
    """保有中の投資信託を B/S（流動資産 stocks）へ計上する AssetCollector。"""

    def collect(guild_id: int, add: AddAssetPart, now: float) -> None:
        fund.collect_fund_assets(guild_id, add)

    return collect
