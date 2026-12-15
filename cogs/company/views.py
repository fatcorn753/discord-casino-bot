"""会社の画面の部品（CompanyPanel・会社一覧と、種類の入力）。"""

import math
from functools import partial

import discord

from cogs.company.broadcast import CompanyBroadcaster
from cogs.company.embeds import (
    LIST_PAGE_SIZE,
    bond_result_embed,
    company_embed,
    company_list_embed,
    guide_embed,
    kind_label,
)
from cogs.company.pick import owner_name
from cogs.shared import ui
from cogs.shared.amount import AmountModal
from cogs.shared.messages import format_failure
from domain import company as company_mod
from domain import fund as fund_mod
from domain.errors import Failure, fail
from domain.ports.contracts import CompanyListRow
from services.company import CompanyService

NONE = discord.AllowedMentions.none()


async def lend_to(company: CompanyService, interaction: discord.Interaction, owner_id: int, amount: int) -> None:
    """ほかの人の会社の会社債を引き受けて、結果を出す（/会社 融資 と、一覧の融資ボタンで共通）。"""
    ok, result = company.bond_buy(ui.guild_id_of(interaction), interaction.user.id, owner_id, amount)
    if not ok:
        await ui.reply_error(interaction, format_failure(result), title="融資できません")
        return
    assert not isinstance(result, Failure)
    await interaction.response.send_message(
        embed=bond_result_embed(interaction.user.id, owner_id, result), allowed_mentions=NONE
    )


class CompanyListView(ui.OwnerView):
    """`/会社 一覧` の画面。会社債を募集中の会社を選んで、融資の金額入力へ進む。

    選んだ会社をこの View が覚えるので、開いた本人だけが操作できる（ephemeral で出す）。
    """

    def __init__(
        self, company: CompanyService, user_id: int, guild: discord.Guild | None, rows: list[CompanyListRow]
    ) -> None:
        super().__init__(user_id, timeout=600, owner_message="この一覧は他の人のものです。`/会社 一覧` で開けます。")
        self.company = company
        self.guild = guild
        self.rows = rows
        self.page = 0
        self.picked: int | None = None  # 選んだ会社の社長 ID
        self._build()

    @property
    def pages(self) -> int:
        return max(1, math.ceil(len(self.rows) / LIST_PAGE_SIZE))

    def _page_rows(self) -> list[CompanyListRow]:
        start = self.page * LIST_PAGE_SIZE
        return self.rows[start : start + LIST_PAGE_SIZE]

    def embed(self) -> discord.Embed:
        return company_list_embed(self._page_rows(), self.page, self.pages)

    def _build(self) -> None:
        self.clear_items()
        page_rows = self._page_rows()
        if not page_rows:
            return
        # 融資できるのは、会社債を募集中の会社だけ（出資は新規受付を終了している）
        lendable = [r for r in page_rows if r["bond_remaining"] > 0]
        if lendable:
            self._add_select(lendable)
        buttons = [
            ("💴 融資", discord.ButtonStyle.primary, self._on_lend, not lendable, 1),
            ("◀ 前へ", discord.ButtonStyle.secondary, self._on_prev, self.page <= 0, 1),
            ("次へ ▶", discord.ButtonStyle.secondary, self._on_next, self.page >= self.pages - 1, 1),
        ]
        for label, style, cb, disabled, row in buttons:
            b = discord.ui.Button(label=label, style=style, disabled=disabled, row=row)
            b.callback = cb
            self.add_item(b)

    def _add_select(self, page_rows: list[CompanyListRow]) -> None:
        select = discord.ui.Select(
            placeholder="融資する会社を選ぶ",
            options=[
                discord.SelectOption(
                    label=r["name"],
                    value=str(r["owner_id"]),
                    description=f"Lv{r['level']}・社長 {owner_name(self.guild, r['owner_id'])}"[:100],
                    default=r["owner_id"] == self.picked,
                )
                for r in page_rows
            ],
            row=0,
        )
        select.callback = self._on_pick
        self.add_item(select)

    async def _on_pick(self, interaction: discord.Interaction) -> None:
        values = ui.selected_values(interaction)
        self.picked = int(values[0]) if values else None
        self._build()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    async def _flip(self, interaction: discord.Interaction, step: int) -> None:
        # 開いてから変わった会社（設立・倒産・募集）を反映するため、ページを動かすたびに取り直す
        self.rows = self.company.company_list(ui.guild_id_of(interaction))
        self.page = max(0, min(self.pages - 1, self.page + step))
        self.picked = None
        self._build()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    async def _on_prev(self, interaction: discord.Interaction) -> None:
        await self._flip(interaction, -1)

    async def _on_next(self, interaction: discord.Interaction) -> None:
        await self._flip(interaction, 1)

    def _picked_row(self) -> CompanyListRow | None:
        return next((r for r in self.rows if r["owner_id"] == self.picked), None)

    async def _on_lend(self, interaction: discord.Interaction) -> None:
        row = self._picked_row()
        if row is None:
            await ui.reply_error(interaction, "先に、一覧から会社を選んでください。", title="会社を選んでいません")
            return
        await interaction.response.send_modal(
            AmountModal(
                title=f"{row['name']} に融資する"[:45],
                label=f"金額（{company_mod.BOND_MIN_AMOUNT:,}ペリカから）",
                required=True,
                on_amount=partial(self._lend, row["owner_id"]),
            )
        )

    async def _lend(self, owner_id: int, interaction: discord.Interaction, amount: int | None) -> None:
        await lend_to(self.company, interaction, owner_id, amount or 0)


