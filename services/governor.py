"""からくりの調速機のサービス。週に 1 度、次の月曜からの段を決めて記録する。決め方は domain/governor.py。

予告を出せなかった変更は効かせない。そのため、案を出す（plan）と、予告のあとに記録する（commit）を分けている。
"""

import datetime
from dataclasses import dataclass

from domain import governor, karakuri, weekly
from domain.governor import Decision
from domain.ports.catalog_types.economy import GovernorLevelContract
from domain.ports.clock import IClock
from domain.ports.repos import IGuildRepo, IKarakuriRepo, IRtpRepo
from services.karakuri import DAY, WEEK, KarakuriService

_LOOK_BACK = 26  # 最後に変えた時期・お試しの回数を数えるときに見る、判断の数（約半年）


@dataclass(frozen=True)
class Plan:
    """次の月曜からの案。"""

    week: str  # 効き始める月曜日
    starts_at: float
    current: int
    proposed: int
    live: bool
    reason: str
    growth: float | None
    base_levels: dict[str, int]  # 持ち主が決めた還元率レベル

    @property
    def changed(self) -> bool:
        return self.proposed != self.current


@dataclass(frozen=True)
class GovernorView:
    """プレイヤーにも見せてよい、いまの調整の様子。"""

    level: GovernorLevelContract
    next_week: str | None = None  # 予告している変更が効き始める月曜日
    next_level: GovernorLevelContract | None = None


@dataclass(frozen=True)
class GovernorStatus:
    """持ち主向けの様子。decisions は新しい順。"""

    live: bool
    trials: int
    level: GovernorLevelContract
    decisions: list[Decision]


def _changed_at(decisions: list[Decision]) -> float:
    """最後に段が変わった時刻（変わっていなければ 0）。decisions は新しい順。"""
    before = [d.step for d in decisions][1:] + [0]
    for decision, previous in zip(decisions, before, strict=False):
        if decision.step != previous:
            return decision.starts_at
    return 0.0


def _trials(decisions: list[Decision]) -> int:
    """お試しで、数字を見て判断した回数。"""
    return sum(not d.live and d.reason not in (governor.FEW_WEEKS, governor.RESET) for d in decisions)


class GovernorService:
    def __init__(
        self, repo: IKarakuriRepo, rtp: IRtpRepo, guilds: IGuildRepo, karakuri_svc: KarakuriService, clock: IClock
    ) -> None:
        self._repo = repo
        self._rtp = rtp
        self._guilds = guilds
        self._karakuri = karakuri_svc
        self.clock = clock

    def _next_monday(self) -> tuple[str, float]:
        this_week = weekly.week_id(self.clock.today())
        day = datetime.date.fromisoformat(this_week) + datetime.timedelta(days=7)
        return day.isoformat(), weekly.week_range(this_week, self.clock.offset_hours())[1]

    def plan(self, guild_id: int) -> Plan | None:
        """次の月曜からの案。もう決めてあるか、予告の期間が足りなければ None。"""
        repo, (week, starts_at) = self._repo.for_guild(guild_id), self._next_monday()
        decisions = repo.decisions(_LOOK_BACK)
        if decisions and decisions[0].starts_at >= starts_at:
            return None
        if starts_at - self.clock.now_ts() < governor.MIN_NOTICE_DAYS * DAY:
            return None
        records = self._karakuri.recent_weeks(guild_id, governor.WEEKS + 1)
        current = repo.recorded_step(starts_at)
        last_closed = starts_at - 2 * WEEK
        cooling_since = starts_at - governor.COOLDOWN_WEEKS * WEEK
        proposed, reason, growth = governor.decide(
            records,
            current,
            settled=_changed_at(decisions) <= last_closed,
            cooling=any(d.reason == governor.SHRINK_BACK and d.starts_at >= cooling_since for d in decisions),
        )
        return Plan(
            week=week,
            starts_at=starts_at,
            current=current,
            proposed=proposed,
            live=repo.governor_live(),
            reason=reason,
            growth=growth,
            base_levels=self._rtp.for_guild(guild_id).rtp_base_levels(),
        )

    def commit(self, guild_id: int, plan: Plan, announced: bool) -> Decision:
        """案を記録する。本番で、予告を出せたときだけ段を変える。"""
        apply = plan.live and plan.changed and announced
        decision = Decision(
            starts_at=plan.starts_at,
            step=plan.proposed if apply else plan.current,
            proposed=plan.proposed,
            live=plan.live,
            reason=governor.NO_NOTICE if plan.live and plan.changed and not announced else plan.reason,
            growth=plan.growth,
        )
        self._repo.for_guild(guild_id).add_decision(decision)
        return decision

    def set_live(self, guild_id: int, live: bool) -> int:
        """本番とお試しを切り替える。お試しの回数が足りなければ、変えずに残りの回数を返す（切り替えたら 0）。"""
        repo = self._repo.for_guild(guild_id)
        if live == repo.governor_live():
            return 0
        if live:
            if (left := governor.TRIAL_WEEKS - _trials(repo.decisions(_LOOK_BACK))) > 0:
                return left
            repo.set_governor_live(True)
            repo.drop_decisions_after(self.clock.now_ts())  # お試しで出した案は、本番として決め直す
        else:
            self.reset(guild_id)
            repo.set_governor_live(False)
        return 0

    def reset(self, guild_id: int) -> bool:
        """すぐにふだんの設定へ戻し、予告していた変更も取り消す。動かしていた分があったか。"""
        repo, now = self._repo.for_guild(guild_id), self.clock.now_ts()
        pending = repo.recorded_step(self._next_monday()[1])
        repo.drop_decisions_after(now)
        current = repo.recorded_step(now)
        if current:
            repo.add_decision(Decision(now, 0, 0, repo.governor_live(), governor.RESET, None))
        return bool(current or pending)

    def view(self, guild_id: int) -> GovernorView | None:
        """いまの調整の様子。本番でないか、からくりを止めていれば None。"""
        repo = self._repo.for_guild(guild_id)
        if not repo.governor_live() or karakuri.FEATURE in self._guilds.features_off(guild_id):
            return None
        week, starts_at = self._next_monday()
        now, coming = repo.recorded_step(self.clock.now_ts()), repo.recorded_step(starts_at)
        if now == coming:
            return GovernorView(governor.LEVELS[now])
        return GovernorView(governor.LEVELS[now], week, governor.LEVELS[coming])

    def status(self, guild_id: int, limit: int) -> GovernorStatus:
        repo = self._repo.for_guild(guild_id)
        decisions = repo.decisions(_LOOK_BACK)
        return GovernorStatus(
            live=repo.governor_live(),
            trials=_trials(decisions),
            level=repo.effective_level(self.clock.now_ts()),
            decisions=decisions[:limit],
        )
