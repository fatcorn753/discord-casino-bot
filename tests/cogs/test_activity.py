"""Discord Activity（認証・残高・ソロ5種・マルチ5卓 WS 秘匿性・起動統合・フロント規約）のテスト。"""

import asyncio
import json
import random
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import discord
import pytest
from aiohttp.test_utils import TestClient, TestServer

from cogs.activity.auth import (
    ActivityConfig,
    DiscordAuthIdentity,
    DiscordOAuthClient,
    TokenSigner,
    parse_activity_config,
)
from cogs.activity.cog import ActivityCog
from cogs.casino.cog import Casino
from cogs.casino.common import CasinoDeps, ReplayView
from cogs.economy.financials import BalanceMenuView
from cogs.shared.bridges import IActivityBridge, NoOpActivityBridge
from domain import features
from domain.games import blackjack as bj_rules
from domain.games import ecard as ecard_rules
from domain.games import manhunt as manhunt_rules
from domain.games import roulette as ro_rules
from tests.fakes import as_interaction
from tests.support import make_test_bot

ROOT = Path(__file__).resolve().parents[2]


class _FakeOAuth(DiscordOAuthClient):
    def __init__(self, identity: DiscordAuthIdentity | None) -> None:
        super().__init__("cid", "csec")
        self._identity = identity

    async def exchange_code(self, code: str, *, redirect_uri: str | None = None, session=None):
        if code != "valid-code":
            return None
        return self._identity


class _FakeGuild:
    """fetch_member だけを持つサーバー。member_ids にいない人は、Discord と同じく NotFound になる。"""

    def __init__(self, member_ids: frozenset[int]) -> None:
        self._member_ids = member_ids

    async def fetch_member(self, user_id: int) -> object:
        if user_id not in self._member_ids:
            raise discord.NotFound(cast(Any, SimpleNamespace(status=404, reason="Not Found")), "Unknown Member")
        return object()


def _make_activity_cog(
    tmp_path: Path,
    *,
    dev_bypass: bool = True,
    allowed_guild_ids: list[int] | None = None,
    require_approval: bool = False,
    identity: DiscordAuthIdentity | None = None,
    member_ids: frozenset[int] = frozenset(),
    replace_commands: bool = False,
) -> tuple[Any, ActivityCog]:
    cfg: dict[str, Any] = {
        "allowed_guild_ids": allowed_guild_ids if allowed_guild_ids is not None else [],
        "require_approval": require_approval,
        "activity": {
            "enabled": True,
            "replace_commands": replace_commands,
            "client_id": "1234567890",
            "client_secret": "secret",
            "host": "127.0.0.1",
            "port": 0,
            "dev_bypass": dev_bypass,
            "session_secret": "unit-test-secret",
        },
    }
    bot = make_test_bot(db_path=str(tmp_path / "activity.db"), config=cfg)
    bot.get_guild = lambda gid: _FakeGuild(member_ids) if gid == 1 else None
    cog = ActivityCog(
        cast(Any, bot),
        cfg,
        bot.services.casino,
        bot.services.economy,
        bot.services.teiai,
        bot.repos.guild,
    )
    cog.solo._rng = random.Random(42)
    if identity is not None:
        cog.server._oauth = _FakeOAuth(identity)
    bot.bridges.register(IActivityBridge, cog)
    return bot, cog


async def _auth_headers(client: TestClient, uid: int = 101, gid: int = 1, name: str = "P1") -> dict[str, str]:
    resp = await client.post("/api/auth/dev", json={"user_id": uid, "guild_id": gid, "display_name": name})
    assert resp.status == 200
    data = await resp.json()
    return {"Authorization": f"Bearer {data['session_token']}"}


async def _ws_receive_room_state(ws, *, predicate=None, timeout: float = 2.0) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        msg = await asyncio.wait_for(ws.receive_json(), timeout=max(0.1, end - loop.time()))
        if msg.get("type") == "room_state" and (predicate is None or predicate(msg["room"])):
            return msg
    raise AssertionError("WS で期待する room_state を受信できませんでした")


