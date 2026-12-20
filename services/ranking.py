"""ランキング（`/ペリカ ランキング`・掲示板・週間発表）の読み取り専用の問い合わせ。"""

from domain.ports.contracts import CompanyValuation
from domain.ports.repos import IAssetRepo, ICompanyRepo, IShopRepo, IWalletRepo
from domain.types import asset_groups


class RankingService:
    """ランキングの描画に要る値だけを読む（書き込みは持たない）。for_guild でサーバーを絞る。"""

    def __init__(
        self, wallet: IWalletRepo, assets: IAssetRepo, company: ICompanyRepo, shop: IShopRepo | None = None
    ) -> None:
        self._wallet = wallet
        self._assets = assets
        self._company = company
        self._shop = shop

    def for_guild(self, guild_id: int) -> "RankingService":
        return RankingService(
            self._wallet.for_guild(guild_id),
            self._assets.for_guild(guild_id),
            self._company.for_guild(guild_id),
            self._shop.for_guild(guild_id) if self._shop is not None else None,
        )

    def named_title_holders(self) -> set[int]:
        """回収の記念称号を持っている人（ランキングで、名前の横に全員共通の印を付ける）。"""
        return self._shop.named_title_holders() if self._shop is not None else set()

    def company_valuation(self, user_id: int) -> CompanyValuation:
        """資産の内訳の「会社」の行に添える、会社資金・建設費・出資の内訳。"""
        return self._company.company_valuation(user_id)

    def wealthy_ids(self) -> set[int]:
        return self._wallet.wealthy_ids()

    def display_status(self, user_id: int, wealthy: set[int] | None = None) -> str:
        return self._wallet.display_status(user_id, wealthy)

    def net_assets(self, user_ids: set[int] | None = None) -> list[tuple[int, int, dict[str, int]]]:
        """[(ユーザーID, 純資産, 内訳)] を多い順に。"""
        # 負債にも溜まった利息（トイチ）を反映してから B/S を1回だけ集計する（#471）
        self._wallet.accrue_debts(user_ids)
        return self._assets.net_assets(user_ids)

    def ranked_assets(self, measure: str, user_ids: set[int] | None = None) -> list[tuple[int, int, dict[str, int]]]:
        """[(ユーザーID, 金額, 区分の小計)] を多い順に（同額はユーザーID順）。

        measure は "net"（純資産）・"gross"（総資産）・"liquid"（流動資産）・"liquid_net"（運転資本 = 流動資産 − 流動負債）のどれか（domain.types.asset_groups のキー）。
        """
        rows = [(uid, asset_groups(parts)) for uid, _net, parts in self.net_assets(user_ids)]
        return sorted(((uid, g[measure], g) for uid, g in rows), key=lambda t: (-t[1], t[0]))
