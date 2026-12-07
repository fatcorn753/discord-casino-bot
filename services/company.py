"""会社（帝愛の子会社）の設立・出資・出荷・増築・定時精算のアプリケーションサービス。"""

from domain.errors import Outcome
from domain.ports.clock import IClock
from domain.ports.contracts import (
    CompanyBankrupt,
    CompanyBondBuyResult,
    CompanyBondOfferView,
    CompanyBondView,
    CompanyFlash,
    CompanyIrDraft,
    CompanyListRow,
    CompanyShipResult,
    CompanyView,
    StakeHolding,
    StakeInvestResult,
)
from domain.ports.repos import ICompanyRepo


class CompanyService:
    """会社のユースケース。時刻は注入された IClock から取り、Cog に時刻を扱わせない。"""

    def __init__(self, company: ICompanyRepo, clock: IClock) -> None:
        self._company = company
        self._clock = clock

    def _repo(self, guild_id: int) -> ICompanyRepo:
        return self._company.for_guild(guild_id)

    def get(self, guild_id: int, user_id: int) -> CompanyView | None:
        return self._repo(guild_id).company_get(user_id, self._clock.now_ts())

    def company_list(self, guild_id: int) -> list[CompanyListRow]:
        """サーバーの会社一覧（Lv 降順 → 出資の合計の降順）。"""
        return self._repo(guild_id).company_list(self._clock.now_ts())

    def found(self, guild_id: int, user_id: int, name: str, kind: str) -> Outcome[CompanyView]:
        return self._repo(guild_id).company_found(user_id, name, kind, self._clock.now_ts())

    def invest(self, guild_id: int, user_id: int, amount: int) -> Outcome[int]:
        return self._repo(guild_id).company_invest(user_id, amount, self._clock.now_ts())

    def withdraw(self, guild_id: int, user_id: int, amount: int | None) -> Outcome[int]:
        """amount が None なら全額を引き出す。"""
        return self._repo(guild_id).company_withdraw(user_id, amount, self._clock.now_ts())

    def ship(self, guild_id: int, user_id: int) -> Outcome[CompanyShipResult]:
        return self._repo(guild_id).company_ship(user_id, self._clock.now_ts())

    def upgrade(self, guild_id: int, user_id: int) -> Outcome[int]:
        return self._repo(guild_id).company_upgrade(user_id, self._clock.now_ts())

    def change_kind(self, guild_id: int, user_id: int, kind: str) -> Outcome[str]:
        return self._repo(guild_id).company_change_kind(user_id, kind, self._clock.now_ts())

    def set_paused(self, guild_id: int, user_id: int, paused: bool) -> Outcome[bool]:
        return self._repo(guild_id).company_set_paused(user_id, paused, self._clock.now_ts())

    # ------------------------------ ほかの人の会社への出資（#71） ------------------------------ #
    def stake_invest(self, guild_id: int, investor_id: int, owner_id: int, amount: int) -> Outcome[StakeInvestResult]:
        return self._repo(guild_id).stake_invest(investor_id, owner_id, amount, self._clock.now_ts())

    def stake_holdings(self, guild_id: int, investor_id: int) -> list[StakeHolding]:
        return self._repo(guild_id).stake_holdings(investor_id, self._clock.now_ts())

    def set_dividend(self, guild_id: int, user_id: int, rate: float) -> Outcome[float]:
        return self._repo(guild_id).company_set_dividend(user_id, rate, self._clock.now_ts())

    # ------------------------------ 業績連動型の会社債（#273） ------------------------------ #
    def bond_offer(
        self, guild_id: int, owner_id: int, target: int, term_days: int, base_rate: float, bonus_rate: float
    ) -> Outcome[CompanyBondOfferView]:
        return self._repo(guild_id).company_bond_offer(
            owner_id, target, term_days, base_rate, bonus_rate, self._clock.now_ts()
        )

    def bond_close_offer(self, guild_id: int, owner_id: int) -> Outcome[int]:
        return self._repo(guild_id).company_bond_close_offer(owner_id, self._clock.now_ts())

    def bond_buy(self, guild_id: int, lender_id: int, owner_id: int, amount: int) -> Outcome[CompanyBondBuyResult]:
        return self._repo(guild_id).company_bond_buy(lender_id, owner_id, amount, self._clock.now_ts())

    def bond_offers_open(self, guild_id: int) -> list[CompanyBondOfferView]:
        return self._repo(guild_id).company_bond_offers_open(self._clock.now_ts())

    def bond_holdings(self, guild_id: int, lender_id: int) -> list[CompanyBondView]:
        return self._repo(guild_id).company_bond_holdings(lender_id, self._clock.now_ts())

    def bonds_issued(self, guild_id: int, owner_id: int) -> list[CompanyBondView]:
        return self._repo(guild_id).company_bonds_issued(owner_id, self._clock.now_ts())

    def settle_all(self, guild_id: int) -> list[CompanyBankrupt]:
        """維持費の精算。倒産した会社の一覧を返す。"""
        return self._repo(guild_id).company_settle_all(self._clock.now_ts())

    # ------------------------------ 会社側からの発信（お知らせ IR・決算速報） ------------------------------ #
    def ir_prepare(self, guild_id: int, user_id: int, body: str) -> Outcome[CompanyIrDraft]:
        """お知らせを出せるか確かめる（会社資金は動かさない）。投稿できたら ir_commit で広報費を引く。"""
        return self._repo(guild_id).company_ir_prepare(user_id, body, self._clock.now_ts())

    def ir_commit(self, guild_id: int, user_id: int) -> Outcome[int]:
        return self._repo(guild_id).company_ir_commit(user_id, self._clock.now_ts())

    def set_flash(self, guild_id: int, user_id: int, on: bool) -> Outcome[bool]:
        return self._repo(guild_id).company_set_flash(user_id, on, self._clock.now_ts())

    def take_flashes(self, guild_id: int) -> list[CompanyFlash]:
        """速報オンの会社の、まだ投稿していない決算（取り出した時点で投稿済みになる）。"""
        return self._repo(guild_id).company_flash_take(self._clock.now_ts())
