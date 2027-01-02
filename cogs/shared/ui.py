"""画面の部品: 埋め込みの生成とペリカの表記。"""

import asyncio
import datetime
import io
from collections.abc import Callable, Hashable, Sequence
from typing import TYPE_CHECKING, Any, cast

import discord

from cogs.shared import logthrottle

if TYPE_CHECKING:
    from cogs.shared.bot import CasinoBot

OK = 0x2ECC71
INFO = 0x3498DB
WARN = 0xF1C40F
ERROR = 0xE74C3C
GOLD = 0xF39C12
DARK = 0x2C2F33  # 地下カジノ用の暗い色

UNIT = "ペリカ"
MEDALS = {1: "🥇", 2: "🥈", 3: "🥉"}
MAX_IMAGE_BYTES = 8 * 1024 * 1024


def bot_of(interaction: discord.Interaction) -> "CasinoBot":
    """interaction.client を CasinoBot として型安全に取り出す。"""
    return cast("CasinoBot", interaction.client)


def selected_values(interaction: discord.Interaction) -> list[str]:
    """Select コンポーネントの選択値リストを型安全に取り出す。"""
    data = interaction.data
    values = data.get("values") if isinstance(data, dict) else None
    return list(values) if values else []


def guild_id_of(interaction: discord.Interaction) -> int:
    """サーバー内コマンドの guild_id を返す（サーバー外なら RuntimeError）。"""
    gid = getattr(interaction, "guild_id", None)
    if gid is None and getattr(interaction, "guild", None) is not None:
        gid = cast(discord.Guild, interaction.guild).id
    if gid is None:
        raise RuntimeError("この操作はサーバー内でのみ利用できます。")
    return gid


async def send_channel(channel: object, **kwargs: Any) -> Any:
    """送信可能なチャンネルであればメッセージを送る。"""
    send = getattr(channel, "send", None)
    if callable(send):
        return await cast(Any, send)(**kwargs)
    return None


def partial_message(channel: object, message_id: int) -> Any:
    """メッセージ編集・削除用の PartialMessage を取得する。"""
    getter = getattr(channel, "get_partial_message", None)
    return getter(message_id) if callable(getter) else None


async def _toggle_pin(message: object, method: str, *, log_key: Hashable | None, label: str) -> bool:
    fn = getattr(message, method, None)
    if not callable(fn):
        return False
    try:
        await cast(Any, fn)()
        return True
    except discord.NotFound:
        if method == "unpin":
            return False
        logthrottle.warn(log_key or (method, label), f"{label}をピン留めできません: メッセージが見つかりません")
        return False
    except discord.HTTPException as exc:
        action = "ピン留め" if method == "pin" else "ピン留め解除"
        logthrottle.warn(log_key or (method, label), f"{label}を{action}できません: {exc!r}")
        return False


async def pin_message(message: object, *, log_key: Hashable | None = None, label: str = "投稿") -> bool:
    """メッセージをピン留めする（権限不足や上限などの失敗では落とさず False を返す）。"""
    return await _toggle_pin(message, "pin", log_key=log_key, label=label)


async def unpin_message(message: object, *, log_key: Hashable | None = None, label: str = "投稿") -> bool:
    """メッセージのピン留めを外す（権限不足や削除済みなどの失敗では落とさず False を返す）。"""
    return await _toggle_pin(message, "unpin", log_key=log_key, label=label)


def pelica(amount: int) -> str:
    """金額を「12,345ペリカ」の形にする。"""
    return f"{int(amount):,}{UNIT}"


def embed(title: str, description: str = "", color: int = INFO) -> discord.Embed:
    e = discord.Embed(title=title, description=description, color=color)
    e.timestamp = datetime.datetime.now(datetime.UTC)
    return e


def ok_embed(title: str, description: str = "") -> discord.Embed:
    return embed(f"✅ {title}", description, OK)


def error_embed(title: str, description: str = "") -> discord.Embed:
    return embed(f"❌ {title}", description, ERROR)


