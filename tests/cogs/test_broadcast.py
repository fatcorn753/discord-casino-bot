"""お知らせの一斉送信（/運営 お知らせ と manage.py announce で共有）。"""

import asyncio
from types import SimpleNamespace

import discord

import manage
from cogs.admin import broadcast as bc


class Channel:
    def __init__(self, fail: bool = False):
        self.sent: list[dict] = []
        self.fail = fail

    async def send(self, **kwargs):
        if self.fail:
            response = SimpleNamespace(status=403, reason="Forbidden")
            raise discord.HTTPException(response, "missing access")  # type: ignore[arg-type]
        self.sent.append(kwargs)


class GuildRepo:
    def for_guild(self, guild_id):
        return self


def test_broadcast_sends_to_each_announce_channel_without_pinging_and_reports_failures(monkeypatch):
    ok, ng = Channel(), Channel(fail=True)
    channels = {1: ok, 2: None, 3: ng}
    monkeypatch.setattr(bc, "announce_channel", lambda guild, repo: channels[guild.id])
    guilds = [SimpleNamespace(id=i, name=f"g{i}") for i in (1, 2, 3)]

    done, failed = asyncio.run(bc.broadcast(guilds, GuildRepo(), "📢 更新", "本文"))  # type: ignore[arg-type]

    assert done == ["g1"]
    assert failed[0] == "g2（投稿できるチャンネルがありません）"
    assert failed[1].startswith("g3（")
    sent = ok.sent[0]
    assert sent["embed"].title == "📢 更新" and sent["embed"].description == "本文"
    assert sent["allowed_mentions"].everyone is False and sent["allowed_mentions"].roles is False


def test_manage_announce_rejects_empty_or_too_long_body_before_connecting(tmp_path, capsys):
    empty = tmp_path / "empty.txt"
    empty.write_text("  \n", encoding="utf-8")
    long = tmp_path / "long.txt"
    long.write_text("あ" * (manage.ANNOUNCE_BODY_MAX + 1), encoding="utf-8")
    for path in (empty, long):
        args = SimpleNamespace(body_file=str(path), title="", guild=None, send=True)
        assert manage.cmd_announce(GuildRepo(), args) == 2  # type: ignore[arg-type]
    assert "本文は" in capsys.readouterr().err
