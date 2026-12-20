"""投資信託ファンドの永続化リポジトリ（責務別サブパッケージ）。"""

from .sip import FundRepo, fund_asset_collector

__all__ = ["FundRepo", "fund_asset_collector"]
