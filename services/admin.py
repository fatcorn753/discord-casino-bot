"""Bot の持ち主が使う運営の操作（ペリカの調整・残高設定・状態解除・ユーザー照会・統計・還元率）のアプリケーションサービス。"""

import statistics
from typing import Any

from domain.ports.contracts import PachinkoStats
from domain.ports.repos import IAssetRepo, IBankRepo, IDebtRepo, IPachinkoRepo, IRtpRepo, IShopRepo, IWalletRepo


class AdminService:
    """`/運営` の操作。台帳に理由を残して残高を動かす。"""

    def __init__(
        self,
        wallet: IWalletRepo,
        rtp: IRtpRepo,
        pachinko: IPachinkoRepo,
        shop: IShopRepo | None = None,
        *,
        debt: IDebtRepo | None = None,
        bank: IBankRepo | None = None,
        assets: IAssetRepo | None = None,
    ) -> None:
        self._wallet = wallet
        self._rtp = rtp
        self._pachinko = pachinko
        self._shop = shop
        self._debt = debt
        self._bank = bank
        self._assets = assets

    def _shop_repo(self, guild_id: int) -> IShopRepo:
        if self._shop is None:
            raise RuntimeError("AdminService: shop リポジトリが渡されていません")
        return self._shop.for_guild(guild_id)

    def _debt_repo(self, guild_id: int) -> IDebtRepo:
        if self._debt is None:
            raise RuntimeError("AdminService: debt リポジトリが渡されていません")
        return self._debt.for_guild(guild_id)

    def _bank_repo(self, guild_id: int) -> IBankRepo:
        if self._bank is None:
            raise RuntimeError("AdminService: bank リポジトリが渡されていません")
        return self._bank.for_guild(guild_id)

    def _assets_repo(self, guild_id: int) -> IAssetRepo:
        if self._assets is None:
            raise RuntimeError("AdminService: assets リポジトリが渡されていません")
        return self._assets.for_guild(guild_id)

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

    def adjust(self, guild_id: int, user_id: int, amount: int, reason: str) -> tuple[int, int]:
        """ペリカを増減する（正なら付与、負なら残高の範囲で没収）。(実際に動いた額, 調整後の残高) を返す。"""
        if amount == 0:
            raise ValueError("amount は 0 以外にしてください")
        w = self._wallet.for_guild(guild_id)
        if amount > 0:
            return amount, w.credit(user_id, amount, reason)
        taken = w.debit_up_to(user_id, -amount, reason)
        return -taken, w.balance(user_id)

    def set_balance(self, guild_id: int, user_id: int, amount: int, reason: str) -> tuple[int, int, int, int]:
        """残高を設定する。(前の残高, 後の残高, 前の借金, 後の借金)。"""
        return self._wallet.for_guild(guild_id).set_balance(user_id, amount, reason)

    def clear_blacklist(self, guild_id: int, user_id: int) -> bool:
        """破産ブラックリストを解除する。解除できたら True。"""
        return self._debt_repo(guild_id).clear_blacklist(user_id)

    def clear_grace(self, guild_id: int, user_id: int) -> bool:
        """破産猶予を解除する。猶予中を解除できたら True。"""
        return self._bank_repo(guild_id).clear_grace(user_id)

    def clear_escape_cooldown(self, guild_id: int, user_id: int) -> bool:
        """海外逃亡のクールダウン・回復タイマーを解除する。解除できたら True。"""
        return self._debt_repo(guild_id).clear_escape_cooldown(user_id)

    def inspect_user(self, guild_id: int, user_id: int, now: float) -> dict[str, Any]:
        """指定ユーザーの主要状態（現金・預金・借金・純資産・猶予・BL・逃亡タイマー・戦績）をまとめて返す。"""
        w = self._wallet.for_guild(guild_id)
        d = self._debt_repo(guild_id)
        b = self._bank_repo(guild_id)
        a = self._assets_repo(guild_id)
        stats = w.peek_stats(user_id)
        net_rows = a.net_assets({user_id})
        net_val, parts = (net_rows[0][1], net_rows[0][2]) if net_rows else (0, {})
        escape_wait, escape_recovery = d.escape_recovery_status(user_id, now)
        return {
            "exists": stats is not None,
            "cash": int(stats["balance"]) if stats is not None else 0,
            "games": int(stats["games_played"]) if stats is not None else 0,
            "total_won": int(stats["total_won"]) if stats is not None else 0,
            "deposit": b.deposit_of(user_id),
            "debt": d.debt(user_id),
            "status": d.status(user_id, now),
            "blacklisted": d.loan_blacklisted(user_id, now),
            "grace_until": b.grace_until(user_id),
            "escape_wait": escape_wait,
            "escape_recovery": escape_recovery,
            "net": net_val,
            "parts": parts,
        }

    def economy_summary(self, guild_id: int, now: float) -> dict[str, Any]:
        """サーバー全体の経済サマリー（口座数・総現金・中央値・純資産・借金・銀行準備率・猶予人数）を返す。"""
        a = self._assets_repo(guild_id)
        b = self._bank_repo(guild_id)
        rows = a.net_assets()
        cashes = [parts.get("cash", 0) for _uid, _net, parts in rows]
        nets = [net for _uid, net, _parts in rows]
        debts = [-parts.get("debt", 0) for _uid, _net, parts in rows if parts.get("debt", 0) < 0]
        return {
            "users": len(rows),
            "total_cash": sum(cashes),
            "median_cash": int(statistics.median(cashes)) if cashes else 0,
            "total_net": sum(nets),
            "median_net": int(statistics.median(nets)) if nets else 0,
            "total_debt": sum(debts),
            "debtors": len(debts),
            "grace_count": len(b.grace_list()),
            "bank": b.bank_status(now),
        }

    def rtp_levels(self, guild_id: int) -> dict[str, int]:
        return self._rtp.for_guild(guild_id).rtp_levels()

    def rtp_set(self, guild_id: int, game: str | None, level: int) -> list[str]:
        """還元率のレベルを変える（game が None なら全ゲーム）。変えたゲームの一覧を返す。"""
        return self._rtp.for_guild(guild_id).rtp_level_set(game, level)

    def pachinko_stats(self, guild_id: int | None, since: float | None) -> PachinkoStats:
        return self._pachinko.pachinko_stats(guild_id, since)
