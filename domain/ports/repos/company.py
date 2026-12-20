"""会社（`/会社`）のリポジトリポート契約。"""

from domain.errors import Outcome
from domain.ports.contracts import (
    CompanyBankrupt,
    CompanyBondBuyResult,
    CompanyBondOfferView,
    CompanyBondView,
    CompanyFlash,
    CompanyIrDraft,
    CompanyListRow,
    CompanyShipResult,
    CompanyValuation,
    CompanyView,
    StakeHolding,
    StakeInvestResult,
)
from domain.ports.repos.base import IGuildScopedRepo


class ICompanyRepo(IGuildScopedRepo):
    def company_get(self, user_id: int, now: float) -> CompanyView | None:
        raise NotImplementedError

    def company_found(self, user_id: int, name: str, kind: str, now: float) -> Outcome[CompanyView]:
        raise NotImplementedError

    def company_invest(self, user_id: int, amount: int, now: float) -> Outcome[int]:
        raise NotImplementedError

    def company_withdraw(self, user_id: int, amount: int | None = None, now: float | None = None) -> Outcome[int]:
        raise NotImplementedError

    def company_ship(self, user_id: int, now: float) -> Outcome[CompanyShipResult]:
        raise NotImplementedError

    def company_upgrade(self, user_id: int, now: float) -> Outcome[int]:
        raise NotImplementedError

    def company_change_kind(self, user_id: int, kind: str, now: float) -> Outcome[str]:
        raise NotImplementedError

    def company_set_paused(self, user_id: int, paused: bool, now: float) -> Outcome[bool]:
        raise NotImplementedError

    def stake_invest(self, investor_id: int, owner_id: int, amount: int, now: float) -> Outcome[StakeInvestResult]:
        raise NotImplementedError

    def stake_holdings(self, investor_id: int, now: float) -> list[StakeHolding]:
        raise NotImplementedError

    def company_valuation(self, user_id: int) -> CompanyValuation:
        raise NotImplementedError

    def company_set_dividend(self, user_id: int, rate: float, now: float) -> Outcome[float]:
        raise NotImplementedError

    def company_bond_offer(
        self, owner_id: int, target: int, term_days: int, base_rate: float, bonus_rate: float, now: float
    ) -> Outcome[CompanyBondOfferView]:
        raise NotImplementedError

    def company_bond_close_offer(self, owner_id: int, now: float) -> Outcome[int]:
        raise NotImplementedError

    def company_bond_buy(self, lender_id: int, owner_id: int, amount: int, now: float) -> Outcome[CompanyBondBuyResult]:
        raise NotImplementedError

    def company_bond_offers_open(self, now: float) -> list[CompanyBondOfferView]:
        raise NotImplementedError

    def company_list(self, now: float) -> list[CompanyListRow]:
        raise NotImplementedError

    def company_bond_holdings(self, lender_id: int, now: float) -> list[CompanyBondView]:
        raise NotImplementedError

    def company_bonds_issued(self, owner_id: int, now: float) -> list[CompanyBondView]:
        raise NotImplementedError

    def company_settle_all(self, now: float) -> list[CompanyBankrupt]:
        raise NotImplementedError

    def company_ir_prepare(self, user_id: int, body: str, now: float) -> Outcome[CompanyIrDraft]:
        """お知らせ（IR）を出せるか確かめ、下書きを返す（会社資金は動かさない）。"""
        raise NotImplementedError

    def company_ir_commit(self, user_id: int, now: float) -> Outcome[int]:
        """お知らせの広報費を会社資金から引き、今日出した印を付ける。(成功か, Failure か残りの会社資金)。"""
        raise NotImplementedError

    def company_set_flash(self, user_id: int, on: bool, now: float) -> Outcome[bool]:
        raise NotImplementedError

    def company_flash_take(self, now: float) -> list[CompanyFlash]:
        """速報オンの会社の、まだ投稿していない決算を返し、投稿済みの印を付ける（二重投稿しない）。"""
        raise NotImplementedError

    def company_collect_living_costs(
        self,
        day: str,
        amounts: dict[int, int],
        *,
        cash_floor: int = 0,
        now: float | None = None,
    ) -> dict[int, int]:
        """生活費を現金（安全床を残す）→ 帝愛信託の順で回収し、実際に回収した額を帝愛物産のプールへ入れる。"""
        raise NotImplementedError