class KindView(ui.OwnerView):
    """事業の種類を変える（既存事業所は建設費累計の50%を会社資金へ清算し、新事業へ転換する）。"""

    def __init__(self, company: CompanyService, user_id: int, current: str):
        super().__init__(user_id, timeout=180)
        self.company = company
        all_kinds: list[tuple[str, str]] = [
            *((k, company_mod.KIND_NAMES[k]) for k in company_mod.KINDS),
            (fund_mod.FUND_KIND, fund_mod.FUND_KIND_NAME),
        ]
        select = discord.ui.Select(
            placeholder="新しい事業を選ぶ",
            options=[discord.SelectOption(label=label, value=k) for k, label in all_kinds if k != current],
        )
        select.callback = self._on_pick
        self.add_item(select)

    def embed(self) -> discord.Embed:
        return ui.embed(
            "🔄 事業の種類を変える",
            f"既存事業所は解体清算され、**建設費累計の50%**が会社資金へ戻ります（在庫は失われます）。\n"
            f"・製造業へ変更: 会社資金から {ui.pelica(company_mod.BUILD_COSTS[0])} で Lv1 から建て直し\n"
            f"・資産運用（ファンド）へ変更: 会社資金（最低 {ui.pelica(fund_mod.MIN_SEED)}）を初期原資に転換",
            ui.GOLD,
        )

    async def _on_pick(self, interaction: discord.Interaction) -> None:
        kind = ui.selected_values(interaction)[0]
        ok, reason = self.company.change_kind(ui.guild_id_of(interaction), interaction.user.id, kind)
        if not ok:
            await ui.reply_error(interaction, format_failure(reason), title="変えられません")
            return
        self.stop()
        msg = (
            f"事業を {kind_label(kind)} へ変更しました。\n`/会社 状況` でリバランス・報酬設定ができます。"
            if kind == fund_mod.FUND_KIND
            else f"事業を {kind_label(kind)} Lv1 へ変更しました（既存事業所の建設費50%を会社資金へ清算）。"
        )
        title = "事業を変更しました" if kind == fund_mod.FUND_KIND else "建て直しました"
        await interaction.response.edit_message(embed=ui.ok_embed(title, msg), view=None)


