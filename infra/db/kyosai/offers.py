"""オファー枠（Composite パターン）の作成・編集・削除・失効・分割購入とペア上限（#193）。"""

from collections.abc import Sequence

from domain import kyosai, p2p, teiai
from domain.errors import Failure, Outcome, fail
from domain.ports.contracts import (
    KyosaiBuyableOffer,
    KyosaiDepthQuote,
    KyosaiOfferBidRow,
    KyosaiOfferBidSummary,
    KyosaiOfferFill,
    KyosaiOfferFrameRow,
    KyosaiOfferPurchaseResult,
    KyosaiSellableOffer,
    OfferFrame,
    OfferSide,
    OfferTarget,
)
from infra.db.sql_loader import sql

from .base import DAY
from .daily import KyosaiRepo as Base


def _chain_ids_of(frame_id: int, parent_map: dict[int, int | None]) -> tuple[int, ...]:
    """枠 ID からルートまでの祖先チェーン（ルートを先頭にした ID の並び）。"""
    rev: list[int] = []
    cur: int | None = frame_id
    while cur is not None:
        rev.append(cur)
        cur = parent_map.get(cur)
    rev.reverse()
    return tuple(rev)


def _to_bid_inputs(
    rows: Sequence[KyosaiOfferBidRow], parent_map: dict[int, int | None]
) -> list[kyosai.AuctionBidInput]:
    return [
        kyosai.AuctionBidInput(
            bid_id=r["id"],
            bidder=r["bidder"],
            unit_price=r["unit_price"],
            units=r["units"],
            chain_ids=_chain_ids_of(r["entry_frame_id"], parent_map),
        )
        for r in rows
    ]


def _bid_summaries(rows: Sequence[KyosaiOfferBidRow], limit: int = 5) -> list[KyosaiOfferBidSummary]:
    return [
        {"id": r["id"], "bidder": r["bidder"], "unit_price": r["unit_price"], "units": r["units"]} for r in rows[:limit]
    ]


def _to_buyable(frame: OfferFrame, eff: int) -> KyosaiBuyableOffer:
    return {
        "id": frame.id,
        "seller": frame.seller,
        "min_delta": frame.min_delta,
        "max_delta": frame.max_delta,
        "net_delta": frame.net_delta,
        "effective_units": eff,
        "unit_price": frame.unit_price or 0,
        "target_kind": frame.target.kind,
        "target_user_id": frame.target.user_id,
        "expiration": frame.expiration,
        "auction": frame.auction,
        "board_id": None,
        "board_min_delta": frame.min_delta,
        "board_max_delta": frame.max_delta,
        "board_net_delta": frame.net_delta,
        "board_effective_units": eff,
        "board_expiration": frame.expiration,
        "buyout_of_id": None,
        "min_bid_unit_price": frame.unit_price or 0,
        "bid_count": 0,
        "top_bids": [],
    }


def _to_sellable(
    frame: OfferFrame,
    eff: int,
    *,
    auction: bool = False,
    board_id: int | None = None,
    buyout_of_id: int | None = None,
    max_ask_unit_price: int | None = None,
    bid_count: int = 0,
    top_bids: list | None = None,
) -> KyosaiSellableOffer:
    return {
        "id": frame.id,
        "buyer": frame.seller,
        "min_delta": frame.min_delta,
        "max_delta": frame.max_delta,
        "net_delta": frame.net_delta,
        "effective_units": eff,
        "unit_price": frame.unit_price or 0,
        "target_kind": frame.target.kind,
        "target_user_id": frame.target.user_id,
        "expiration": frame.expiration,
        "auction": auction,
        "board_id": board_id,
        "buyout_of_id": buyout_of_id,
        "max_ask_unit_price": max_ask_unit_price,
        "bid_count": bid_count,
        "top_bids": top_bids or [],
    }


def _to_depth_quote(frame: OfferFrame, eff: int) -> KyosaiDepthQuote:
    return {
        "frame_id": frame.id,
        "owner": frame.seller,
        "side": frame.side,
        "unit_price": frame.unit_price or 0,
        "units": eff,
    }


_PUBLIC_VIEWER = -1  # 公開の枠だけを拾うための、だれでもない見る人

# 事後交差スキャン（#251）の対象エントリ: (枠, 実効口数, ルートからの祖先チェーン)
_PostCrossEntry = tuple[OfferFrame, int, list[OfferFrame]]
# (売りエントリ, 買いエントリ, 幾何平均の約定単価)
_PostCrossPair = tuple[_PostCrossEntry, _PostCrossEntry, int]


