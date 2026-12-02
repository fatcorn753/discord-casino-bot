"""動いている Bot の版。デプロイのたびに打つ日付のタグ（例: 2026.12.2）を VERSION ファイルから読む。"""

from pathlib import Path

from infra.paths import VERSION_PATH

DEV = "dev"


def read_version(path: Path = VERSION_PATH) -> str:
    """VERSION の中身。無い・空なら手元の開発版として "dev"。"""
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return DEV
    return text or DEV
