"""ショップ・帝愛の競売・装備・称号のアプリケーションサービス。"""

from dataclasses import dataclass

from domain import promo, santa, shop, teiai
from domain.earnings import MemoHistoryEntry, MemoInfo
from domain.errors import Failure, Outcome
from domain.ports.clock import IClock
from domain.ports.contracts import (
    AuctionHorseRow,
    AuctionListing,
    AuctionSnapshot,
    CatalogSnapshot,
    InsiderStock,
    ListingRow,
    ProfileView,
    ShopStockInfo,
    TeiaiMarketListing,
)
from domain.ports.repos import (
    IAuctionRepo,
    IBankRepo,
    IDebtRepo,
    IEarningsRepo,
    IGuildRepo,
    IHorseRepo,
    IKarakuriRepo,
    IP2PRepo,
    IShopRepo,
    IWalletRepo,
)
from domain.types import CONSUMABLE_EFFECTS, MarketPurchase, PurchaseResult


@dataclass(frozen=True)
class BuyItemPrecheck:
    ok: bool
    status: str = ""
    stock: ShopStockInfo | None = None
    balance: int = 0
    total: int = 0
    price: int = 0  # 1 個の値段（特価のときは、値引き後）


@dataclass(frozen=True)
class TitleRename:
    """回収の記念称号の名前を変えた結果。"""

    name: str  # 表示名（全員共通の印つき）
    cost: int  # 払った額（1 回目は 0）
    next_cost: int  # 次に変えるときの料金


