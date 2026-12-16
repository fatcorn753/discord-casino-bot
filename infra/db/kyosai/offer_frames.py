"""オファー枠（Composite パターン）の作成・編集・削除・失効とペア上限（#193）。購入・売却・交差の約定は offers.py。"""

from domain import kyosai, p2p, teiai
from domain.errors import Failure, Outcome, fail
from domain.ports.contracts import (
    KyosaiOfferBidRow,
    KyosaiOfferFrameRow,
    OfferFrame,
    OfferSide,
    OfferTarget,
)
from infra.db.sql_loader import sql

from .base import DAY
from .daily import KyosaiRepo as Base


def _subtree_ids(frame: OfferFrame) -> set[int]:
    ids = {frame.id}
    for child in frame.children:
        ids.update(_subtree_ids(child))
    return ids


class KyosaiRepo(Base):
    def _expire_offer_frames_for(self, guild_id: int, now: float) -> int:
        """期限切れの枠（および配下の子枠）をまとめて expired に更新する（精算待ちの競り盤とその祖先は除く）。"""
        rows = self._all(
            "WITH RECURSIVE "
            "protected(id, parent_id) AS ("
            "SELECT f.id, f.parent_id FROM kyosai_offer_frames f "
            "LEFT JOIN kyosai_offer_frames p ON p.id = f.parent_id "
            "WHERE f.guild_id=? AND f.status='active' AND f.auction=1 "
            "AND (f.parent_id IS NULL OR COALESCE(p.auction, 0)=0 OR p.status!='active') "
            "UNION ALL "
            "SELECT anc.id, anc.parent_id FROM kyosai_offer_frames anc "
            "JOIN protected pr ON pr.parent_id = anc.id WHERE anc.status='active'"
            "), "
            "dead(id) AS ("
            "SELECT id FROM kyosai_offer_frames WHERE guild_id=? AND status='active' AND expiration<=? "
            "UNION ALL "
            "SELECT c.id FROM kyosai_offer_frames c JOIN dead d ON c.parent_id = d.id WHERE c.status='active'"
            ") "
            "SELECT DISTINCT id FROM dead WHERE id NOT IN (SELECT id FROM protected)",
            (guild_id, guild_id, now),
        )
        ids = [r["id"] for r in rows]
        if not ids:
            return 0
        placeholders = ",".join("?" * len(ids))
        self._conn.execute(
            f"UPDATE kyosai_offer_frames SET status='expired' WHERE id IN ({placeholders})",
            ids,
        )
        return len(ids)

    def kyosai_expire_offer_frames(self, now: float) -> int:
        with self._db.tx():
            return self._expire_offer_frames_for(self._g(), now)

    def _is_katagi_for(self, guild_id: int, user_id: int, now: float) -> bool:
        return (
            self._status_reader.status_for(guild_id, user_id, now) == teiai.KATAGI
            and self._account.debt(guild_id, user_id) == 0
        )

    def _pair_total_for(self, guild_id: int, seller: int, buyer: int, now: float) -> int:
        """支払う側 buyer から受取側 seller への、24時間の取引額の合計（方向別）。P2P の取引と共済オファー購入を合算する。"""
        kyosai_sum = self._scalar(
            sql("kyosai/offers", "sum_pair_kyosai_volume"),
            (guild_id, now - DAY, seller, buyer),
        )
        market_sum = self._scalar(
            sql("kyosai/offers", "sum_pair_market_volume"),
            (guild_id, now - DAY, seller, buyer),
        )
        return kyosai_sum + market_sum

    def _pair_limit_for(self, guild_id: int, buyer: int, now: float) -> int:
        """支払う側（買い手）の運転資本から求める、この相手への24時間の支払い上限。"""
        return p2p.pair_daily_limit_for(self._working_capital_reader(guild_id, buyer, now))

    def _seller_frame_lookup(
        self, guild_id: int, seller: int, side: str = kyosai.SIDE_SELL
    ) -> tuple[dict[int, int | None], dict[int, int]]:
        """(親マップ, 各枠の side 側の残り上限)。None（親委譲）の枠は総口数を上限として扱う。

        - side='sell'（売り競り盤）: min_delta がある枠の net_delta − min_delta（band_abs は H − H_min。#302）
        - side='buy'（逆競り盤。#239）: max_delta がある枠の max_delta − net_delta（band_abs は H_max − H。#302）
        """
        rows = self._all(
            "SELECT id, parent_id, min_delta, max_delta, net_delta, side FROM kyosai_offer_frames WHERE guild_id=? AND seller=?",
            (guild_id, seller),
        )
        parent_map = {int(r["id"]): (int(r["parent_id"]) if r["parent_id"] is not None else None) for r in rows}
        has_band_abs = any(r["side"] == "band_abs" for r in rows)
        seller_holdings = self.units_of_for(guild_id, seller) if has_band_abs else 0
        if side == kyosai.SIDE_BUY:
            node_caps = {
                int(r["id"]): (
                    int(r["max_delta"]) - seller_holdings
                    if r["side"] == "band_abs" and r["max_delta"] is not None
                    else (kyosai.TOTAL_UNITS if r["max_delta"] is None else int(r["max_delta"]) - int(r["net_delta"]))
                )
                for r in rows
            }
        else:
            node_caps = {
                int(r["id"]): (
                    seller_holdings - int(r["min_delta"])
                    if r["side"] == "band_abs" and r["min_delta"] is not None
                    else (kyosai.TOTAL_UNITS if r["min_delta"] is None else int(r["net_delta"]) - int(r["min_delta"]))
                )
                for r in rows
            }
        return parent_map, node_caps

    def _active_sell_bids_for_board(self, guild_id: int, board_id: int) -> list[KyosaiOfferBidRow]:
        """逆競り盤（buy 枠の競り）上の active 売り入札。気配板では安い順（unit_price ASC, id ASC）で並ぶ（#239）。"""
        return self._all(
            "SELECT * FROM kyosai_offer_bids WHERE guild_id=? AND board_frame_id=? AND side='sell' AND status='active' "
            "ORDER BY unit_price ASC, id ASC",
            (guild_id, board_id),
        )

    def _seller_forest_for(self, guild_id: int, seller: int, now: float) -> list[OfferFrame]:
        rows: list[KyosaiOfferFrameRow] = self._all(
            "SELECT * FROM kyosai_offer_frames "
            "WHERE guild_id=? AND seller=? AND status='active' AND expiration>? ORDER BY id",
            (guild_id, seller, now),
        )
        return kyosai.build_offer_forest(rows, now)

    def _seller_forest_all_for(self, guild_id: int, seller: int) -> list[OfferFrame]:
        rows: list[KyosaiOfferFrameRow] = self._all(
            "SELECT * FROM kyosai_offer_frames WHERE guild_id=? AND seller=? AND status='active' ORDER BY id",
            (guild_id, seller),
        )
        return kyosai.build_offer_forest_all(rows)

    def _active_bid_boards_for(self, guild_id: int, seller: int) -> set[int]:
        rows = self._all(
            "SELECT DISTINCT b.board_frame_id "
            "FROM kyosai_offer_bids b "
            "JOIN kyosai_offer_frames f ON f.id = b.board_frame_id "
            "WHERE b.guild_id=? AND b.status='active' AND f.guild_id=? AND f.seller=? AND f.status='active'",
            (guild_id, guild_id, seller),
        )
        return {int(r["board_frame_id"]) for r in rows}

    def _frame_locked_by_bids_for(self, guild_id: int, seller: int, frame_id: int) -> bool:
        boards = self._active_bid_boards_for(guild_id, seller)
        if not boards:
            return False
        chain = kyosai.find_frame_chain_any(self._seller_forest_all_for(guild_id, seller), frame_id)
        if chain is None:
            return False
        if chain[-1].auction:
            bc = kyosai.find_auction_board_chain(chain)
            if bc is not None and bc[-1].id in boards:
                return True
        return bool(_subtree_ids(chain[-1]) & boards)

    def _seller_active_count_for(self, guild_id: int, seller: int, now: float) -> int:
        return self._scalar(
            "SELECT COUNT(*) FROM kyosai_offer_frames "
            "WHERE guild_id=? AND seller=? AND status='active' AND expiration>?",
            (guild_id, seller, now),
        )

    def kyosai_offer_frame_create(
        self,
        seller: int,
        now: float,
        *,
        parent_id: int | None = None,
        min_delta: int | None = None,
        max_delta: int | None = None,
        unit_price: int | None = None,
        target: OfferTarget | None = None,
        expiration: float | None = None,
        auction: bool | None = None,
        side: OfferSide | None = None,
    ) -> Outcome[OfferFrame]:
        """新しいオファー枠（ルートまたは子枠）を作成する。保有口数も残高もロックしない。

        side は売り（既定）・買い・バンド・絶対バンド。sell / buy / band / band_abs は任意にネストできる。
        min_delta / max_delta は設定上限（売りは min_delta=-S、買いは max_delta=+B、バンドは [L, U]、
        絶対バンドは保有口数の絶対区間 [H_min, H_max]。#238）。
        作成時の保有口数チェックはせず、実効口数で動的に絞る。
        """
        with self._db.tx():
            gid = self._g()
            self.bank_sync(gid, now)
            self._expire_offer_frames_for(gid, now)
            if self._gate_locked_for(gid, now):
                return False, fail("kyosai_gate_locked")
            self._account.ensure(gid, seller)
            if not self._is_katagi_for(gid, seller, now):
                return False, fail("kyosai_katagi_only")
            if self._seller_active_count_for(gid, seller, now) >= kyosai.OFFER_MAX_FRAMES_PER_USER:
                return False, fail("kyosai_frame_max_active", max=kyosai.OFFER_MAX_FRAMES_PER_USER)
            seller_units = self.units_of_for(gid, seller)
            seller_cash = self._account.raw_balance(gid, seller)
            parent_chain = None
            if parent_id is not None:
                parent_chain = kyosai.find_frame_chain(self._seller_forest_for(gid, seller, now), parent_id, now)
                if parent_chain is None:
                    return False, fail("kyosai_frame_not_found")
            ok, spec = kyosai.resolve_offer_frame_spec(
                seller=seller,
                seller_units=seller_units,
                seller_cash=seller_cash,
                now=now,
                parent_chain=parent_chain,
                min_delta=min_delta,
                max_delta=max_delta,
                unit_price=unit_price,
                target=target,
                expiration=expiration,
                auction=auction,
                max_unit_price=None,  # 単価の固定上限は設けない（約定・入札時に支払う側の動的上限で見る）
                side=side,
            )
            if not ok or isinstance(spec, Failure):
                assert isinstance(spec, Failure)
                return False, spec
            cur = self._conn.execute(
                "INSERT INTO kyosai_offer_frames "
                "(guild_id, seller, parent_id, min_delta, max_delta, net_delta, unit_price, target_kind, "
                "target_user_id, expiration, created_at, auction, side) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    gid,
                    seller,
                    parent_id,
                    spec.min_delta,
                    spec.max_delta,
                    spec.net_delta,
                    spec.unit_price,
                    spec.target.kind,
                    spec.target.user_id,
                    spec.expiration,
                    now,
                    1 if spec.auction else 0,
                    spec.side,
                ),
            )
            frame_id = cur.lastrowid
            assert frame_id is not None
            return True, OfferFrame(
                id=frame_id,
                seller=seller,
                min_delta=spec.min_delta,
                max_delta=spec.max_delta,
                net_delta=spec.net_delta,
                unit_price=spec.unit_price,
                target=spec.target,
                expiration=spec.expiration,
                parent_id=parent_id,
                children=(),
                auction=spec.auction,
                side=spec.side,
            )

    def _adding_auction_to_bidded_board(
        self, guild_id: int, seller: int, chain: list[OfferFrame], new_auction: bool
    ) -> bool:
        frame = chain[-1]
        if not new_auction or frame.auction or len(chain) <= 1:
            return False
        parent_board = kyosai.find_auction_board_chain(chain[:-1])
        if parent_board is None:
            return False
        return parent_board[-1].id in self._active_bid_boards_for(guild_id, seller)

    def kyosai_offer_frame_edit(
        self,
        seller: int,
        frame_id: int,
        now: float,
        *,
        min_delta: int | None = None,
        max_delta: int | None = None,
        unit_price: int | None = None,
        target: OfferTarget | None = None,
        expiration: float | None = None,
        auction: bool | None = None,
    ) -> Outcome[OfferFrame]:
        """既存オファー枠を編集する。net_delta は維持し、入力は設定上限（残口数ではない）。親の期限を縮めた場合は子孫の期限も再帰的に丸める。"""
        with self._db.tx():
            gid = self._g()
            self.bank_sync(gid, now)
            self._expire_offer_frames_for(gid, now)
            if self._gate_locked_for(gid, now):
                return False, fail("kyosai_gate_locked")
            self._account.ensure(gid, seller)
            if not self._is_katagi_for(gid, seller, now):
                return False, fail("kyosai_katagi_only")
            chain = kyosai.find_frame_chain(self._seller_forest_for(gid, seller, now), frame_id, now)
            if chain is None:
                return False, fail("kyosai_frame_not_found")
            if self._frame_locked_by_bids_for(gid, seller, frame_id):
                return False, fail("kyosai_frame_has_bids")
            frame = chain[-1]
            parent_chain = chain[:-1] if len(chain) > 1 else None
            ok, spec = kyosai.resolve_offer_frame_edit(
                frame=frame,
                parent_chain=parent_chain,
                seller=seller,
                now=now,
                min_delta=min_delta,
                max_delta=max_delta,
                unit_price=unit_price,
                target=target,
                expiration=expiration,
                auction=auction,
                max_unit_price=None,  # 単価の固定上限は設けない（約定・入札時に支払う側の動的上限で見る）
            )
            if not ok or isinstance(spec, Failure):
                assert isinstance(spec, Failure)
                return False, spec
            if self._adding_auction_to_bidded_board(gid, seller, chain, spec.auction):
                return False, fail("kyosai_frame_has_bids")
            self._conn.execute(
                "UPDATE kyosai_offer_frames "
                "SET min_delta=?, max_delta=?, unit_price=?, target_kind=?, target_user_id=?, expiration=?, auction=? "
                "WHERE id=?",
                (
                    spec.min_delta,
                    spec.max_delta,
                    spec.unit_price,
                    spec.target.kind,
                    spec.target.user_id,
                    spec.expiration,
                    1 if spec.auction else 0,
                    frame_id,
                ),
            )
            if spec.expiration < frame.expiration:
                self._clamp_descendant_expirations(frame_id, spec.expiration)
            updated = kyosai.find_frame_chain(self._seller_forest_for(gid, seller, now), frame_id, now)
            assert updated is not None
            return True, updated[-1]

    def _clamp_descendant_expirations(self, root_id: int, max_exp: float) -> None:
        self._conn.execute(
            "WITH RECURSIVE sub(id) AS ("
            "SELECT id FROM kyosai_offer_frames WHERE parent_id=? AND status='active' "
            "UNION ALL "
            "SELECT c.id FROM kyosai_offer_frames c JOIN sub s ON c.parent_id = s.id WHERE c.status='active'"
            ") "
            "UPDATE kyosai_offer_frames SET expiration = MIN(expiration, ?) WHERE id IN (SELECT id FROM sub)",
            (root_id, max_exp),
        )

    def kyosai_offer_frame_delete(self, seller: int, frame_id: int, now: float) -> Outcome[int]:
        """オファー枠（配下の子孫すべてを含む）を手動削除する。削除した枠数を返す。"""
        with self._db.tx():
            gid = self._g()
            self._expire_offer_frames_for(gid, now)
            exists = self._one(
                "SELECT 1 FROM kyosai_offer_frames WHERE id=? AND guild_id=? AND seller=? AND status='active'",
                (frame_id, gid, seller),
            )
            if exists is None:
                return False, fail("kyosai_frame_not_found")
            if self._frame_locked_by_bids_for(gid, seller, frame_id):
                return False, fail("kyosai_frame_has_bids")
            rows = self._all(
                "WITH RECURSIVE sub(id) AS ("
                "SELECT id FROM kyosai_offer_frames WHERE id=? AND guild_id=? AND seller=? AND status='active' "
                "UNION ALL "
                "SELECT c.id FROM kyosai_offer_frames c JOIN sub s ON c.parent_id = s.id WHERE c.status='active'"
                ") SELECT DISTINCT id FROM sub",
                (frame_id, gid, seller),
            )
            ids = [r["id"] for r in rows]
            placeholders = ",".join("?" * len(ids))
            self._conn.execute(
                f"UPDATE kyosai_offer_frames SET status='deleted' WHERE id IN ({placeholders})",
                ids,
            )
            return True, len(ids)

    def kyosai_offer_frames_of(self, seller: int, now: float) -> list[OfferFrame]:
        with self._lock:
            return self._seller_forest_for(self._g(), seller, now)
