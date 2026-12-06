"""ランキング（`/ペリカ ランキング`・掲示板・週間発表）の読み取り専用の問い合わせ。"""

from domain.ports.contracts import CompanyValuation
from domain.ports.repos import IAssetRepo, ICompanyRepo, IWalletRepo
from domain.types import asset_groups


class RankingService:
    """ランキングの描画に要る値だけを読む（書き込みは持たない）。for_guild でサーバーを絞る。"""

    def __init__(self, wallet: IWalletRepo, assets: IAssetRepo, company: ICompanyRepo) -> None:
        self._wallet = wallet
        self._assets = assets
        self._company = company

    def for_guild(self, guild_id: int) -> "RankingService":
        return RankingService(
            self._wallet.for_guild(guild_id), self._assets.for_guild(guild_id), self._company.for_guild(guild_id)
        )

    def company_valuation(self, user_id: int) -> CompanyValuation:
        """資産の内訳の「会社」の行に添える、会社資金・建設費・出資の内訳。"""
        return self._company.company_valuation(user_id)

    def wealthy_ids(self) -> set[int]:
        return self._wallet.wealthy_ids()

    def display_status(self, user_id: int, wealthy: set[int] | None = None) -> str:
        return self._wallet.display_status(user_id, wealthy)

    def net_assets(self, user_ids: set[int] | None = None) -> list[tuple[int, int, dict[str, int]]]:
        """[(ユーザーID, 純資産, 内訳)] を多い順に。"""
        # 富豪の判定は、借金の利息（トイチ）を計上してから数える。先に呼んで、負債にも利息を反映させる
        self._wallet.wealthy_ids()
        return self._assets.net_assets(user_ids)

    def ranked_assets(self, user_ids: set[int] | None = None) -> list[tuple[int, int, dict[str, int]]]:
        """[(ユーザーID, 流動資産, 区分の小計)] を多い順に（同額はユーザーID順）。

        ランキングは流動資産だけで並べる。純資産・総資産は固定資産（買い込んだ馬・持ち物など）が大半を占め、
        買い込んだ人が上位に居座るため廃止した（docs/denomination-plan.md）。富豪の判定は引き続き純資産で行う。
        """
        rows = [(uid, asset_groups(parts)) for uid, _net, parts in self.net_assets(user_ids)]
        return sorted(((uid, g["liquid"], g) for uid, g in rows), key=lambda t: (-t[1], t[0]))
