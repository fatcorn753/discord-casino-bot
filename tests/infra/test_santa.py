"""サンタの箱（1 人 1 回・対象者・中身の受け渡し）。"""

import random

import pytest

from domain import santa
from domain import shop as shop_mod
from infra.db.repositories import open_repositories

G, U, NEW = 1, 10, 11
WISH = "当たりますように"
pytestmark = pytest.mark.real_scope
PELICA = santa.Prize(1, "2,000 ペリカ", pelica=2000)
ITEM = santa.Prize(1, "保険券 ×10", item_id="insurance", qty=10)


def _player(eco, uid, created_at):
    eco.db.conn.execute(
        "INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 100, ?)", (G, uid, created_at)
    )


def test_santa_claim_gives_once(tmp_path):
    eco = open_repositories(str(tmp_path / "t.db"), strict=True)
    _player(eco, U, santa.STARTS_AT - 1)
    a = eco.for_guild(G)
    assert a.shop.santa_claim(U, PELICA, WISH) == "ok"
    assert a.wallet.balance(U) == 2100
    assert a.shop.santa_claim(U, ITEM, WISH) == "done"
    assert a.inventory.items(G, U) == {}


def test_santa_item_is_recorded_so_it_cannot_be_repeated(tmp_path):
    eco = open_repositories(str(tmp_path / "t.db"), strict=True)
    _player(eco, U, santa.STARTS_AT - 1)
    a = eco.for_guild(G)
    assert a.shop.santa_claim(U, ITEM, WISH) == "ok"
    assert a.shop.santa_claim(U, ITEM, WISH) == "done"
    assert a.inventory.items(G, U) == {"insurance": 10}
    assert a.wallet.balance(U) == 100
    reason = eco.db.conn.execute("SELECT reason FROM ledger WHERE kind=?", (santa.LEDGER_KIND,)).fetchone()[0]
    assert WISH in reason


def test_santa_refuses_accounts_made_after_start(tmp_path):
    eco = open_repositories(str(tmp_path / "t.db"), strict=True)
    _player(eco, NEW, santa.STARTS_AT + 1)
    a = eco.for_guild(G)
    assert a.shop.santa_claim(NEW, PELICA, WISH) == "no_account"
    assert a.shop.santa_claim(U, PELICA, WISH) == "no_account"


def test_santa_prizes_exist_in_shop_and_title_is_worthless():
    for prize in santa.PRIZES:
        if prize.item_id:
            assert prize.item_id in shop_mod.BY_ID
    for title_id in santa.TITLE_IDS:
        assert shop_mod.BY_ID[title_id].price == 0 and shop_mod.kept_on_seizure(title_id)
    assert sum(p.weight for p in santa.PRIZES) == 100
    assert santa.draw(random.Random(1)) in santa.PRIZES


def test_santa_extra_boxes_are_paid_and_limited(tmp_path):
    eco = open_repositories(str(tmp_path / "t.db"), strict=True)
    _player(eco, U, santa.STARTS_AT - 1)
    a = eco.for_guild(G)
    assert a.shop.santa_buy(U) == "unopened"  # 無料の箱が先
    assert a.shop.santa_claim(U, ITEM, WISH) == "ok"
    assert a.shop.santa_buy(U) == "balance"  # 残高 100
    eco.db.conn.execute("UPDATE accounts SET balance = 20000 WHERE guild_id=? AND user_id=?", (G, U))
    for _ in range(santa.MAX_PAID):
        assert a.shop.santa_buy(U) == "ok"
        assert a.shop.santa_buy(U) == "unopened"  # 連打しても二重に取らない
        assert a.shop.santa_claim(U, ITEM, WISH) == "ok"
    assert a.shop.santa_buy(U) == "limit"
    assert a.shop.santa_claim(U, ITEM, WISH) == "done"
    assert a.wallet.balance(U) == 20000 - santa.BOX_PRICE * santa.MAX_PAID
    assert a.inventory.items(G, U) == {"insurance": 30}