class IrModal(discord.ui.Modal):
    """お知らせ（IR）の本文を入れる Modal。送ると、パネルと同じ発信の部品で告知チャンネルへ出す。"""

    def __init__(self, panel: "CompanyPanel") -> None:
        super().__init__(title="お知らせを出す")
        self.panel = panel
        self.body: discord.ui.TextInput[IrModal] = discord.ui.TextInput(
            label=f"本文（{company_mod.IR_BODY_MAX}文字まで・広報費 {company_mod.IR_FEE:,}ペリカ）",
            style=discord.TextStyle.paragraph,
            required=True,
            max_length=company_mod.IR_BODY_MAX,
        )
        self.add_item(self.body)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.panel.publish_ir(interaction, self.body.value)


class CompanyPanel(ui.OwnerView):
    """`/会社 状況` の画面。出荷・出資・引き出し・増築・種類の変更と、会社からの発信（お知らせ・決算速報）を、ボタンで行う。"""

    def __init__(
        self,
        company: CompanyService,
        user_id: int,
        guild_id: int,
        broadcaster: CompanyBroadcaster | None = None,
    ) -> None:
        super().__init__(
            user_id, timeout=600, owner_message="これは他の人の会社です。`/会社 状況` で自分の会社を開けます。"
        )
        self.company = company
        self.broadcaster = broadcaster  # 無ければ、お知らせは出せない（増築の速報も出さない）
        self.user_id, self.guild_id = user_id, guild_id
        self._build()

    def embed(self) -> discord.Embed:
        c = self.company.get(self.guild_id, self.user_id)
        return company_embed(c) if c else guide_embed()

    def _build(self) -> None:
        self.clear_items()
        c = self.company.get(self.guild_id, self.user_id)
        if c is None:
            return
        paused = bool(c.get("paused", 0))
        pause_label = "▶️ 生産再開" if paused else "⏸️ 生産停止"
        pause_style = discord.ButtonStyle.success if paused else discord.ButtonStyle.secondary
        flash_label = "📰 決算速報をオフにする" if c.get("flash_on") else "📰 決算速報をオンにする"
        buttons = [
            ("📦 出荷する", discord.ButtonStyle.success, self._on_ship, c["stock_value"] <= 0, 0),
            ("💴 出資する", discord.ButtonStyle.primary, self._on_invest, False, 0),
            ("🏧 引き出す", discord.ButtonStyle.secondary, self._on_withdraw, c["funds"] <= 0, 0),
            (pause_label, pause_style, self._on_toggle_pause, False, 0),
            ("🏗️ 増築する", discord.ButtonStyle.primary, self._on_upgrade, c["upgrade_cost"] is None, 1),
            ("🔁 種類を変える", discord.ButtonStyle.danger, self._on_kind, len(company_mod.KINDS) < 2, 1),
            ("🔄 更新", discord.ButtonStyle.secondary, self._on_refresh, False, 1),
            (
                "📣 お知らせを出す",
                discord.ButtonStyle.primary,
                self._on_ir,
                self.broadcaster is None or bool(c.get("ir_done_today")),
                2,
            ),
            (flash_label, discord.ButtonStyle.secondary, self._on_toggle_flash, False, 2),
        ]
        for label, style, cb, disabled, row in buttons:
            b = discord.ui.Button(label=label, style=style, disabled=disabled, row=row)
            b.callback = cb
            self.add_item(b)

    async def redraw(self, interaction: discord.Interaction, note: str = "") -> None:
        self._build()
        embed = self.embed()
        if note:
            embed.description = f"{embed.description}\n✅ {note}"
        await interaction.response.edit_message(embed=embed, view=self)

    async def _fail(self, interaction: discord.Interaction, reason: object) -> None:
        await ui.reply_error(interaction, format_failure(reason), title="できません")

    async def _on_toggle_pause(self, interaction: discord.Interaction) -> None:
        gid = ui.guild_id_of(interaction)
        c = self.company.get(gid, interaction.user.id)
        if c is None:
            return await self._fail(interaction, fail("company_none"))
        want = not bool(c.get("paused", 0))
        ok, res = self.company.set_paused(gid, interaction.user.id, want)
        if not ok:
            return await self._fail(interaction, res)
        await self.redraw(
            interaction,
            "生産を一時停止しました（変動費ゼロ・維持費のみ）。" if want else "生産を再開しました。",
        )

    async def _on_ship(self, interaction: discord.Interaction) -> None:
        ok, result = self.company.ship(ui.guild_id_of(interaction), interaction.user.id)
        if not ok:
            return await self._fail(interaction, result)
        assert not isinstance(result, Failure)
        note = f"出荷しました: 会社資金 +{ui.pelica(result['paid'])}（ピンハネ {ui.pelica(result['pinhane'])}）"
        if result.get("dividends"):
            note += f"\n出資者へ配当 {ui.pelica(result['dividends'])} を配りました（会社資金から）"
        if result["left"]:
            note += f"。帝愛物産の買取予算が足りず、{ui.pelica(result['left'])} 分は在庫に残りました"
        await self.redraw(interaction, note)

    async def _on_invest(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(
            AmountModal(title="会社へ出資する", label="金額（ペリカ）", required=True, on_amount=self._invest)
        )

    async def _on_withdraw(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(
            AmountModal(
                title="会社資金を引き出す", label="金額（空欄なら全額）", required=False, on_amount=self._withdraw
            )
        )

    async def _invest(self, interaction: discord.Interaction, amount: int | None) -> None:
        ok, result = self.company.invest(ui.guild_id_of(interaction), interaction.user.id, amount or 0)
        if not ok:
            return await self._fail(interaction, result)
        await self.redraw(interaction, "出資しました")

    async def _withdraw(self, interaction: discord.Interaction, amount: int | None) -> None:
        # 空欄・0 は全額
        ok, result = self.company.withdraw(ui.guild_id_of(interaction), interaction.user.id, amount or None)
        if not ok:
            return await self._fail(interaction, result)
        await self.redraw(interaction, "引き出しました")

    async def _on_upgrade(self, interaction: discord.Interaction) -> None:
        gid = ui.guild_id_of(interaction)
        ok, result = self.company.upgrade(gid, interaction.user.id)
        if not ok:
            return await self._fail(interaction, result)
        await self.redraw(interaction, f"増築しました: 事業所は Lv{result} になりました")
        if self.broadcaster is not None:
            await self.broadcaster.flash_upgrade(interaction.guild, gid, interaction.user.id)

    async def _on_toggle_flash(self, interaction: discord.Interaction) -> None:
        gid = ui.guild_id_of(interaction)
        c = self.company.get(gid, interaction.user.id)
        if c is None:
            return await self._fail(interaction, fail("company_none"))
        want = not bool(c.get("flash_on", 0))
        ok, res = self.company.set_flash(gid, interaction.user.id, want)
        if not ok:
            return await self._fail(interaction, res)
        await self.redraw(
            interaction,
            "決算速報をオンにしました（次の決算から告知チャンネルに出ます）。"
            if want
            else "決算速報をオフにしました。",
        )

    async def _on_ir(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(IrModal(self))

    async def publish_ir(self, interaction: discord.Interaction, body: str) -> None:
        if self.broadcaster is None:
            return await self._fail(interaction, fail("company_ir_no_channel"))
        ok, result = await self.broadcaster.publish_ir(
            interaction.guild, ui.guild_id_of(interaction), interaction.user.id, body
        )
        if not ok:
            return await self._fail(interaction, result)
        await self.redraw(
            interaction, f"お知らせを告知チャンネルに出しました（広報費 {ui.pelica(company_mod.IR_FEE)}）"
        )

    async def _on_kind(self, interaction: discord.Interaction) -> None:
        c = self.company.get(ui.guild_id_of(interaction), interaction.user.id)
        if c is None:
            return await self._fail(interaction, fail("company_none"))
        view = KindView(self.company, interaction.user.id, c["kind"])
        await interaction.response.send_message(embed=view.embed(), view=view, ephemeral=True)

    async def _on_refresh(self, interaction: discord.Interaction) -> None:
        await self.redraw(interaction)
