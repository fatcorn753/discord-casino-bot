"""財務 3 表（P/L・C/F）の期間集計サービス。#185 のロジック層（UI・導線は別 Sub-issue #186）。

集計ルールは domain/financials.py の純粋ロジックにあり、このサービスは
リポジトリから期間の台帳行を読んで集計するユースケース調整だけを行う。
"""

import datetime
from dataclasses import dataclass

from domain import financials as fin
from domain.ports.clock import IClock
from domain.ports.repos import IWalletRepo


@dataclass(frozen=True)
class CashFlowReport:
    """C/F の期間集計。cash_start/cash_end は期首・期末の残高（台帳が期間前になければ None）。

    不変条件: statement.net == cash_end - cash_start（営業+投資+財務 = 期間内の現金増減）。
    """

    since: float
    until: float
    statement: fin.CashFlowStatement
    cash_start: int | None
    cash_end: int | None


@dataclass(frozen=True)
class ProfitLossReport:
    """P/L の期間集計。振替（投資・財務区分など）は statement に含まれない。"""

    since: float
    until: float
    statement: fin.ProfitLossStatement


class FinancialsService:
    """台帳（ledger）から期間を切って P/L・C/F を集計する読み取り専用サービス。"""

    def __init__(self, wallet: IWalletRepo, clock: IClock) -> None:
        self._wallet = wallet
        self.clock = clock

    def cash_flow(self, guild_id: int, user_id: int, since: float, until: float) -> CashFlowReport:
        """任意期間 [since, until) の C/F を集計する。"""
        wallet = self._wallet.for_guild(guild_id)
        rows = wallet.ledger_rows_between(user_id, since, until)
        return CashFlowReport(
            since=since,
            until=until,
            statement=fin.aggregate_cash_flow(rows),
            cash_start=wallet.balance_at(user_id, since),
            cash_end=wallet.balance_at(user_id, until),
        )

    def profit_loss(self, guild_id: int, user_id: int, since: float, until: float) -> ProfitLossReport:
        """任意期間 [since, until) の P/L を実現損益明細（realized_pnl_entries）から集計する（#307）。"""
        wallet = self._wallet.for_guild(guild_id)
        rows = wallet.realized_pnl_rows_between(user_id, since, until)
        return ProfitLossReport(since=since, until=until, statement=fin.aggregate_realized_pnl(rows))

    def cash_flow_period(
        self, guild_id: int, user_id: int, period: str, now: datetime.datetime | None = None
    ) -> CashFlowReport:
        """期間名（today / week / all）で C/F を集計する。now を省略すると clock の現在時刻。"""
        now = self.clock.now() if now is None else now
        since, until = fin.period_bounds(period, now)
        return self.cash_flow(guild_id, user_id, since, until)

    def profit_loss_period(
        self, guild_id: int, user_id: int, period: str, now: datetime.datetime | None = None
    ) -> ProfitLossReport:
        """期間名（today / week / all）で P/L を集計する。now を省略すると clock の現在時刻。"""
        now = self.clock.now() if now is None else now
        since, until = fin.period_bounds(period, now)
        return self.profit_loss(guild_id, user_id, since, until)