def _public_fixed_entries(
    forest: list[OfferFrame],
    owner_units: int,
    owner_cash: int | None,
    now: float,
    *,
    physical: bool = True,
    sell_holdings: int | None = None,
) -> list[tuple[OfferFrame, int]]:
    """半板に出る公開の定価末端枠と、祖先チェーンの区間と物理制約で縮めた実効口数（競り盤・即決バイアウトを除く。0 口は除く）。

    対象オーナーの全有効枠（side フィルタなし）から森を作り、collect_available_offers が末端枠を拾う。
    交差の自動約定と気配板（#252）が、同じ「公開の定価」の範囲を見るように、ここで1か所に決める。
    sell_holdings は売り側実効口数を絞る譲渡可能口数（#239: ロック中の口は売り気配にも実効にも出ない）。
    """
    out: list[tuple[OfferFrame, int]] = []
    for root in forest:
        for entry in root.collect_available_offers(
            _PUBLIC_VIEWER,
            owner_units,
            now,
            total_units=kyosai.TOTAL_UNITS,
            owner_cash=owner_cash,
            physical=physical,
            sell_holdings=sell_holdings,
        ):
            frame = entry.frame
            if entry.board is None and entry.buyout_of is None and frame.target.kind == kyosai.TARGET_PUBLIC:
                out.append((frame, entry.effective_units))
    return out


def _public_fixed_leaves(forest: list[OfferFrame], now: float) -> list[OfferFrame]:
    """半板に出る公開の定価末端枠（競り盤・即決バイアウトを除く。保有口数・残高では絞らない）。交差の自動約定の対象。"""
    return [frame for frame, _ in _public_fixed_entries(forest, kyosai.TOTAL_UNITS, None, now, physical=False)]


def _buy_entries(
    forest: list[OfferFrame], viewer: int, owner_units: int, owner_cash: int, now: float
) -> list[tuple[OfferFrame, int, OfferFrame | None, OfferFrame | None]]:
    """買いオファーの森から、viewer に見える買い枠の提示エントリを (枠, 実効口数, 盤, バイアウト親) つきで拾う。

    - 定価の買い末端枠: (frame, eff, None, buyout_of)。実効 0 は除く
    - 逆競り枠（buy 枠の auction=True。#239）: (frame, eff, board, None)。盤が自分自身なら board=frame。
      #239 Phase B では band 競り盤（side='band' の auction 親）の買い競り子も board=band でここに載る
    """
    out: list[tuple[OfferFrame, int, OfferFrame | None, OfferFrame | None]] = []
    for root in forest:
        for entry in root.collect_available_offers(
            viewer, owner_units, now, total_units=kyosai.TOTAL_UNITS, owner_cash=owner_cash
        ):
            frame = entry.frame
            if frame.side != kyosai.SIDE_BUY or entry.effective_units <= 0:
                continue
            if entry.board is None:
                out.append((frame, entry.effective_units, None, entry.buyout_of))
            elif entry.board.side in (kyosai.SIDE_BUY, kyosai.SIDE_BAND):
                out.append(
                    (frame, entry.effective_units, entry.board, None)
                )  # 逆競り盤（#239）または band 競り盤（#239 Phase B）
    return out


