"""信用買い・空売りの永続化リポジトリ（責務別サブパッケージ）。"""

from .interest import MarginRepo

__all__ = ["MarginRepo"]
