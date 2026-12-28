"""からくり（自動運営）のサービス。週を締めて記録し、気になる動きを挙げる。計算は domain/karakuri.py。

ここは測るだけで、設定は変えない。動かすのは services/governor.py。
"""

import datetime
from dataclasses import dataclass

from domain import governor, karakuri, weekly
from domain.ports.clock import IClock
from domain.ports.repos import IKarakuriRepo, IRtpRepo

DAY = 86400.0
WEEK = 7 * DAY


@dataclass(frozen=True)
class WeekReport:
    """締めた 1 週間の記録と、その内訳。"""

    record: karakuri.WeekRecord
    measure: karakuri.Measure


class KarakuriService:
    def __init__(self, repo: IKarakuriRepo, rtp: IRtpRepo, clock: IClock) -> None:
        self._repo = repo
        self._rtp = rtp
        self.clock = clock

    def _measure(self, guild_id: int, since: float, until: float) -> karakuri.Measure:
        repo = self._repo.for_guild(guild_id)
        return karakuri.measure(
            repo.flow_rows(since, until),
            repo.house_grants(since, until, self.clock.offset_hours()),
            # 月曜 0 時に段が変わったあとで先週を締めるので、いまのレベルでなく、その期間のレベルで測る
            governor.shifted(self._rtp.for_guild(guild_id).rtp_base_levels(), repo.recorded_step(since)),
        )

    def game_plays(self, guild_id: int, since: float, until: float) -> dict[str, int]:
        """{ゲーム: 遊んだ回数}。"""
        return {g.game: g.plays for g in self._measure(guild_id, since, until).games}

    def _report(self, guild_id: int, week: str, since: float, until: float, now: float) -> WeekReport:
        """[since, until) の内訳。期末の総量は、いまの総量から、そのあとの増減を引いて求める。"""
        repo = self._repo.for_guild(guild_id)
        m = self._measure(guild_id, since, until)
        after = self._measure(guild_id, until, now).net if until < now else 0
        end = repo.supply().total - after
        record = karakuri.WeekRecord(
            week=week,
            supply_start=end - m.net,
            supply_end=end,
            net=m.net,
            structural=m.structural,
            luck=m.luck,
            other=m.other,
            players=repo.players(since, until),
            plays=m.plays,
        )
        return WeekReport(record, m)

    def close_weeks(self, guild_id: int) -> tuple[bool, list[WeekReport]]:
        """まだ記録していない、終わった週を古い順に締める。(初めて動いたか, 新しく締めた週)。

        初めてのときは先週だけを締める。Bot が止まっていて何週も空いたときは、間の週も記録する。
        """
        repo = self._repo.for_guild(guild_id)
        previous = weekly.previous_week_id(self.clock.today())
        last = repo.weeks(1)
        weeks = weekly.weeks_between(last[0].week, previous) if last else [previous]
        now, reports = self.clock.now_ts(), []
        for week in weeks:
            since, until = weekly.week_range(week, self.clock.offset_hours())
            report = self._report(guild_id, week, since, until, now)
            if repo.add_week(report.record):
                reports.append(report)
        return not last, reports

    def recent_weeks(self, guild_id: int, count: int) -> list[karakuri.WeekRecord]:
        """終わった週の記録を、新しい順に count 個まで。台帳が途中からの週で止める。

        からくりを入れる前の週は記録が無いので、台帳から計算して足す。
        """
        repo, now = self._repo.for_guild(guild_id), self.clock.now_ts()
        first, saved = repo.first_ts(), {r.week: r for r in repo.weeks(count)}
        records: list[karakuri.WeekRecord] = []
        week = weekly.previous_week_id(self.clock.today())
        while len(records) < count:
            record = saved.get(week)
            if record is None:
                since, until = weekly.week_range(week, self.clock.offset_hours())
                if first is None or first > since:
                    break
                record = self._report(guild_id, week, since, until, now).record
                repo.add_week(record)
            records.append(record)
            week = weekly.previous_week_id(datetime.date.fromisoformat(week))
        return records

    def last_seven_days(self, guild_id: int) -> WeekReport:
        """いままでの 7 日間の内訳（記録はしない）。"""
        now = self.clock.now_ts()
        since = now - WEEK
        return self._report(guild_id, weekly.week_id(self.clock.today()), since, now, now)

    def history(self, guild_id: int, limit: int) -> list[karakuri.WeekRecord]:
        """締めた週の記録（新しい順）。"""
        return self._repo.for_guild(guild_id).weeks(limit)

    def alerts(self, guild_id: int) -> list[karakuri.Alert]:
        """いま当てはまる、気になる動き。"""
        repo, now = self._repo.for_guild(guild_id), self.clock.now_ts()
        week = self._measure(guild_id, now - WEEK, now)
        past = self._measure(guild_id, now - WEEK * (1 + karakuri.SPIKE_WEEKS), now - WEEK)
        first = repo.first_ts()
        gains: dict[int, int] = {}
        for uid, kind, net in repo.user_kind_nets(now - DAY, now):
            if karakuri.is_income(kind):
                gains[uid] = gains.get(uid, 0) + net
        return karakuri.watch(
            karakuri.DayWatch(
                supply=repo.supply().total,
                day_net=self._measure(guild_id, now - DAY, now).net,
                holdings=repo.holdings(),
                gains=gains,
                sources_now={s.kind: s.net for s in week.sources},
                sources_past={s.kind: s.net for s in past.sources},
                past_weeks=min(karakuri.SPIKE_WEEKS, int((now - WEEK - first) // WEEK)) if first is not None else 0,
                unclassified=week.unclassified,
            )
        )

    def new_alerts(self, guild_id: int) -> list[karakuri.Alert]:
        """今週まだ知らせていないもの。届いたあとに mark_alerted を呼ぶ。"""
        sent = self._repo.for_guild(guild_id).alerted(weekly.week_id(self.clock.today()))
        return [a for a in self.alerts(guild_id) if a.key not in sent]

    def mark_alerted(self, guild_id: int, alerts: list[karakuri.Alert]) -> None:
        self._repo.for_guild(guild_id).mark_alerted(weekly.week_id(self.clock.today()), [a.key for a in alerts])
