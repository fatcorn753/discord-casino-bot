"""Issue #465 の回帰テスト: begin_game / settle_game の例外時にも、セッションとエスクローが解放されること。"""

import datetime

import pytest

from services.casino import CasinoService
from tests.infra.test_services import (
    FakeClock,
    FakeSessions,
    StubEscrow,
    StubEvents,
    StubNotices,
    StubRecords,
    StubRtp,
    StubShop,
    StubWallet,
)

GUILD, UID, BET = 10, 1, 1000


def make_service(sessions, escrow, shop, rtp):
    return CasinoService(
        wallet=StubWallet({UID: 5000}),
        escrow=escrow,
        shop=shop,
        rtp=rtp,
        events=StubEvents(),
        notices=StubNotices(),
        records=StubRecords(),
        sessions=sessions,
        clock=FakeClock(datetime.datetime(2026, 11, 15, 12, 0)),
    )


class RaisingShop(StubShop):
    """スキン取得（get_profile）だけが失敗する.shop。"""

    def get_profile(self, user_id: int, raw: bool = False):
        raise RuntimeError("shop DB 障害")


class FlakyRtp(StubRtp):
    """rtp_level_get が、fail フラグの間だけ失敗する。"""

    def __init__(self) -> None:
        self.fail = False

    def rtp_level_get(self, game: str) -> int:
        if self.fail:
            raise RuntimeError("rtp DB 障害")
        return super().rtp_level_get(game)


class RaisingEscrow(StubEscrow):
    """精算（settle_with_penalty）だけが失敗する。"""

    def settle_with_penalty(self, escrow_id: int, payout: int, game: str, penalty: int):
        raise RuntimeError("escrow DB 障害")


def test_begin_game_refunds_escrow_and_ends_session_when_skin_lookup_fails():
    """預かり成功後の例外でも、預かり金は返金され、セッションは解放される（#465）。"""
    sessions, escrow = FakeSessions(), StubEscrow()
    svc = make_service(sessions, escrow, RaisingShop(), StubRtp())
    with pytest.raises(RuntimeError):
        svc.begin_game(GUILD, UID, BET, "スロット")
    assert escrow.refunded == [1] and escrow.bets == {}  # 預かり金は返金済み
    assert not sessions.is_active(UID)  # 再起動までロックされない


def test_begin_game_still_ends_session_when_place_bet_declines():
    """預かり自体が断られたときは、返金せずセッションだけ解放する（従来どおり）。"""
    sessions, escrow = FakeSessions(), StubEscrow()

    class DecliningEscrow(StubEscrow):
        def place_bet(self, user_id: int, amount: int, game: str):
            return None

    svc = make_service(sessions, DecliningEscrow(), StubShop(), StubRtp())
    res = svc.begin_game(GUILD, UID, BET, "スロット")
    assert not res.ok and res.reason_kind == "place_bet"
    assert escrow.refunded == [] and not sessions.is_active(UID)


def test_settle_game_ends_session_when_rtp_lookup_fails_and_allows_retry():
    """精算前段（RTP 取得）の例外でもセッションは解放され、預かり金は再精算のために残る（#465）。"""
    sessions, escrow, rtp = FakeSessions(), StubEscrow(), FlakyRtp()
    svc = make_service(sessions, escrow, StubShop(), rtp)
    begin = svc.begin_game(GUILD, UID, BET, "スロット")
    assert begin.ok and sessions.is_active(UID)

    rtp.fail = True
    with pytest.raises(RuntimeError):
        svc.settle_game(GUILD, UID, begin.escrow_id, "スロット", BET, 2500)
    assert not sessions.is_active(UID)  # 例外でもロックされない
    assert escrow.refunded == [] and begin.escrow_id in escrow.bets  # 二重払いを防ぐため、ここでは返金しない

    rtp.fail = False  # 障害が回復すれば、同じ預かり金をあらためて精算できる
    settle = svc.settle_game(GUILD, UID, begin.escrow_id, "スロット", BET, 2500)
    assert not settle.duplicate and settle.net == 1500 and not sessions.is_active(UID)


def test_settle_game_still_ends_session_when_settle_itself_fails():
    """精算そのものの失敗でも、セッションは解放される（従来どおり）。"""
    sessions, escrow = FakeSessions(), RaisingEscrow()
    svc = make_service(sessions, escrow, StubShop(), StubRtp())
    begin = svc.begin_game(GUILD, UID, BET, "スロット")
    with pytest.raises(RuntimeError):
        svc.settle_game(GUILD, UID, begin.escrow_id, "スロット", BET, 2500)
    assert not sessions.is_active(UID)
