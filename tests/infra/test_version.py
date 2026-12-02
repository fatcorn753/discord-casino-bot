"""Bot の版: VERSION ファイルの読み取りと、/help への表示。"""

import asyncio
from types import SimpleNamespace

from cogs.help.cog import HOME, Help, page_embed
from infra.version import DEV, read_version


def test_read_version_strips_and_falls_back_to_dev(tmp_path):
    path = tmp_path / "VERSION"
    assert read_version(path) == DEV  # 無い
    path.write_text("\n", encoding="utf-8")
    assert read_version(path) == DEV  # 空
    path.write_text("2026.12.2\n", encoding="utf-8")
    assert read_version(path) == "2026.12.2"


def test_help_home_shows_the_version():
    footer = page_embed(HOME, "2026.12.2").footer.text or ""
    assert footer.endswith("｜ v2026.12.2")
    assert (page_embed(HOME, DEV).footer.text or "").endswith("｜ 開発版")
    assert "｜ v" not in (page_embed(HOME).footer.text or "")

    sent = []

    async def send(**kw):
        sent.append(kw)

    it = SimpleNamespace(response=SimpleNamespace(send_message=send))
    asyncio.run(Help.help.callback(Help("2026.12.2"), it))  # type: ignore[arg-type]
    assert sent[0]["embed"].footer.text.endswith("v2026.12.2") and sent[0]["view"].version == "2026.12.2"
