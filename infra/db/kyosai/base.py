"""帝愛共済リポジトリの基礎部分: コンストラクタと口（持ち口）の管理・回収・引き戻し。

クエリ定義は infra/db/sql/kyosai/base.sql にある。
"""

from domain import kyosai
from domain.ports.bridges import (
    GainsTaxCollector,
    IStatusReader,
    NoOpStatusReader,
    WorkingCapitalReader,
    noop_gains_tax_collector,
)
from domain.ports.repos import IKyosaiRepo
from infra.db.account import AccountCore
from infra.db.bank import BankRepo
from infra.db.base import EcoDb, ScopedRepo
from infra.db.notices import NoticeRepo
from infra.db.sql_loader import sql

DAY = 86400


class KyosaiRepo(ScopedRepo, IKyosaiRepo):
    def __init__(
        self,
        db: EcoDb,
        account: AccountCore,
        bank: BankRepo,
        notices: NoticeRepo,
        guild_id: int = 0,
        strict: bool = False,
        *,
        status_reader: IStatusReader | None = None,
        working_capital_reader: WorkingCapitalReader | None = None,
        tax: GainsTaxCollector | None = None,
    ) -> None:
        super().__init__(db, guild_id, strict)
        self._account = account
        self._bank = bank
        self._note = notices
        self._status_reader: IStatusReader = status_reader or NoOpStatusReader()
        self._tax: GainsTaxCollector = tax or noop_gains_tax_collector
        # 未注入時のフォールバックは現金 − 借金（流動性の運転資本の近似。LSP 準拠）
        self._working_capital_reader: WorkingCapitalReader = (
            working_capital_reader
            if working_capital_reader is not None
            else lambda gid, uid, now: account.raw_balance(gid, uid) - account.debt(gid, uid)
        )

    # 口

    def _holdings_for(self, guild_id: int, *, with_house: bool = True) -> list[tuple[int, int]]:
        rows = self._all(sql("kyosai/base", "list_unit_holders"), (guild_id,))
        players = [(r["user_id"], r["units"]) for r in rows]
        if not with_house:
            return players
        house = self._scalar(sql("kyosai/base", "select_house_units"), (guild_id,))
        return [(kyosai.HOUSE, house), *players] if house and house > 0 else players

    def units_of_for(self, guild_id: int, user_id: int) -> int:
        if user_id == kyosai.HOUSE:
            v = self._scalar(sql("kyosai/base", "select_house_units"), (guild_id,))
            return v if v is not None else 0
        v = self._scalar(sql("kyosai/base", "select_units"), (guild_id, user_id))
        return v if v is not None else 0

    def locked_units_of_for(self, guild_id: int, user_id: int) -> int:
        """その人の進行中の売り入札（side='sell' かつ status='active'）の譲渡ロック口数の合計（#239）。

        所有権は本人のままなので units は減らないが、譲渡できるのはこの分を引いた口数だけ。
        """
        v = self._scalar(
            "SELECT COALESCE(SUM(locked_units), 0) FROM kyosai_offer_bids "
            "WHERE guild_id=? AND bidder=? AND side='sell' AND status='active'",
            (guild_id, user_id),
        )
        return v if v is not None else 0

    def transferable_units_of_for(self, guild_id: int, user_id: int) -> int:
        """譲渡可能口数 = max(0, 保有口数 H − locked)。他枠への売却・売りオファーの実効/約定・気配板売り側・
        売り競り精算時の保有判定・別逆競りへの新規売り入札はすべてこの口数で行い、同じ口の二重売りを防ぐ（#239）。"""
        return max(0, self.units_of_for(guild_id, user_id) - self.locked_units_of_for(guild_id, user_id))

    def _move_units_for(self, guild_id: int, src: int, dst: int, units: int, now: float) -> None:
        if src == kyosai.HOUSE:
            self._ensure_state_for(guild_id)
            self._conn.execute(sql("kyosai/base", "decrease_house_units"), (units, guild_id))
        else:
            self._conn.execute(sql("kyosai/base", "decrease_units"), (units, guild_id, src))
        if dst == kyosai.HOUSE:
            self._ensure_state_for(guild_id)
            self._conn.execute(sql("kyosai/base", "increase_house_units"), (units, guild_id))
        else:
            self._conn.execute(
                sql("kyosai/base", "upsert_units_add"),
                (guild_id, dst, units),
            )

    def _refund_bids_on_seller_frames(self, guild_id: int, user_id: int, now: float) -> None:
        # active と同様に standby（返金済み補欠）入札も cancelled にする（#255。escrow=0 なので返金は発生しない）
        rows = self._all(
            "SELECT b.id, b.board_frame_id, b.bidder, b.escrow, b.status "
            "FROM kyosai_offer_bids b "
            "JOIN kyosai_offer_frames f ON f.id = b.board_frame_id "
            "WHERE b.guild_id=? AND b.status IN ('active', 'standby') AND f.guild_id=? AND f.seller=? AND f.status='active' "
            "ORDER BY b.id",
            (guild_id, guild_id, user_id),
        )
        for r in rows:
            # #239: 売り入札（side='sell'）は escrow=0 なので返金はないが、譲渡ロックは必ず解除する
            self._conn.execute(
                "UPDATE kyosai_offer_bids SET status='cancelled', settled_at=?, locked_units=0 WHERE id=?",
                (now, r["id"]),
            )
            if r["escrow"] > 0:
                self._account.ensure(guild_id, r["bidder"])
                self._account.apply(
                    guild_id,
                    r["bidder"],
                    r["escrow"],
                    "共済:オファー競りの入札の返金（出品取消）",
                    kind="kyosai_auction_refund",
                )
            self._note.note_for(
                guild_id,
                r["bidder"],
                "kyosai_offer_auction_cancelled",
                frame_id=r["board_frame_id"],
                refund=r["escrow"],
                standby=r["status"] == "standby",
            )

    def cancel_offer_frames_for(self, guild_id: int, user_id: int, now: float) -> int:
        """その人の有効なオファー枠（と競り入札の預かり金）をすべて取り消す（破産・強制執行・休眠回収）。取消件数を返す。"""
        self._refund_bids_on_seller_frames(guild_id, user_id, now)
        cur = self._conn.execute(
            "UPDATE kyosai_offer_frames SET status='deleted' WHERE guild_id=? AND seller=? AND status='active'",
            (guild_id, user_id),
        )
        return cur.rowcount

    def recover_units_for(self, guild_id: int, user_id: int, now: float) -> int:
        """その人の口を、すべて帝愛の持ち口へ回収し、全オファー枠を取り消す（破産・休眠）。回収した口数を返す。"""
        if user_id != kyosai.HOUSE:
            self.cancel_offer_frames_for(guild_id, user_id, now)
        units = self.units_of_for(guild_id, user_id)
        if units > 0 and user_id != kyosai.HOUSE:
            self.bank_sync(guild_id, now)
            self._move_units_for(guild_id, user_id, kyosai.HOUSE, units, now)
        return units

    # 取引停止時の引き戻し（破産猶予入り・自己破産。#25 と同型の逃避をふさぐ）

    def prepare(self, guild_id: int, user_id: int, now: float) -> None:
        self._kyosai_pull_back_for(guild_id, user_id, now)

    def on_grace_enter(self, guild_id: int, user_id: int, now: float) -> None:
        self._kyosai_pull_back_for(guild_id, user_id, now)

    def _kyosai_pull_back_for(self, guild_id: int, user_id: int, now: float) -> int:
        """進行中の競りの入札（active と standby 両方。#255）と、出品中の全オファー枠を取り消す。引き戻した件数を返す。"""
        pulled = self.cancel_offer_frames_for(guild_id, user_id, now)
        for row in self._all(sql("kyosai/base", "list_open_top_bidder_auctions"), (guild_id, user_id)):
            if row["top_bid"] > 0:
                self._account.ensure(guild_id, user_id)
                self._account.apply(
                    guild_id, user_id, row["top_bid"], "共済:競りの入札の返金（取引停止）", kind="kyosai_auction_refund"
                )
            self._conn.execute(sql("kyosai/base", "reset_top_bid"), (row["id"],))
            pulled += 1
        for row in self._all(
            "SELECT id, escrow, side, locked_units FROM kyosai_offer_bids "
            "WHERE guild_id=? AND bidder=? AND status IN ('active', 'standby') ORDER BY id",
            (guild_id, user_id),
        ):
            # #239: 売り入札（side='sell'。逆競りへの入札）も同様に取り消して譲渡ロックを解除する
            # （target=user の逆競りを使った破産直前の資産逃避を塞ぐため。全保有口数 H はこのあと通常どおり回収される）
            self._conn.execute(
                "UPDATE kyosai_offer_bids SET status='cancelled', settled_at=?, locked_units=0 WHERE id=?",
                (now, row["id"]),
            )
            if row["escrow"] > 0:
                self._account.ensure(guild_id, user_id)
                self._account.apply(
                    guild_id,
                    user_id,
                    row["escrow"],
                    "共済:オファー競りの入札の返金（取引停止）",
                    kind="kyosai_auction_refund",
                )
            pulled += 1
        return pulled

    def _ensure_state_for(self, guild_id: int) -> None:
        self._conn.execute(sql("kyosai/base", "ensure_state"), (guild_id,))

    def bank_sync(self, guild_id: int, now: float) -> None:
        self._bank.bank_sync_for(guild_id, now)
        self._ensure_state_for(guild_id)
        self._ensure_supply_for(guild_id)

    def _ensure_supply_for(self, guild_id: int) -> None:
        """口がまだ1つもないサーバーでは、総口数をすべて帝愛の持ち口として用意する（競りで売り出す。#93）。"""
        house = self._scalar(sql("kyosai/base", "select_house_units"), (guild_id,)) or 0
        circ = self._scalar(sql("kyosai/base", "sum_circulating_units"), (guild_id,)) or 0
        if house + circ <= 0:
            self._conn.execute(sql("kyosai/base", "set_house_units"), (kyosai.TOTAL_UNITS, guild_id))

    def _gate_locked_for(self, guild_id: int, now: float) -> bool:
        _, _, _, _, core_ratio = self._bank.kyosai_reserve_snapshot_for(guild_id, now)
        debtors = self._scalar(sql("kyosai/base", "count_grace_debtors"), (guild_id,))
        return kyosai.gate_locked(core_ratio, debtors)
