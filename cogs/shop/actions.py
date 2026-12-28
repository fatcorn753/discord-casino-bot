"""ショップの購入・競売・使用・装備・解除・称号表示切替のアクション群。"""

import datetime
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any, cast

import discord

from cogs.shared import ui
from cogs.shared.confirm import confirm_action, confirmed_reply, user_session
from cogs.shared.messages import format_failure, format_memo
from cogs.shop.discord_ops import ShopError, apply_title_nick, nick_blocker, set_color_role
from cogs.shop.embeds import SLOT_OF_KIND, UNEQUIP_NAMES, market_label, stock_text
from domain import relics, shop
from domain.earnings import MemoHistoryEntry
from domain.errors import Failure

if TYPE_CHECKING:
    from cogs.shop.cog import ShopCog


async def _complete_purchase(reply: Callable[..., Any], title: str, target_text: str, res: Any, hint: str) -> None:
    if not res.ok:
        await reply(embed=ui.error_embed("買えませんでした", format_failure(res.reason)), ephemeral=True)
        return
    await reply(
        embed=ui.ok_embed(title, f"{target_text}\n残高: **{ui.pelica(res.balance)}**\n{hint}"),
        ephemeral=True,
    )


def _item_hint(unique: bool) -> str:
    return "「🎒 持ち物」の画面で身につけましょう。" if unique else "「🎒 持ち物」の画面で使えます。"


async def buy_auction_horse(
    cog: "ShopCog", interaction: discord.Interaction, horse_id: int, *, confirm_fn: Callable | None = None
) -> None:
    """競売の馬を買う（買い物の間は「プレイ中」にする）。"""
    fn = confirm_action if confirm_fn is None else confirm_fn
    async with user_session(cog._sessions, interaction, "いまは買えません") as ok:
        if not ok:
            return
        gid = ui.guild_id_of(interaction)
        uid = interaction.user.id
        horse = next((h for h in cog.service.auction_horses(gid) if h["id"] == horse_id), None)
        if horse is None:
            await ui.reply_error(interaction, "その馬は、もう売れてしまいました。", title="買えませんでした")
            return
        reply = await confirmed_reply(
            interaction,
            horse["price"] >= cog.CONFIRM_FROM,
            "競売で買いますか？",
            f"{horse['silks']} **{horse['name']}**\n約 {ui.pelica(horse['price'])} かかります。",
            "買う",
            confirm_fn=fn,
        )
        if reply is None:
            return
        res = cog.service.auction_buy_horse(gid, uid, horse_id)
        await _complete_purchase(
            reply,
            "競売で競走馬を買いました",
            f"{horse['silks']} **{horse['name']}**",
            res,
            "`/競馬 厩舎` で、出走を申し込めます。",
        )


async def buy_auction(
    cog: "ShopCog",
    interaction: discord.Interaction,
    item_id: str,
    qty: int = 1,
    *,
    confirm_fn: Callable | None = None,
) -> None:
    """競売で買う。買い物の間は「プレイ中」にする。"""
    fn = confirm_action if confirm_fn is None else confirm_fn
    it = shop.BY_ID.get(item_id)
    if it is None:
        await ui.reply_error(interaction, "競売の画面で選んでください。", title="品が見つかりません")
        return
    async with user_session(cog._sessions, interaction, "いまは買えません") as ok:
        if not ok:
            return
        gid = ui.guild_id_of(interaction)
        uid = interaction.user.id
        qty = 1 if it.unique else qty
        entry = next((x for x in cog.service.auction_list(gid) if x["item_id"] == item_id), None)
        if entry is None:
            await ui.reply_error(interaction, "その品は、もう売れてしまいました。", title="買えませんでした")
            return
        name_qty = f"**{shop.label(it)}**" + (f" ×{qty}" if qty > 1 else "")
        reply = await confirmed_reply(
            interaction,
            entry["price"] * min(qty, entry["qty"]) >= cog.CONFIRM_FROM,
            "競売で買いますか？",
            f"{name_qty}\n約 {ui.pelica(entry['price'] * qty)} かかります。",
            "買う",
            confirm_fn=fn,
        )
        if reply is None:
            return
        res = cog.service.auction_buy(gid, uid, item_id, qty)
        await _complete_purchase(reply, "競売で買いました", name_qty, res, _item_hint(it.unique))


