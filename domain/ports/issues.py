"""公開の課題管理（GitHub issue）への書き込みの抽象契約（DIP: サービスが HTTP の実装に直接依存しないため）。"""

from dataclasses import dataclass


@dataclass(frozen=True)
class IssueRef:
    """作った issue。"""

    number: int
    url: str


@dataclass(frozen=True)
class ClosedIssue:
    """閉じられた issue。reason は GitHub の state_reason（completed / not_planned など。無ければ空）。"""

    number: int
    reason: str


class IIssueTracker:
    """相談を公開の issue として出し、閉じられたものを見つける契約。"""

    def enabled(self) -> bool:
        """設定がそろっていて、issue を作れるか。"""
        raise NotImplementedError

    async def create(self, title: str, body: str, labels: list[str]) -> IssueRef | None:
        """issue を作る。失敗したら None（例外は外へ出さない）。"""
        raise NotImplementedError

    async def closed_since(self, since: float, label: str) -> list[ClosedIssue] | None:
        """since（UNIX 秒）より後に更新された、label 付きの閉じた issue。取得に失敗したら None。"""
        raise NotImplementedError

    async def hide(self, number: int, title: str, body: str) -> bool:
        """題名と本文を差し替えて閉じる（運営による非表示）。できたら True。"""
        raise NotImplementedError


class DisabledIssueTracker(IIssueTracker):
    """設定が無いときの代わり。issue は作らず、相談は Bot の記録にだけ残る。"""

    def enabled(self) -> bool:
        return False

    async def create(self, title: str, body: str, labels: list[str]) -> IssueRef | None:
        return None

    async def closed_since(self, since: float, label: str) -> list[ClosedIssue] | None:
        return []

    async def hide(self, number: int, title: str, body: str) -> bool:
        return False
