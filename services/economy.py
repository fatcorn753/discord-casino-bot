"""経済・デイリー・送金・週間ランキング補完のアプリケーションサービス。"""

import datetime
from dataclasses import dataclass, field

from domain import living_cost
from domain import missions as missions_mod
from domain import shop as shop_mod
from domain.earnings import MemoInfo
from domain.errors import Failure, Notice, Outcome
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
    INoticeRepo,
    IRecordRepo,
    IShopRepo,
    IWalletRepo,
)
from domain.types import INITIAL_BALANCE, LIABILITY_KEYS, LIQUID_KEYS, DailyResult, TransferResult, asset_groups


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
class TitleRename:
    """回収の記念称号の名前を変えた結果。"""

    name: str  # 表示名（全員共通の印つき）
    cost: int  # 払った額（1 回目は 0）
    next_cost: int  # 次に変えるときの料金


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
        # display_status は借金の利息（トイチ）を計上してから数えるので、純資産より先に読む
        display_status = wallet.display_status(target_id)
        ranked = self._assets.for_guild(guild_id).net_assets()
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
            crypto_held=self._crypto.for_guild(guild_id).crypto_values().get(target_id, 0),
            bonds_held=self._bonds.for_guild(guild_id).bond_values().get(target_id, 0),
            play=self._records.for_guild(guild_id).play_summary(target_id),
        )

    # ------------------------------ 回収の記念称号の名前 ------------------------------ #
    def rename_title(self, guild_id: int, user_id: int, raw_name: str) -> Outcome[TitleRename]:
        """回収の記念称号の名前を変える。1 回目は無料、2 回目からカタログの料金を払う。"""
        _ok, checked = shop_mod.check_title_name(raw_name)
        if isinstance(checked, Failure):
            return False, checked
        shop_repo = self._shop.for_guild(guild_id)
        _done, result = shop_repo.rename_title(user_id, checked, shop_mod.NAMED_TITLE_RENAME_PRICE)
        if isinstance(result, Failure):
            return False, result
        item = shop_mod.BY_ID[shop_mod.NAMED_TITLE]
        return True, TitleRename(shop_mod.title_text(item, checked), result, shop_mod.NAMED_TITLE_RENAME_PRICE)

    def title_rename_cost(self, guild_id: int, user_id: int) -> int:
        """次に名前を変えるときの料金（1 回目は 0）。"""
        renames = self._shop.for_guild(guild_id).title_renames(user_id)
        return 0 if renames == 0 else shop_mod.NAMED_TITLE_RENAME_PRICE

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
        exemption: int,
        rate: float,
    ) -> dict[int, int]:
        """直近7日以内にデイリーを受け取った人から、資産比例の生活費を回収する。"""
        if self._company is None:
            raise RuntimeError("生活費回収には会社リポジトリが必要です")
        wallet = self._wallet.for_guild(guild_id)
        since = today - datetime.timedelta(days=7)
        active = wallet.active_daily_users(since, today)
        parts = self._assets.for_guild(guild_id).asset_parts(self.clock.now_ts())
        charges: dict[int, int] = {}
        for user_id in active:
            user_parts = parts.get(user_id)
            if user_parts is None:
                continue
            liquid = sum(user_parts.get(key, 0) for key in LIQUID_KEYS)
            liabilities = -sum(user_parts.get(key, 0) for key in LIABILITY_KEYS)
            debt = max(0, -user_parts.get("debt", 0))
            amount = living_cost.calculate(liquid, liabilities, debt, True, exemption, rate)
            if amount:
                charges[user_id] = amount
        return self._company.for_guild(guild_id).company_collect_living_costs(today.isoformat(), charges)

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
        """その週の王者に限定称号を贈り、順位を返す（発表済みなら None）。"""
        return self._records.for_guild(guild_id).weekly_award(week)

    def backfill_weekly(self) -> int:
        return self._records.backfill_weekly(self.clock.offset_hours())
