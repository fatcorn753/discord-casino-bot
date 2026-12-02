"""抽選（参加費を預かり、締切で 1 人に全額を渡す）のアプリケーションサービス。"""

from domain.errors import Outcome
from domain.ports.clock import IClock
from domain.ports.contracts import RaffleResult, RaffleView
from domain.ports.repos import IRaffleRepo
from domain.raffle import LOTTERY, scheduled_kind, scheduled_slot


class RaffleService:
    """抽選の募集・参加・中止・締切の精算。"""

    def __init__(self, raffle: IRaffleRepo, clock: IClock) -> None:
        self._raffle = raffle
        self._clock = clock

    def open(
        self,
        guild_id: int,
        host_id: int,
        fee: int,
        minutes: int,
        channel_id: int,
        kind: str = LOTTERY,
        closes: float | None = None,
    ) -> Outcome[str]:
        """募集を始める。closes を渡せば締切はその時刻（自動開催）、なければ今から minutes 分後。"""
        if closes is None:
            closes = self._clock.now_ts() + minutes * 60
        return self._raffle.for_guild(guild_id).raffle_open(host_id, fee, closes, channel_id, kind)

    def scheduled_due(self, guild_id: int, open_hour: int, close_hour: int) -> tuple[float, str] | None:
        """いま自動開催を出すべきなら (締切, 形式) を返す。募集時間の外・出し済み・募集中があれば None。

        再起動などで開始時刻を過ぎていても、締切の前なら出す（同じ締切では1回だけ）。
        """
        offset = self._clock.offset_hours()
        slot = scheduled_slot(self._clock.now_ts(), offset, open_hour, close_hour)
        if slot is None:
            return None
        repo = self._raffle.for_guild(guild_id)
        if repo.raffle_scheduled_exists(slot[1]) or repo.raffle_get() is not None:
            return None
        return slot[1], scheduled_kind(slot[1], offset)

    def current(self, guild_id: int) -> RaffleView | None:
        """募集中の抽選。無ければ None。"""
        return self._raffle.for_guild(guild_id).raffle_get()

    def set_message(self, guild_id: int, raffle_id: int, message_id: int, channel_id: int | None = None) -> None:
        self._raffle.for_guild(guild_id).raffle_set_message(raffle_id, message_id, channel_id)

    def join(self, guild_id: int, user_id: int) -> Outcome[str]:
        return self._raffle.for_guild(guild_id).raffle_join(user_id, self._clock.now_ts())

    def cancel(self, guild_id: int) -> RaffleResult | None:
        """募集を中止して、参加費を返す。中止した抽選を返す（無ければ None）。"""
        return self._raffle.for_guild(guild_id).raffle_close(cancel=True)

    def close_if_due(self, guild_id: int) -> RaffleResult | None:
        """締切を過ぎた抽選を締めて、当選者を決める。締めたときだけ結果を返す。"""
        repo = self._raffle.for_guild(guild_id)
        raffle = repo.raffle_get()
        if raffle is None or self._clock.now_ts() < raffle["closes"]:
            return None
        return repo.raffle_close()
