#!/usr/bin/env python3
"""スキンの絵柄のうち、画像がまだない絵文字を Noto Emoji から取ってきて assets/visual/emoji/ に置く。

使い方（catalogs/skins.yaml に絵柄を足したあと、手元で1回）:
    uv run python scripts/fetch_emoji_icons.py

取ってきた PNG はコミットする。本番では動かさない（scripts/ は本番に配らない）。
"""

import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from infra.catalogs import bind_catalogs  # noqa: E402

bind_catalogs()

from cogs.shared.visual.emoji import emoji_file_name, symbol_path  # noqa: E402
from domain import skins  # noqa: E402

BASE = "https://raw.githubusercontent.com/googlefonts/noto-emoji/v2.047/png/128/emoji_u"
OUT = ROOT / "assets" / "visual" / "emoji"


def main() -> None:
    everything = [*skins.SKINS.values(), *(s for season in skins.SEASONS for s in season.skins)]
    wanted = {s.title_prefix.strip() for s in everything} | {
        v for s in everything for v in (s.reel_symbols or {}).values()
    }
    missing = sorted(x for x in wanted if x and symbol_path(x) is None)
    for symbol in missing:
        name = emoji_file_name(symbol)
        with urllib.request.urlopen(BASE + name, timeout=20) as res:
            (OUT / name).write_bytes(res.read())
        print(f"{symbol} → {name}")
    print(f"{len(missing)} 個を足しました")


if __name__ == "__main__":
    main()
