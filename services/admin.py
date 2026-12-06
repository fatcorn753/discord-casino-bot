"""Bot の持ち主が使う運営の操作（ペリカの付与・残高の設定・還元率・パチンコの集計）のアプリケーションサービス。"""

from domain.ports.contracts import PachinkoStats
from domain.ports.repos import IPachinkoRepo, IRtpRepo, IShopRepo, IWalletRepo


class AdminService:
    """`/運営` の操作。台帳に理由を残して残高を動かす。"""

    def __init__(
        self, wallet: IWalletRepo, rtp: IRtpRepo, pachinko: IPachinkoRepo, shop: IShopRepo | None = None
    ) -> None:
        self._wallet = wallet
        self._rtp = rtp
        self._pachinko = pachinko
        self._shop = shop

    def _shop_repo(self, guild_id: int) -> IShopRepo:
        if self._shop is None:
            raise RuntimeError("AdminService: shop リポジトリが渡されていません")
        return self._shop.for_guild(guild_id)

    def grant_named_title(self, guild_id: int, user_id: int) -> bool:
        """回収の記念称号を贈る（持っていれば何もしない）。贈ったら True。

        誰に贈るかは、回収の移行で決める。コマンドからは呼ばない。
        """
        return self._shop_repo(guild_id).grant_named_title(user_id)

    def reset_title_name(self, guild_id: int, user_id: int) -> bool:
        """回収の記念称号の名前を、初期名に戻す。戻したら True（初期名のままなら False）。"""
        return self._shop_repo(guild_id).reset_title_name(user_id)

    def grant(self, guild_id: int, user_id: int, amount: int, reason: str) -> int:
        """ペリカを付与して、付与後の残高を返す。"""
        return self._wallet.for_guild(guild_id).credit(user_id, amount, reason)

    def set_balance(self, guild_id: int, user_id: int, amount: int, reason: str) -> tuple[int, int, int, int]:
        """残高を設定する。(前の残高, 後の残高, 前の借金, 後の借金)。"""
        return self._wallet.for_guild(guild_id).set_balance(user_id, amount, reason)

    def rtp_levels(self, guild_id: int) -> dict[str, int]:
        return self._rtp.for_guild(guild_id).rtp_levels()

    def rtp_set(self, guild_id: int, game: str | None, level: int) -> list[str]:
        """還元率のレベルを変える（game が None なら全ゲーム）。変えたゲームの一覧を返す。"""
        return self._rtp.for_guild(guild_id).rtp_level_set(game, level)

    def pachinko_stats(self, guild_id: int | None, since: float | None) -> PachinkoStats:
        return self._pachinko.pachinko_stats(guild_id, since)
