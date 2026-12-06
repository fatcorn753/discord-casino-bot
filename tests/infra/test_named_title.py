"""回収の記念称号（名前を変えられる限定称号）: カタログ・名前の規則・名前の変更・価値 0・没収されない・表示。"""

import asyncio
import time
from types import SimpleNamespace

import discord
import pytest

from cogs.economy import embeds as economy_embeds
from cogs.shared import ranking
from cogs.shop import actions as shop_actions
from cogs.shop.views import ShopView
from domain import nick, p2p, shop, teiai
from domain.errors import Failure
from infra.db.repositories import open_repositories
from tests.fakes import as_interaction, must
from tests.support import make_ranking_repos, make_shop_cog, make_test_bot, set_test_balance, set_test_debt

U, A = 1, 2
PRICE = shop.NAMED_TITLE_RENAME_PRICE
ITEM = shop.BY_ID[shop.NAMED_TITLE]


@pytest.fixture
def eco(tmp_path):
    return open_repositories(str(tmp_path / "t.db"))


def held(eco, user_id=U):
    return eco.shop.inventory(user_id).get(shop.NAMED_TITLE, 0)


# ----------------------------- カタログ ----------------------------- #
def test_named_title_is_a_limited_title_that_is_not_sold():
    assert ITEM.kind == shop.TITLE and ITEM.limited and ITEM.price == 0
    assert ITEM.name == "インフレ作成者" and ITEM.mark == "🎈"
    assert ITEM not in shop.of_kind(shop.TITLE)  # ショップの一覧に出ない
    assert ITEM in shop.of_kind(shop.TITLE, include_limited=True)
    assert 0 < PRICE and shop.NAMED_TITLE_WORD == "インフレ"


def test_named_title_cannot_be_bought(eco):
    res = eco.shop.purchase(U, ITEM.id, shop.label(ITEM), ITEM.price, ITEM.unique)
    assert not res.ok and held(eco) == 0


# ----------------------------- 名前の規則 ----------------------------- #
@pytest.mark.parametrize(
    ("raw", "name"),
    [
        ("インフレ作成者", "インフレ作成者"),
        ("ｲﾝﾌﾚ王", "インフレ王"),  # 半角カナは NFKC で全角に揃える
        ("  インフレの帝王 ", "インフレの帝王"),
        ("ＩＮＦＬＡインフレ", "INFLAインフレ"),
    ],
)
def test_check_title_name_accepts_and_normalizes(raw, name):
    assert shop.check_title_name(raw) == (True, name)


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        ("", "title_name_empty"),
        ("   ", "title_name_empty"),
        ("ただの人", "title_name_needs_word"),
        ("インフ レ", "title_name_needs_word"),
        ("イン\nフレ", "title_name_invalid_chars"),
        ("インフレ\n", "title_name_invalid_chars"),  # 前後の改行も弾く
        ("@everyone インフレ", "title_name_invalid_chars"),
        ("<@123>インフレ", "title_name_invalid_chars"),
        ("インフレ【王】", "title_name_invalid_chars"),  # ニックネームの【】を壊す
        ("httpインフレ", "title_name_invalid_chars"),
        ("インフレ" * 3 + "王", "title_name_too_long"),
    ],
)
def test_check_title_name_rejects(raw, code):
    ok, reason = shop.check_title_name(raw)
    assert not ok and isinstance(reason, Failure) and reason.code == code