async def buy_teiai_market(
    cog: "ShopCog",
    interaction: discord.Interaction,
    listing_id: int,
    qty: int = 1,
    *,
    confirm_fn: Callable | None = None,
) -> None:
    """帝愛の期間限定の出品を買う(#72)。闇市品は、買ったあとに本当の中身を知らせる。"""
    fn = confirm_action if confirm_fn is None else confirm_fn
    async with user_session(cog._sessions, interaction, "いまは買えません") as ok:
        if not ok:
            return
        gid = ui.guild_id_of(interaction)
        uid = interaction.user.id
        entry = next((x for x in cog.service.market_list(gid) if x["id"] == listing_id), None)
        if entry is None:
            await ui.reply_error(
                interaction, "その出品は、もう売り切れたか、期間が終わりました。", title="買えませんでした"
            )
            return
        it = shop.BY_ID[entry["item_id"]]
        qty = 1 if it.unique else min(qty, entry["qty"])
        name_qty = f"**{market_label(entry)}**" + (f" ×{qty}" if qty > 1 else "")
        warn = "\n闇市品です。中身は買うまで分からず、返品はできません。" if entry["black"] else ""
        reply = await confirmed_reply(
            interaction,
            entry["black"] or entry["price"] * qty >= cog.CONFIRM_FROM,
            "帝愛の出品を買いますか？",
            f"{name_qty}\n約 {ui.pelica(entry['price'] * qty)} かかります。{warn}",
            "買う",
            confirm_fn=fn,
        )
        if reply is None:
            return
        res = cog.service.market_buy(gid, uid, listing_id, qty)
        if not res.ok:
            await ui.reply_error(interaction, format_failure(res.reason), title="買えませんでした")
            return
        got = shop.BY_ID[res.got]
        match res.outcome:
            case "worse":
                reveal = f"\n😱 鑑定の結果……中身は **{shop.label(got)}** でした。闇市なので、返品はできません。"
            case "better":
                reveal = f"\n✨ 鑑定の結果……中身はなんと **{shop.label(got)}** でした！"
            case _ if entry["black"]:
                reveal = "\n🔍 鑑定の結果、表示どおりの品でした。"
            case _:
                reveal = ""
        await reply(
            embed=ui.ok_embed(
                "帝愛の出品を買いました",
                f"{name_qty}{reveal}\n残高: **{ui.pelica(res.balance)}**\n{_item_hint(got.unique)}",
            ),
            ephemeral=True,
        )


async def buy_insider_memo(
    cog: "ShopCog", interaction: discord.Interaction, it, *, confirm_fn: Callable | None = None
) -> None:
    """帝愛市の、週1の決算メモ（#155: オークション価格・告知後のみ）。持ち物には増えず、買うとその場で、本人にだけメモが見える。"""
    fn = confirm_action if confirm_fn is None else confirm_fn
    async with user_session(cog._sessions, interaction, "いまは買えません") as ok:
        if not ok:
            return
        gid = ui.guild_id_of(interaction)
        uid = interaction.user.id
        stock = cog.service.insider_stock(gid)
        price = cog.service.insider_price(gid)
        if stock is None or price is None or stock["left"] <= 0:
            why = (
                "いま、売れる情報はありません（次の決算が決まるまで、お待ちください）。"
                if stock is None or price is None
                else "この決算の裏情報メモは、売り切れです（サーバーで5枚まで）。"
            )
            await ui.reply_error(interaction, why, title="買えません")
            return
        reply = await confirmed_reply(
            interaction,
            True,
            "購入しますか？",
            f"**{it.name}**\n{ui.pelica(price)} かかります（残り {stock['left']}/{stock['total']} 枚）。\n"
            "買われるほど値上がりするオークション形式です。確度は約65%で、ガセもあります。\n"
            "月曜9:00の告知のあとにだけ売り出されます。",
            "買う",
            confirm_fn=fn,
        )
        if reply is None:
            return
        done, result = cog.service.insider_buy(gid, uid)
        if not done:
            await ui.reply_error(interaction, format_failure(result), title="買えませんでした")
            return
        assert not isinstance(result, Failure)
        await reply(embed=ui.embed("🕵️ 裏情報メモ（決算・帝愛市）", format_memo(result), ui.DARK), ephemeral=True)


