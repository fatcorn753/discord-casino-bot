"""プロジェクト内の基準パス解決（Composition Root / infra 共通）。"""

from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
CATALOGS_DIR = ROOT_DIR / "catalogs"
CONFIG_PATH = ROOT_DIR / "config.json"
DATA_DIR = ROOT_DIR / "data"
DB_PATH = DATA_DIR / "casino.db"
# デプロイ時に git のタグから書き出す（リポジトリには入れない）。本番には .git が無いため
VERSION_PATH = ROOT_DIR / "VERSION"
