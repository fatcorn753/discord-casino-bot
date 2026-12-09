"""持ち物の B/S 評価（#333）: 売れない称号・コレクションは、差し押さえで換金できる額で数える。"""

import pytest

from domain import shop, teiai
from infra.db.repositories import open_repositories

pytestmark = pytest.mark.real_scope

G, UID = 10, 1


def _items_part(tmp_path, item_id: str) -> int:
    tmp_path.mkdir()
    repos = open_repositories(str(tmp_path / "t.db"), strict=True)
    try:
        repos.wallet.for_guild(G).balance(UID)
        repos.inventory.add(G, UID, item_id, 1)
        return repos.assets.for_guild(G).asset_parts(repos.db.now_ts())[UID].get("items", 0)
    finally:
        repos.close()


def test_title_and_collection_count_at_seize_rate(tmp_path):
    for item_id in ("title_rookie", "col_beer"):
        assert _items_part(tmp_path / item_id, item_id) == int(shop.BY_ID[item_id].price * teiai.SEIZE_RATE)


def test_tradable_item_counts_at_full_price_and_named_title_at_zero(tmp_path):
    assert _items_part(tmp_path / "skin", "skin_kuro") == shop.BY_ID["skin_kuro"].price
    assert _items_part(tmp_path / "named", shop.NAMED_TITLE) == 0