class ShopService:
    """ショップ・帝愛の競売・持ち物・称号解決のユースケース調停役。"""

    def __init__(
        self,
        shop_repo: IShopRepo,
        auction: IAuctionRepo,
        horses: IHorseRepo,
        earnings: IEarningsRepo,
        debt: IDebtRepo,
        p2p: IP2PRepo,
        wallet: IWalletRepo,
        guild: IGuildRepo,
        clock: IClock,
        bank: IBankRepo | None = None,
        karakuri: IKarakuriRepo | None = None,
    ) -> None:
        self._clock = clock
        self._shop = shop_repo
        self._auction = auction
        self._horses = horses
        self._earnings = earnings
        self._debt = debt
        self._p2p = p2p
        self._wallet = wallet
        self._guild = guild
        self._bank = bank
        self._karakuri = karakuri

    def peek_balance(self, guild_id: int, user_id: int) -> int:
        me = self._wallet.for_guild(guild_id).peek_stats(user_id)
        return me["balance"] if me else 0

    def stocks_for_items(self, guild_id: int, user_id: int, items: list[shop.Item]) -> dict[str, ShopStockInfo]:
        repo = self._shop.for_guild(guild_id)
        now = self._clock.now_ts()
        out: dict[str, ShopStockInfo] = {}
        for item in items:
            if item.id in shop.STOCK_RULES:
                st = repo.shop_stock(user_id, item.id, now)
                if st is not None:
                    out[item.id] = st
        return out

    def sales(self, guild_id: int) -> dict[str, int]:
        """今週の特価 {品の ID: 値引き（%）}。からくりの店番が決める。"""
        if self._karakuri is None:
            return {}
        return self._karakuri.for_guild(guild_id).promo_values(promo.SALE, self._clock.now_ts())

    def precheck_buy(self, guild_id: int, user_id: int, item: shop.Item, qty: int) -> BuyItemPrecheck:
        shop_repo = self._shop.for_guild(guild_id)
        balance = self._wallet.for_guild(guild_id).balance(user_id)
        price = promo.sale_price(item.price, self.sales(guild_id).get(item.id, 0))
        total = price * qty
        if item.unique and shop_repo.inventory(user_id).get(item.id, 0) > 0:
            return BuyItemPrecheck(ok=False, status="owned", balance=balance, total=total)
        stock = shop_repo.shop_stock(user_id, item.id, self._clock.now_ts())
        if stock is not None and qty > stock["stock"]:
            return BuyItemPrecheck(ok=False, status="out_of_stock", stock=stock, balance=balance, total=total)
        if balance < total:
            return BuyItemPrecheck(ok=False, status="insufficient_balance", balance=balance, total=total)
        return BuyItemPrecheck(ok=True, balance=balance, total=total, price=price)

    def arm_consumable(self, guild_id: int, user_id: int, item_id: str) -> int | None:
        """消耗品を有効化し、有効になった残り枚数を返す（未所持なら None）。"""
        repo = self._shop.for_guild(guild_id)
        if not repo.arm(user_id, item_id):
            return None
        return int(repo.get_profile(user_id)[CONSUMABLE_EFFECTS[item_id]])

    def catalog_snapshot(self, guild_id: int, user_id: int, tab: str, items: list[shop.Item]) -> CatalogSnapshot:
        """カタログ画面描画・選択肢構築用のスナップショットを 1 回の取得で組む。"""
        inv = self._shop.for_guild(guild_id).inventory(user_id)
        balance = self.peek_balance(guild_id, user_id)
        waiting = (
            len(self._auction.for_guild(guild_id).auction_list(self._clock.now_ts()))
            + len(self._horses.for_guild(guild_id).auction_horses(self._clock.now_ts()))
            if tab == "home"
            else 0
        )
        stocks = self.stocks_for_items(guild_id, user_id, items) if tab != "home" else {}
        return {"inv": inv, "balance": balance, "waiting": waiting, "stocks": stocks, "sales": self.sales(guild_id)}

    def auction_snapshot(
        self,
        guild_id: int,
        user_id: int,
        tab: str | None,
        p2p_enabled: bool,
        kind: str | None,
        mode: str | None,
        order: str,
        limit: int,
    ) -> AuctionSnapshot:
        """競売画面描画・選択肢構築用のスナップショット（二重クエリ防止）。"""
        now = self._clock.now_ts()
        listed = self._auction.for_guild(guild_id).auction_list(now)
        market = self._auction.for_guild(guild_id).market_list(now)
        horses = self._horses.for_guild(guild_id).auction_horses(now)
        p2p_repo = self._p2p.for_guild(guild_id)
        p2p_total = p2p_repo.p2p_count(now) if p2p_enabled else 0
        resolved_tab = tab if tab is not None else ("players" if p2p_enabled and p2p_total else "teiai")
        if not p2p_enabled:
            resolved_tab = "teiai"
        p2p_rows: list[tuple[ListingRow, str]] = []
        if resolved_tab == "players":
            rows = p2p_repo.p2p_active(kind, now, limit=limit, mode=mode, order=order)
            p2p_rows = [(r, p2p_repo.p2p_label(r)) for r in rows]
        return {
            "balance": self.peek_balance(guild_id, user_id),
            "listed": listed,
            "market": market,
            "horses": horses,
            "p2p_total": p2p_total,
            "tab": resolved_tab,
            "p2p_rows": p2p_rows,
        }

    def equipped_title(self, guild_id: int, user_id: int) -> str | None:
        """装備中の称号の表示名（回収の記念称号は、全員共通の印とその人の名前）。"""
        return self._shop.for_guild(guild_id).get_profile(user_id)["title_name"]

    def named_title_texts(self, guild_id: int, user_id: int) -> list[str]:
        """その人の記念称号の表示名（ニックネームから称号を外すとき、既知の称号として使う）。持っていなければ空。"""
        repo = self._shop.for_guild(guild_id)
        if not repo.inventory(user_id).get(shop.NAMED_TITLE):
            return []
        item = shop.BY_ID[shop.NAMED_TITLE]
        return [shop.title_text(item, repo.title_name(user_id)), shop.title_text(item)]

    # ------------------------------ 回収の記念称号の名前 ------------------------------ #
    def title_name(self, guild_id: int, user_id: int) -> str:
        """記念称号のいまの名前（印なし。変えていなければ初期名）。"""
        return self._shop.for_guild(guild_id).title_name(user_id) or shop.BY_ID[shop.NAMED_TITLE].name

    def title_rename_cost(self, guild_id: int, user_id: int) -> int:
        """次に名前を変えるときの料金（1 回目は 0）。"""
        renames = self._shop.for_guild(guild_id).title_renames(user_id)
        return 0 if renames == 0 else shop.NAMED_TITLE_RENAME_PRICE

    def rename_title(self, guild_id: int, user_id: int, raw_name: str) -> Outcome[TitleRename]:
        """回収の記念称号の名前を変える。1 回目は無料、2 回目からカタログの料金を払う。"""
        _ok, checked = shop.check_title_name(raw_name)
        if isinstance(checked, Failure):
            return False, checked
        _done, result = self._shop.for_guild(guild_id).rename_title(user_id, checked, shop.NAMED_TITLE_RENAME_PRICE)
        if isinstance(result, Failure):
            return False, result
        item = shop.BY_ID[shop.NAMED_TITLE]
        return True, TitleRename(shop.title_text(item, checked), result, shop.NAMED_TITLE_RENAME_PRICE)

    def nick_tag(self, guild_id: int, user_id: int) -> str | None:
        status = self._debt.for_guild(guild_id).status(user_id)
        if status != teiai.KATAGI:
            return teiai.STATUS_NAME[status]
        if self._guild.nick_pref(guild_id, user_id):
            return self.equipped_title(guild_id, user_id)
        return (
            teiai.STATUS_NAME[teiai.WEALTHY]
            if self._wallet.for_guild(guild_id).display_status(user_id) == teiai.WEALTHY
            else None
        )

    # ------------------------------ 買う・身につける（Cog から使う） ------------------------------ #
    def inventory(self, guild_id: int, user_id: int) -> dict[str, int]:
        return self._shop.for_guild(guild_id).inventory(user_id)

    def profile(self, guild_id: int, user_id: int) -> ProfileView:
        return self._shop.for_guild(guild_id).get_profile(user_id)

    def purchase(self, guild_id: int, user_id: int, item: shop.Item, qty: int, price: int) -> PurchaseResult:
        """買う。price は precheck_buy が返した 1 個の値段（確認している間に特価が終わっても、見せた値段で売る）。"""
        return self._shop.for_guild(guild_id).purchase(
            user_id, item.id, shop.label(item), price, item.unique, qty=qty, now=self._clock.now_ts()
        )

    def equip(self, guild_id: int, user_id: int, slot: str, item_id: str | None) -> bool:
        """slot に item_id を身につける（None なら外す）。"""
        return self._shop.for_guild(guild_id).equip(user_id, slot, item_id)

    def auction_list(self, guild_id: int) -> list[AuctionListing]:
        return self._auction.for_guild(guild_id).auction_list(self._clock.now_ts())

    def auction_buy(self, guild_id: int, user_id: int, item_id: str, qty: int) -> PurchaseResult:
        return self._auction.for_guild(guild_id).auction_buy(user_id, item_id, qty, self._clock.now_ts())

    # ---- 帝愛の出品（#72） ----
    def market_list(self, guild_id: int) -> list[TeiaiMarketListing]:
        return self._auction.for_guild(guild_id).market_list(self._clock.now_ts())

    def market_buy(self, guild_id: int, user_id: int, listing_id: int, qty: int) -> MarketPurchase:
        return self._auction.for_guild(guild_id).market_buy(user_id, listing_id, qty, self._clock.now_ts())

    def auction_horses(self, guild_id: int) -> list[AuctionHorseRow]:
        return self._horses.for_guild(guild_id).auction_horses(self._clock.now_ts())

    def auction_buy_horse(self, guild_id: int, user_id: int, horse_id: int) -> PurchaseResult:
        return self._horses.for_guild(guild_id).auction_buy_horse(user_id, horse_id, self._clock.now_ts())

    def insider_stock(self, guild_id: int) -> InsiderStock | None:
        return self._earnings.for_guild(guild_id).insider_stock(self._clock.now_ts())

    def insider_price(self, guild_id: int) -> int | None:
        """週1決算メモの、次の1枚のオークション価格（サーバーで売れた枚数で逓増・#155）。"""
        return self._earnings.for_guild(guild_id).insider_price(self._clock.now_ts())

    def insider_buy(self, guild_id: int, user_id: int) -> Outcome[MemoInfo]:
        return self._earnings.for_guild(guild_id).insider_buy(user_id, self._clock.now_ts())

    def memo_history(self, guild_id: int, user_id: int) -> list[MemoHistoryEntry]:
        """買ったメモの一覧（新しい順・本人のぶんだけ）。"""
        return self._earnings.for_guild(guild_id).memo_history(user_id)

    def rumor_stock(self, guild_id: int) -> InsiderStock | None:
        """平時の噂メモの在庫（漏れている噂があるときだけ・#155）。"""
        return self._earnings.for_guild(guild_id).rumor_stock(self._clock.now_ts())

    def rumor_price(self, guild_id: int) -> int | None:
        """平時の噂メモのいまの値段。サーモスタットの長期規模 E に比例する基準額 × 残り在庫の逓増（#155）。"""
        return self._earnings.for_guild(guild_id).rumor_price(self._clock.now_ts(), self._rumor_capacity(guild_id))

    def _rumor_capacity(self, guild_id: int) -> float:
        """噂メモの価格の基になる、サーモスタットの長期規模 E。"""
        return (
            self._bank.for_guild(guild_id).bank_status(self._clock.now_ts())["thermostat"]["capacity"]
            if self._bank
            else 0.0
        )

    def rumor_buy(self, guild_id: int, user_id: int, price: int) -> Outcome[MemoInfo]:
        """平時の噂メモを買う。price は確認画面に表示した値だが、課金はリポジトリが tx 内で
        capacity から再計算したいまの価格で行う（旧い表示価格のまま買わせない）。"""
        return self._earnings.for_guild(guild_id).rumor_buy(
            user_id, self._clock.now_ts(), self._rumor_capacity(guild_id)
        )

    def santa_status(self, guild_id: int, user_id: int) -> str:
        """箱を開けられるか（"ok" / "done" / "no_account" / "ended"）。買った箱は、終了後でも開けられる。"""
        repo = self._shop.for_guild(guild_id)
        status = repo.santa_status(user_id)
        if self._clock.now_ts() < santa.ENDS_AT or (status == "ok" and repo.santa_paid(user_id) > 0):
            return status
        return "ended"

    def santa_extra_left(self, guild_id: int, user_id: int) -> int:
        """いま追加で買える箱の数（開けていない箱があるときは 0）。"""
        if self.santa_status(guild_id, user_id) != "done":
            return 0
        return santa.MAX_PAID - self._shop.for_guild(guild_id).santa_paid(user_id)

    def santa_buy(self, guild_id: int, user_id: int) -> str:
        if self._clock.now_ts() >= santa.ENDS_AT:
            return "ended"
        return self._shop.for_guild(guild_id).santa_buy(user_id)

    def santa_claim(self, guild_id: int, user_id: int, prize: santa.Prize, wish: str) -> str:
        """確定した中身を渡す。終了前に引いたものは、終了後でも受け取れる。"""
        return self._shop.for_guild(guild_id).santa_claim(user_id, prize, wish)