def test_auth_security_and_proxy_prefix(tmp_path: Path):
    async def scenario() -> None:
        ident = DiscordAuthIdentity("acc-tok", 555, "利根川", "")
        bot, cog = _make_activity_cog(
            tmp_path,
            dev_bypass=False,
            allowed_guild_ids=[1],
            require_approval=True,
            identity=ident,
            member_ids=frozenset({555}),
        )
        async with TestClient(TestServer(cog.server.app)) as client:
            assert (await client.get("/api/health")).status == 200
            assert (await client.get("/.proxy/api/health")).status == 200
            idx = await client.get("/")
            assert idx.status == 200
            assert idx.headers.get("Cache-Control") == "no-cache"
            js_resp = await client.get("/static/js/views/blackjack.js")
            assert js_resp.status == 200
            assert js_resp.headers.get("Cache-Control") == "no-cache"
            assert (await client.post("/api/auth/dev", json={"user_id": 1, "guild_id": 1})).status == 403
            assert (await client.get("/api/me")).status == 401
            assert (await client.get("/api/me", headers={"Authorization": "Bearer bad.sig"})).status == 401

            # 未承認ギルドは OAuth2 成功でも 403
            bad_g = await client.post("/api/auth/token", json={"code": "valid-code", "guild_id": 999})
            assert bad_g.status == 403
            # dev_bypass=False ではテストNPC用エンドポイントは 403
            assert (await client.post("/api/dev/rooms/dummy/bot-join", json={})).status == 403
            assert (await client.post("/api/dev/rooms/dummy/bot-step", json={})).status == 403

            # 承認済みギルドは /.proxy 経由でも通る
            ok = await client.post("/.proxy/api/auth/token", json={"code": "valid-code", "guild_id": 1})
            assert ok.status == 200
            tok = (await ok.json())["session_token"]
            me = await client.get("/.proxy/api/me", headers={"Authorization": f"Bearer {tok}"})
            assert me.status == 200
            me_json = await me.json()
            assert me_json["user"]["id"] == "555"

            # 期限切れトークン検証
            expired_signer = TokenSigner("unit-test-secret", bot.services.clock, ttl_seconds=-10)
            exp_tok = expired_signer.issue(user_id=555, guild_id=1, channel_id=1, display_name="X")
            assert (await client.get("/api/me", headers={"Authorization": f"Bearer {exp_tok}"})).status == 401

            # 無効化された機能はゲーム開始を拒否
            bot.repos.guild.set_feature(1, "slot", False)
            assert features.feature_of_command("カジノ スロット") == "slot"
            blocked = await client.post(
                "/api/solo/slot/spin",
                headers={"Authorization": f"Bearer {tok}"},
                json={"bet": 100},
            )
            assert blocked.status == 400
        await cog.rooms.close()
        cog.solo.close()

    asyncio.run(scenario())