_JST = datetime.timezone(datetime.timedelta(hours=9))


class MemoHistoryView(discord.ui.View):
    """買ったメモを選んで見直す選択肢。選ぶと、買ったときと同じ文面を本人にだけ出す（残高・在庫は変わらない）。"""

    def __init__(self, entries: Sequence[MemoHistoryEntry], user_id: int) -> None:
        super().__init__(timeout=300)
        self._entries = list(entries)
        self._user_id = user_id
        select: discord.ui.Select[MemoHistoryView] = discord.ui.Select(
            placeholder="見直すメモを選ぶ",
            options=[
                discord.SelectOption(label=_memo_history_label(e)[:100], value=str(i))
                for i, e in enumerate(self._entries)
            ],
        )
        select.callback = self._on_pick
        self.add_item(select)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self._user_id

    async def _on_pick(self, interaction: discord.Interaction) -> None:
        entry = self._entries[int(ui.selected_values(interaction)[0])]
        title = "🕵️ 裏情報メモ（決算・帝愛市）" if entry.info.kind == "earnings" else "📢 噂メモ（帝愛市）"
        await interaction.response.send_message(embed=ui.embed(title, format_memo(entry.info), ui.DARK), ephemeral=True)


def _memo_history_label(e: MemoHistoryEntry) -> str:
    kind = "決算メモ" if e.info.kind == "earnings" else "噂メモ"
    when = datetime.datetime.fromtimestamp(e.ts, tz=_JST).strftime("%m/%d %H:%M")
    return f"{kind}（{e.info.symbol_name}・{when}・{e.price:,}ペリカ）"


async def show_memo_history(cog: "ShopCog", interaction: discord.Interaction) -> None:
    """帝愛市で買ったメモを一覧にして、選んだものを本人にだけ再表示する。"""
    entries = cog.service.memo_history(ui.guild_id_of(interaction), interaction.user.id)
    if not entries:
        await ui.reply_error(interaction, "まだ、帝愛市でメモを買っていません。", title="買ったメモはありません")
        return
    await interaction.response.send_message(
        embed=ui.embed("🕵️ 買ったメモ", "見直したいメモを選んでください（新しい順・最大25件）。", ui.DARK),
        view=MemoHistoryView(entries, interaction.user.id),
        ephemeral=True,
    )


async def buy_rumor_memo(
    cog: "ShopCog", interaction: discord.Interaction, it, *, confirm_fn: Callable | None = None
) -> None:
    """帝愛市の、平時の噂メモ（#155: 噂がある間だけ・規模連動の基準額×残り逓増で即買い）。本人にだけ見える。"""
    fn = confirm_action if confirm_fn is None else confirm_fn
    async with user_session(cog._sessions, interaction, "いまは買えません") as ok:
        if not ok:
            return
        gid = ui.guild_id_of(interaction)
        uid = interaction.user.id
        stock = cog.service.rumor_stock(gid)
        price = cog.service.rumor_price(gid)
        if stock is None or price is None or stock["left"] <= 0:
            why = (
                "いまは流れている噂がありません（噂が出るまで、お待ちください）。"
                if stock is None or price is None
                else "この噂のメモは、売り切れです（サーバーで3枚まで）。"
            )
            await ui.reply_error(interaction, why, title="買えません")
            return
        reply = await confirmed_reply(
            interaction,
            price >= it.price,
            "購入しますか？",
            f"**{it.name}**\n{ui.pelica(price)} かかります（残り {stock['left']}/{stock['total']} 枚）。\n"
            "確度は約62%ですが、空騒ぎ（発動しても何も起きない）の可能性もあります。残りが少ないほど高くなります。",
            "買う",
            confirm_fn=fn,
        )
        if reply is None:
            return
        done, result = cog.service.rumor_buy(gid, uid, price)
        if not done:
            await ui.reply_error(interaction, format_failure(result), title="買えませんでした")
            return
        assert not isinstance(result, Failure)
        await reply(embed=ui.embed("📢 噂メモ（帝愛市）", format_memo(result), ui.DARK), ephemeral=True)