def warn_embed(title: str, description: str = "") -> discord.Embed:
    return embed(f"⚠️ {title}", description, WARN)


async def reply_embed(interaction: discord.Interaction, embed: discord.Embed, *, ephemeral: bool = True) -> None:
    """interaction への応答。未応答なら response.send_message、応答済みなら followup.send へ送る。

    テストの偽 interaction など is_done を持たない response では、未応答として扱う。
    """
    response = getattr(interaction, "response", None)
    is_done = getattr(response, "is_done", None) if response is not None else None
    if response is not None and not (callable(is_done) and is_done()):
        await response.send_message(embed=embed, ephemeral=ephemeral)
    else:
        await interaction.followup.send(embed=embed, ephemeral=ephemeral)


async def reply_error(
    interaction: discord.Interaction, text: str, *, title: str = "できません", ephemeral: bool = True
) -> None:
    """エラーの返信（見た目は error_embed と同じ。❌ タイトル・ephemeral 既定）という統一入口。"""
    await reply_embed(interaction, error_embed(title, text), ephemeral=ephemeral)


async def reply_warn(
    interaction: discord.Interaction, text: str, *, title: str = "確認", ephemeral: bool = True
) -> None:
    """注意の返信（見た目は warn_embed と同じ）。"""
    await reply_embed(interaction, warn_embed(title, text), ephemeral=ephemeral)


async def reply_ok(interaction: discord.Interaction, text: str, *, title: str = "完了", ephemeral: bool = True) -> None:
    """成功の返信（見た目は ok_embed と同じ）。"""
    await reply_embed(interaction, ok_embed(title, text), ephemeral=ephemeral)


async def reply_text(interaction: discord.Interaction, text: str, *, ephemeral: bool = True) -> None:
    """テキストのみの返信（応答済みなら followup で送る）。"""
    is_done = getattr(interaction.response, "is_done", None)
    if callable(is_done) and is_done():
        await interaction.followup.send(text, ephemeral=ephemeral)
    else:
        await interaction.response.send_message(text, ephemeral=ephemeral)


async def post_public(
    interaction: discord.Interaction,
    content: str | None = None,
    *,
    embed: discord.Embed | None = None,
    allowed_mentions: discord.AllowedMentions | None = None,
    file: discord.File | None = None,
    wait: bool = False,
) -> discord.Message | discord.WebhookMessage:
    """チャンネルへ公開で投稿する（ephemeral 初回応答後の followup.send は Discord 仕様で強制 ephemeral になるため）。"""
    args: tuple[str, ...] = (content,) if content is not None else ()
    kw: dict[str, Any] = {}
    if embed is not None:
        kw["embed"] = embed
    if allowed_mentions is not None:
        kw["allowed_mentions"] = allowed_mentions
    if file is not None:
        kw["file"] = file
    channel = getattr(interaction, "channel", None)
    if isinstance(channel, discord.abc.Messageable):
        try:
            return await channel.send(*args, **kw)
        except discord.HTTPException:
            pass
    if wait:
        kw["wait"] = True
    return await interaction.followup.send(*args, **kw)


async def render_off_loop(render: Callable[..., bytes], *args: Any, **kw: Any) -> bytes:
    """描画を別スレッドで行う。複数コマの描画は数百 ms かかり、そのまま呼ぶと全員の操作が止まる。"""
    return await asyncio.to_thread(render, *args, **kw)


def attach_embed_image(embed: discord.Embed, png: bytes | None, filename: str) -> discord.File | None:
    """画像バイト列があれば Embed に attachment:// 画像として紐付け、送信用の discord.File を返す。"""
    if not png:
        return None
    embed.set_image(url=f"attachment://{filename}")
    return discord.File(io.BytesIO(png), filename=filename)


def keep_embed_image(embed: discord.Embed, filename: str) -> discord.Embed:
    """既存の添付画像を再アップロードせず Embed 内に維持する（テキストのみ更新時のモザイク・レイアウト崩れ防止）。"""
    embed.set_image(url=f"attachment://{filename}")
    return embed