def test_balance_and_all_five_solo_games(tmp_path: Path):
    async def scenario() -> None:
        bot, cog = _make_activity_cog(tmp_path)
        uid, gid = 201, 1
        bot.repos.wallet.for_guild(gid).credit(uid, 50_000, "test-fund")

        async with TestClient(TestServer(cog.server.app)) as client:
            hdr = await _auth_headers(client, uid=uid, gid=gid, name="カイジ")

            # 残高カード
            bal_resp = await client.get("/api/balance", headers=hdr)
            assert bal_resp.status == 200
            bal_data = (await bal_resp.json())["card"]
            expected = bot.services.economy.balance_card(gid, uid, uid)
            assert expected is not None and bal_data["balance"] == expected.stats["balance"]

            # 1. ブラックジャック（start → hit/stand）
            bj = await (await client.post("/api/solo/blackjack/start", headers=hdr, json={"bet": 200})).json()
            assert bj["ok"] is True
            if not bj["finished"]:
                # 二重開始は拒否
                dup = await client.post("/api/solo/blackjack/start", headers=hdr, json={"bet": 200})
                assert dup.status == 400
                st = await (await client.post("/api/solo/blackjack/stand", headers=hdr, json={})).json()
                assert st["ok"] is True and st["finished"] is True
            assert not bot.sessions.is_active(uid)

            # 2. ブラックジャック 信用ダブル確認
            poor_uid = 202
            poor_bal = bot.repos.wallet.for_guild(gid).balance(poor_uid)
            poor_hdr = await _auth_headers(client, uid=poor_uid, gid=gid, name="債務者")
            bj_p = await (
                await client.post("/api/solo/blackjack/start", headers=poor_hdr, json={"bet": poor_bal})
            ).json()
            if not bj_p["finished"]:
                need_cfm = await (
                    await client.post("/api/solo/blackjack/double", headers=poor_hdr, json={"credit_confirmed": False})
                ).json()
                assert need_cfm["needs_credit_confirm"] is True
                done_dbl = await (
                    await client.post("/api/solo/blackjack/double", headers=poor_hdr, json={"credit_confirmed": True})
                ).json()
                assert done_dbl["ok"] is True and done_dbl["finished"] is True

            # 3. ルーレット（赤・ストレート）
            await asyncio.sleep(0.55)
            r1 = await (
                await client.post("/api/solo/roulette/spin", headers=hdr, json={"bet": 100, "kind": "red"})
            ).json()
            assert r1["ok"] is True and 0 <= r1["result"] <= 36
            await asyncio.sleep(0.55)
            r2 = await (
                await client.post(
                    "/api/solo/roulette/spin", headers=hdr, json={"bet": 100, "kind": "number", "number": 7}
                )
            ).json()
            assert r2["ok"] is True

            # 4. スロット
            await asyncio.sleep(0.55)
            sl = await (await client.post("/api/solo/slot/spin", headers=hdr, json={"bet": 100})).json()
            assert sl["ok"] is True and len(sl["grid"]) == 9 and len(sl["display_grid"]) == 9

            # 5. チンチロ（ソロ）
            await asyncio.sleep(0.55)
            ch = await (await client.post("/api/solo/chinchiro/start", headers=hdr, json={"bet": 100})).json()
            assert ch["ok"] is True
            while not ch["finished"]:
                ch = await (await client.post("/api/solo/chinchiro/roll", headers=hdr, json={})).json()
                assert ch["ok"] is True

            # 6. パチンコ（単発 & 連続）
            await asyncio.sleep(0.55)
            pa = await (await client.post("/api/solo/pachinko/play", headers=hdr, json={"bet": 100, "sets": 2})).json()
            assert pa["ok"] is True and pa["sets_count"] == 2 and len(pa["results"]) == 2

            # エスクロー残りゼロ・台帳一致
            escrows = bot.repos.db.conn.execute("SELECT COUNT(*) FROM escrow").fetchone()[0]
            assert escrows == 0
            ledger = bot.repos.db.conn.execute("SELECT SUM(delta) FROM ledger WHERE user_id=?", (uid,)).fetchone()[0]
            assert ledger == bot.repos.wallet.for_guild(gid).balance(uid)
        await cog.rooms.close()
        cog.solo.close()

    asyncio.run(scenario())


