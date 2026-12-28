"""からくりの呼び込み・お題・店番のサービス。週に 1 度、その週の計画を決めて記録する。決め方は domain/promo.py。"""

import datetime
from dataclasses import dataclass

from domain import features, governor, karakuri, promo, shop, weekly
from domain.ports.clock import IClock
from domain.ports.repos import IGuildRepo, IKarakuriRepo
from domain.promo import Promo
from services.karakuri import DAY, WEEK, KarakuriService


@dataclass(frozen=True)
class WeekPlan:
    """今週の計画。みんなへの知らせに使う。"""

    event: Promo | None
    missions: list[Promo]
    sales: list[Promo]

    @property
    def empty(self) -> bool:
        return self.event is None and not self.missions and not self.sales


class PromoService:
    def __init__(self, repo: IKarakuriRepo, guilds: IGuildRepo, karakuri_svc: KarakuriService, clock: IClock) -> None:
        self._repo = repo
        self._guilds = guilds
        self._karakuri = karakuri_svc
        self.clock = clock

    def _stopped_games(self, guild_id: int) -> set[str]:
        off = self._guilds.features_off(guild_id)
        return {game for game, key in features.CASINO_GAMES.items() if key in off}

    def plan_week(self, guild_id: int) -> WeekPlan | None:
        """今週の計画を決めて記録する。もう決めてあれば None。"""
        repo, week = self._repo.for_guild(guild_id), weekly.week_id(self.clock.today())
        if repo.promos(week):
            return None
        starts, ends = weekly.week_range(week, self.clock.offset_hours())
        records = self._karakuri.recent_weeks(guild_id, governor.WEEKS + 1)
        plan = WeekPlan(None, [], [])
        if sum(r.plays for r in records) >= karakuri.PUBLIC_MIN_PLAYS:  # 使われていないサーバーでは、何もしない
            plays = self._karakuri.game_plays(guild_id, starts - WEEK, starts)
            wanted = governor.fell(records) or repo.recorded_step(self.clock.now_ts()) > 0
            plan = WeekPlan(
                event=self._plan_event(guild_id, week, starts, plays) if wanted else None,
                missions=self._plan_missions(guild_id, ends, plays),
                sales=self._plan_sales(guild_id, week, ends),
            )
        rows = [Promo(promo.WEEK, "", 0, starts, ends), *plan.missions, *plan.sales]
        repo.add_promos(week, [*rows, plan.event] if plan.event else rows)
        return plan

    def _plan_event(self, guild_id: int, week: str, week_starts: float, plays: dict[str, int]) -> Promo | None:
        repo, now = self._repo.for_guild(guild_id), self.clock.now_ts()
        day = datetime.date.fromisoformat(week) + datetime.timedelta(days=promo.EVENT_WEEKDAY)
        hours = repo.players_by_hour(now - promo.HOUR_DAYS * DAY, now, self.clock.offset_hours())
        hour = promo.event_hour(hours, day, guild_id)
        game = promo.event_game(plays, self._stopped_games(guild_id), repo.last_promo_event(), week)
        if hour is None or game is None:
            return None
        starts = week_starts + promo.EVENT_WEEKDAY * DAY + hour * 3600
        if starts <= now:  # 週の途中で動き始めて、もう過ぎている
            return None
        return Promo(promo.EVENT, game, promo.EVENT_BOOST, starts, starts + promo.EVENT_MINUTES * 60)

    def _plan_missions(self, guild_id: int, week_ends: float, plays: dict[str, int]) -> list[Promo]:
        """明日から、来週の計画が効き始める火曜の 0 時まで。今日のミッションは、途中で変えない。"""
        today = self.clock.today()
        midnight = weekly.week_range(weekly.week_id(today), self.clock.offset_hours())[0] + today.weekday() * DAY
        weights = promo.mission_weights(plays, self._stopped_games(guild_id))
        return [Promo(promo.MISSION, g, w, midnight + DAY, week_ends + DAY) for g, w in weights.items()]

    def _plan_sales(self, guild_id: int, week: str, week_ends: float) -> list[Promo]:
        if "shop" in self._guilds.features_off(guild_id):
            return []
        repo, now = self._repo.for_guild(guild_id), self.clock.now_ts()
        first, sold, shown = repo.first_ts() or now, repo.last_sold(), repo.last_on_sale()
        idle = {
            item.id: (now - max(first, sold.get(shop.label(item), 0), shown.get(item.id, 0))) / WEEK
            for kind in promo.SALE_KINDS
            for item in shop.of_kind(kind)
        }
        return [Promo(promo.SALE, i, off, now, week_ends) for i, off in promo.pick_sales(idle, week).items()]

    def coming_event(self, guild_id: int) -> Promo | None:
        """今週これから開くイベント。"""
        if karakuri.FEATURE in self._guilds.features_off(guild_id):
            return None
        event = self._repo.for_guild(guild_id).pending_event(self.clock.now_ts())
        return None if event is None or event.target in self._stopped_games(guild_id) else event

    def due_event(self, guild_id: int) -> tuple[Promo, int] | None:
        """いま開く時間のイベントと、残りの分。短くなりすぎたら開かない。"""
        event, now = self.coming_event(guild_id), self.clock.now_ts()
        if event is None or event.starts > now:
            return None
        minutes = round((event.ends - now) / 60)
        return (event, minutes) if minutes >= promo.EVENT_MIN_MINUTES else None

    def mark_opened(self, guild_id: int, event: Promo) -> None:
        self._repo.for_guild(guild_id).mark_event_opened(event)