async def buy_item(
    cog: "ShopCog",
    interaction: discord.Interaction,
    item: str,
    qty: int = 1,
    *,
    shown_price: int | None = None,
    confirm_fn: Callable | None = None,
) -> None:
    """景品を買う。item は ID か名前。消耗品だけ qty 個（1〜MAX_QTY）まとめて買える。

    shown_price は、画面に出していた 1 個の値段。特価が終わって高くなっていたら、安い品でも確かめる。
    """
    fn = confirm_action if confirm_fn is None else confirm_fn
    it = shop.find(item)
    if it is None:
        await ui.reply_error(interaction, "`/ショップ` の画面で選んでください。", title="景品が見つかりません")
        return
    if it.limited:
        how = (
            "記念に贈られたもので、今回限りです。"
            if it.id == shop.ANNIVERSARY_TITLE
            else "毎週月曜0時の週間ランキングで、1位の人に贈られます。"
        )
        await ui.reply_error(
            interaction,
            f"**{it.name}** は買えない限定称号です。{how}",
            title="買えません",
        )
        return
    if it.id == shop.INSIDER_MEMO:
        await buy_insider_memo(cog, interaction, it, confirm_fn=fn)
        return
    if it.id == shop.RUMOR_MEMO:
        await buy_rumor_memo(cog, interaction, it, confirm_fn=fn)
        return
    async with user_session(cog._sessions, interaction, "いまは買えません") as ok:
        if not ok:
            return
        gid = ui.guild_id_of(interaction)
        uid = interaction.user.id
        if it.unique:
            qty = 1
        pre = cog.service.precheck_buy(gid, uid, it, qty)
        if not pre.ok:
            match pre.status:  # 失敗理由に応じた文面で返信する
                case "owned":
                    await ui.reply_error(
                        interaction,
                        "すでに持っています。「🎒 持ち物」の画面で身につけられます。",
                        title="買えませんでした",
                    )
                case "out_of_stock":
                    assert pre.stock is not None
                    await ui.reply_error(
                        interaction,
                        f"**{it.name}** の在庫は、いま {pre.stock['stock']}個 です（{stock_text(pre.stock)}）。\n"
                        "在庫は1人ずつ別々で、時間がたつと補充されます。",
                        title="在庫が足りません",
                    )
                case _:
                    await ui.reply_error(
                        interaction,
                        f"ペリカが足りません（{pre.total:,}ペリカ必要・残高 {pre.balance:,}ペリカ）。\n`/ペリカ デイリー` で6時間ごとにもらえます。",
                        title="買えませんでした",
                    )
            return
        name_qty = f"**{shop.label(it)}**" + (f" ×{qty}" if qty > 1 else "")
        reply = await confirmed_reply(
            interaction,
            pre.total >= cog.CONFIRM_FROM or (shown_price is not None and pre.price > shown_price),
            "購入しますか？",
            f"{name_qty}\n{ui.pelica(pre.total)} かかります。",
            "買う",
            confirm_fn=fn,
        )
        if reply is None:
            return
        res = cog.service.purchase(gid, uid, it, qty, pre.price)
        await _complete_purchase(reply, "購入しました", name_qty, res, _item_hint(it.unique))


