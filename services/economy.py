"""経済・デイリー・送金・週間ランキング補完のアプリケーションサービス。"""

import datetime
from dataclasses import dataclass, field

from domain import living_cost, teiai
from domain import missions as missions_mod
from domain.earnings import MemoInfo
from domain.errors import Notice
from domain.ports.clock import IClock
from domain.ports.contracts import (
    LedgerEntry,
    PlaySummary,
    ProfileView,
    RankEntry,
    UserRow,
    WeeklyAward,
)
from domain.ports.repos import (
    IAssetRepo,
    IBondRepo,
    ICompanyRepo,
    ICryptoRepo,
    IEarningsRepo,
    IKarakuriRepo,
    INoticeRepo,
    IRecordRepo,
    IShopRepo,
    IWalletRepo,
)
from domain.types import (
    INITIAL_BALANCE,
    ITEMS_WEIGHT,
    PRODUCTIVE_FIXED_WEIGHT,
    DailyResult,
    TransferResult,
    adjusted_wealth,
    asset_groups,
)


@dataclass(frozen=True)
class BalanceCard:
    """`/ペリカ 残高` に出す値（表示の組み立ては cogs/economy/embeds.py）。"""

    stats: UserRow
    rank: RankEntry | None  # 純資産（貸借対照表）での順位
    groups: dict[str, int] | None  # 貸借対照表の区分の小計（domain.types.asset_groups）
    display_status: str
    profile: ProfileView
    has_frozen_equipment: bool  # 差し押さえ中の称号・カード・演出を、元は装備していたか
    inventory: dict[str, int]
    crypto_held: int
    bonds_held: int
    play: PlaySummary


@dataclass(frozen=True)
class MissionBoard:
    """`/ペリカ ミッション` に出す値。"""

    status: list[tuple[missions_mod.Mission, int, bool]]
    win_streak: int
    best_streak: int
    next_reset: datetime.datetime


@dataclass(frozen=True)
class DailyClaimOutcome:
    result: DailyResult
    memo: MemoInfo | None = None
    notices: list[Notice] = field(default_factory=list)


