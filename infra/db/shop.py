"""ショップの持ち物・装備・消耗品。

表の定義は infra/db/schema/ddl/shop.py にある。
"""

from typing import Any, cast

from domain import santa, teiai
from domain import shop as shop_mod
from domain.errors import Outcome, fail
from domain.ports.bridges import IStatusReader
from domain.ports.contracts import ProfileView, SeizedBelongings, ShopStockInfo
from domain.ports.repos import IShopRepo
from domain.types import CONSUMABLE_EFFECTS, PurchaseResult
from infra.db.account import AccountCore
from infra.db.base import EcoDb, ScopedRepo
from infra.db.inventory import InventoryCore
from infra.db.profile import ProfileCore


class ShopRepo(ScopedRepo, IShopRepo):
    """ショップの持ち物・装備・消耗品。"""

    SLOTS = shop_mod.EQUIP_SLOTS

    def __init__(
        self,
        db: EcoDb,
        account: AccountCore,
        status_reader: IStatusReader,
        guild_id: int = 0,
        strict: bool = False,
        *,
        inventory: InventoryCore | None = None,
        profile: ProfileCore | None = None,
    ) -> None:
        super().__init__(db, guild_id, strict)
        self._account = account
        self._status_reader = status_reader
        self._inventory = inventory or InventoryCore(db)
        self._profile = profile or ProfileCore(db)

    def santa_status(self, user_id: int) -> str:
        """開けられる箱があるか。"ok" / "done"（全部受取済み） / "no_account"（対象外）。"""
        with self._lock:
            if not self._one(
                "SELECT 1 FROM accounts WHERE guild_id=? AND user_id=? AND created_at < ?",
                (self._g(), user_id, santa.STARTS_AT),
            ):
                return "no_account"
            # 箱の数の記録は台帳が兼ねる（品物が当たった場合も、増減 0 の行を残す）。
            # 買った箱は、受け取るまで残るので、再起動で引き直しの途中が消えても失われない
            opened = self._santa_count(user_id, santa.LEDGER_KIND)
            return "ok" if opened < 1 + self.santa_paid(user_id) else "done"

    def santa_paid(self, user_id: int) -> int:
        """追加で買った箱の数。"""
        with self._lock:
            return self._santa_count(user_id, santa.FEE_KIND)

    def _santa_count(self, user_id: int, kind: str) -> int:
        row = self._one(
            "SELECT COUNT(*) AS n FROM ledger WHERE guild_id=? AND user_id=? AND kind=?", (self._g(), user_id, kind)
        )
        return int(row["n"]) if row else 0

    def santa_buy(self, user_id: int) -> str:
        """追加の箱を買う。"ok" / "no_account" / "unopened" / "limit" / "debt" / "balance" を返す。"""
        with self._db.tx():
            status = self.santa_status(user_id)
            if status != "done":
                return "unopened" if status == "ok" else status
            if self.santa_paid(user_id) >= santa.MAX_PAID:
                return "limit"
            gid = self._g()
            if self._account.debt(gid, user_id) > 0:
                return "debt"
            if self._account.raw_balance(gid, user_id) < santa.BOX_PRICE:
                return "balance"
            self._account.apply(gid, user_id, -santa.BOX_PRICE, "サンタの箱の追加", kind=santa.FEE_KIND)
        return "ok"

    def santa_claim(self, user_id: int, prize: santa.Prize, wish: str) -> str:
        """サンタの箱の中身を渡す。"ok" / "done"（受取済み） / "no_account"（対象外）を返す。"""
        with self._db.tx():
            status = self.santa_status(user_id)
            if status != "ok":
                return status
            gid = self._g()
            reason = f"サンタの箱: {prize.label}（願い事: {wish}）"
            if prize.pelica:
                self._account.apply(gid, user_id, prize.pelica, reason, kind=santa.LEDGER_KIND)
            else:
                self._inventory.add(gid, user_id, prize.item_id, prize.qty)
                balance = self._account.raw_balance(gid, user_id)
                self._account.ledger(gid, user_id, 0, balance, reason, kind=santa.LEDGER_KIND)
        return "ok"

    def seize_belongings_for(self, guild_id: int, user_id: int) -> SeizedBelongings:
        """破産で、持ち物・装備・消耗品（デイリー2倍券・保険券）をすべて没収する。没収した品と個数を返す。

        呼び出し側のトランザクションの中で使う。
        """
        owned = self._inventory.items(guild_id, user_id)
        # 名前を変えられる称号（価値 0）は没収しない。持ち物と装備をそのまま残す
        kept = {i: q for i, q in owned.items() if shop_mod.kept_on_seizure(i)}
        kept_title = self._profile.equipment(guild_id, user_id).get(shop_mod.TITLE)
        items = [(i, q) for i, q in owned.items() if i not in kept]
        buff_items = {"daily_boost": shop_mod.DAILY_DOUBLE, "insurance": shop_mod.INSURANCE}
        for buff, charges in self._profile.buffs(guild_id, user_id).items():
            items.append((buff_items[buff], charges))
        self._inventory.delete_for_user(guild_id, user_id)
        self._profile.clear_user(guild_id, user_id)
        for item_id, qty in kept.items():
            self._inventory.add(guild_id, user_id, item_id, qty)
        if kept_title in kept:
            self._profile.equip(guild_id, user_id, shop_mod.TITLE, kept_title)
        return SeizedBelongings(items=tuple(items))

    def shop_stock(self, user_id: int, item_id: str, now: float) -> ShopStockInfo | None:
        """在庫のある品の、このプレイヤーの在庫 {stock: 買える数, max, next_at: 次に1つ増える時刻（満タンなら None）}。在庫のない品は None。

        読み取りだけ（記録がなければ、満タン）。
        """
        rule = shop_mod.STOCK_RULES.get(item_id)
        if rule is None:
            return None
        with self._lock:
            row = self._one(
                "SELECT stock, updated FROM shop_stock WHERE guild_id=? AND user_id=? AND item_id=?",
                (self._g(), user_id, item_id),
            )
        exact = shop_mod.stock_now(rule, row["stock"], row["updated"], now) if row else float(rule.max)
        return {
            "stock": int(exact + 1e-9),
            "exact": exact,
            "max": rule.max,
            "next_at": shop_mod.next_refill_at(rule, exact, now),
        }

    def purchase(
        self,
        user_id: int,
        item_id: str,
        label: str,
        price: int,
        unique: bool,
        qty: int = 1,
        now: float | None = None,
    ) -> PurchaseResult:
        """購入。支払い・持ち物の追加を1回の処理で行う。持っているもの（消耗品以外）は買えない。在庫のある品は、在庫の数まで。"""
        if qty < 1 or price <= 0:
            return PurchaseResult(False, fail("shop_invalid_qty_or_price"))
        total = price * qty
        now = self._now() if now is None else now
        with self._db.tx():
            gid = self._g()
            self._account.ensure(gid, user_id)
            stock = self.shop_stock(user_id, item_id, now)
            if stock is not None and qty > stock["stock"]:
                return PurchaseResult(
                    False,
                    fail("shop_out_of_stock", stock=stock["stock"], next_at=stock["next_at"]),
                    self._account.raw_balance(gid, user_id),
                )
            have = self._inventory.qty(gid, user_id, item_id)
            if unique and have > 0:
                return PurchaseResult(False, fail("already_owned"), self._account.raw_balance(gid, user_id))
            debt = self._account.debt(gid, user_id)
            if debt > 0:
                return PurchaseResult(
                    False,
                    fail("debt_blocks", debt=debt, verb="買い物はできません"),
                    self._account.raw_balance(gid, user_id),
                )
            bal = self._account.raw_balance(gid, user_id)
            if bal < total:
                return PurchaseResult(
                    False,
                    fail("insufficient_balance_need", need=total, balance=bal),
                    bal,
                )
            self._account.apply(
                gid, user_id, -total, f"購入:{label}" + (f"×{qty}" if qty > 1 else ""), kind="shop_purchase"
            )
            if stock is not None:  # 在庫を減らす（減らしたあとの在庫と、その時刻を記録する）
                self._conn.execute(
                    "INSERT INTO shop_stock (guild_id, user_id, item_id, stock, updated) VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(guild_id, user_id, item_id) DO UPDATE SET stock=excluded.stock, updated=excluded.updated",
                    (gid, user_id, item_id, stock["exact"] - qty, now),
                )
            self._inventory.add(gid, user_id, item_id, qty)
            return PurchaseResult(True, balance=self._account.raw_balance(gid, user_id))

    def inventory(self, user_id: int) -> dict[str, int]:
        with self._lock:
            return self._inventory.items(self._g(), user_id)

    def _load_profile(self, guild_id: int, user_id: int) -> dict[str, Any]:
        equipment = self._profile.equipment(guild_id, user_id)
        buffs = self._profile.buffs(guild_id, user_id)
        prof: dict[str, Any] = {"user_id": user_id, **dict.fromkeys(self.SLOTS), "daily_boost": 0, "insurance": 0}
        if equipment or buffs:
            prof["guild_id"] = guild_id
        for slot, item_id in equipment.items():
            if slot in self.SLOTS:
                prof[slot] = item_id
        for buff, charges in buffs.items():
            if buff in ("daily_boost", "insurance"):
                prof[buff] = charges
        return prof

    # ------------------------- 名前を変えられる称号（回収の記念称号） ------------------------- #
    def _title_name_row(self, guild_id: int, user_id: int, item_id: str) -> Any | None:
        return self._one(
            "SELECT name, renames FROM title_names WHERE guild_id=? AND user_id=? AND item_id=?",
            (guild_id, user_id, item_id),
        )

    def title_name(self, user_id: int) -> str | None:
        """その人が付けた称号の名前（付けていなければ None。表示ではカタログの初期名になる）。"""
        item_id = shop_mod.NAMED_TITLE
        with self._lock:
            row = self._title_name_row(self._g(), user_id, item_id)
        return row["name"] if row else None

    def title_renames(self, user_id: int) -> int:
        """自分で名前を変えた回数（1 回目は無料）。"""
        item_id = shop_mod.NAMED_TITLE
        with self._lock:
            row = self._title_name_row(self._g(), user_id, item_id)
        return int(row["renames"]) if row else 0

    def named_title_holders(self) -> set[int]:
        """このサーバーで、名前を変えられる称号を持っている人。"""
        item_id = shop_mod.NAMED_TITLE
        with self._lock:
            return set(self._inventory.holders_of(self._g(), item_id))

    def grant_named_title(self, user_id: int) -> bool:
        """名前を変えられる称号を贈る（管理用。持っていれば何もしない）。贈ったら True。"""
        item_id = shop_mod.NAMED_TITLE
        with self._db.tx():
            gid = self._g()
            if self._inventory.has(gid, user_id, item_id):
                return False
            self._account.ensure(gid, user_id)
            self._inventory.add(gid, user_id, item_id, 1)
            return True

    def rename_title(self, user_id: int, name: str, price: int) -> Outcome[int]:
        """称号の名前を変える。1 回目は無料、2 回目から price を払う。(成功か, 払った額か Failure)。

        name は domain.shop.check_title_name で整えた名前を渡す。
        """
        item_id = shop_mod.NAMED_TITLE
        with self._db.tx():
            gid = self._g()
            if not self._inventory.has(gid, user_id, item_id):
                return False, fail("title_name_not_owned")
            row = self._title_name_row(gid, user_id, item_id)
            renames = int(row["renames"]) if row else 0
            current = (row["name"] if row else None) or shop_mod.BY_ID[item_id].name
            if name == current:
                return False, fail("title_name_same")
            cost = 0 if renames == 0 else price
            if cost > 0:
                debt = self._account.debt(gid, user_id)
                if debt > 0:
                    return False, fail("debt_blocks", debt=debt, verb="名前を変えられません")
                bal = self._account.raw_balance(gid, user_id)
                if bal < cost:
                    return False, fail("insufficient_balance_need", need=cost, balance=bal)
                self._account.apply(gid, user_id, -cost, f"購入:称号の名前の変更（{name}）", kind="shop_purchase")
            self._conn.execute(
                "INSERT INTO title_names (guild_id, user_id, item_id, name, renames) VALUES (?, ?, ?, ?, 1) "
                "ON CONFLICT(guild_id, user_id, item_id) DO UPDATE SET name=excluded.name, renames=renames + 1",
                (gid, user_id, item_id, name),
            )
            return True, cost

    def reset_title_name(self, user_id: int) -> bool:
        """称号の名前を初期名に戻す（管理用）。変えた回数は残す（戻しても、無料の 1 回は戻らない）。戻したら True。"""
        item_id = shop_mod.NAMED_TITLE
        with self._db.tx():
            cur = self._conn.execute(
                "UPDATE title_names SET name=NULL WHERE guild_id=? AND user_id=? AND item_id=? AND name IS NOT NULL",
                (self._g(), user_id, item_id),
            )
            return cur.rowcount > 0

    def get_profile(self, user_id: int, raw: bool = False) -> ProfileView:
        """装備中の称号・カード・演出、消耗品の効果、身分（status）。読み取り専用（口座は作らない）。

        カタギでないとき（借金・延滞・破産者）は、買った称号・カード・演出が「差し押さえ中」なので、装備の欄は None で返り、
        frozen が True になる（装備の記録は残り、カタギに戻ると使える）。raw=True なら、差し押さえ中でも、記録のとおりに返す。
        """
        with self._lock:
            gid = self._g()
            prof = self._load_profile(gid, user_id)
            prof["status"] = self._status_reader.status_for(gid, user_id, self._now())
            title = shop_mod.BY_ID.get(prof["title"]) if prof["title"] else None
            custom = (
                self._title_name_row(gid, user_id, title.id) if title and title.id == shop_mod.NAMED_TITLE else None
            )
            prof["title_name"] = shop_mod.title_text(title, custom["name"] if custom else None) if title else None
        prof["frozen"] = prof["status"] != teiai.KATAGI
        if prof["frozen"] and not raw:
            for slot in self.SLOTS:
                prof[slot] = None
            prof["title_name"] = None
        return cast("ProfileView", prof)

    def equip(self, user_id: int, slot: str, item_id: str | None) -> bool:
        """称号・カードの色・アイコンを装備（None で外す）。持っていないものは装備できない。"""
        if slot not in self.SLOTS:
            raise ValueError(slot)
        with self._db.tx():
            gid = self._g()
            if item_id is None:
                self._profile.unequip(gid, user_id, slot)
                return True
            if not self._inventory.has(gid, user_id, item_id):
                return False
            self._profile.equip(gid, user_id, slot, item_id)
            return True

    def arm(self, user_id: int, item_id: str) -> bool:
        """消耗品を1つ使って、その効果を有効にする。持っていない・消耗品でないものは False。"""
        effect = CONSUMABLE_EFFECTS.get(item_id)
        if effect is None:
            return False
        with self._db.tx():
            gid = self._g()
            if not self._inventory.consume(gid, user_id, item_id, 1):
                return False
            self._profile.add_buff(gid, user_id, effect, 1)
            return True
