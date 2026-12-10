"""GitHub の REST API で、相談を issue にする（IIssueTracker の実装）。

トークンは config.json の consult.github_token（fine-grained token。このリポジトリの Issues の読み書きだけ）。
トークンはログにも例外にも出さない。通信に失敗しても Bot は止めず、相談は DB に残る。
"""

import datetime
import logging
import re
from typing import Any

import aiohttp

from domain.ports.issues import ClosedIssue, IIssueTracker, IssueRef

_log = logging.getLogger(__name__)
_API = "https://api.github.com"
_REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_TIMEOUT = aiohttp.ClientTimeout(total=15)


class GitHubIssueTracker(IIssueTracker):
    def __init__(self, repo: str, token: str) -> None:
        self._repo = repo if _REPO_RE.fullmatch(repo or "") else ""
        self._token = token or ""

    def enabled(self) -> bool:
        return bool(self._repo and self._token)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "casino-bot-consult",
        }

    async def _call(self, method: str, path: str, **kwargs: Any) -> Any | None:
        """API を呼ぶ。2xx なら JSON、それ以外・通信の失敗は None（本文やトークンは記録しない）。"""
        if not self.enabled():
            return None
        url = f"{_API}/repos/{self._repo}{path}"
        try:
            async with aiohttp.ClientSession(timeout=_TIMEOUT, headers=self._headers()) as session:
                async with session.request(method, url, **kwargs) as resp:
                    if resp.status // 100 != 2:
                        _log.warning("GitHub API %s %s が %s を返しました", method, path, resp.status)
                        return None
                    return await resp.json()
        except (aiohttp.ClientError, TimeoutError) as exc:
            _log.warning("GitHub API %s %s に失敗: %s", method, path, type(exc).__name__)
            return None

    async def create(self, title: str, body: str, labels: list[str]) -> IssueRef | None:
        data = await self._call("POST", "/issues", json={"title": title, "body": body, "labels": labels})
        if not isinstance(data, dict) or not isinstance(data.get("number"), int):
            return None
        return IssueRef(number=data["number"], url=str(data.get("html_url") or ""))

    async def closed_since(self, since: float, label: str) -> list[ClosedIssue] | None:
        iso = datetime.datetime.fromtimestamp(since, datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        params = {"state": "closed", "labels": label, "since": iso, "per_page": "100"}
        data = await self._call("GET", "/issues", params=params)
        if not isinstance(data, list):
            return None
        return [
            ClosedIssue(number=item["number"], reason=str(item.get("state_reason") or ""))
            for item in data
            if isinstance(item, dict) and isinstance(item.get("number"), int) and "pull_request" not in item
        ]

    async def hide(self, number: int, title: str, body: str) -> bool:
        payload = {"title": title, "body": body, "state": "closed", "state_reason": "not_planned"}
        return await self._call("PATCH", f"/issues/{number}", json=payload) is not None