async def use_item(cog: "ShopCog", interaction: discord.Interaction, item: str) -> None:
    """景品を身につける・使う。item は ID か名前（持っているものを優先する）。"""
    gid = ui.guild_id_of(interaction)
    uid = interaction.user.id
    inv = cog.service.inventory(gid, uid)
    owned = [i for i in shop.find_all(item) if inv.get(i.id, 0) > 0]
    it = owned[0] if owned else shop.find(item)
    if it is None or inv.get(it.id, 0) <= 0:
        await ui.reply_error(interaction, "「🎒 持ち物」の画面で確認できます。", title="持っていません")
        return
    if it.id in shop.AUTO_USED:
        note = {
            shop.STREAK_GUARD: "持っているだけで、デイリーを受け取れなかった日があったとき、次のデイリーで自動で使われます（1枚で1日ぶん）。",
            shop.HORSE_VOUCHER: "`/競馬 厩舎` で使います（名前と見た目を決めて、競走馬を迎えます）。",
            shop.CARROT: "`/競馬 厩舎` で使います（馬のステータスを、5ポイント動かします）。",
            shop.GOLD_CARROT: "`/競馬 厩舎` で使います（馬のステータスの合計を、10ポイント増やします）。",
            shop.LABOR_DRINK: "`/地下 作業` の画面の「🥤 栄養ドリンク」で飲みます（疲労を60回復します）。",
        }[it.id]
        await ui.reply_ok(interaction, f"**{it.name}**: {note}", title="ここでは使いません")
        return
    if it.kind == shop.CONSUMABLE:
        if cog._sessions.is_active(uid):
            await ui.reply_error(
                interaction, "ゲームの途中は、消耗品を使えません。終わってからにしてください。", title="使えません"
            )
            return
        active = cog.service.arm_consumable(gid, uid, it.id)
        if active is None:
            await ui.reply_error(interaction, "持っていません。", title="使えません")
            return
        await ui.reply_ok(interaction, f"**{it.name}**: {it.desc}\n有効な枚数: **{active}枚**", title="使いました")
        return
    if it.kind == shop.RELIC:
        await ui.reply_ok(
            interaction,
            f"**{it.name}** は、使う品ではありません。{relics.buff_text(it.id)}（出品している間は、効きません）。\n"
            "競売の画面の「📤 出品する」で、売れます。",
            title="発掘品です",
        )
        return
    if it.kind == shop.COLLECTION:
        await ui.reply_ok(
            interaction,
            f"**{shop.label(it)}** は、持っているだけで `/ペリカ 残高` に飾られます（装備はありません）。",
            title="コレクションです",
        )
        return
    if it.kind == shop.COLOR_ROLE:
        await interaction.response.defer(ephemeral=True)
        guild = cast(discord.Guild, interaction.guild)
        member = cast(discord.Member, interaction.user)
        try:
            async with cog._role_lock(gid):
                await set_color_role(guild, member, it)
        except ShopError as exc:
            await ui.reply_error(interaction, str(exc), title="名前の色を変えられません")
            return
        await interaction.followup.send(
            embed=ui.ok_embed(
                "名前の色を変えました",
                f"**{it.name}** になりました。\n他の色つきロールがこれより上にあると、そちらの色が優先されます。",
            ),
            ephemeral=True,
        )
        return
    cog.service.equip(gid, uid, SLOT_OF_KIND[it.kind], it.id)
    note = ""
    if it.kind == shop.TITLE:
        await interaction.response.defer(ephemeral=True)
        guild = cast(discord.Guild, interaction.guild)
        member = cast(discord.Member, interaction.user)
        problem, others = await cog.sync_title_nick(uid, guild, member)
        if problem:
            note = f"\n⚠️ ニックネームには反映できませんでした: {problem}"
        elif cog._guild_repo.nick_pref(gid, uid):
            note = "\nニックネームにも反映しました。"
        if others:
            note += f"\n※ 他のサーバー {others} 件では反映できませんでした。"
        await interaction.followup.send(
            embed=ui.ok_embed("装備しました", f"**{shop.label(it)}**\n`/ペリカ 残高` で確認できます。{note}"),
            ephemeral=True,
        )
        return
    await ui.reply_ok(interaction, f"**{shop.label(it)}**\n`/ペリカ 残高` で確認できます。", title="装備しました")


async def unequip_item(cog: "ShopCog", interaction: discord.Interaction, slot: str) -> None:
    """slot（UNEQUIP_NAMES のキー）の装備を外す。"""
    name = UNEQUIP_NAMES[slot]
    guild = cast(discord.Guild, interaction.guild)
    member = cast(discord.Member, interaction.user)
    gid = ui.guild_id_of(interaction)
    if slot == "role":
        await interaction.response.defer(ephemeral=True)
        try:
            async with cog._role_lock(gid):
                await set_color_role(guild, member, None)
        except ShopError as exc:
            await ui.reply_error(interaction, str(exc), title="外せません")
            return
        await interaction.followup.send(embed=ui.ok_embed("外しました", "名前の色を元に戻しました。"), ephemeral=True)
        return
    cog.service.equip(gid, interaction.user.id, slot, None)
    if slot == "title":
        await interaction.response.defer(ephemeral=True)
        problem, others = await cog.sync_title_nick(interaction.user.id, guild, member)
        note = f"\n⚠️ ニックネームを戻せませんでした: {problem}" if problem else ""
        if others:
            note += f"\n※ 他のサーバー {others} 件では戻せませんでした。"
        await interaction.followup.send(embed=ui.ok_embed("外しました", f"{name}を外しました。{note}"), ephemeral=True)
        return
    await ui.reply_ok(interaction, f"{name}を外しました。", title="外しました")


