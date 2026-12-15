"""相談の入力フォーム・送る前のプレビュー・持ち主の判断ボタン・表示。"""

import re
from typing import TYPE_CHECKING, Any, cast

import discord

from cogs.shared import ui
from cogs.shared.bridges import IConsultButtonBridge, NoOpConsultButtonBridge
from domain import consult
from domain.ports.contracts import ConsultRow

if TYPE_CHECKING:
    from cogs.consult.cog import ConsultCog
    from cogs.shared.bot import CasinoBot

STATUS_LABEL = {
    "pending": "⏳ 運営の確認待ち",
    "open": "📬 受付中",
    "closed": "✅ 済み",
    "hidden": "🙈 非表示",
    "rejected": "🚫 公開しない",
}


def safe(text: str) -> str:
    """Discord に出す利用者の文字。Markdown とメンションを効かなくする（文字は domain/consult.py で整えてある）。"""
    return discord.utils.escape_markdown(discord.utils.escape_mentions(text))


def public_note(kind: str) -> str:
    if kind == consult.PRIVATE:
        return "🔒 この相談は運営だけが読みます（公開しません）。"
    return "🌐 運営が確認したあと、GitHub で公開されます。あなたの名前やIDは出ません（相談者は仮名で表示）。"


def preview_embed(kind: str, title: str, body: str) -> discord.Embed:
    embed = ui.embed(f"📮 相談の確認（{consult.KINDS[kind]}）", f"**{safe(title)}**\n\n{safe(body)}")
    embed.add_field(name="送る前に", value=public_note(kind) + "\nこの内容でよければ「送る」を押してください。")
    return embed


def ticket_embed(row: ConsultRow, *, guild_name: str = "", show_user: bool = False) -> discord.Embed:
    """相談 1 件。show_user は持ち主だけに見せるとき（送った人とサーバーを出す）。"""
    code = consult.ticket_code(row["id"])
    embed = ui.embed(f"📮 相談 {code}（{consult.KINDS.get(row['kind'], row['kind'])}）", f"**{safe(row['title'])}**")
    embed.description = f"{embed.description}\n\n{safe(row['body'])}"[:4000]
    embed.add_field(name="状態", value=STATUS_LABEL.get(row["status"], row["status"]))
    embed.add_field(name="受付", value=f"<t:{int(row['created'])}:f>")
    if row["issue_url"]:
        embed.add_field(name="公開先", value=row["issue_url"], inline=False)
    if show_user:
        embed.add_field(name="送った人", value=f"<@{row['user_id']}>（`{row['user_id']}`）")
        embed.add_field(name="サーバー", value=f"{safe(guild_name) or '?'}（`{row['guild_id']}`）")
    return embed


class ConsultModal(discord.ui.Modal):
    """題名と内容を書くフォーム。送ると、まずプレビューが出る（ここではまだ送らない）。"""

    def __init__(self, cog: "ConsultCog", kind: str):
        super().__init__(title=f"相談（{consult.KINDS[kind]}）")
        self._cog, self.kind = cog, kind
        hint = (
            "運営だけが読みます"
            if kind == consult.PRIVATE
            else "運営の確認のあと GitHub で公開されます（名前は出ません）"
        )
        self.subject = discord.ui.TextInput(label="題名", max_length=consult.TITLE_MAX, placeholder="ひとことで")
        self.body = discord.ui.TextInput(
            label="内容",
            style=discord.TextStyle.paragraph,
            min_length=consult.BODY_MIN,
            max_length=consult.BODY_MAX,
            placeholder=hint,
        )
        self.add_item(self.subject)
        self.add_item(self.body)

    async def on_submit(self, interaction: discord.Interaction):
        await self._cog.preview(interaction, self.kind, self.subject.value, self.body.value)


class PreviewView(discord.ui.View):
    """送る前の確認。送る・やめるのどちらか（10 分で消える）。"""

    def __init__(self, cog: "ConsultCog", author_id: int, kind: str, title: str, body: str):
        super().__init__(timeout=600)
        self._cog, self._author = cog, author_id
        self.kind, self.subject, self.body = kind, title, body
        self._done = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self._author and not self._done

    @discord.ui.button(label="送る", emoji="📮", style=discord.ButtonStyle.success)
    async def send(self, interaction: discord.Interaction, _button: discord.ui.Button):
        self._done = True
        await self._cog.send(interaction, self.kind, self.subject, self.body)

    @discord.ui.button(label="やめる", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, _button: discord.ui.Button):
        self._done = True
        await interaction.response.edit_message(embed=ui.embed("📮 相談", "送るのをやめました。"), view=None)


class ConsultDecisionButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"consult:(?P<act>publish|keep|reject|reply|replyclose|userreply):(?P<id>\d+)",
):
    """持ち主の DM に出す判断ボタン・相談者の返信ボタン。再起動しても動くよう、相談番号を custom_id に入れている。"""

    LABEL = {
        "publish": ("公開する", "🌐", discord.ButtonStyle.success),
        "keep": ("運営だけに残す", "🔒", discord.ButtonStyle.primary),
        "reject": ("却下", "🚫", discord.ButtonStyle.danger),
        "reply": ("返答する", "💬", discord.ButtonStyle.secondary),
        "replyclose": ("返答して閉じる", "✅", discord.ButtonStyle.secondary),
        "userreply": ("運営に返信する", "💬", discord.ButtonStyle.primary),
    }

    def __init__(self, act: str, ticket_id: int):
        label, emoji, style = self.LABEL[act]
        super().__init__(
            discord.ui.Button(label=label, emoji=emoji, style=style, custom_id=f"consult:{act}:{ticket_id}")
        )
        self.act, self.ticket_id = act, ticket_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Item[Any], match: re.Match):
        return cls(match["act"], int(match["id"]))

    async def callback(self, interaction: discord.Interaction):
        bot = cast("CasinoBot", interaction.client)
        bridge = bot.bridges.resolve_or(IConsultButtonBridge, NoOpConsultButtonBridge())
        await bridge.handle_button(interaction, self.act, self.ticket_id)


def decision_view(row: ConsultRow, publishable: bool) -> discord.ui.View | None:
    """持ち主のボタン。判断待ちなら判断と返答、受付中なら返答だけ。済み・非表示などはボタンを出さない。

    公開済み（issue あり）の相談は GitHub で閉じるので、「返答して閉じる」は出さない。
    """
    if row["status"] == "pending":
        acts: tuple[str, ...] = ("publish", "keep", "reject") if publishable else ("keep", "reject")
        acts += ("reply", "replyclose")
    elif row["status"] == "open":
        acts = ("reply",) if row["issue_number"] is not None else ("reply", "replyclose")
    else:
        return None
    view = discord.ui.View(timeout=None)
    for act in acts:
        view.add_item(ConsultDecisionButton(act, row["id"]))
    return view


def user_reply_view(row: ConsultRow) -> discord.ui.View | None:
    """相談者が運営へ返信するためのボタン。受付中・確認待ちのときだけ出す。"""
    if row["status"] not in ("pending", "open"):
        return None
    view = discord.ui.View(timeout=None)
    view.add_item(ConsultDecisionButton("userreply", row["id"]))
    return view


def user_reply_embed(row: ConsultRow, text: str, *, guild_name: str = "") -> discord.Embed:
    """相談者からの返信を持ち主へ DM で知らせるカード。"""
    code = consult.ticket_code(row["id"])
    embed = ui.embed(f"💬 相談 {code} に返信がありました", f"**{safe(row['title'])}**\n\n{safe(text)}"[:4000])
    embed.add_field(name="状態", value=STATUS_LABEL.get(row["status"], row["status"]))
    embed.add_field(name="送った人", value=f"<@{row['user_id']}>（`{row['user_id']}`）")
    embed.add_field(name="サーバー", value=f"{safe(guild_name) or '?'}（`{row['guild_id']}`）")
    return embed


class ReplyModal(discord.ui.Modal):
    """持ち主の返答を書くフォーム。送ると、送った人へ DM で届く。"""

    def __init__(self, cog: "ConsultCog", ticket_id: int, close: bool):
        code = consult.ticket_code(ticket_id)
        super().__init__(title=f"相談 {code} に返答" + ("して閉じる" if close else ""))
        self._cog, self.ticket_id, self.close = cog, ticket_id, close
        self.text = discord.ui.TextInput(
            label="返答", style=discord.TextStyle.paragraph, min_length=1, max_length=consult.REPLY_MAX
        )
        self.add_item(self.text)

    async def on_submit(self, interaction: discord.Interaction):
        await self._cog.reply(interaction, self.ticket_id, self.text.value, self.close)


class UserReplyModal(discord.ui.Modal):
    """相談者が運営へ返信を書くフォーム。送ると、Bot 経由で持ち主の DM に届く。"""

    def __init__(self, cog: "ConsultCog", ticket_id: int):
        code = consult.ticket_code(ticket_id)
        super().__init__(title=f"相談 {code} への返信")
        self._cog, self.ticket_id = cog, ticket_id
        self.text = discord.ui.TextInput(
            label="運営への返信",
            style=discord.TextStyle.paragraph,
            min_length=1,
            max_length=consult.REPLY_MAX,
        )
        self.add_item(self.text)

    async def on_submit(self, interaction: discord.Interaction):
        await self._cog.user_reply(interaction, self.ticket_id, self.text.value)