def test_multiplayer_ws_secrecy_and_full_flows(tmp_path: Path):
    async def scenario() -> None:
        bot, cog = _make_activity_cog(tmp_path)
        gid = 1
        for uid in (11, 12):
            bot.repos.wallet.for_guild(gid).credit(uid, 50_000, "test-fund")

        async with TestClient(TestServer(cog.server.app)) as client:
            h1 = await _auth_headers(client, uid=11, gid=gid, name="Alice")
            h2 = await _auth_headers(client, uid=12, gid=gid, name="Bob")
            t1 = h1["Authorization"].removeprefix("Bearer ")
            t2 = h2["Authorization"].removeprefix("Bearer ")

            async with client.ws_connect("/ws") as ws1, client.ws_connect("/ws") as ws2:
                await ws1.send_json({"type": "auth", "token": t1})
                await ws2.send_json({"type": "auth", "token": t2})
                # ---------- 1. ポーカー: 伏せ札非漏洩 ---------- #
                created = await (
                    await client.post("/api/rooms", headers=h1, json={"game": "poker", "bet": 500, "hands": 1})
                ).json()
                assert created["ok"] is True
                pid = created["room"]["room_id"]
                await ws1.send_json({"type": "subscribe_room", "room_id": pid})
                await ws2.send_json({"type": "subscribe_room", "room_id": pid})
                await client.post(f"/api/rooms/{pid}/join", headers=h2, json={})
                await client.post(f"/api/rooms/{pid}/start", headers=h1, json={})

                r1 = (await (await client.get(f"/api/rooms/{pid}", headers=h1)).json())["room"]["state"]
                r2 = (await (await client.get(f"/api/rooms/{pid}", headers=h2)).json())["room"]["state"]
                s1_other = next(s for s in r1["seats"] if s["uid"] == "12")
                s2_other = next(s for s in r2["seats"] if s["uid"] == "11")
                assert s1_other["hole"] is None and s2_other["hole"] is None
                # WS 配信でも伏せ札が漏洩しないことを確認
                ws1_poker = await _ws_receive_room_state(ws1, predicate=lambda r: r["state"]["phase"] == "playing")
                ws2_poker = await _ws_receive_room_state(ws2, predicate=lambda r: r["state"]["phase"] == "playing")
                ws1_other = next(s for s in ws1_poker["room"]["state"]["seats"] if s["uid"] == "12")
                ws2_other = next(s for s in ws2_poker["room"]["state"]["seats"] if s["uid"] == "11")
                assert ws1_other["hole"] is None and ws2_other["hole"] is None
                # 決着（フォールド）
                actor_hdr = h1 if r1["current_uid"] == "11" else h2
                fold_res = await (
                    await client.post(f"/api/rooms/{pid}/action", headers=actor_hdr, json={"action": "fold"})
                ).json()
                assert fold_res["ok"] is True and fold_res["room"]["finished"] is True
                await asyncio.sleep(0.55)

                # ---------- 2. Eカード: 先攻伏せ札非漏洩 & 利根川時計 ---------- #
                ec = await (
                    await client.post(
                        "/api/rooms", headers=h1, json={"game": "ecard", "bet": 500, "side": ecard_rules.SIDE_SLAVE}
                    )
                ).json()
                eid = ec["room"]["room_id"]
                await client.post(f"/api/rooms/{eid}/join", headers=h2, json={})
                # T1 は皇帝側 (host=11) が先攻
                pick1 = await (
                    await client.post(
                        f"/api/rooms/{eid}/action", headers=h1, json={"action": "pick", "card": ecard_rules.CITIZEN}
                    )
                ).json()
                assert pick1["ok"] is True
                guest_view = (await (await client.get(f"/api/rooms/{eid}", headers=h2)).json())["room"]["state"]
                assert guest_view["emp_locked"] is True and guest_view["watch_peek"] is None
                # 時計で初めて伏せ札を覗き見できる
                watch = await (
                    await client.post(f"/api/rooms/{eid}/action", headers=h2, json={"action": "watch"})
                ).json()
                assert watch["room"]["state"]["watch_peek"] == ecard_rules.CITIZEN
                # キャンセルせずクリーンアップ（close() で後始末）

                # ---------- 3. 黒札: 手札非漏洩 ---------- #
                h3 = await _auth_headers(client, uid=13, gid=gid, name="Carol")
                h4 = await _auth_headers(client, uid=14, gid=gid, name="Dave")
                bot.repos.wallet.for_guild(gid).credit(13, 50_000, "test-fund")
                bot.repos.wallet.for_guild(gid).credit(14, 50_000, "test-fund")
                kf = await (
                    await client.post(
                        "/api/rooms", headers=h3, json={"game": "kurofuda", "bet": 200, "target_players": 2}
                    )
                ).json()
                kid = kf["room"]["room_id"]
                await client.post(f"/api/rooms/{kid}/join", headers=h4, json={})
                k3 = (await (await client.get(f"/api/rooms/{kid}", headers=h3)).json())["room"]["state"]
                k3_other = next(s for s in k3["seats"] if s["uid"] == "14")
                assert k3_other["hand"] is None
                assert k3["debtor_discards"] == 0
                assert k3["purge_cause"] == ""
                assert k3["comeback_available"] is True
                await client.post(f"/api/rooms/{kid}/action", headers=h3, json={"action": "forfeit"})
                await asyncio.sleep(0.55)

                # ---------- 3b. dev テストNPC参戦・1手進行（手札非漏洩維持） ---------- #
                bot.repos.wallet.for_guild(gid).credit(2002, 50_000, "test-fund")
                kf_dev = await (
                    await client.post(
                        "/api/rooms", headers=h3, json={"game": "kurofuda", "bet": 200, "target_players": 2}
                    )
                ).json()
                kdid = kf_dev["room"]["room_id"]
                joined_bot = await (await client.post(f"/api/dev/rooms/{kdid}/bot-join", headers=h3, json={})).json()
                assert joined_bot["ok"] is True
                kd_state = joined_bot["room"]["state"]
                assert kd_state["stage"] == "playing"
                bot_seat = next(s for s in kd_state["seats"] if s["uid"] == "2002")
                assert bot_seat["hand"] is None
                if kd_state["active_uid"] == "2002":
                    step_res = await (await client.post(f"/api/dev/rooms/{kdid}/bot-step", headers=h3, json={})).json()
                    assert step_res["ok"] is True
                    step_bot = next(s for s in step_res["room"]["state"]["seats"] if s["uid"] == "2002")
                    # NPC の 1 手で決着することがある。手札は、決着したあとだけ公開される
                    assert step_res["room"]["finished"] or step_bot["hand"] is None
                await client.post(f"/api/rooms/{kdid}/action", headers=h3, json={"action": "forfeit"})
                await asyncio.sleep(0.55)

                # ---------- 4. チンチロ卓: 参加→開始→振り ---------- #
                ct = await (
                    await client.post("/api/rooms", headers=h3, json={"game": "chinchiro_table", "bet": 200})
                ).json()
                cid = ct["room"]["room_id"]
                await client.post(f"/api/rooms/{cid}/join", headers=h4, json={})
                st = await (await client.post(f"/api/rooms/{cid}/start", headers=h3, json={})).json()
                assert st["ok"] is True and st["room"]["stage"] == "rolling"

                # ---------- 5. 黒服狙撃: 潜伏者正体・部屋の厳格非漏洩 ---------- #
                h5 = await _auth_headers(client, uid=15, gid=gid, name="Eve")
                h6 = await _auth_headers(client, uid=16, gid=gid, name="Frank")
                bot.repos.wallet.for_guild(gid).credit(15, 50_000, "test-fund")
                bot.repos.wallet.for_guild(gid).credit(16, 50_000, "test-fund")
                mh = await (
                    await client.post(
                        "/api/rooms",
                        headers=h5,
                        json={"game": "manhunt", "bet": 200, "role": manhunt_rules.ROLE_GUARD},
                    )
                ).json()
                mid = mh["room"]["room_id"]
                await ws1.send_json({"type": "subscribe_room", "room_id": mid})
                await client.post(f"/api/rooms/{mid}/join", headers=h6, json={})
                ws1_mh = await _ws_receive_room_state(ws1, predicate=lambda r: r["room_id"] == mid)
                assert ws1_mh["room"]["state"].get("hider_secret") is None
                guard_view = (await (await client.get(f"/api/rooms/{mid}", headers=h5)).json())["room"]["state"]
                hider_view = (await (await client.get(f"/api/rooms/{mid}", headers=h6)).json())["room"]["state"]
                assert guard_view["my_role"] == manhunt_rules.ROLE_GUARD
                assert guard_view["hider_secret"] is None
                assert hider_view["hider_secret"] is not None
                assert "hider_unit" in hider_view["hider_secret"]
        await cog.rooms.close()
        cog.solo.close()

    asyncio.run(scenario())