async def send_response_with_file(
    interaction: discord.Interaction,
    *,
    embed: discord.Embed,
    view: discord.ui.View | None | Any = discord.utils.MISSING,
    file: discord.File | None = None,
    ephemeral: bool = False,
) -> None:
    """interaction.response.send_message へ、画像がある場合のみ file を付けて送信する。"""
    kw: dict[str, Any] = {"embed": embed}
    if view is not discord.utils.MISSING:
        kw["view"] = view
    if ephemeral:
        kw["ephemeral"] = True
    if file is not None:
        kw["file"] = file
    await interaction.response.send_message(**kw)


async def followup_with_file(
    interaction: discord.Interaction,
    *,
    embed: discord.Embed,
    view: discord.ui.View | None | Any = discord.utils.MISSING,
    file: discord.File | None = None,
    ephemeral: bool = False,
    wait: bool = False,
) -> Any:
    """interaction.followup.send へ、画像がある場合のみ file を付けて送信する。"""
    kw: dict[str, Any] = {"embed": embed}
    if view is not discord.utils.MISSING:
        kw["view"] = view
    if ephemeral:
        kw["ephemeral"] = True
    if wait:
        kw["wait"] = True
    if file is not None:
        kw["file"] = file
    return await interaction.followup.send(**kw)


async def edit_original_with_file(
    interaction: discord.Interaction,
    *,
    embed: discord.Embed,
    view: discord.ui.View | None | Any = discord.utils.MISSING,
    file: discord.File | None = None,
    keep_attachment: bool = False,
) -> None:
    """interaction.edit_original_response で更新する。

    file が None のときは既定で前の画像を消す（残すと埋め込みの外に出る）。
    Embed 内で同じ attachment:// を維持したいときだけ keep_attachment=True を指定する。
    """
    kw: dict[str, Any] = {"embed": embed}
    if view is not discord.utils.MISSING:
        kw["view"] = view
    if file is not None:
        kw["attachments"] = [file]
    elif not keep_attachment:
        kw["attachments"] = []
    await interaction.edit_original_response(**kw)


async def edit_message_with_file(
    message: Any,
    *,
    embed: discord.Embed,
    view: discord.ui.View | None | Any = discord.utils.MISSING,
    file: discord.File | None = None,
    keep_attachment: bool = False,
) -> None:
    """メッセージオブジェクトを更新する。

    file が None のときは既定で前の画像を消す（残すと埋め込みの外に出る）。
    Embed 内で同じ attachment:// を維持したいときだけ keep_attachment=True を指定する。
    """
    kw: dict[str, Any] = {"embed": embed}
    if view is not discord.utils.MISSING:
        kw["view"] = view
    if file is not None:
        kw["attachments"] = [file]
    elif not keep_attachment:
        kw["attachments"] = []
    await message.edit(**kw)


async def safe_edit_message(
    interaction: discord.Interaction,
    *,
    embed: discord.Embed | Any = discord.utils.MISSING,
    view: discord.ui.View | None | Any = discord.utils.MISSING,
    attachments: Sequence[discord.Attachment | discord.File] | Any = discord.utils.MISSING,
) -> None:
    """ボタン押下後のメッセージ更新。3秒超過（10062 Unknown interaction）時は message.edit へフォールバックする。"""
    kw: dict[str, Any] = {}
    if embed is not discord.utils.MISSING:
        kw["embed"] = embed
    if view is not discord.utils.MISSING:
        kw["view"] = view
    if attachments is not discord.utils.MISSING:
        kw["attachments"] = attachments
    is_done = getattr(interaction.response, "is_done", None)  # テストの偽 response は持たない（未応答として扱う）
    try:
        if not (callable(is_done) and is_done()):
            await interaction.response.edit_message(**kw)
        else:
            await interaction.edit_original_response(**kw)
        return
    except (discord.NotFound, discord.InteractionResponded) as exc:
        if isinstance(exc, discord.NotFound) and exc.code != 10062:
            raise
    msg = getattr(interaction, "message", None)
    if msg is not None:
        try:
            await msg.edit(**kw)
        except discord.HTTPException:
            pass