def _has_auction_descendant(frame: OfferFrame) -> bool:
    """frame の子孫（自身を除く）に auction=True の枠が 1 つでもあれば True。"""
    return any(c.auction or _has_auction_descendant(c) for c in frame.children)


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

        - side='sell'（売り競り盤）: min_delta がある枠の net_delta − min_delta（売り残）
        - side='buy'（逆競り盤。#239）: max_delta がある枠の max_delta − net_delta（買い残）
        """
        rows = self._all(
            "SELECT id, parent_id, min_delta, max_delta, net_delta, side FROM kyosai_offer_frames WHERE guild_id=? AND seller=?",
            (guild_id, seller),
        )
        parent_map = {int(r["id"]): (int(r["parent_id"]) if r["parent_id"] is not None else None) for r in rows}
        if side == kyosai.SIDE_BUY:
            node_caps = {
                int(r["id"]): (
                    kyosai.TOTAL_UNITS
                    if r["side"] == "band_abs" or r["max_delta"] is None
                    else int(r["max_delta"]) - int(r["net_delta"])
                )
                for r in rows
            }
        else:
            node_caps = {
                int(r["id"]): (
                    kyosai.TOTAL_UNITS
                    if r["side"] == "band_abs" or r["min_delta"] is None
                    else int(r["net_delta"]) - int(r["min_delta"])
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
            if spec.side == kyosai.SIDE_BAND_ABS and _has_auction_descendant(frame):
                # 絶対バンドを祖先に持つ競りは非単調になるため一時ガード（#238）。既存競り子孫を持つ枠の band_abs 化もここで弾く
                return False, fail("kyosai_band_abs_no_auction")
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

    def _collect_seller_buyable(
        self,
        guild_id: int,
        seller: int,
        rows: list[KyosaiOfferFrameRow],
        buyer: int,
        now: float,
    ) -> list[KyosaiBuyableOffer]:
        seller_units = self.units_of_for(guild_id, seller)
        if seller_units <= 0:
            return []
        # #239: 売り側の実効口数は譲渡可能口数（保有 − 売り入札のロック）で絞る
        seller_sellable = self.transferable_units_of_for(guild_id, seller)
        out: list[KyosaiBuyableOffer] = []
        for root in kyosai.build_offer_forest(rows, now):
            for entry in root.collect_available_offers(
                buyer, seller_units, now, total_units=kyosai.TOTAL_UNITS, sell_holdings=seller_sellable
            ):
                if entry.board is None and entry.frame.side == kyosai.SIDE_SELL:
                    out.append(_to_buyable(entry.frame, entry.effective_units))
        return out

    def kyosai_buyable_offers(self, buyer: int, now: float) -> list[KyosaiBuyableOffer]:
        """買い手 buyer が購入・入札可能な売りオファーの一覧を返す（中間ノード・残0は除く）。

        対象オーナーの全有効枠（side フィルタなし）から森を作り、collect_available_offers が売り末端枠を拾う。
        公開枠・個人宛て枠を合算して完全に単価の安い順（同単価は id 昇順）で並べる（#237）。
        """
        with self._lock:
            gid = self._g()
            rows: list[KyosaiOfferFrameRow] = self._all(
                "SELECT * FROM kyosai_offer_frames "
                "WHERE guild_id=? AND seller!=? AND status='active' AND expiration>? ORDER BY id",
                (gid, buyer, now),
            )
            by_seller: dict[int, list[KyosaiOfferFrameRow]] = {}
            for r in rows:
                by_seller.setdefault(r["seller"], []).append(r)
            offers: list[KyosaiBuyableOffer] = []
            for seller, seller_rows in by_seller.items():
                offers.extend(self._collect_seller_buyable(gid, seller, seller_rows, buyer, now))
            offers.sort(key=lambda o: (o["unit_price"], o["id"]))
            return offers

    def kyosai_offer_buy(self, buyer: int, frame_id: int, units: int, now: float) -> Outcome[KyosaiOfferPurchaseResult]:
        """末端定価の売りオファー枠から指定口数を分割購入する。"""
        if units <= 0:
            return False, fail("kyosai_bad_units")
        with self._db.tx():
            gid = self._g()
            self.bank_sync(gid, now)
            self._expire_offer_frames_for(gid, now)
            if self._gate_locked_for(gid, now):
                return False, fail("kyosai_gate_locked")
            self._account.ensure(gid, buyer)
            if not self._is_katagi_for(gid, buyer, now):
                return False, fail("kyosai_katagi_only")
            row = self._one(
                "SELECT seller FROM kyosai_offer_frames WHERE id=? AND guild_id=? AND status='active' AND expiration>?",
                (frame_id, gid, now),
            )
            if row is None:
                return False, fail("kyosai_frame_not_found")
            seller = int(row["seller"])
            if seller == buyer:
                return False, fail("kyosai_bad_buyer")
            chain = kyosai.find_frame_chain(self._seller_forest_for(gid, seller, now), frame_id, now)
            if chain is None:
                return False, fail("kyosai_frame_not_found")
            frame = chain[-1]
            if frame.side != kyosai.SIDE_SELL:
                return False, fail("kyosai_frame_not_found")
            if frame.auction:
                return False, fail("kyosai_frame_is_auction")
            if not frame.is_leaf(now) or bool(_subtree_ids(frame) & self._active_bid_boards_for(gid, seller)):
                return False, fail("kyosai_frame_not_leaf")
            if not frame.visible_to(buyer):
                return False, fail("kyosai_frame_not_found")
            # #239: 売り手の実効売り口数は譲渡可能口数（保有 − ロック）で計算する
            eff = kyosai.effective_sell_units(chain, self.transferable_units_of_for(gid, seller))
            if eff <= 0:
                return False, fail("kyosai_frame_sold_out")
            if units > eff:
                return False, fail("kyosai_frame_buy_limit", max_units=eff)
            return self._execute_offer_purchase(gid, buyer, chain, eff, units, now)

    def _execute_offer_purchase(
        self,
        gid: int,
        buyer: int,
        chain: list[OfferFrame],
        eff: int,
        units: int,
        now: float,
    ) -> Outcome[KyosaiOfferPurchaseResult]:
        frame = chain[-1]
        price = frame.unit_price or 0
        total = units * price
        bal = self._account.raw_balance(gid, buyer)
        if bal < total:
            return False, fail("insufficient_balance_need", need=total, balance=bal)
        used = self._pair_total_for(gid, frame.seller, buyer, now)
        limit = self._pair_limit_for(gid, buyer, now)
        if used + total > limit:
            return False, fail("p2p_pair_limit", limit=limit, used=used, amount=total)
        total, fee = self._settle_fill_for(
            gid,
            seller=frame.seller,
            buyer=buyer,
            units=units,
            unit_price=price,
            chains=(chain,),
            trade_frame_id=frame.id,
            now=now,
        )
        self._post_cross_scan_for(gid, now)  # 口の移動で復活した待機枠の事後交差を拾う（#251）
        return True, {
            "frame_id": frame.id,
            "seller": frame.seller,
            "buyer": buyer,
            "units": units,
            "unit_price": price,
            "total": total,
            "fee": fee,
            "remaining_effective_units": eff - units,
        }

    def _settle_fill_for(
        self,
        gid: int,
        *,
        seller: int,
        buyer: int,
        units: int,
        unit_price: int,
        chains: tuple[list[OfferFrame], ...],
        trade_frame_id: int,
        now: float,
    ) -> tuple[int, int]:
        """1件の約定を精算する（代金・手数料・口の移動・枠の残口数・取引記録）。検証は呼ぶ側で済ませる。(総額, 手数料)。"""
        total = units * unit_price
        fee = p2p.fee_of(total)
        if total > 0:
            self._account.apply(gid, buyer, -total, "共済:口の購入", kind="kyosai_unit_buy")
            self._account.ensure(gid, seller)
            net = total - fee
            self._account.apply(gid, seller, net, "共済:口の売却", income=net, kind="kyosai_unit_sell")
            if fee > 0:
                self._bank.bank_income_for(gid, fee, now)
        self._move_units_for(gid, seller, buyer, units, now)
        for chain in chains:
            sign = -1 if chain[-1].side == kyosai.SIDE_SELL else 1  # 売り約定で net_delta -= k、買い約定で += k
            for node in chain:
                if node.side == kyosai.SIDE_BAND_ABS:
                    continue  # band_abs は net_delta の範囲ではなく保有口数 H を直接参照するため 0 のまま維持（#238）
                self._conn.execute(
                    "UPDATE kyosai_offer_frames SET net_delta = net_delta + ? WHERE id=?", (sign * units, node.id)
                )
        self._conn.execute(
            "INSERT INTO kyosai_offer_trades (guild_id, frame_id, seller, buyer, units, unit_price, total, fee, traded_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (gid, trade_frame_id, seller, buyer, units, unit_price, total, fee, now),
        )
        return total, fee

    # 買いオファー（#234）: 口を持つ人が、自分に見える買い枠へ売る

    def _buy_frame_effective_for(self, gid: int, chain: list[OfferFrame]) -> int:
        owner = chain[-1].seller
        return kyosai.effective_buy_units(
            chain, self.units_of_for(gid, owner), self._account.raw_balance(gid, owner), chain[-1].unit_price
        )

    def kyosai_sellable_offers(self, seller: int, now: float) -> list[KyosaiSellableOffer]:
        """口を持つ seller に見える買いオファーの一覧（売り手向けの半板）。口が 0 なら空。

        対象オーナーの全有効枠（side フィルタなし）から森を作り、collect_available_offers が買い末端枠を拾う。
        公開枠・個人宛て枠を合算して完全に単価の高い順（同単価は id 昇順）で並べる（#237。#239: 逆競り枠も
        買い提示上限単価（unit_price）の高い順で並ぶ）。
        買い手がカタギでない枠と、実効口数が 0 の枠は出さない。
        """
        with self._lock:
            gid = self._g()
            if self.units_of_for(gid, seller) <= 0:
                return []
            rows: list[KyosaiOfferFrameRow] = self._all(
                "SELECT * FROM kyosai_offer_frames "
                "WHERE guild_id=? AND seller!=? AND status='active' AND expiration>? ORDER BY id",
                (gid, seller, now),
            )
            by_buyer: dict[int, list[KyosaiOfferFrameRow]] = {}
            for r in rows:
                by_buyer.setdefault(r["seller"], []).append(r)
            offers: list[KyosaiSellableOffer] = []
            for buyer, buyer_rows in by_buyer.items():
                if not self._is_katagi_for(gid, buyer, now):
                    continue
                budget = self._account.raw_balance(gid, buyer)
                forest = kyosai.build_offer_forest(buyer_rows, now)
                parent_map, node_caps = self._seller_frame_lookup(gid, buyer, side=kyosai.SIDE_BUY)
                for frame, eff, board, buyout_of in _buy_entries(
                    forest, seller, self.units_of_for(gid, buyer), budget, now
                ):
                    if board is not None:
                        # 逆競り枠（#239）: 盤上の active 売り入札と、これ以上入れない最高希望売却単価を添える
                        bid_rows = self._active_sell_bids_for_board(gid, board.id)
                        entry_chain = _chain_ids_of(frame.id, parent_map)
                        max_ask = kyosai.max_required_ask_price(
                            frame.unit_price or 0, entry_chain, node_caps, _to_bid_inputs(bid_rows, parent_map)
                        )
                        offers.append(
                            _to_sellable(
                                frame,
                                eff,
                                auction=True,
                                board_id=board.id,
                                max_ask_unit_price=max_ask,
                                bid_count=len(bid_rows),
                                top_bids=_bid_summaries(bid_rows),
                            )
                        )
                    else:
                        offers.append(
                            _to_sellable(frame, eff, buyout_of_id=buyout_of.id if buyout_of is not None else None)
                        )
            offers.sort(key=lambda o: (-o["unit_price"], o["id"]))
            return offers

    def kyosai_depth_quotes(self, now: float) -> list[KyosaiDepthQuote]:
        """気配板（#252）に載せる、全員公開・定価・末端の枠と実効口数（特定ユーザー宛て・競り・子を持つ親は除く）。

        対象オーナーの全有効枠（side フィルタなし）から森を作るので、バンドの木の中の売り子・買い子も漏らさない。
        実効口数は半板と同じ: 売りは min(チェーンの売り区間, 出品者の保有口数)、
        買いは min(チェーンの買い区間, 総口数-保有口数, 買い手の残高 // 単価)。買い手がカタギでない買い枠と、実効口数 0 の枠は入れない。
        """
        with self._lock:
            gid = self._g()
            rows: list[KyosaiOfferFrameRow] = self._all(
                "SELECT * FROM kyosai_offer_frames WHERE guild_id=? AND status='active' AND expiration>? ORDER BY id",
                (gid, now),
            )
            by_owner: dict[int, list[KyosaiOfferFrameRow]] = {}
            for r in rows:
                by_owner.setdefault(r["seller"], []).append(r)
            quotes: list[KyosaiDepthQuote] = []
            for owner, owner_rows in by_owner.items():
                forest = kyosai.build_offer_forest(owner_rows, now)
                owner_units = self.units_of_for(gid, owner)
                owner_cash = self._account.raw_balance(gid, owner)
                katagi = self._is_katagi_for(gid, owner, now)
                # #239: 売り気配の実効口数は譲渡可能口数（保有 − ロック）で絞る
                for frame, eff in _public_fixed_entries(
                    forest, owner_units, owner_cash, now, sell_holdings=self.transferable_units_of_for(gid, owner)
                ):
                    if eff <= 0 or (frame.side == kyosai.SIDE_BUY and not katagi):
                        continue
                    quotes.append(_to_depth_quote(frame, eff))
            return quotes

    def kyosai_offer_sell(
        self, seller: int, frame_id: int, units: int, now: float
    ) -> Outcome[KyosaiOfferPurchaseResult]:
        """末端の買いオファー枠へ、指定口数を分割して売る（1〜min(実効口数, 自分の保有口数)）。"""
        if units <= 0:
            return False, fail("kyosai_bad_units")
        with self._db.tx():
            gid = self._g()
            self.bank_sync(gid, now)
            self._expire_offer_frames_for(gid, now)
            if self._gate_locked_for(gid, now):
                return False, fail("kyosai_gate_locked")
            self._account.ensure(gid, seller)
            if not self._is_katagi_for(gid, seller, now):
                return False, fail("kyosai_katagi_only")
            row = self._one(
                "SELECT seller FROM kyosai_offer_frames WHERE id=? AND guild_id=? AND status='active' AND expiration>?",
                (frame_id, gid, now),
            )
            if row is None:
                return False, fail("kyosai_frame_not_found")
            buyer = int(row["seller"])
            if buyer == seller:
                return False, fail("kyosai_bad_buyer")
            chain = kyosai.find_frame_chain(self._seller_forest_for(gid, buyer, now), frame_id, now)
            if chain is None or not chain[-1].visible_to(seller):
                return False, fail("kyosai_frame_not_found")
            frame = chain[-1]
            if frame.side != kyosai.SIDE_BUY:
                return False, fail("kyosai_frame_not_found")
            if not frame.is_leaf(now):
                return False, fail("kyosai_frame_not_leaf")
            # #239: 売れるのは譲渡可能口数（保有 − 売り入札のロック）まで。同じ口の二重売りを防ぐ
            have = self.transferable_units_of_for(gid, seller)
            if have <= 0:
                return False, fail("kyosai_no_units")
            eff = self._buy_frame_effective_for(gid, chain)
            if eff <= 0 or not self._is_katagi_for(gid, buyer, now):
                return False, fail("kyosai_buy_frame_exhausted")
            limit = min(eff, have)
            if units > limit:
                return False, fail("kyosai_frame_sell_limit", max_units=limit)
            price = frame.unit_price or 0
            total = units * price
            used = self._pair_total_for(gid, seller, buyer, now)
            limit = self._pair_limit_for(gid, buyer, now)
            if used + total > limit:
                # 売り手には相手（買い手）の上限額・運転資本を漏らさない専用エラーを返す
                return False, fail("p2p_pair_limit_counterparty")
            total, fee = self._settle_fill_for(
                gid,
                seller=seller,
                buyer=buyer,
                units=units,
                unit_price=price,
                chains=(chain,),
                trade_frame_id=frame.id,
                now=now,
            )
            self._note.note_for(
                gid,
                buyer,
                "kyosai_offer_bought",
                frame_id=frame.id,
                units=units,
                unit_price=price,
                total=total,
            )
            self._post_cross_scan_for(gid, now)  # 口と残高の移動で復活した待機枠の事後交差を拾う（#251）
            return True, {
                "frame_id": frame.id,
                "seller": seller,
                "buyer": buyer,
                "units": units,
                "unit_price": price,
                "total": total,
                "fee": fee,
                "remaining_effective_units": eff - units,
            }

    # 交差の自動約定（#234）: 公開の定価どうしで、買い単価 >= 売り単価になったら、先に出ていた枠の単価で約定させる

    def kyosai_offer_cross(self, owner: int, frame_id: int, now: float) -> list[KyosaiOfferFill]:
        """作成・編集した枠 frame_id が反対側の公開の定価枠と交差していれば、自動で約定させる。約定した分を返す。

        バンド（unit_price IS NULL）を作成・編集したときは何もしない。
        """
        with self._db.tx():
            gid = self._g()
            self.bank_sync(gid, now)
            self._expire_offer_frames_for(gid, now)
            if self._gate_locked_for(gid, now) or not self._is_katagi_for(gid, owner, now):
                return []
            forest = self._seller_forest_for(gid, owner, now)
            target = kyosai.find_frame_chain(forest, frame_id, now)
            if target is None or target[-1].unit_price is None:
                return []
            taker = next(
                (f for f in _public_fixed_leaves(forest, now) if f.id == frame_id),
                None,
            )
            if taker is None:
                return []
            fills: list[KyosaiOfferFill] = []
            for maker in self._crossing_makers_for(gid, taker, now):
                fill = self._fill_crossing_for(gid, taker, maker, now)
                if fill is not None:
                    fills.append(fill)
            # 即時交差（メイカー値）を優先処理したあと、その結果で別の待機枠が玉突き復活した場合のみ、
            # 事後交差スキャンが幾何平均（等対数リターン）で拾う（#251）
            fills.extend(self._post_cross_scan_for(gid, now))
            return fills

    def _crossing_makers_for(self, gid: int, taker: OfferFrame, now: float) -> list[OfferFrame]:
        """taker と交差する、ほかの人の公開の定価末端枠。約定させる順（買う側から見て有利な単価順、同じ単価は古い枠から）。

        対象オーナーの全有効枠（side フィルタなし）から森を作り、反対側の末端枠だけを拾う。
        """
        opposite = kyosai.SIDE_SELL if taker.side == kyosai.SIDE_BUY else kyosai.SIDE_BUY
        owners = self._all(
            "SELECT DISTINCT seller FROM kyosai_offer_frames "
            "WHERE guild_id=? AND seller!=? AND status='active' AND expiration>?",
            (gid, taker.seller, now),
        )
        makers: list[OfferFrame] = []
        for r in owners:
            for frame in _public_fixed_leaves(self._seller_forest_for(gid, int(r["seller"]), now), now):
                if frame.side != opposite or frame.unit_price is None or taker.unit_price is None:
                    continue
                buy_price, sell_price = (
                    (taker.unit_price, frame.unit_price)
                    if taker.side == kyosai.SIDE_BUY
                    else (frame.unit_price, taker.unit_price)
                )
                if kyosai.offers_cross(buy_price, sell_price):
                    makers.append(frame)
        if taker.side == kyosai.SIDE_BUY:
            makers.sort(key=lambda f: (f.unit_price or 0, f.id))
        else:
            makers.sort(key=lambda f: (-(f.unit_price or 0), f.id))
        return makers

    def _fill_crossing_for(self, gid: int, taker: OfferFrame, maker: OfferFrame, now: float) -> KyosaiOfferFill | None:
        """taker と maker を、いまの実効売り/買い口数・ペア上限の範囲で約定させる（できなければ None）。"""
        t_chain = kyosai.find_frame_chain(self._seller_forest_for(gid, taker.seller, now), taker.id, now)
        m_chain = kyosai.find_frame_chain(self._seller_forest_for(gid, maker.seller, now), maker.id, now)
        if t_chain is None or m_chain is None or not self._is_katagi_for(gid, maker.seller, now):
            return None
        sell_chain, buy_chain = (m_chain, t_chain) if taker.side == kyosai.SIDE_BUY else (t_chain, m_chain)
        seller, buyer = sell_chain[-1].seller, buy_chain[-1].seller
        price = maker.unit_price or 0
        units = kyosai.fill_units(
            # #239: 交差約定の売り側実効も譲渡可能口数で計算する
            sell_cap=kyosai.effective_sell_units(sell_chain, self.transferable_units_of_for(gid, seller)),
            buy_cap=kyosai.effective_buy_units(
                buy_chain,
                self.units_of_for(gid, buyer),
                self._account.raw_balance(gid, buyer),
                buy_chain[-1].unit_price,
            ),
            pair_room=self._pair_limit_for(gid, buyer, now) - self._pair_total_for(gid, seller, buyer, now),
            unit_price=price,
        )
        if units <= 0:
            return None
        total, fee = self._settle_fill_for(
            gid,
            seller=seller,
            buyer=buyer,
            units=units,
            unit_price=price,
            chains=(t_chain, m_chain),
            trade_frame_id=maker.id,
            now=now,
        )
        code = "kyosai_offer_bought" if maker.side == kyosai.SIDE_BUY else "kyosai_offer_sold"
        self._note.note_for(gid, maker.seller, code, frame_id=maker.id, units=units, unit_price=price, total=total)
        return {
            "maker_frame_id": maker.id,
            "taker_frame_id": taker.id,
            "seller": seller,
            "buyer": buyer,
            "units": units,
            "unit_price": price,
            "total": total,
            "fee": fee,
        }

    # 事後交差の自動約定（#251）: 外部イベントで実効口数が復活した公開定価の売り枠・買い枠が P_b >= P_s なら、
    # テイカー不在のため幾何平均（等対数リターン）単価で約定させる。毎分の tick と共済イベント直後にスキャンする

    def kyosai_post_cross_scan(self, now: float) -> list[KyosaiOfferFill]:
        """公開定価末端の売り枠と買い枠の事後交差（P_b >= P_s）をスキャンし、幾何平均単価で自動約定した分を返す（#251）。

        帝愛競り落札・他約定でのバンド回復・配当やカジノ等での残高増加で実効 0 口だった枠が目覚めて
        反対側の公開定価枠と交差した場合に拾う。手数料・ペア日次上限・カタギ・封鎖・自己約定禁止・
        双方へのお知らせ・祖先チェーンの net_delta 更新は即時交差と同じ。1回のスキャンの約定回数には上限がある。
        """
        with self._db.tx():
            gid = self._g()
            self.bank_sync(gid, now)
            self._expire_offer_frames_for(gid, now)
            if self._gate_locked_for(gid, now):
                return []
            return self._post_cross_scan_for(gid, now)

    def _post_cross_scan_for(self, gid: int, now: float) -> list[KyosaiOfferFill]:
        """事後交差スキャンの本体（外側のトランザクション内で呼ぶ）。約定した分を返す。"""
        self._expire_offer_frames_for(gid, now)
        if self._gate_locked_for(gid, now):
            return []
        fills: list[KyosaiOfferFill] = []
        for _ in range(kyosai.POST_CROSS_MAX_FILLS):  # 無限往復防止の安全弁（#251）
            pair = self._best_post_cross_pair_for(gid, now)
            if pair is None:
                break
            fill = self._fill_post_cross_for(gid, pair, now)
            if fill is None:
                break
            fills.append(fill)
        return fills

    def _public_fixed_entries_all_for(self, gid: int, now: float) -> list[_PostCrossEntry]:
        """全オーナーの公開定価末端枠と実効口数・祖先チェーン（実効 0 口・カタギでないオーナーの枠は除く。#251）。"""
        rows: list[KyosaiOfferFrameRow] = self._all(
            "SELECT * FROM kyosai_offer_frames WHERE guild_id=? AND status='active' AND expiration>? ORDER BY id",
            (gid, now),
        )
        by_owner: dict[int, list[KyosaiOfferFrameRow]] = {}
        for r in rows:
            by_owner.setdefault(r["seller"], []).append(r)
        out: list[_PostCrossEntry] = []
        for owner, owner_rows in by_owner.items():
            if not self._is_katagi_for(gid, owner, now):
                continue
            forest = kyosai.build_offer_forest(owner_rows, now)
            for frame, eff in _public_fixed_entries(
                forest, self.units_of_for(gid, owner), self._account.raw_balance(gid, owner), now
            ):
                if eff <= 0:
                    continue
                chain = kyosai.find_frame_chain(forest, frame.id, now)
                if chain is not None:
                    out.append((frame, eff, chain))
        return out

    def _best_post_cross_pair_for(self, gid: int, now: float) -> _PostCrossPair | None:
        """事後交差して約定できる最良ペアを返す。買い枠は単価高い順・売り枠は単価安い順（同単価は id ASC）。

        自己約定（同じオーナーの売り枠と買い枠）は除き、実効口数とペア上限の残りで 1 口も約定できないペアは飛ばす。
        """
        entries = self._public_fixed_entries_all_for(gid, now)
        buys = sorted(
            (e for e in entries if e[0].side == kyosai.SIDE_BUY),
            key=lambda e: (-(e[0].unit_price or 0), e[0].id),
        )
        sells = sorted(
            (e for e in entries if e[0].side == kyosai.SIDE_SELL),
            key=lambda e: (e[0].unit_price or 0, e[0].id),
        )
        for b_frame, b_eff, b_chain in buys:
            for s_frame, s_eff, s_chain in sells:
                if s_frame.seller == b_frame.seller:
                    continue
                buy_price, sell_price = b_frame.unit_price or 0, s_frame.unit_price or 0
                if not kyosai.offers_cross(buy_price, sell_price):
                    break  # 売りは安い順なので、これより高い売り単価では交差しない
                price = kyosai.geometric_cross_price(sell_price, buy_price)
                room = self._pair_limit_for(gid, b_frame.seller, now) - self._pair_total_for(
                    gid, s_frame.seller, b_frame.seller, now
                )
                if kyosai.fill_units(sell_cap=s_eff, buy_cap=b_eff, pair_room=room, unit_price=price) > 0:
                    return (s_frame, s_eff, s_chain), (b_frame, b_eff, b_chain), price
        return None

    def _fill_post_cross_for(self, gid: int, pair: _PostCrossPair, now: float) -> KyosaiOfferFill | None:
        """事後交差した売り枠と買い枠を幾何平均単価で約定させる（できなければ None）。双方へお知らせを送る。"""
        (s_frame, _s_eff, s_chain), (b_frame, _b_eff, b_chain), price = pair
        seller, buyer = s_frame.seller, b_frame.seller
        sell_cap = kyosai.effective_sell_units(s_chain, self.units_of_for(gid, seller))
        buy_cap = kyosai.effective_buy_units(
            b_chain, self.units_of_for(gid, buyer), self._account.raw_balance(gid, buyer), b_frame.unit_price
        )
        room = self._pair_limit_for(gid, buyer, now) - self._pair_total_for(gid, seller, buyer, now)
        units = kyosai.fill_units(sell_cap=sell_cap, buy_cap=buy_cap, pair_room=room, unit_price=price)
        if units <= 0:
            return None
        maker_id, taker_id = sorted((s_frame.id, b_frame.id))  # 両枠とも待機側なので、古い枠をメイカーとして記録する
        total, fee = self._settle_fill_for(
            gid,
            seller=seller,
            buyer=buyer,
            units=units,
            unit_price=price,
            chains=(s_chain, b_chain),
            trade_frame_id=maker_id,
            now=now,
        )
        self._note.note_for(
            gid, seller, "kyosai_offer_sold", frame_id=s_frame.id, units=units, unit_price=price, total=total
        )
        self._note.note_for(
            gid, buyer, "kyosai_offer_bought", frame_id=b_frame.id, units=units, unit_price=price, total=total
        )
        return {
            "maker_frame_id": maker_id,
            "taker_frame_id": taker_id,
            "seller": seller,
            "buyer": buyer,
            "units": units,
            "unit_price": price,
            "total": total,
            "fee": fee,
        }