def test_discord_integration_entry_points_and_conditional_buttons(tmp_path: Path):
    async def scenario() -> None:
        bot, cog = _make_activity_cog(tmp_path, replace_commands=True)
        launched: list[bool] = []

        async def _launch_activity() -> None:
            launched.append(True)

        fake_it = SimpleNamespace(
            client=bot,
            guild_id=1,
            user=SimpleNamespace(id=77, display_name="Tester"),
            response=SimpleNamespace(launch_activity=_launch_activity, send_message=lambda *a, **k: asyncio.sleep(0)),
        )
        casino_cog = Casino(bot.config, bot.services.casino, bot.services.economy, bot.services.teiai, bot.repos.guild)
        await casino_cog.open_activity.callback(casino_cog, as_interaction(fake_it), None)  # type: ignore[arg-type]
        assert launched == [True]
        assert cog.consume_launch_intent(1, 77) == {"game": "lobby"}
        assert cog.consume_launch_intent(1, 77) is None

        # 既存 /カジノ <ゲーム> コマンドも Activity 有効時は直接ポップアップを起動する
        await casino_cog.blackjack.callback(casino_cog, as_interaction(fake_it), 1000)  # type: ignore[arg-type]
        assert len(launched) == 2
        assert cog.consume_launch_intent(1, 77) == {"game": "blackjack", "bet": 1000}

        await casino_cog.pachinko.callback(casino_cog, as_interaction(fake_it), 500, 3)  # type: ignore[arg-type]
        assert len(launched) == 3
        assert cog.consume_launch_intent(1, 77) == {"game": "pachinko", "bet": 500}

        # 未登録（無効）時は False を返しチャット版へフォールバックする
        bot.bridges.unregister(IActivityBridge, cog)
        assert await casino_cog._maybe_launch_activity(as_interaction(fake_it), "slot", bet=500) is False
        assert len(launched) == 3
        bot.bridges.register(IActivityBridge, cog)

        # Activity 無効時のボタン非表示 / 有効時のボタン表示
        deps_off = CasinoDeps(bot.services.casino, bot.services.teiai, bot.repos.guild, {})
        deps_on = CasinoDeps(bot.services.casino, bot.services.teiai, bot.repos.guild, {"activity": {"enabled": True}})
        rv_off = ReplayView(deps_off, 1, 100, lambda i, b: asyncio.sleep(0), guild_id=1)
        rv_on = ReplayView(deps_on, 1, 100, lambda i, b: asyncio.sleep(0), guild_id=1, activity_game="blackjack")
        assert len(rv_off.children) == 2
        assert len(rv_on.children) == 3

        bm_off = BalanceMenuView(bot.services.financials, bot.services.ranking, 1, 1, "X", activity_enabled=False)
        bm_on = BalanceMenuView(bot.services.financials, bot.services.ranking, 1, 1, "X", activity_enabled=True)
        assert len(bm_off.children) == 1
        assert len(bm_on.children) == 2

        # NoOpActivityBridge は LSP 準拠
        noop = NoOpActivityBridge()
        assert noop.is_enabled() is False
        assert noop.consume_launch_intent(1, 1) is None

        # sync_global_preserving_entry_points が type==4 を保持する
        from cogs.activity.cog import sync_global_preserving_entry_points

        sent_payloads: list[list[dict[str, Any]]] = []
        fake_cmd = SimpleNamespace(to_dict=lambda tree: {"name": "カジノ", "type": 1})

        class _FakeHTTP:
            async def get_global_commands(self, app_id: int):
                return [{"id": "999", "name": "launch", "type": 4, "handler": 2}]

            async def bulk_upsert_global_commands(self, app_id: int, *, payload: list[dict[str, Any]]):
                sent_payloads.append(payload)
                return payload

        fake_bot = SimpleNamespace(
            application_id=12345,
            http=_FakeHTTP(),
            tree=SimpleNamespace(_get_all_commands=lambda guild=None: [fake_cmd]),
        )
        await sync_global_preserving_entry_points(cast(Any, fake_bot))
        assert sent_payloads and any(c.get("type") == 4 and c.get("id") == "999" for c in sent_payloads[0])

        # parse_activity_config 既定値
        assert parse_activity_config({}).enabled is False
        assert isinstance(ActivityConfig(), ActivityConfig)

    asyncio.run(scenario())