def test_longest_name_fits_in_the_nickname_limit():
    longest = "インフレ" * (shop.NAMED_TITLE_MAX // 4)
    assert shop.check_title_name(longest)[0]
    title = shop.title_text(ITEM, longest)
    built = nick.build("とても長いニックネームのひと" * 3, title)
    assert nick.ulen(built) <= nick.NICK_LIMIT and built.endswith(nick.suffix(title))


# ----------------------------- 付与・名前の変更 ----------------------------- #
def test_grant_is_idempotent(eco):
    assert eco.shop.grant_named_title(U)
    assert not eco.shop.grant_named_title(U)
    assert held(eco) == 1 and eco.shop.title_name(U) is None


def test_first_rename_is_free_and_later_ones_cost(eco):
    eco.shop.grant_named_title(U)
    eco.wallet.credit(U, PRICE, "テスト")
    before = eco.wallet.balance(U)
    assert eco.shop.rename_title(U, "インフレの王", PRICE) == (True, 0)
    assert eco.wallet.balance(U) == before
    assert eco.shop.rename_title(U, "インフレの神", PRICE) == (True, PRICE)
    assert eco.wallet.balance(U) == before - PRICE
    assert eco.shop.title_name(U) == "インフレの神" and eco.shop.title_renames(U) == 2
    reasons = [r[0] for r in eco.db.conn.execute("SELECT reason FROM ledger WHERE user_id=?", (U,))]
    assert any(r.startswith("購入:称号の名前の変更") for r in reasons)  # 台帳ではショップの購入に数える


def test_rename_failures(eco):
    assert must(eco.shop.rename_title(U, "インフレの王", PRICE)[1]).code == "title_name_not_owned"
    eco.shop.grant_named_title(U)
    assert must(eco.shop.rename_title(U, ITEM.name, PRICE)[1]).code == "title_name_same"
    assert eco.shop.rename_title(U, "インフレの王", PRICE)[0]
    with eco.db.tx():
        set_test_balance(eco, U, PRICE - 1)
    assert must(eco.shop.rename_title(U, "インフレの神", PRICE)[1]).code == "insufficient_balance_need"
    with eco.db.tx():
        set_test_balance(eco, U, PRICE * 2)
        set_test_debt(eco, U, 100)
    assert must(eco.shop.rename_title(U, "インフレの神", PRICE)[1]).code == "debt_blocks"
    assert eco.shop.title_name(U) == "インフレの王" and eco.shop.title_renames(U) == 1


def test_admin_reset_restores_the_initial_name_but_keeps_the_count(eco):
    eco.shop.grant_named_title(U)
    assert not eco.shop.reset_title_name(U)  # 初期名のままなら、戻すものがない
    eco.shop.rename_title(U, "インフレの王", PRICE)
    assert eco.shop.reset_title_name(U)
    assert eco.shop.title_name(U) is None and eco.shop.title_renames(U) == 1
    eco.wallet.credit(U, PRICE, "テスト")
    assert eco.shop.rename_title(U, "インフレの王", PRICE) == (True, PRICE)  # 戻しても、無料の 1 回は戻らない


def test_services_rename_and_admin(tmp_path):
    bot = make_test_bot(str(tmp_path / "s.db"))
    eco, svc = bot.repos, bot.services
    assert svc.admin.grant_named_title(0, U)
    assert svc.shop.title_rename_cost(0, U) == 0
    ok, result = svc.shop.rename_title(0, U, "ｲﾝﾌﾚ大臣")
    assert ok and result.name == "🎈インフレ大臣" and result.cost == 0 and result.next_cost == PRICE
    assert svc.shop.title_rename_cost(0, U) == PRICE
    ok, reason = svc.shop.rename_title(0, U, "大臣")
    assert not ok and reason.code == "title_name_needs_word"
    eco.shop.equip(U, shop.TITLE, shop.NAMED_TITLE)
    assert svc.shop.equipped_title(0, U) == "🎈インフレ大臣"
    assert svc.shop.named_title_texts(0, U) == ["🎈インフレ大臣", "🎈インフレ作成者"]
    assert svc.admin.reset_title_name(0, U) and svc.shop.equipped_title(0, U) == "🎈インフレ作成者"
    assert svc.shop.named_title_texts(0, A) == []


# ----------------------------- 価値 0・没収されない・売れない ----------------------------- #
def test_named_title_adds_nothing_to_assets(eco):
    eco.wallet.balance(U)
    before = {uid: net for uid, net, _ in eco.assets.net_assets()}[U]
    eco.shop.grant_named_title(U)
    after = {uid: net for uid, net, _ in eco.assets.net_assets()}[U]
    assert after == before


def test_named_title_is_not_tradable(eco):
    eco.shop.grant_named_title(U)
    assert not p2p.tradable(shop.NAMED_TITLE)
    ok, _reason = eco.p2p.p2p_list(U, "item", shop.NAMED_TITLE, 1, "fixed", 1_000, None, time.time())
    assert not ok and held(eco) == 1


def test_bankruptcy_keeps_the_named_title_and_does_not_auction_it(eco):
    eco.wallet.credit(U, 100_000, "テスト")
    lucky = shop.BY_ID["title_lucky"]
    assert eco.shop.purchase(U, lucky.id, lucky.name, lucky.price, True).ok
    eco.shop.grant_named_title(U)
    eco.shop.rename_title(U, "インフレの王", PRICE)
    eco.shop.equip(U, shop.TITLE, shop.NAMED_TITLE)
    with eco.db.tx():
        set_test_balance(eco, U, 0)
        set_test_debt(eco, U, 40_000)
    ok, result = eco.debt.bankrupt(U)
    assert ok and result["shop_value"] == int(lucky.price * teiai.SEIZE_RATE)  # 記念称号は換金額に入らない
    assert eco.shop.inventory(U) == {shop.NAMED_TITLE: 1}  # ほかの品は没収、記念称号は残る
    assert eco.shop.get_profile(U, raw=True)["title"] == shop.NAMED_TITLE  # 装備もそのまま
    assert eco.shop.title_name(U) == "インフレの王"
    listed = {x["item_id"] for x in eco.auction.auction_list(time.time() + 1)}
    assert shop.NAMED_TITLE not in listed


# ----------------------------- 表示 ----------------------------- #
def test_profile_shows_the_mark_and_the_name_and_hides_it_while_frozen(eco):
    eco.shop.grant_named_title(U)
    eco.shop.equip(U, shop.TITLE, shop.NAMED_TITLE)
    assert eco.shop.get_profile(U)["title_name"] == "🎈インフレ作成者"
    eco.shop.rename_title(U, "インフレの王", PRICE)
    assert eco.shop.get_profile(U)["title_name"] == "🎈インフレの王"
    with eco.db.tx():
        set_test_debt(eco, U, 100)
    assert eco.shop.get_profile(U)["title_name"] is None  # 借金中は、ほかの称号と同じく差し押さえ中の表示
    assert eco.shop.get_profile(U, raw=True)["title_name"] == "🎈インフレの王"


def test_ordinary_title_name_is_unchanged(eco):
    eco.wallet.credit(U, 10_000, "テスト")
    rookie = shop.BY_ID["title_rookie"]
    assert eco.shop.purchase(U, rookie.id, rookie.name, rookie.price, True).ok
    eco.shop.equip(U, shop.TITLE, rookie.id)
    assert eco.shop.get_profile(U)["title_name"] == rookie.name


def test_balance_card_shows_the_custom_name(tmp_path):
    bot = make_test_bot(str(tmp_path / "b.db"))
    bot.repos.shop.grant_named_title(U)
    bot.repos.shop.rename_title(U, "インフレの王", PRICE)
    bot.repos.shop.equip(U, shop.TITLE, shop.NAMED_TITLE)
    card = must(bot.services.economy.balance_card(0, U, U))
    e = economy_embeds.balance_embed(card, "たつ", "https://example.invalid/a.png")
    assert "## 🏷️ 🎈インフレの王" in must(e.description)


@pytest.mark.parametrize("measure", ["gross", "net", "liquid_net", "liquid"])
def test_ranking_marks_holders(eco, measure):
    """総資産・純資産・運転資本・流動資産のどのタブでも、同じ印が出る。"""
    eco.wallet.balance(U)
    eco.wallet.balance(A)
    eco.shop.grant_named_title(U)
    text = must(ranking.build_embed(make_ranking_repos(eco), None, "🏆", measure=measure).description)
    line_u = next(line for line in text.splitlines() if f"<@{U}>" in line)
    line_a = next(line for line in text.splitlines() if f"<@{A}>" in line)
    assert ITEM.mark in line_u and ITEM.mark not in line_a


# ------------------- 持ち物の画面の「記念称号の名前を変える」 ------------------- #
class _Resp:
    def __init__(self, it):
        self._it = it

    def is_done(self):
        return self._it.done

    async def send_message(self, *a, **kw):
        self._it.done = True
        self._it.sent.append(kw)

    async def defer(self, **kw):
        self._it.done = True


class _It:
    def __init__(self, uid):
        self.user = SimpleNamespace(id=uid, display_name="テスト")
        self.guild_id = 0
        self.guild = None  # ニックネームの反映は、ShopCog のブリッジの担当（ここでは呼ばない）
        self.done = False
        self.sent = []
        self.response = _Resp(self)
        self.followup = SimpleNamespace(send=self._follow)

    async def _follow(self, *a, **kw):
        self.sent.append(kw)


def rename(cog, interaction, name, confirm_fn=None):
    return shop_actions.rename_title(cog, interaction, name, confirm_fn=confirm_fn)


def _button_labels(view):
    return [c.label for c in view.children if isinstance(c, discord.ui.Button)]


def test_rename_button_only_for_holders(tmp_path):
    bot = make_test_bot(str(tmp_path / "v.db"))
    cog = make_shop_cog(bot)

    async def build():
        return ShopView(cog, U, 0, screen="inv")

    assert not any("記念称号" in (x or "") for x in _button_labels(asyncio.run(build())))
    bot.repos.shop.grant_named_title(U)
    assert any("記念称号" in (x or "") for x in _button_labels(asyncio.run(build())))


def test_rename_free_then_confirmed_paid(tmp_path):
    bot = make_test_bot(str(tmp_path / "c.db"))
    cog = make_shop_cog(bot)
    bot.repos.shop.grant_named_title(U)
    it = _It(U)
    asyncio.run(rename(cog, as_interaction(it), "ｲﾝﾌﾚ大臣"))
    assert "変えました" in it.sent[-1]["embed"].title and "🎈インフレ大臣" in it.sent[-1]["embed"].description

    asked = []

    async def decline(interaction, title, description, label):
        asked.append(description)
        return False

    it = _It(U)
    asyncio.run(rename(cog, as_interaction(it), "インフレの神", decline))
    assert asked and f"{PRICE:,}" in asked[0] and bot.repos.shop.title_name(U) == "インフレ大臣"

    it = _It(U)
    asyncio.run(rename(cog, as_interaction(it), "ただの神", decline))  # 規則違反は、払う確認の前に断る
    assert len(asked) == 1 and "インフレ" in it.sent[-1]["embed"].description

    async def agree(interaction, title, description, label):
        interaction.done = True  # 本物の confirm_action は、確認の投稿で応答を済ませる
        return True

    bot.repos.wallet.credit(U, PRICE, "テスト")
    before = bot.repos.wallet.balance(U)
    it = _It(U)
    asyncio.run(rename(cog, as_interaction(it), "インフレの神", agree))
    assert bot.repos.shop.title_name(U) == "インフレの神" and bot.repos.wallet.balance(U) == before - PRICE
