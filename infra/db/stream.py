"""配信（/配信）の記録。配信パネル・スパチャの合計・勝敗の賭け（預かり・山分け・返金）。

表の定義は infra/db/schema/tables.py（streams・stream_rounds・stream_bets）、
クエリ定義は infra/db/sql/stream.sql にある。数字と山分けの計算は domain/stream.py。
スパチャのお金の移動は送金（WalletRepo.transfer）で行い、ここでは合計だけを記録する。
"""

from typing import cast

from domain import stream
from domain.errors import Outcome, fail
from domain.ports.contracts import StreamRoundView, StreamRow, StreamSettleResult, StreamView
from domain.ports.repos import IStreamRepo
from infra.db.account import AccountCore
from infra.db.bank import BankRepo
from infra.db.base import EcoDb, ScopedRepo
from infra.db.discord_posts import init_discord_post, set_discord_message
from infra.db.sql_loader import sql

ACTIVE = ("open", "locked")  # 決まっていない勝負の状態


class StreamRepo(ScopedRepo, IStreamRepo):
    """配信の開始・スパチャの合計・勝負の受付と精算・配信の終了。"""

    def __init__(
        self, db: EcoDb, account: AccountCore, bank: BankRepo, guild_id: int = 0, strict: bool = False
    ) -> None:
        super().__init__(db, guild_id, strict)
        self._account = account
        self._bank = bank

    # ------------------------------ 読む ------------------------------ #
    def _round_view(self, stream_id: int) -> StreamRoundView | None:
        """その配信の、決まっていない勝負（あれば1つ）と、いまの賭けの合計。"""
        r = self._one(sql("stream", "get_active_round"), {"stream_id": stream_id})
        if r is None:
            return None
        sums = self._one(sql("stream", "round_bet_sums"), {"stream_id": stream_id, "round_no": r["round_no"]})
        assert sums is not None  # 集計なので必ず1行返る
        r.update(win_total=sums["w"], lose_total=sums["l"], bettors=sums["n"])
        return cast("StreamRoundView", r)

    def _view(self, guild_id: int, stream_id: int) -> StreamView | None:
        row = self._one(sql("stream", "get_stream"), {"guild_id": guild_id, "stream_id": stream_id})
        if row is None:
            return None
        view = cast("StreamView", row)
        view["round"] = self._round_view(stream_id)
        return view

    def _live_of(self, guild_id: int, streamer: int, stream_id: int) -> StreamRow | None:
        """配信者本人の、配信中のパネル。違う人・終わった配信なら None。"""
        return self._one(
            sql("stream", "get_live_of_streamer"),
            {"guild_id": guild_id, "stream_id": stream_id, "streamer": streamer},
        )

    def stream_get(self, stream_id: int) -> StreamView | None:
        with self._lock:
            return self._view(self._g(), stream_id)

    # ------------------------------ 配信 ------------------------------ #
    def stream_start(self, streamer: int, title: str, url: str, channel_id: int, now: float) -> Outcome[int]:
        """配信パネルを作る。(成功か, 番号 か Failure)。1人が同時に開けるのは1つ。"""
        title = title.strip()
        if not title or len(title) > stream.TITLE_MAX:
            return False, fail("stream_bad_title", max=stream.TITLE_MAX)
        url = url.strip()
        if url and not url.startswith(("https://", "http://")):
            return False, fail("stream_bad_url")
        with self._db.tx():
            gid = self._g()
            self._account.ensure(gid, streamer)
            if self._one(sql("stream", "exists_live_streamer"), {"guild_id": gid, "streamer": streamer}):
                return False, fail("stream_already_live")
            cur = self._conn.execute(
                sql("stream", "insert_stream"),
                {
                    "guild_id": gid,
                    "streamer": streamer,
                    "title": title,
                    "url": url,
                    "started": now,
                    "ends": now + stream.MAX_HOURS * 3600,
                },
            )
            assert cur.lastrowid is not None
            init_discord_post(self._conn, "stream", cur.lastrowid, channel_id)
            return True, cur.lastrowid

    def stream_set_message(self, stream_id: int, channel_id: int, message_id: int) -> None:
        with self._db.tx():
            if (
                self._one(sql("stream", "exists_stream_in_guild"), {"stream_id": stream_id, "guild_id": self._g()})
                is None
            ):
                return
            set_discord_message(self._conn, "stream", stream_id, message_id, channel_id)

    def stream_set_voice(self, stream_id: int, voice_channel_id: int, created: bool) -> None:
        """配信している場所（ボイスチャンネル）を記録する。created は Bot が作った VC か（閉じたら消す）。"""
        with self._db.tx():
            if (
                self._one(sql("stream", "exists_stream_in_guild"), {"stream_id": stream_id, "guild_id": self._g()})
                is None
            ):
                return
            if voice_channel_id <= 0:
                self._conn.execute(sql("stream", "delete_voice_channel"), {"stream_id": stream_id})
                return
            self._conn.execute(
                sql("stream", "upsert_voice_channel"),
                {"stream_id": stream_id, "voice_channel_id": voice_channel_id, "created_vc": int(created)},
            )

    def stream_add_tip(self, stream_id: int, amount: int) -> None:
        """スパチャの合計に足す（お金の移動は、送金で済んでいる）。"""
        with self._db.tx():
            self._conn.execute(
                sql("stream", "add_tip"),
                {"amount": amount, "guild_id": self._g(), "stream_id": stream_id},
            )

    # ------------------------------ 勝負 ------------------------------ #
    def stream_round_open(self, streamer: int, stream_id: int, label: str, now: float) -> Outcome[StreamView]:
        """勝負を始めて、賭けの受付を開く。決まっていない勝負があるうちは、次を始められない。"""
        label = label.strip() or "次の勝負"
        if len(label) > stream.ROUND_LABEL_MAX:
            return False, fail("stream_bad_label", max=stream.ROUND_LABEL_MAX)
        with self._db.tx():
            gid = self._g()
            if self._live_of(gid, streamer, stream_id) is None:
                return False, fail("stream_not_streamer")
            if self._round_view(stream_id) is not None:
                return False, fail("stream_round_active")
            next_no = int(self._scalar(sql("stream", "next_round_no"), {"stream_id": stream_id}))
            self._conn.execute(
                sql("stream", "insert_round"),
                {"stream_id": stream_id, "round_no": next_no, "label": label, "created": now},
            )
            view = self._view(gid, stream_id)
            assert view is not None
            return True, view

    def stream_round_lock(self, streamer: int, stream_id: int) -> Outcome[StreamView]:
        """賭けの受付を締め切る（勝負が始まったら押す）。"""
        with self._db.tx():
            gid = self._g()
            if self._live_of(gid, streamer, stream_id) is None:
                return False, fail("stream_not_streamer")
            r = self._round_view(stream_id)
            if r is None or r["status"] != "open":
                return False, fail("stream_no_open_round")
            self._conn.execute(sql("stream", "lock_round"), {"stream_id": stream_id, "round_no": r["round_no"]})
            view = self._view(gid, stream_id)
            assert view is not None
            return True, view

    def stream_bet(self, user_id: int, stream_id: int, side: str, amount: int, now: float) -> Outcome[StreamView]:
        """賭ける。賭け金は、精算まで預かる。同じ側なら、上限まで足せる（反対の側には変えられない）。"""
        if side not in stream.SIDES:
            return False, fail("stream_bad_side")
        if amount < stream.BET_MIN:
            return False, fail("stream_bet_min", min=stream.BET_MIN)
        with self._db.tx():
            gid = self._g()
            s = self._one(sql("stream", "get_live_stream_header"), {"guild_id": gid, "stream_id": stream_id})
            r = self._round_view(stream_id) if s else None
            if s is None or r is None or r["status"] != "open":
                return False, fail("stream_no_open_round")
            if s["streamer"] == user_id:
                return False, fail("stream_self_bet")
            self._account.ensure(gid, user_id)
            debt = self._account.debt(gid, user_id)
            if debt > 0:
                return False, fail("debt_blocks", debt=debt, verb="賭けられません")
            mine = self._one(
                sql("stream", "get_user_bet"),
                {"stream_id": stream_id, "round_no": r["round_no"], "user_id": user_id},
            )
            if mine and mine["side"] != side:
                return False, fail("stream_other_side")
            already = mine["amount"] if mine else 0
            if already + amount > stream.BET_MAX:
                return False, fail("stream_bet_max", max=stream.BET_MAX, already=already)
            bal = self._account.raw_balance(gid, user_id)
            if bal < amount:
                return False, fail("insufficient_balance_need", need=amount, balance=bal)
            self._account.apply(gid, user_id, -amount, f"配信の賭け（#{stream_id}）", kind="stream_bet")
            self._conn.execute(
                sql("stream", "upsert_bet"),
                {"stream_id": stream_id, "round_no": r["round_no"], "user_id": user_id, "side": side, "amount": amount},
            )
            view = self._view(gid, stream_id)
            assert view is not None
            return True, view

    def _settle(
        self, gid: int, stream_id: int, r: StreamRoundView, winner: str | None, now: float
    ) -> StreamSettleResult:
        """勝負を精算する（トランザクションの中で呼ぶ）。当てた人に配当を、無効なら全員に賭け金を返す。"""
        bets = {
            b["user_id"]: (b["side"], b["amount"])
            for b in self._all(
                sql("stream", "list_round_bets"),
                {"stream_id": stream_id, "round_no": r["round_no"]},
            )
        }
        result = stream.settle(bets, winner)
        for uid, paid in result.payouts.items():
            stake = bets[uid][1]
            reason = f"配信の賭けの返金（#{stream_id}）" if result.refunded else f"配信の賭けの配当（#{stream_id}）"
            self._account.apply(
                gid, uid, paid, reason, income=0 if result.refunded else paid - stake, kind="stream_payout"
            )
        if result.rake:  # 控除と山分けの端数は、配信者の取り分（帝愛銀行には入らない）
            head = self._view(gid, stream_id)
            assert head is not None
            self._account.apply(
                gid,
                head["streamer"],
                result.rake,
                f"配信の賭けの取り分（#{stream_id}）",
                income=result.rake,
                kind="stream_payout",
            )
        status = "void" if winner is None else winner
        self._conn.execute(
            sql("stream", "settle_round"),
            {"status": status, "settled": now, "stream_id": stream_id, "round_no": r["round_no"]},
        )
        view = self._view(gid, stream_id)
        assert view is not None
        return StreamSettleResult(
            stream=view,
            round_no=r["round_no"],
            label=r["label"],
            winner=winner,
            payouts=result.payouts,
            rake=result.rake,
            refunded=result.refunded,
        )

    def stream_round_settle(
        self, streamer: int, stream_id: int, winner: str | None, now: float
    ) -> Outcome[StreamSettleResult]:
        """配信者が勝敗を決める。winner は win / lose、None は無効（全額返す）。"""
        if winner is not None and winner not in stream.SIDES:
            return False, fail("stream_bad_side")
        with self._db.tx():
            gid = self._g()
            if self._live_of(gid, streamer, stream_id) is None:
                return False, fail("stream_not_streamer")
            r = self._round_view(stream_id)
            if r is None:
                return False, fail("stream_no_round")
            return True, self._settle(gid, stream_id, r, winner, now)

    def _end(self, gid: int, stream_id: int, now: float) -> StreamSettleResult | None:
        """配信を閉じる（トランザクションの中で呼ぶ）。決まっていない勝負は、無効にして全額返す。"""
        r = self._round_view(stream_id)
        voided = self._settle(gid, stream_id, r, None, now) if r is not None else None
        self._conn.execute(sql("stream", "end_stream"), {"ends": now, "stream_id": stream_id})
        return voided

    def stream_end(self, streamer: int, stream_id: int, now: float) -> Outcome[StreamSettleResult | None]:
        """配信者が配信を終える。(成功か, 無効にした勝負の精算 か None か Failure)。"""
        with self._db.tx():
            gid = self._g()
            if self._live_of(gid, streamer, stream_id) is None:
                return False, fail("stream_not_streamer")
            return True, self._end(gid, stream_id, now)

    def stream_close_due(self, now: float) -> list[tuple[StreamView, StreamSettleResult | None]]:
        """時間切れの配信を閉じる（配信者が閉じ忘れても、預かった賭け金が戻るように）。"""
        out: list[tuple[StreamView, StreamSettleResult | None]] = []
        with self._db.tx():
            gid = self._g()
            for s in self._all(sql("stream", "list_due_streams"), {"guild_id": gid, "now": now}):
                voided = self._end(gid, s["id"], now)
                view = self._view(gid, s["id"])
                assert view is not None
                out.append((view, voided))
        return out