def test_login_requires_guild_membership(tmp_path: Path):
    """guild_id は自己申告なので、そのサーバーのメンバーでない人はログインできない。"""

    async def scenario() -> None:
        ident = DiscordAuthIdentity("acc-tok", 666, "部外者", "")
        bot, cog = _make_activity_cog(tmp_path, dev_bypass=False, identity=ident, member_ids=frozenset({555}))
        async with TestClient(TestServer(cog.server.app)) as client:
            body = {"code": "valid-code", "guild_id": 1}
            denied = await client.post("/api/auth/token", json=body)
            assert denied.status == 403 and "session_token" not in await denied.json()
            # Bot がいないサーバーを名乗っても、通らない
            assert (await client.post("/api/auth/token", json={**body, "guild_id": 2})).status == 403

            # Discord に確かめられないときも、通さない
            async def _down(_uid: int) -> None:
                raise discord.HTTPException(cast(Any, SimpleNamespace(status=503, reason="down")), "down")

            bot.get_guild = lambda _gid: SimpleNamespace(fetch_member=_down)
            assert (await client.post("/api/auth/token", json=body)).status == 403

    asyncio.run(scenario())


def test_ws_authenticates_by_first_message_not_url(tmp_path: Path):
    """トークンは URL では受け付けない（アクセスログに残るため）。"""

    async def scenario() -> None:
        _bot, cog = _make_activity_cog(tmp_path)
        async with TestClient(TestServer(cog.server.app)) as client:
            hdr = await _auth_headers(client)
            tok = hdr["Authorization"].removeprefix("Bearer ")
            assert (await client.get(f"/api/me?token={tok}")).status == 401
            bad: list[Any] = [
                {"type": "auth", "token": "bad.sig"},
                {"type": "subscribe_room", "room_id": "x"},
                {"type": "auth"},
                ["auth"],
            ]
            for first in bad:
                async with client.ws_connect(f"/ws?token={tok}") as ws:
                    await ws.send_json(first)
                    msg = await asyncio.wait_for(ws.receive(), 2)
                    assert msg.data == 4401, first
            async with client.ws_connect("/ws") as ws:
                await ws.send_json({"type": "auth", "token": tok})
                assert (await asyncio.wait_for(ws.receive_json(), 2))["type"] == "rooms_list"

    asyncio.run(scenario())