async def set_title_display(cog: "ShopCog", interaction: discord.Interaction, mode: str) -> None:
    """称号をニックネームに付ける（mode="on"）／付けない（"off"）。"""
    uid = interaction.user.id
    guild = cast(discord.Guild, interaction.guild)
    member = cast(discord.Member, interaction.user)
    gid = ui.guild_id_of(interaction)
    guild_repo = cog._guild_repo
    was_on = guild_repo.nick_pref(gid, uid)
    if mode == "on":
        reason = nick_blocker(guild, member)
        if reason:
            await ui.reply_error(interaction, reason, title="ニックネームに付けられません")
            return
        guild_repo.set_nick_pref(gid, uid, True)
        await interaction.response.defer(ephemeral=True)
        problem, _others = await cog.sync_title_nick(uid, guild, member)
        title = cog.service.equipped_title(gid, uid)
        if problem:
            if not was_on:
                guild_repo.set_nick_pref(gid, uid, False)
            await ui.reply_error(interaction, problem, title="ニックネームに付けられません")
            return
        msg = (
            f"称号 **{title}** をニックネームの後ろに付けました。"
            if title
            else "称号を装備すると、ニックネームの後ろに付きます。「🎒 持ち物」の画面で称号を選んでください。"
        )
        await interaction.followup.send(
            embed=ui.ok_embed(
                "ニックネームに付けます",
                msg
                + "\n自分でニックネームを変えると、称号が消えることがあります。そのときは「🎒 持ち物」の画面で付け直せます。",
            ),
            ephemeral=True,
        )
        return
    await interaction.response.defer(ephemeral=True)
    problem = ""
    if was_on:
        try:
            await apply_title_nick(guild, member, None, guild_repo, cog.service.named_title_texts(gid, uid))
        except ShopError as exc:
            problem = f"\n⚠️ ニックネームを元に戻せませんでした（手動で直してください）: {exc}"
        guild_repo.set_nick_pref(gid, uid, False)
    await interaction.followup.send(
        embed=ui.ok_embed(
            "ニックネームには付けません",
            f"称号の表示をやめて、ニックネームを元に戻しました。{problem}" if was_on else "もともと付けていません。",
        ),
        ephemeral=True,
    )


async def rename_title(
    cog: "ShopCog", interaction: discord.Interaction, raw_name: str, *, confirm_fn: Callable | None = None
) -> None:
    """回収の記念称号の名前を変える（1 回目は無料、2 回目からは払う確認を出す）。"""
    fn = confirm_action if confirm_fn is None else confirm_fn
    gid, uid = ui.guild_id_of(interaction), interaction.user.id
    valid, checked = shop.check_title_name(raw_name)  # 払う確認の前に、名前の規則を確かめる
    if not valid:
        await ui.reply_error(interaction, format_failure(checked), title="名前を変えられません")
        return
    cost = cog.service.title_rename_cost(gid, uid)
    if cost > 0:
        ok = await fn(
            interaction,
            "称号の名前を変えますか？",
            f"2 回目からは **{ui.pelica(cost)}** かかります。\n新しい名前: **{checked}**",
            "払って変える",
        )
        if ok is not True:
            return
    else:
        await interaction.response.defer(ephemeral=True)
    ok, result = cog.service.rename_title(gid, uid, raw_name)
    if isinstance(result, Failure):
        await ui.reply_error(interaction, format_failure(result), title="名前を変えられません")
        return
    problem = ""
    if isinstance(interaction.user, discord.Member) and interaction.guild is not None:
        problem, _others = await cog.sync_title_nick(uid, interaction.guild, interaction.user)
    paid = f"（{ui.pelica(result.cost)} を払いました）" if result.cost else "（1 回目なので無料）"
    await interaction.followup.send(
        embed=ui.ok_embed(
            "称号の名前を変えました",
            f"**{result.name}**{paid}\n次からは {ui.pelica(result.next_cost)} かかります。"
            + (f"\n⚠️ ニックネームには反映できませんでした: {problem}" if problem else ""),
        ),
        ephemeral=True,
    )
