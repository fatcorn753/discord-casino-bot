"""オファー枠の分割購入・売却・気配板・交差の自動約定と事後交差スキャン（#193・#234・#251）。作成・編集・削除・失効は offer_frames.py。"""

from collections.abc import Sequence

from domain import kyosai, kyosai_auction, p2p, teiai
from domain.errors import Outcome, fail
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
)

from .offer_frames import KyosaiRepo as Base
from .offer_frames import _subtree_ids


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
            elif entry.board.side in (kyosai.SIDE_BUY, kyosai.SIDE_BAND, kyosai.SIDE_BAND_ABS):
                out.append(
                    (frame, entry.effective_units, entry.board, None)
                )  # 逆競り盤（#239）または band / band_abs 競り盤（#239 Phase B・#302）
    return out


class KyosaiRepo(Base):
    def _is_katagi_readonly_for(self, guild_id: int, user_id: int, now: float) -> bool:
        """参照専用のカタギ判定（#463）。with self._lock: だけで動く読み取り系メソッドから呼ぶため、
        借金の照会に debt_readonly を使い、tx() 外で利息計上・自動差し押さえの書き込みを走らせない
        （debt_readonly は自身の tx() 内で完結するので conn.in_transaction は False のまま）。"""
        return (
            self._status_reader.status_for(guild_id, user_id, now) == teiai.KATAGI
            and self._account.debt_readonly(guild_id, user_id) == 0
        )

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
                if not self._is_katagi_readonly_for(gid, buyer, now):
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
                        max_ask = kyosai_auction.max_required_ask_price(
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
                katagi = self._is_katagi_readonly_for(gid, owner, now)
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
                forest,
                self.units_of_for(gid, owner),
                self._account.raw_balance(gid, owner),
                now,
                sell_holdings=self.transferable_units_of_for(gid, owner),  # #462: 譲渡ロック中の口は売らない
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
        # #462: 売り側の実効は譲渡可能口数（保有 − 逆競り入札のロック）で計算し、ロック中の口の二重売りを防ぐ
        sell_cap = kyosai.effective_sell_units(s_chain, self.transferable_units_of_for(gid, seller))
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