def test_solo_settlement_tags_match_chat_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """ミッションの判定に使う印（数字の的中・ダブル勝ち・ナチュラル）が、チャット版と同じように付く。"""

    async def scenario() -> None:
        bot, cog = _make_activity_cog(tmp_path)
        bot.repos.wallet.for_guild(1).credit(1, 50_000, "test-fund")
        seen: list[set[str]] = []
        real = bot.services.casino.settle_game

        def _spy(*args: Any, **kwargs: Any) -> Any:
            seen.append(set(kwargs.get("tags") or ()))
            return real(*args, **kwargs)

        monkeypatch.setattr(bot.services.casino, "settle_game", _spy)
        monkeypatch.setattr(ro_rules, "spin", lambda _rng: 7)
        for kind, number, want in (("number", 7, {"roulette_number"}), ("number", 8, set()), ("red", None, set())):
            await asyncio.sleep(0.55)
            ok, _ = await cog.solo.roulette_spin(1, 1, "P", 100, kind, number)
            assert ok and seen[-1] == want, kind

        for outcome, double, want in (
            ("win", True, {"double_win"}),
            ("lose", True, set()),
            ("win", False, set()),
            ("blackjack", False, {"natural"}),
        ):
            await asyncio.sleep(0.55)
            with monkeypatch.context() as m:
                m.setattr(bj_rules.Game, "finished", False, raising=False)
                m.setattr(bj_rules.Game, "result", lambda _self, o=outcome: o)
                ok, _ = await cog.solo.bj_start(1, 1, "P", 100)
                assert ok
                if 1 in cog.solo._bj_sessions:
                    ok, _ = await (cog.solo.bj_double(1, 1) if double else cog.solo.bj_stand(1, 1))
                    assert ok
            assert seen[-1] == want, outcome
        cog.solo.close()

    asyncio.run(scenario())