_PRE_EDIT_DROP = frozenset({"ephemeral", "wait", "file", "files", "delete_after"})


def _pre_edit_kwargs(kwargs: dict[str, Any]) -> dict[str, Any]:
    """編集 API に渡せない引数（ephemeral・wait・添付ファイル系）を除いた複製を返す。添付は編集で指定しなければそのまま残る。"""
    return {k: v for k, v in kwargs.items() if k not in _PRE_EDIT_DROP}


async def send_pre_edited(interaction: discord.Interaction, *args: Any, **kwargs: Any) -> None:
    """send_message と同じ引数で盤面を出し、直後に同じ内容で1回だけ編集して、最初から「(編集済)」を付ける（#444）。

    Discord は最初の編集で「(編集済)」の行を足すので、ボタンの位置がそこでずれる。先に付けておけば、以降の更新でずれない。
    編集に失敗しても盤面は出ているので、黙って続ける。
    """
    await interaction.response.send_message(*args, **kwargs)
    edit = _pre_edit_kwargs(kwargs)
    if args:
        edit["content"] = args[0]  # 編集の API は、本文を位置引数で受け取らない
    try:
        await interaction.edit_original_response(**edit)
    except (discord.HTTPException, AttributeError):  # AttributeError: テストの偽 interaction
        pass


async def pre_edit_message(msg: discord.Message, *args: Any, **kwargs: Any) -> None:
    """送信済みの盤面に同じ内容で1回だけ編集して、「(編集済)」を最初から付ける（#444）。channel.send・followup.send(wait=True)・DM 送信用。

    編集に失敗しても盤面は出ているので、黙って続ける。
    """
    try:
        await msg.edit(*args, **_pre_edit_kwargs(kwargs))
    except (discord.HTTPException, AttributeError):  # AttributeError: テストの偽メッセージ
        pass


class OwnerView(discord.ui.View):
    """開いた本人（owner_id）だけが操作できる View の基底クラス。"""

    def __init__(self, owner_id: int, timeout: float | None = 300, owner_message: str = ""):
        super().__init__(timeout=timeout)
        self.owner_id = owner_id
        self._owner_message = owner_message

    async def _reject_non_owner(self, interaction: discord.Interaction) -> None:
        if self._owner_message:
            await interaction.response.send_message(self._owner_message, ephemeral=True)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await self._reject_non_owner(interaction)
            return False
        return True


def option_pages(
    options: Sequence[tuple[str, discord.SelectOption]],
) -> list[tuple[str, list[discord.SelectOption]]]:
    """(種類, 選択肢) の並びを、1つの選択肢に入る 25 件ずつに分ける。25 件までなら、分けずに1つで返す。

    1つの選択肢には 25 件までしか入らない（Discord の決まり）。超えたぶんを切り捨てると、持っている品を選べなくなる。
    """
    if len(options) <= 25:
        return [("すべて", [o for _, o in options])] if options else []
    groups: dict[str, list[discord.SelectOption]] = {}
    for kind, option in options:
        groups.setdefault(kind, []).append(option)
    pages = []
    for kind, items in groups.items():
        for i in range(0, len(items), 25):
            part = items[i : i + 25]
            pages.append(
                (f"{kind}（{i + 1}〜{i + len(part)}）" if len(items) > 25 else f"{kind}（{len(items)}）", part)
            )
    return pages[:25]


def page_select(
    pages: Sequence[tuple[str, list[discord.SelectOption]]], current: int, row: int
) -> discord.ui.Select[Any]:
    """`option_pages` のどれを見るかを選ぶ選択肢（値は番号）。"""
    return discord.ui.Select(
        placeholder="種類を選ぶ",
        row=row,
        options=[
            discord.SelectOption(label=label[:100], value=str(i), default=i == current)
            for i, (label, _) in enumerate(pages)
        ],
    )