class EconomyService:
    """デイリーボーナス・送金・週間集計補完のユースケース調整。"""

    def __init__(
        self,
        wallet: IWalletRepo,
        notices: INoticeRepo,
        earnings: IEarningsRepo,
        records: IRecordRepo,
        clock: IClock,
        shop: IShopRepo,
        crypto: ICryptoRepo,
        bonds: IBondRepo,
        assets: IAssetRepo,
        company: ICompanyRepo | None = None,
        karakuri: IKarakuriRepo | None = None,
    ) -> None:
        self._wallet = wallet
        self._notices = notices
        self._earnings = earnings
        self._records = records
        self.clock = clock
        self._shop = shop
        self._crypto = crypto
        self._bonds = bonds
        self._assets = assets
        self._company = company
        self._karakuri = karakuri

    # ------------------------------ 残高・履歴（読み取り） ------------------------------ #
    def balance_of(self, guild_id: int, user_id: int) -> int:
        return self._wallet.for_guild(guild_id).balance(user_id)

    def peek_balance(self, guild_id: int, user_id: int) -> int:
        """いまの残高。口座を作らずに読む（初めての人は、最初に遊ぶときに初期支給が入る額を返す）。"""
        stats = self._wallet.for_guild(guild_id).peek_stats(user_id)
        return stats["balance"] if stats else INITIAL_BALANCE

    def history(self, guild_id: int, user_id: int, limit: int) -> list[LedgerEntry]:
        return self._wallet.for_guild(guild_id).history(user_id, limit)

    def balance_card(self, guild_id: int, viewer_id: int, target_id: int) -> BalanceCard | None:
        """残高カードの値。本人なら口座を作って読み、他人は読み取り専用で調べる（見るだけで口座を作らない）。

        口座がなければ None。
        """
        wallet = self._wallet.for_guild(guild_id)
        shop_repo = self._shop.for_guild(guild_id)
        stats = wallet.stats(target_id) if target_id == viewer_id else wallet.peek_stats(target_id)
        if stats is None:
            return None
        # 利息（トイチ）を反映したうえで B/S を1回だけ集計し、富豪判定・現物・債券もその結果から使い回す（#471）
        wallet.accrue_debts()
        ranked = self._assets.for_guild(guild_id).net_assets()
        wealthy = {uid for uid, net, _parts in ranked if net >= teiai.WEALTHY_ASSETS}
        display_status = wallet.display_status(target_id, wealthy=wealthy)
        mine = next(((i + 1, parts) for i, (uid, _net, parts) in enumerate(ranked) if uid == target_id), None)
        rank = (mine[0], ranked[mine[0] - 1][1], len(ranked)) if mine else None
        groups = asset_groups(mine[1]) if mine else None
        profile = shop_repo.get_profile(target_id)  # カタギでないときは、装備が差し押さえ中で、空になって返る
        raw = shop_repo.get_profile(target_id, raw=True)
        return BalanceCard(
            stats=stats,
            rank=rank,
            groups=groups,
            display_status=display_status,
            profile=profile,
            has_frozen_equipment=bool(profile["frozen"]) and any(raw[slot] for slot in shop_repo.SLOTS),
            inventory=shop_repo.inventory(target_id),
            crypto_held=mine[1].get("crypto", 0) if mine else 0,
            bonds_held=mine[1].get("bonds", 0) if mine else 0,
            play=self._records.for_guild(guild_id).play_summary(target_id),
        )

    def mission_board(self, guild_id: int, user_id: int) -> MissionBoard:
        now = self.clock.now()
        records = self._records.for_guild(guild_id)
        status = records.mission_status(user_id, now.date())
        streak, best = records.win_streak(user_id)
        tomorrow = datetime.datetime.combine(
            now.date() + datetime.timedelta(days=1), datetime.time(), tzinfo=now.tzinfo
        )
        return MissionBoard(status=status, win_streak=streak, best_streak=best, next_reset=tomorrow)

    def claim_daily(self, guild_id: int, user_id: int, now: datetime.datetime, slot: int) -> DailyClaimOutcome:
        """デイリー受取・一時通知の掃き出し・裏情報メモ抽選を 1 ユースケースとして実行する。"""
        result = self._wallet.for_guild(guild_id).claim_daily(user_id, now.date(), slot)
        if not result.ok:
            return DailyClaimOutcome(result=result)
        notices = self._notices.for_guild(guild_id).take_notices(user_id)
        memo = self._earnings.for_guild(guild_id).earnings_memo(user_id, now.timestamp())
        return DailyClaimOutcome(result=result, memo=memo, notices=notices)

    def collect_living_costs(
        self,
        guild_id: int,
        today: datetime.date,
        scale_k: int,
        max_rate: float,
        *,
        cash_floor: int = 500,
        productive_fixed_weight: float = PRODUCTIVE_FIXED_WEIGHT,
        items_weight: float = ITEMS_WEIGHT,
    ) -> dict[int, int]:
        """直近7日以内にデイリーを受け取った人から、調整済み純資産に対する C∞ 累進生活費を回収する（#369）。"""
        if self._company is None:
            raise RuntimeError("生活費回収には会社リポジトリが必要です")
        wallet = self._wallet.for_guild(guild_id)
        since = today - datetime.timedelta(days=7)
        active = wallet.active_daily_users(since, today)
        now_ts = self.clock.now_ts()
        if self._karakuri is not None:  # からくりの調速機が、全員同じ倍率で動かす
            max_rate *= self._karakuri.for_guild(guild_id).effective_level(now_ts).living
        parts = self._assets.for_guild(guild_id).asset_parts(now_ts)
        charges: dict[int, int] = {}
        for user_id in active:
            user_parts = parts.get(user_id)
            if user_parts is None:
                continue
            wealth = adjusted_wealth(
                user_parts,
                productive_fixed_weight=productive_fixed_weight,
                items_weight=items_weight,
            )
            amount = living_cost.calculate(wealth, True, scale_k, max_rate)
            if amount:
                charges[user_id] = amount
        return self._company.for_guild(guild_id).company_collect_living_costs(
            today.isoformat(), charges, cash_floor=cash_floor, now=now_ts
        )

    def transfer(
        self,
        guild_id: int,
        sender_id: int,
        receiver_id: int,
        amount: int,
        fee_rate: float,
        daily_limit: int,
        min_games: int,
        now: datetime.datetime | None = None,
    ) -> TransferResult:
        now = self.clock.now() if now is None else now
        day_start = datetime.datetime.combine(now.date(), datetime.time(), tzinfo=now.tzinfo).timestamp()
        return self._wallet.for_guild(guild_id).transfer(
            sender_id, receiver_id, amount, fee_rate, daily_limit, day_start, min_games
        )

    def weekly_last_announced(self, guild_id: int) -> str | None:
        return self._records.for_guild(guild_id).weekly_last_announced()

    def set_weekly_announced(self, guild_id: int, week: str) -> None:
        self._records.for_guild(guild_id).set_weekly_announced(week)

    def weekly_award(self, guild_id: int, week: str) -> WeeklyAward | None:
        """その週の王者に限定称号を、遊んだ人にお礼を贈り、順位を返す（発表済みなら None）。"""
        return self._records.for_guild(guild_id).weekly_award(week, self.clock.offset_hours())

    def backfill_weekly(self) -> int:
        return self._records.backfill_weekly(self.clock.offset_hours())
