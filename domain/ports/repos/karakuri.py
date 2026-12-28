"""からくり（自動運営）のリポジトリポート契約。"""

from typing import TYPE_CHECKING

from domain.flows import FlowRow, MoneySupply
from domain.ports.repos.base import IGuildScopedRepo

if TYPE_CHECKING:
    from domain.karakuri import WeekRecord


class IKarakuriRepo(IGuildScopedRepo):
    """お金の流れの読み取りと、週ごとの記録。期間は [since, until)。"""

    def flow_rows(self, since: float, until: float) -> tuple[FlowRow, ...]:
        raise NotImplementedError

    def house_grants(self, since: float, until: float, tz_hours: float) -> int:
        """台帳に出ない蛇口（帝愛が新しく出した会社の買取代金）。日単位で数える。"""
        raise NotImplementedError

    def supply(self) -> MoneySupply:
        raise NotImplementedError

    def players(self, since: float, until: float) -> int:
        """ゲームに賭けた人の数。"""
        raise NotImplementedError

    def first_ts(self) -> float | None:
        """台帳のいちばん古い記録の時刻。"""
        raise NotImplementedError

    def holdings(self) -> dict[int, int]:
        """{ユーザー: 現金（負は0）＋預金＋会社の資金}。"""
        raise NotImplementedError

    def user_kind_nets(self, since: float, until: float) -> list[tuple[int, str, int]]:
        """[(ユーザー, kind, 増減の合計), ...]。"""
        raise NotImplementedError

    def weeks(self, limit: int) -> list["WeekRecord"]:
        """新しい順の記録。"""
        raise NotImplementedError

    def add_week(self, record: "WeekRecord") -> bool:
        """記録する。すでにある週なら何もせず False（同じ週の日誌を 2 度出さない）。"""
        raise NotImplementedError

    def alerted(self, week: str) -> set[str]:
        raise NotImplementedError

    def mark_alerted(self, week: str, keys: list[str]) -> None:
        raise NotImplementedError