def test_only_participants_can_advance_poker_hand(tmp_path: Path):
    async def scenario() -> None:
        _bot, cog = _make_activity_cog(tmp_path)
        called: list[bool] = []

        async def _next() -> bool:
            called.append(True)
            return True

        eng = cast(Any, SimpleNamespace(seats={11: object()}, next_hand=_next))
        assert await cog.rooms._poker_action(eng, 99, "next_hand", {}) is not None and not called
        assert await cog.rooms._poker_action(eng, 11, "next_hand", {}) is None and called

    asyncio.run(scenario())


def test_chat_commands_stay_chat_unless_replaced(tmp_path: Path):
    """有効にしただけなら `/カジノ <ゲーム>` はチャット版のまま。無効なら `開く` 自体を出さない。"""

    async def scenario() -> None:
        bot, cog = _make_activity_cog(tmp_path)
        svc = bot.services
        on = Casino(bot.config, svc.casino, svc.economy, svc.teiai, bot.repos.guild)
        off = Casino({}, svc.casino, svc.economy, svc.teiai, bot.repos.guild)
        fake_it = as_interaction(SimpleNamespace(client=bot))  # type: ignore[arg-type]
        assert cog.is_enabled() and await on._maybe_launch_activity(fake_it, "slot", bet=100) is False
        assert on.casino.get_command("開く") is not None
        assert off.casino.get_command("開く") is None
        assert off.casino.get_command("スロット") is not None
        # 無効な Cog を作っても、ほかの Cog の一覧は変わらない
        assert Casino(bot.config, svc.casino, svc.economy, svc.teiai, bot.repos.guild).casino.get_command("開く")

    asyncio.run(scenario())


def test_frontend_static_conventions_and_sdk_bundle():
    act_dir = ROOT / "assets" / "activity"
    cfg = json.loads((act_dir / "config.json").read_text(encoding="utf-8"))
    assert len(cfg["games"]) == 10
    for game in cfg["games"]:
        assert (ROOT / game["image"]).is_file(), f"Missing lobby image for {game['id']}: {game['image']}"
    bal_img = cfg["balanceCardMeta"]["image"]
    assert (ROOT / bal_img).is_file(), f"Missing balance card lobby image: {bal_img}"

    sdk_text = (act_dir / "vendor" / "discord-sdk.mjs").read_text(encoding="utf-8")
    assert len(sdk_text) > 50_000
    assert not re.search(r'(?:from|import)\s*["\'](?:npm:|https?:)', sdk_text)

    for css in sorted((act_dir / "styles").glob("*.css")):
        text = re.sub(r"/\*.*?\*/", "", css.read_text(encoding="utf-8"), flags=re.S)
        for selector in re.findall(r"([^{}]+)\{", text):
            assert not re.search(r"#[a-zA-Z_-][\w-]*", selector), f"CSS #id selector in {css.name}: {selector.strip()}"

    for js in sorted((act_dir / "js").rglob("*.js")):
        text = js.read_text(encoding="utf-8")
        assert "classList" not in text, f"classList used in {js}"
        assert ".className" not in text, f"className used in {js}"
        assert "innerHTML" not in text, f"innerHTML used in {js}"
