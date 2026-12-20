"""会社債（募集・締切・引受・一覧・保有/発行ビュー）。"""

from typing import Any, cast

from domain import company as company_mod
from domain import fund as fund_mod
from domain import teiai
from domain.errors import Outcome, fail
from domain.ports.contracts import (
    CompanyBondBuyResult,
    CompanyBondOfferView,
    CompanyBondView,
    CompanyListRow,
)

from .ops import CompanyRepo as Base


class CompanyRepo(Base):
    def company_bond_offer(
        self, owner_id: int, target: int, term_days: int, base_rate: float, bonus_rate: float, now: float
    ) -> Outcome[CompanyBondOfferView]:
        """社長が会社債の募集枠を開く。"""
        if target < company_mod.BOND_MIN_AMOUNT:
            return False, fail("company_bond_min", min=company_mod.BOND_MIN_AMOUNT)
        if not (company_mod.BOND_MIN_TERM_DAYS <= term_days <= company_mod.BOND_MAX_TERM_DAYS):
            return False, fail(
                "company_bond_term_range", min=company_mod.BOND_MIN_TERM_DAYS, max=company_mod.BOND_MAX_TERM_DAYS
            )
        if not (0.0 <= base_rate <= company_mod.BOND_BASE_RATE_MAX):
            return False, fail("company_bond_base_rate_range", max=company_mod.BOND_BASE_RATE_MAX)
        if not (0.0 <= bonus_rate <= company_mod.BOND_BONUS_RATE_MAX):
            return False, fail("company_bond_bonus_rate_range", max=company_mod.BOND_BONUS_RATE_MAX)
        with self._db.tx():
            gid = self._g()
            c = self._current(gid, owner_id, now)
            if c is None:
                return False, fail("company_none")
            if c["kind"] == fund_mod.FUND_KIND:
                # ファンドは _settle()・_company_dissolve_for() が別経路のため、社債の満期償還も倒産弁済も走らない。募集自体を禁じる
                return False, fail("company_bond_fund")
            if self._status_reader.status_for(gid, owner_id, now) != teiai.KATAGI:
                return False, fail("company_katagi_only")
            self._expire_offers_for(gid, now, owner_id)
            open_cnt = int(
                self._scalar(
                    "SELECT COUNT(*) FROM company_bond_offers WHERE guild_id=? AND owner_id=? AND status='open'",
                    (gid, owner_id),
                )
                or 0
            )
            if open_cnt >= company_mod.BOND_MAX_OPEN_OFFERS:
                return False, fail("company_bond_offer_exists")
            principal, _, _, overdue = self._bond_obligations(gid, owner_id)
            if overdue > 0:
                return False, fail("company_bond_has_overdue")
            cap = company_mod.bond_cap(c["level"])
            room = cap - principal
            if target > room:
                return False, fail("company_bond_cap", room=max(0, room), cap=cap)
            expires_at = now + company_mod.BOND_OFFER_HOURS * 3600
            cur = self._conn.execute(
                "INSERT INTO company_bond_offers "
                "(guild_id, owner_id, target, term_days, base_rate, bonus_rate, created, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (gid, owner_id, target, term_days, base_rate, bonus_rate, now, expires_at),
            )
            offer_id = int(cur.lastrowid or 0)
            row = self._one("SELECT * FROM company_bond_offers WHERE id=?", (offer_id,))
            assert row is not None
            return True, cast(
                "CompanyBondOfferView",
                {
                    **row,
                    "company_name": c["name"],
                    "company_kind": c["kind"],
                    "company_level": c["level"],
                    "remaining": target,
                },
            )

    def company_bond_close_offer(self, owner_id: int, now: float) -> Outcome[int]:
        """募集中の会社債枠を締め切る。"""
        with self._db.tx():
            gid = self._g()
            c = self._current(gid, owner_id, now)
            if c is None:
                return False, fail("company_none")
            self._expire_offers_for(gid, now, owner_id)
            # 募集枠は company_bond_offer() が tx 内で BOND_MAX_OPEN_OFFERS（=1）件までしか開けないため、
            # open な枠は高々1件。ORDER BY id DESC LIMIT 1 で最新1件を取る実装と矛盾しない
            row = self._one(
                "SELECT id FROM company_bond_offers WHERE guild_id=? AND owner_id=? AND status='open' ORDER BY id DESC LIMIT 1",
                (gid, owner_id),
            )
            if row is None:
                return False, fail("company_bond_no_open_offer")
            self._conn.execute("UPDATE company_bond_offers SET status='closed' WHERE id=?", (row["id"],))
            return True, int(row["id"])

    def company_bond_buy(self, lender_id: int, owner_id: int, amount: int, now: float) -> Outcome[CompanyBondBuyResult]:
        """個人プレイヤーが募集中の会社債を引き受ける（会社資金からは購入不可）。"""
        if lender_id == owner_id:
            return False, fail("company_bond_self")
        if amount < company_mod.BOND_MIN_AMOUNT:
            return False, fail("company_bond_min", min=company_mod.BOND_MIN_AMOUNT)
        with self._db.tx():
            gid = self._g()
            self._account.ensure(gid, lender_id)
            if self._status_reader.status_for(gid, lender_id, now) != teiai.KATAGI:
                return False, fail("company_katagi_only")
            if self._games_played(gid, lender_id) < company_mod.BOND_LENDER_MIN_GAMES:
                return False, fail("company_bond_min_games", min_games=company_mod.BOND_LENDER_MIN_GAMES)
            c = self._current(gid, owner_id, now)
            if c is None:
                return False, fail("stake_no_company")
            self._expire_offers_for(gid, now, owner_id)
            # open な募集枠は高々1件（BOND_MAX_OPEN_OFFERS=1・company_bond_offer() が tx 内で強制）なので、
            # 最新1件を引き当て先にしてよい
            offer = self._one(
                "SELECT * FROM company_bond_offers WHERE guild_id=? AND owner_id=? AND status='open' ORDER BY id DESC LIMIT 1",
                (gid, owner_id),
            )
            if offer is None:
                return False, fail("company_bond_no_open_offer")
            room = min(
                offer["target"] - offer["raised"],
                company_mod.bond_cap(c["level"]) - self._bond_obligations(gid, owner_id)[0],
            )
            if amount > room:
                return False, fail("company_bond_offer_room", room=max(0, room))
            bal = self._account.raw_balance(gid, lender_id)
            if bal < amount:
                return False, fail("insufficient_balance", balance=bal)
            base_interest = company_mod.bond_base_interest(amount, offer["base_rate"])
            due_at = now + offer["term_days"] * company_mod.DAY_SECONDS
            self._account.apply(gid, lender_id, -amount, f"会社債引受:{c['name']}", kind="company_bond_buy")
            c["funds"] += amount
            self._save(c)
            new_raised = offer["raised"] + amount
            new_status = "filled" if new_raised >= offer["target"] else "open"
            self._conn.execute(
                "UPDATE company_bond_offers SET raised=?, status=? WHERE id=?", (new_raised, new_status, offer["id"])
            )
            cur = self._conn.execute(
                "INSERT INTO company_bonds "
                "(guild_id, owner_id, lender_id, offer_id, principal, base_interest, bonus_rate, term_days, issued_at, due_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    gid,
                    owner_id,
                    lender_id,
                    offer["id"],
                    amount,
                    base_interest,
                    offer["bonus_rate"],
                    offer["term_days"],
                    now,
                    due_at,
                ),
            )
            self._notice_sink.note_for(gid, owner_id, "company_bond_bought", name=c["name"], amount=amount)
            return True, {
                "bond_id": int(cur.lastrowid or 0),
                "company_name": c["name"],
                "principal": amount,
                "base_interest": base_interest,
                "bonus_rate": offer["bonus_rate"],
                "term_days": offer["term_days"],
                "due_at": due_at,
            }

    def company_bond_offers_open(self, now: float) -> list[CompanyBondOfferView]:
        """サーバー内で募集中の会社債枠一覧。"""
        with self._db.tx():
            gid = self._g()
            self._expire_offers_for(gid, now)
            rows = self._all(
                "SELECT o.*, c.name AS company_name, c.kind AS company_kind, c.level AS company_level "
                "FROM company_bond_offers o "
                "JOIN companies c ON c.guild_id=o.guild_id AND c.user_id=o.owner_id "
                "WHERE o.guild_id=? AND o.status='open' ORDER BY o.id DESC",
                (gid,),
            )
            out: list[CompanyBondOfferView] = []
            for r in rows:
                c = self._current(gid, r["owner_id"], now)
                if c is None:
                    continue
                rem = max(0, r["target"] - r["raised"])
                if rem <= 0:
                    continue
                out.append(cast("CompanyBondOfferView", {**r, "remaining": rem}))
            return out

    def company_list(self, now: float) -> list[CompanyListRow]:
        """サーバー内の会社一覧（Lv 降順 → 出資の合計の降順 → 社長 ID 順）。表示の前に各社を精算する（倒産した会社は出ない）。会社資金・在庫は返さない。"""
        with self._db.tx():
            gid = self._g()
            self._expire_offers_for(gid, now)
            stakes = {
                r["owner_id"]: int(r["total"])
                for r in self._all(
                    "SELECT owner_id, SUM(amount) AS total FROM company_stakes WHERE guild_id=? GROUP BY owner_id",
                    (gid,),
                )
            }
            offers = {
                r["owner_id"]: max(0, int(r["target"]) - int(r["raised"]))
                for r in self._all(
                    "SELECT owner_id, target, raised FROM company_bond_offers WHERE guild_id=? AND status='open'",
                    (gid,),
                )
            }
            out: list[CompanyListRow] = []
            for row in self._all("SELECT * FROM companies WHERE guild_id=?", (gid,)):
                c = dict(row)
                if not self._settle(c, now):
                    continue  # 倒産していたら、精算で消えている
                out.append(
                    {
                        "owner_id": c["user_id"],
                        "name": c["name"],
                        "kind": c["kind"],
                        "level": c["level"],
                        "dividend_rate": c.get("dividend_rate") or 0.0,
                        "stakes_total": stakes.get(c["user_id"], 0),
                        "bond_remaining": offers.get(c["user_id"], 0),
                    }
                )
            out.sort(key=lambda r: (-r["level"], -r["stakes_total"], r["owner_id"]))
            return out

    def _to_bond_views(self, gid: int, rows: list[dict[str, Any]], now: float) -> list[CompanyBondView]:
        if not rows:
            return []
        settled_owners: set[int] = set()
        for r in rows:
            owner_id = r["owner_id"]
            if owner_id not in settled_owners:
                self._current(gid, owner_id, now)
                settled_owners.add(owner_id)
        ids = [r["id"] for r in rows]
        placeholders = ",".join("?" for _ in ids)
        fresh_rows = self._all(
            "SELECT b.*, c.name AS company_name, c.kind AS company_kind "
            "FROM company_bonds b JOIN companies c ON c.guild_id=b.guild_id AND c.user_id=b.owner_id "
            f"WHERE b.id IN ({placeholders}) AND b.status IN ('active', 'overdue')",
            tuple(ids),
        )
        by_id = {r["id"]: r for r in fresh_rows}
        out: list[CompanyBondView] = []
        for bid in ids:
            fresh = by_id.get(bid)
            if fresh is None:
                continue
            rem = company_mod.bond_remaining(
                fresh["principal"], fresh["base_interest"], fresh["accrued_bonus"], fresh["repaid"]
            )
            out.append(cast("CompanyBondView", {**fresh, "remaining": rem}))
        return out

    def company_bond_holdings(self, lender_id: int, now: float) -> list[CompanyBondView]:
        """自分が保有している未償還の会社債一覧。"""
        with self._db.tx():
            gid = self._g()
            rows = self._all(
                "SELECT id, owner_id FROM company_bonds WHERE guild_id=? AND lender_id=? AND status IN ('active', 'overdue') ORDER BY due_at",
                (gid, lender_id),
            )
            return self._to_bond_views(gid, rows, now)

    def company_bonds_issued(self, owner_id: int, now: float) -> list[CompanyBondView]:
        """自分の会社が発行している未償還の会社債一覧。"""
        with self._db.tx():
            gid = self._g()
            rows = self._all(
                "SELECT id, owner_id FROM company_bonds WHERE guild_id=? AND owner_id=? AND status IN ('active', 'overdue') ORDER BY due_at",
                (gid, owner_id),
            )
            return self._to_bond_views(gid, rows, now)
