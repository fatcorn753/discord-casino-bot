"""地下作業（`/地下`）のリポジトリポート契約。"""

import random
from typing import Literal, overload

from domain.errors import Outcome
from domain.ports.contracts import (
    LaborClick,
    LaborClickHourRow,
    LaborCollectDetail,
    LaborFindSummary,
    LaborState,
    LaborTop,
)
from domain.ports.repos.base import IGuildScopedRepo


class ILaborRepo(IGuildScopedRepo):
    def labor_donated_total(self) -> int:
        raise NotImplementedError

    def labor_finds(self, user_id: int, limit: int = 6) -> list[LaborFindSummary]:
        raise NotImplementedError

    def labor_state(self, user_id: int, now: float, day: str = "") -> LaborState:
        raise NotImplementedError

    def labor_top(self, limit: int = 10, day: str | None = None, user_id: int | None = None) -> LaborTop:
        raise NotImplementedError

    def labor_click(self, user_id: int, now: float, day: str = "", rng: random.Random | None = None) -> LaborClick:
        raise NotImplementedError

    def labor_click_hours(self, user_id: int, since: float) -> list[LaborClickHourRow]:
        raise NotImplementedError

    @overload
    def labor_collect(self, user_id: int, now: float, day: str = "", detail: Literal[False] = False) -> int: ...
    @overload
    def labor_collect(self, user_id: int, now: float, day: str, detail: Literal[True]) -> LaborCollectDetail: ...
    def labor_collect(self, user_id: int, now: float, day: str = "", detail: bool = False) -> int | LaborCollectDetail:
        raise NotImplementedError

    def labor_drink(self, user_id: int, now: float, day: str = "") -> Outcome[str]:
        raise NotImplementedError

    def labor_upgrade(self, user_id: int, tool: str, now: float, day: str = "") -> Outcome[str]:
        raise NotImplementedError

    def labor_hire(self, user_id: int, kind: str, now: float, day: str = "") -> Outcome[str]:
        raise NotImplementedError

    def labor_dismiss(self, user_id: int, kind: str, now: float, day: str = "") -> Outcome[str]:
        raise NotImplementedError

    def labor_dorm(self, user_id: int, now: float, day: str = "") -> Outcome[str]:
        raise NotImplementedError

    def labor_set_renew(self, user_id: int, on: bool, now: float, day: str = "") -> Outcome[str]:
        raise NotImplementedError
