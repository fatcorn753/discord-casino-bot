"""準備率・超過準備・引当金ロック・純資産・銀行状態の表示。"""

from domain import rates, teiai, thermostat, yield_curve
from domain.ports.contracts import BankStatus

from .deposits import BankRepo as Base


class BankRepo(Base):
    def _bonds_outstanding_for(self, guild_id: int) -> int:
        """帝愛社債（保有中の債券）の元本残高。銀行の負債として準備率に数える（#35）。"""
        return self._scalar(
            "SELECT COALESCE(SUM(principal), 0) FROM bonds WHERE guild_id=? AND status='active'", (guild_id,)
        )

    def _bonds_maturity_liability_for(self, guild_id: int) -> float:
        """保有中の社債の満期償還債務合計（`face_value` または `principal*(1+rate/100)`）。"""
        total = 0.0
        for face, _tau in self._bond_obligations_for_sync(guild_id, 0.0):
            total += face
        return total

    def bank_locks_for(self, guild_id: int, now: float) -> float:
        """引当金のロック額: 破産猶予中の人への CDS の配当見込み（対象の借金の上限つき）+ 借金のある人の借金の LOCK_DEBT_RATE。"""
        locks = 0.0
        for r in self._all(
            "SELECT d.user_id, d.debt, g.grace_until FROM teiai_debts d "
            "LEFT JOIN teiai_grace g ON g.guild_id=d.guild_id AND g.user_id=d.user_id "
            "WHERE d.guild_id=? AND d.debt>0",
            (guild_id,),
        ):
            locks += teiai.LOCK_DEBT_RATE * r["debt"]
            if r["grace_until"] is not None:
                claims = self._scalar(
                    "SELECT COALESCE(SUM(stake * odds), 0) FROM cds WHERE guild_id=? AND target_id=? AND buyer_id!=target_id "
                    "AND status='active'",
                    (guild_id, r["user_id"]),
                )
                locks += min(claims, teiai.CDS_PAYOUT_CAP_RATE * r["debt"])
        return locks

    def excess_reserve_for(self, guild_id: int, now: float) -> float:
        """銀行を現在時刻へ同期したうえで超過準備 $S$ を返す。"""
        state = self.bank_sync_for(guild_id, now)
        return self._excess_reserve_from_cash_for(guild_id, state["cash"], now)

    def _reserve_for(self, guild_id: int, cash: float, now: float) -> tuple[int, int, float, float, float | None]:
        """(信託総額, 社債の元本残高, 引当金, 利用可能現金, 準備率 θ)。θ = 利用可能現金 ÷ (信託 + 社債)（どちらもなければ None）。"""
        total, _unseasoned, _core = self._deposit_layers_for(guild_id)
        bonds = self._bonds_outstanding_for(guild_id)
        locks = self.bank_locks_for(guild_id, now)
        available = cash - locks
        liabilities = total + bonds
        return total, bonds, locks, available, (available / liabilities if liabilities > 0 else None)

    def kyosai_reserve_snapshot_for(self, guild_id: int, now: float) -> tuple[float, float, float, float, float | None]:
        """共済用の (利用可能現金, コア負債, 純資産 NW, 未熟成信託, コア準備率) を返す（#142）。"""
        state = self.bank_sync_for(guild_id, now)
        total, unseasoned, core = self._deposit_layers_for(guild_id)
        bonds = self._bonds_outstanding_for(guild_id)
        locks = self.bank_locks_for(guild_id, now)
        available = state["cash"] - locks
        core_liabilities = core + float(bonds)
        net_worth = yield_curve.bank_net_worth(state["cash"], state["loaned"], locks, float(total), float(bonds))
        core_ratio = yield_curve.core_reserve_ratio(state["cash"], locks, core, unseasoned, float(bonds))
        return available, core_liabilities, net_worth, unseasoned, core_ratio

    def bank_status(self, now: float) -> BankStatus:
        """銀行の状態（表示用）。"""
        with self._db.tx():
            gid = self._g()
            state = self.bank_sync_for(gid, now)
            total, unseasoned, core = self._deposit_layers_for(gid)
            bonds = self._bonds_outstanding_for(gid)
            locks = self.bank_locks_for(gid, now)
            available = state["cash"] - locks
            liabilities = total + bonds
            ratio = available / liabilities if liabilities > 0 else None
            core_ratio = yield_curve.core_reserve_ratio(state["cash"], locks, core, unseasoned, float(bonds))
            surplus = self._excess_reserve_from_cash_for(gid, state["cash"], now)
            net_worth = yield_curve.bank_net_worth(state["cash"], state["loaned"], locks, float(total), float(bonds))

            status_ratio = core_ratio if core_ratio is not None else ratio
            if available <= 0 and liabilities > 0:
                level = "frozen"
            elif status_ratio is None or status_ratio >= teiai.RUN_WARN_RATIO:
                level = "safe"
            elif status_ratio >= teiai.RUN_DANGER_RATIO:
                level = "warn"
            else:
                level = "danger"

            thermo = self._thermo_state_for(gid, now)
            th = self._one("SELECT burned, bailed FROM teiai_thermostat WHERE guild_id=?", (gid,))
            tr = self._one("SELECT paid, excess_unpaid FROM teiai_trust WHERE guild_id=?", (gid,))
            burned = th["burned"] if th is not None else 0.0
            bailed = th["bailed"] if th is not None else 0.0
            trust_paid = tr["paid"] if tr is not None else 0.0
            excess_unpaid = tr["excess_unpaid"] if tr is not None else 0.0
            r_t = self.risk_free_per_day_for(gid, now)
            r_eff = rates.effective_short_rate(r_t, surplus)
            exit_fee_rate = max(0.0, 1.0 - yield_curve.marginal_trust_payout_rate(rates.LIQ_PARAMS, surplus))
            return {
                "cash": state["cash"],
                "loaned": state["loaned"],
                "deposits": total,
                "core_deposits": core,
                "unseasoned_deposits": unseasoned,
                "bonds": bonds,
                "locks": locks,
                "available": available,
                "ratio": ratio,
                "core_ratio": core_ratio,
                "surplus": surplus,
                "net_worth": net_worth,
                "level": level,
                "thermostat": {
                    "enforce": thermostat.ENFORCE,
                    "load": thermo.load,
                    "capacity": thermo.capacity,
                    "room": max(thermo.capacity - thermostat.COUPLING * thermo.load, 0.0) / thermostat.COUPLING,
                    "burned": burned,
                    "bailed": bailed,
                },
                "trust_rate": self.trust_rate_per_day_for(gid, now),
                "risk_free": r_t,
                "effective_short_rate": r_eff,
                "rf_target": rates.CIR_PARAMS.mu,
                "exit_fee_rate": exit_fee_rate,
                "trust_paid": trust_paid,
                "excess_unpaid": excess_unpaid,
            }
