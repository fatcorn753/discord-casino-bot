"""サーバーへの追加を、Bot の持ち主が承認する仕組み（DM のボタン）と `/運営` コマンド入口。

Bot が新しいサーバーに追加されると、持ち主（owner_ids）に DM が届き、【許可する】【断って退出させる】を選べる。
コマンドの業務ロジックは approval_ops / economy_ops / content_ops へ分離し、ここはコマンド定義と委譲のみを持つ。
"""

from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands

from cogs.admin import approval_ops, consult_ops, content_ops, economy_ops, feature_ops
from cogs.admin.embeds import LEVEL_NAME as LEVEL_NAME
from cogs.admin.embeds import bulk_preview_lines as bulk_preview_lines
from cogs.admin.embeds import pachinko_stats_embed as pachinko_stats_embed
from cogs.admin.embeds import rtp_table_embed as rtp_table_embed
from cogs.admin.targets import channel_choices, guild_choices, namespace_guild, user_choices
from cogs.admin.targets import parse_user_id as parse_user_id
from cogs.admin.targets import postable as postable
from cogs.admin.views import AnnounceModal as AnnounceModal
from cogs.admin.views import ApprovalButton
from cogs.shared.bridges import (
    BotBridges,
    IApprovalBridge,
    IEventAdminBridge,
    IHorseAdminBridge,
    IQuizAdminBridge,
    IRaffleAdminBridge,
)
from domain import approval, events, features
from domain.games import rtplevel
from domain.ports.repos import IGuildRepo
from domain.ports.session import ISessionGuard
from services.admin import AdminService
from services.consult import ConsultService
from services.governor import GovernorService
from services.karakuri import KarakuriService
from services.labor import LaborService
from services.quiz import QuizService

if TYPE_CHECKING:
    from cogs.shared.bot import CasinoBot

MAX_IMAGE_BYTES = content_ops.MAX_IMAGE_BYTES
MAX_IMPORT_BYTES = content_ops.MAX_IMPORT_BYTES
RENOTIFY_AFTER = 3600  # 承認待ちのサーバーで誰かがコマンドを使ったとき、前の通知からこれ以上たっていれば催促する（秒）


class ApprovalCog(commands.Cog, IApprovalBridge):
    def __init__(
        self,
        bot: commands.Bot,
        config: dict[str, Any],
        guild_repo: IGuildRepo,
        admin_svc: AdminService,
        quiz_svc: QuizService,
        labor_svc: LaborService,
        *,
        event_bridge: IEventAdminBridge | None = None,
        horse_bridge: IHorseAdminBridge | None = None,
        raffle_bridge: IRaffleAdminBridge | None = None,
        quiz_bridge: IQuizAdminBridge | None = None,
        consult_svc: ConsultService | None = None,
        sessions: ISessionGuard | None = None,
        karakuri_svc: KarakuriService | None = None,
        governor_svc: GovernorService | None = None,
    ):
        self.bot = bot
        self._config = config
        self._guild_repo = guild_repo
        self._admin = admin_svc
        self._quiz = quiz_svc
        self._labor_svc = labor_svc
        self._consult = consult_svc
        self._karakuri = karakuri_svc
        self._governor = governor_svc
        self._sessions: ISessionGuard | None = sessions if sessions is not None else getattr(bot, "sessions", None)
        self._clock = labor_svc.clock  # 管理操作の時刻（承認依頼の催促・集計の期間）も、共有の IClock から取る
        self._event_bridge = event_bridge
        self._horse_bridge = horse_bridge
        self._raffle_bridge = raffle_bridge
        self._quiz_bridge = quiz_bridge
        self.purging: set[int] = set()  # 発言を消している最中のチャンネル（同じチャンネルを二重に消さない）

    async def cog_load(self):
        self.bot.add_dynamic_items(ApprovalButton)

    async def cog_unload(self) -> None:
        bridges = getattr(self.bot, "bridges", None)
        if isinstance(bridges, BotBridges):
            bridges.unregister(IApprovalBridge, self)

    # --------------------------- 依頼の送信・承認イベント --------------------------- #
    async def ensure_requested(self, guild: discord.Guild, reset_denied: bool = False) -> None:
        await approval_ops.ensure_requested(self, guild, RENOTIFY_AFTER, reset_denied=reset_denied)

    async def announce_approved(self, guild: discord.Guild) -> None:
        await approval_ops.announce_approved(guild)

    async def handle_button(self, interaction: discord.Interaction, allow: bool, guild_id: int) -> None:
        await approval_ops.handle_button(self, interaction, allow, guild_id)

    @commands.Cog.listener()
    async def on_guild_join(self, guild: discord.Guild):
        await approval_ops.handle_guild_join(self, guild)

    @commands.Cog.listener()
    async def on_ready(self):
        await approval_ops.handle_ready(self)

    # ------------------- 許可・運営コマンド定義（Bot の持ち主だけ・DMでだけ使える） ------------------- #
    group = app_commands.Group(
        name="運営",
        description="[管理者] Bot の運営管理コマンド。Bot とのDMで使えます",
        allowed_contexts=app_commands.AppCommandContext(guild=False, dm_channel=True, private_channel=True),
    )
    user_group = app_commands.Group(
        name="ユーザー", description="[管理者] ユーザーの照会・ペリカ調整・残高設定・状態解除・履歴", parent=group
    )
    stats_group = app_commands.Group(name="統計", description="[管理者] 経済サマリー・パチンコ統計", parent=group)
    server_group = app_commands.Group(name="サーバー", description="[管理者] サーバーの許可・一覧・取消", parent=group)
    raffle_group = app_commands.Group(name="抽選", description="[管理者] 抽選の開催・中止", parent=group)
    quiz_group = app_commands.Group(name="クイズ", description="[管理者] クイズの登録・一覧・削除", parent=group)
    event_group = app_commands.Group(
        name="イベント", description="[管理者] 特別イベントを開く・終わらせる", parent=group
    )
    rtp_group = app_commands.Group(
        name="還元率", description="[管理者] ゲームごとの還元率のレベル（1〜6。3が標準）を変える", parent=group
    )
    feature_group = app_commands.Group(
        name="機能", description="[管理者] 機能の停止・再開・一覧・セッション解除", parent=group
    )
    consult_group = app_commands.Group(
        name="相談", description="[管理者] /相談 で届いたものを見る・判断する・非表示にする", parent=group
    )

    async def guild_autocomplete(self, interaction: discord.Interaction, current: str):
        return guild_choices(self.bot, current) if interaction.user.id in approval.owner_ids(self._config) else []

    async def channel_autocomplete(self, interaction: discord.Interaction, current: str):
        guild = namespace_guild(self.bot, interaction)
        if interaction.user.id not in approval.owner_ids(self._config) or guild is None:
            return []
        return channel_choices(guild, current)

    async def user_autocomplete(self, interaction: discord.Interaction, current: str):
        if interaction.user.id not in approval.owner_ids(self._config):
            return []
        guild = namespace_guild(self.bot, interaction)
        return [] if guild is None else user_choices(guild, current)

    # ---- ユーザー管理（/運営 ユーザー） ---- #
    @user_group.command(name="照会", description="[管理者] 指定した人の残高・借金・猶予・BL・戦績をまとめて見る")
    @app_commands.rename(guild_id="サーバー", user_id="ユーザー")
    @app_commands.describe(
        guild_id="対象のサーバー（候補から選ぶ）",
        user_id="対象の人（名前の候補が出なければ、ユーザーIDを貼る）",
    )
    async def user_inspect(self, interaction: discord.Interaction, guild_id: str, user_id: str):
        if await approval_ops.owner_only(self, interaction):
            await economy_ops.inspect_user(self, interaction, guild_id, user_id)

    user_inspect.autocomplete("guild_id")(guild_autocomplete)
    user_inspect.autocomplete("user_id")(user_autocomplete)

    @user_group.command(name="調整", description="[管理者] 指定した人のペリカを増減する（正で付与、負で没収）")
    @app_commands.rename(guild_id="サーバー", user_id="ユーザー", amount="金額", reason="理由")
    @app_commands.describe(
        guild_id="対象のサーバー（候補から選ぶ）",
        user_id="対象の人（名前の候補が出なければ、ユーザーIDを貼る）",
        amount="増減する額（-10,000,000〜10,000,000。正で付与、負で残高から没収）",
        reason="台帳に残す理由（なくてもよい）",
    )
    async def adjust(
        self,
        interaction: discord.Interaction,
        guild_id: str,
        user_id: str,
        amount: app_commands.Range[int, -10_000_000, 10_000_000],
        reason: str = "",
    ):
        if await approval_ops.owner_only(self, interaction):
            await economy_ops.adjust(self, interaction, guild_id, user_id, amount, reason)

    adjust.autocomplete("guild_id")(guild_autocomplete)
    adjust.autocomplete("user_id")(user_autocomplete)

    @user_group.command(name="残高設定", description="[管理者] 指定したサーバーの指定した人の残高を、指定した額にする")
    @app_commands.rename(guild_id="サーバー", user_id="ユーザー", amount="金額", reason="理由")
    @app_commands.describe(
        guild_id="対象のサーバー（候補から選ぶ）",
        user_id="対象の人（名前の候補が出なければ、ユーザーIDを貼る）",
        amount="残高をこの額にする（0〜1,000,000,000）。マイナス（例 -5000）なら、手元を0にして、その額の借金にする",
        reason="台帳に残す理由（なくてもよい）",
    )
    async def set_balance(
        self,
        interaction: discord.Interaction,
        guild_id: str,
        user_id: str,
        amount: app_commands.Range[int, -1_000_000_000, 1_000_000_000],
        reason: str = "",
    ):
        if await approval_ops.owner_only(self, interaction):
            await economy_ops.set_balance(self, interaction, guild_id, user_id, amount, reason)

    set_balance.autocomplete("guild_id")(guild_autocomplete)
    set_balance.autocomplete("user_id")(user_autocomplete)

    @user_group.command(
        name="状態解除", description="[管理者] BL・破産猶予・海外逃亡クールダウン・称号名を解除/リセットする"
    )
    @app_commands.rename(guild_id="サーバー", user_id="ユーザー", target="対象")
    @app_commands.describe(
        guild_id="対象のサーバー（候補から選ぶ）",
        user_id="対象の人（名前の候補が出なければ、ユーザーIDを貼る）",
        target="解除・リセットする項目",
    )
    @app_commands.choices(
        target=[
            app_commands.Choice(name="ブラックリスト解除", value="blacklist"),
            app_commands.Choice(name="破産猶予解除", value="grace"),
            app_commands.Choice(name="海外逃亡クールダウン解除", value="escape"),
            app_commands.Choice(name="称号名リセット", value="title_name"),
        ]
    )
    async def user_clear_status(
        self,
        interaction: discord.Interaction,
        guild_id: str,
        user_id: str,
        target: app_commands.Choice[str],
    ):
        if await approval_ops.owner_only(self, interaction):
            await economy_ops.clear_status(self, interaction, guild_id, user_id, target.value)

    user_clear_status.autocomplete("guild_id")(guild_autocomplete)
    user_clear_status.autocomplete("user_id")(user_autocomplete)

    @user_group.command(
        name="クリック履歴", description="[管理者] 「働く」を押した記録（1時間ごと）を見る。自動操作の疑いの確認用"
    )
    @app_commands.rename(guild_id="サーバー", user_id="ユーザー", hours="時間")
    @app_commands.describe(
        guild_id="見るサーバー（候補から選ぶ）",
        user_id="見る相手（名前の候補が出なければ、ユーザーIDを貼る）",
        hours="さかのぼる時間（1〜336。省略で24）",
    )
    async def click_history(
        self,
        interaction: discord.Interaction,
        guild_id: str,
        user_id: str,
        hours: app_commands.Range[int, 1, 336] = 24,
    ):
        if await approval_ops.owner_only(self, interaction):
            await economy_ops.click_history(self, interaction, guild_id, user_id, hours)

    click_history.autocomplete("guild_id")(guild_autocomplete)
    click_history.autocomplete("user_id")(user_autocomplete)

    # ---- 相談（/運営 相談） ---- #
    @consult_group.command(
        name="照会", description="[管理者] 相談を、送った人とサーバーつきで見る（判断待ちなら判断もできる）"
    )
    @app_commands.rename(ticket="番号")
    @app_commands.describe(ticket="相談番号（例: S-0042）")
    async def consult_show(self, interaction: discord.Interaction, ticket: str):
        if await approval_ops.owner_only(self, interaction):
            await consult_ops.show(self, interaction, ticket)

    @consult_group.command(name="一覧", description="[管理者] 届いた相談を新しい順に見る")
    @app_commands.rename(status="状態")
    @app_commands.choices(
        status=[
            app_commands.Choice(name="運営の確認待ち", value="pending"),
            app_commands.Choice(name="受付中", value="open"),
            app_commands.Choice(name="済み", value="closed"),
        ]
    )
    async def consult_list(self, interaction: discord.Interaction, status: app_commands.Choice[str] | None = None):
        if await approval_ops.owner_only(self, interaction):
            await consult_ops.listing(self, interaction, status.value if status else None)

    @consult_group.command(
        name="非表示", description="[管理者] 相談を非表示にする（公開済みなら issue の文面を消して閉じる）"
    )
    @app_commands.rename(ticket="番号")
    @app_commands.describe(ticket="相談番号（例: S-0042）")
    async def consult_hide(self, interaction: discord.Interaction, ticket: str):
        if await approval_ops.owner_only(self, interaction):
            await consult_ops.hide(self, interaction, ticket)

    # ---- イベント・還元率・機能 ---- #
    @event_group.command(
        name="開始", description="[管理者] 特別イベントを開く。指定したゲームで勝つと、勝ち分に上乗せされる"
    )
    @app_commands.rename(game="ゲーム", minutes="時間", boost="上乗せ率", guild_id="サーバー", channel_id="チャンネル")
    @app_commands.describe(
        game="対象のゲーム",
        minutes="開く時間（分。省略で30分）",
        boost="定例イベントに対する強さ（％。100で定例と同じ、200で2倍。省略で200）",
        guild_id="開くサーバー（候補から選ぶ。空なら許可されている全サーバー）",
        channel_id="告知するチャンネル（サーバーを選んでから、候補から選ぶ。空なら告知チャンネル）",
    )
    @app_commands.choices(game=[app_commands.Choice(name=name, value=name) for name in events.GAMES])
    async def event_start(
        self,
        interaction: discord.Interaction,
        game: app_commands.Choice[str],
        minutes: app_commands.Range[int, 1, 180] = 30,
        boost: app_commands.Range[int, 50, 500] = 200,
        guild_id: str | None = None,
        channel_id: str | None = None,
    ):
        if await approval_ops.owner_only(self, interaction):
            await economy_ops.event_start(self, interaction, game.value, minutes, boost, guild_id, channel_id)

    event_start.autocomplete("guild_id")(guild_autocomplete)
    event_start.autocomplete("channel_id")(channel_autocomplete)

    @event_group.command(name="終了", description="[管理者] 開催中の特別イベントを、すぐ終わらせる")
    @app_commands.rename(guild_id="サーバー")
    @app_commands.describe(guild_id="終わらせるサーバー（候補から選ぶ。空なら全サーバー）")
    async def event_stop(self, interaction: discord.Interaction, guild_id: str | None = None):
        if await approval_ops.owner_only(self, interaction):
            await economy_ops.event_stop(self, interaction, guild_id)

    event_stop.autocomplete("guild_id")(guild_autocomplete)

    @rtp_group.command(name="設定", description="[管理者] ゲームの還元率レベル（1〜6。3が標準）を変える")
    @app_commands.rename(guild_id="サーバー", game="ゲーム", level="レベル")
    @app_commands.describe(
        guild_id="変えるサーバー（候補から選ぶ）",
        game="対象のゲーム（「すべて」で全ゲーム）",
        level="1(渋い)〜6(甘い)。3が標準",
    )
    @app_commands.choices(
        game=[app_commands.Choice(name="すべて", value="*")]
        + [app_commands.Choice(name=g, value=g) for g in rtplevel.GAMES],
    )
    @app_commands.choices(
        level=[
            app_commands.Choice(name=f"{n}　{LEVEL_NAME[n]}" + ("（標準）" if n == 3 else ""), value=n)
            for n in rtplevel.LEVELS
        ],
    )
    async def rtp_set(
        self,
        interaction: discord.Interaction,
        guild_id: str,
        game: app_commands.Choice[str],
        level: app_commands.Choice[int],
    ):
        if await approval_ops.owner_only(self, interaction):
            await economy_ops.rtp_set(self, interaction, guild_id, game.value, level.value)

    rtp_set.autocomplete("guild_id")(guild_autocomplete)

    @rtp_group.command(name="一覧", description="[管理者] ゲームごとの還元率レベルと、還元率の目安を見る")
    @app_commands.rename(guild_id="サーバー")
    @app_commands.describe(guild_id="見るサーバー（候補から選ぶ。空なら全サーバー）")
    async def rtp_list(self, interaction: discord.Interaction, guild_id: str | None = None):
        if await approval_ops.owner_only(self, interaction):
            await economy_ops.rtp_list(self, interaction, guild_id)

    rtp_list.autocomplete("guild_id")(guild_autocomplete)

    _FEATURE_CHOICES = [app_commands.Choice(name="すべて", value="*")] + [
        app_commands.Choice(name=name, value=key) for key, name in features.FEATURES.items()
    ]

    @feature_group.command(
        name="停止", description="[管理者] 機能を止める（新しく始めることだけ。途中のものは精算する）"
    )
    @app_commands.rename(guild_id="サーバー", feature="機能")
    @app_commands.describe(guild_id="止めるサーバー（候補から選ぶ）", feature="止める機能")
    @app_commands.choices(feature=_FEATURE_CHOICES)
    async def feature_off(self, interaction: discord.Interaction, guild_id: str, feature: app_commands.Choice[str]):
        if await approval_ops.owner_only(self, interaction):
            await feature_ops.feature_set(self, interaction, guild_id, feature.value, on=False)

    feature_off.autocomplete("guild_id")(guild_autocomplete)

    @feature_group.command(name="再開", description="[管理者] 止めた機能を再開する")
    @app_commands.rename(guild_id="サーバー", feature="機能")
    @app_commands.describe(guild_id="再開するサーバー（候補から選ぶ）", feature="再開する機能")
    @app_commands.choices(feature=_FEATURE_CHOICES)
    async def feature_on(self, interaction: discord.Interaction, guild_id: str, feature: app_commands.Choice[str]):
        if await approval_ops.owner_only(self, interaction):
            await feature_ops.feature_set(self, interaction, guild_id, feature.value, on=True)

    feature_on.autocomplete("guild_id")(guild_autocomplete)

    @feature_group.command(
        name="調速機", description="[管理者] 利息・生活費・還元率の自動調整を、本番にする／お試しに戻す"
    )
    @app_commands.rename(guild_id="サーバー", mode="動かし方")
    @app_commands.describe(guild_id="切り替えるサーバー（候補から選ぶ）", mode="お試しは、案を持ち主へ見せるだけ")
    @app_commands.choices(
        mode=[
            app_commands.Choice(name="本番（予告してから本当に動かす）", value="live"),
            app_commands.Choice(name="お試し（ふだんの設定に戻し、案だけ見せる）", value="trial"),
        ]
    )
    async def governor_mode(self, interaction: discord.Interaction, guild_id: str, mode: app_commands.Choice[str]):
        if await approval_ops.owner_only(self, interaction):
            await feature_ops.governor_mode(self, interaction, guild_id, live=mode.value == "live")

    governor_mode.autocomplete("guild_id")(guild_autocomplete)

    @feature_group.command(name="一覧", description="[管理者] 機能ごとの稼働・停止を見る")
    @app_commands.rename(guild_id="サーバー")
    @app_commands.describe(guild_id="見るサーバー（候補から選ぶ。空なら全サーバー）")
    async def feature_list(self, interaction: discord.Interaction, guild_id: str | None = None):
        if await approval_ops.owner_only(self, interaction):
            await feature_ops.feature_list(self, interaction, guild_id)

    feature_list.autocomplete("guild_id")(guild_autocomplete)

    @feature_group.command(
        name="セッション解除",
        description="[管理者] ゲームの二重プレイ防止ロックが詰まったときに強制解除する（空で全員解除）",
    )
    @app_commands.rename(user_id="ユーザー")
    @app_commands.describe(user_id="解除する人のユーザーID（空ならロック中の全員を解除）")
    async def clear_sessions(self, interaction: discord.Interaction, user_id: str | None = None):
        if await approval_ops.owner_only(self, interaction):
            await feature_ops.clear_sessions(self, interaction, user_id)

    # ---- 統計（/運営 統計） ---- #
    @stats_group.command(name="経済", description="[管理者] サーバーの総ペリカ・中央値・借金・銀行準備率を見る")
    @app_commands.rename(guild_id="サーバー")
    @app_commands.describe(guild_id="見るサーバー（候補から選ぶ。空なら許可されている全サーバー）")
    async def economy_summary(self, interaction: discord.Interaction, guild_id: str | None = None):
        if await approval_ops.owner_only(self, interaction):
            await economy_ops.economy_summary(self, interaction, guild_id)

    economy_summary.autocomplete("guild_id")(guild_autocomplete)

    @stats_group.command(name="パチンコ", description="[管理者] パチンコの当たり率を、設計した数字と実際の記録で比べる")
    @app_commands.rename(guild_id="サーバー", days="日数")
    @app_commands.describe(
        guild_id="見るサーバー（候補から選ぶ。空なら全サーバーの合計）", days="過去何日分か（空なら全期間）"
    )
    async def pachinko_stats(
        self,
        interaction: discord.Interaction,
        guild_id: str | None = None,
        days: app_commands.Range[int, 1, 365] | None = None,
    ):
        if await approval_ops.owner_only(self, interaction):
            await economy_ops.pachinko_stats(self, interaction, guild_id, days)

    pachinko_stats.autocomplete("guild_id")(guild_autocomplete)

    @stats_group.command(
        name="からくり", description="[管理者] からくり（自動運営）のはかり。直近7日のお金の増え方を、運を除いて見る"
    )
    @app_commands.rename(guild_id="サーバー")
    @app_commands.describe(guild_id="見るサーバー（候補から選ぶ。空なら許可されている全サーバー）")
    async def karakuri_stats(self, interaction: discord.Interaction, guild_id: str | None = None):
        if await approval_ops.owner_only(self, interaction):
            await economy_ops.karakuri_stats(self, interaction, guild_id)

    karakuri_stats.autocomplete("guild_id")(guild_autocomplete)

    # ---- 告知・臨時開催・抽選・クイズ ---- #
    @group.command(
        name="競馬開催", description="[管理者] 臨時の競馬レースを開催する（出走の申し込み → 馬券の発売 → 発走）"
    )
    @app_commands.rename(guild_id="サーバー", entry_min="申し込み分", bet_min="発売分", channel_id="チャンネル")
    @app_commands.describe(
        guild_id="開催するサーバー（候補から選ぶ）",
        channel_id="開催の掲示・馬券・レースを出すチャンネル（候補から選ぶ。空なら告知チャンネル）",
        entry_min="出走の申し込みを受け付ける時間（分。1〜120。省略で5分）",
        bet_min="馬券を発売する時間（分。1〜120。省略で5分。そのあと2分で発走）",
    )
    async def special_race(
        self,
        interaction: discord.Interaction,
        guild_id: str,
        entry_min: app_commands.Range[int, 1, 120] = 5,
        bet_min: app_commands.Range[int, 1, 120] = 5,
        channel_id: str | None = None,
    ):
        if await approval_ops.owner_only(self, interaction):
            await content_ops.special_race(self, interaction, guild_id, entry_min, bet_min, channel_id)

    special_race.autocomplete("guild_id")(guild_autocomplete)
    special_race.autocomplete("channel_id")(channel_autocomplete)

    @group.command(name="お知らせ", description="[管理者] Bot から、文字や画像をお知らせとして告知チャンネルに出す")
    @app_commands.rename(guild_id="サーバー", image="画像", title="見出し", channel_id="チャンネル")
    @app_commands.describe(
        guild_id="送り先のサーバー（候補から選ぶ。空なら許可されている全サーバー）",
        image="添付する画像（なくてもよい。8MBまで）",
        title="見出し（なくてもよい。空なら「📢 お知らせ」）",
        channel_id="送り先のチャンネル（サーバーを選んでから、候補から選ぶ。空なら告知チャンネル）",
    )
    async def announce(
        self,
        interaction: discord.Interaction,
        guild_id: str | None = None,
        image: discord.Attachment | None = None,
        title: str | None = None,
        channel_id: str | None = None,
    ):
        if await approval_ops.owner_only(self, interaction):
            await content_ops.announce(self, interaction, guild_id, image, title, channel_id)

    announce.autocomplete("guild_id")(guild_autocomplete)
    announce.autocomplete("channel_id")(channel_autocomplete)

    @raffle_group.command(
        name="開催",
        description="[管理者] 抽選（くじ・ビンゴ）を始める。参加費は500ペリカ以上（上限なし）。省略するとランダム",
    )
    @app_commands.rename(guild_id="サーバー", fee="掛金", minutes="募集時間", channel_id="チャンネル", kind="形式")
    @app_commands.describe(
        guild_id="抽選を開くサーバー（候補から選ぶ）",
        fee="参加費（500以上。省略すると500〜3,000のランダム）",
        minutes="募集する時間（分。省略で60分。上限なし）",
        channel_id="募集を出すチャンネル（候補から選ぶ。空なら告知チャンネル）",
        kind="くじ（1人を選ぶ）かビンゴ（最初に揃った人）か。省略でくじ",
    )
    @app_commands.choices(
        kind=[app_commands.Choice(name="くじ", value="lottery"), app_commands.Choice(name="ビンゴ", value="bingo")]
    )
    async def raffle_start(
        self,
        interaction: discord.Interaction,
        guild_id: str,
        fee: app_commands.Range[int, 500] | None = None,
        minutes: app_commands.Range[int, 1] = 60,
        channel_id: str | None = None,
        kind: app_commands.Choice[str] | None = None,
    ):
        if await approval_ops.owner_only(self, interaction):
            await content_ops.raffle_start(
                self, interaction, guild_id, fee, minutes, channel_id, kind.value if kind else "lottery"
            )

    raffle_start.autocomplete("guild_id")(guild_autocomplete)
    raffle_start.autocomplete("channel_id")(channel_autocomplete)

    @raffle_group.command(name="中止", description="[管理者] 募集中の抽選をやめて、参加費を全員に返す")
    @app_commands.rename(guild_id="サーバー")
    @app_commands.describe(guild_id="抽選を開いているサーバー（候補から選ぶ）")
    async def raffle_cancel(self, interaction: discord.Interaction, guild_id: str):
        if await approval_ops.owner_only(self, interaction):
            await content_ops.raffle_cancel(self, interaction, guild_id)

    raffle_cancel.autocomplete("guild_id")(guild_autocomplete)

    @quiz_group.command(
        name="追加", description="[管理者] クイズを登録する。入力フォームが開き、全サーバーに告知もできる"
    )
    @app_commands.rename(announce="告知", guild_id="サーバー", channel_id="チャンネル")
    @app_commands.describe(
        announce="問題を告知する（既定: する）",
        guild_id="告知するサーバー（候補から選ぶ。空なら許可されている全サーバー）",
        channel_id="告知するチャンネル（サーバーを選んでから、候補から選ぶ。空なら告知チャンネル）",
    )
    @app_commands.choices(
        announce=[app_commands.Choice(name="する", value=1), app_commands.Choice(name="しない", value=0)]
    )
    async def quiz_add(
        self,
        interaction: discord.Interaction,
        announce: app_commands.Choice[int] | None = None,
        guild_id: str | None = None,
        channel_id: str | None = None,
    ):
        if await approval_ops.owner_only(self, interaction):
            await content_ops.quiz_add(self, interaction, announce is None or announce.value == 1, guild_id, channel_id)

    quiz_add.autocomplete("guild_id")(guild_autocomplete)
    quiz_add.autocomplete("channel_id")(channel_autocomplete)

    @quiz_group.command(name="一覧", description="[管理者] 登録したクイズを見る")
    async def quiz_list(self, interaction: discord.Interaction):
        if await approval_ops.owner_only(self, interaction):
            await content_ops.quiz_list(self, interaction)

    @quiz_group.command(name="削除", description="[管理者] クイズを削除する（回答の記録も消える）")
    @app_commands.rename(quiz_id="番号")
    @app_commands.describe(quiz_id="`/運営 クイズ 一覧` の # の番号")
    async def quiz_delete(self, interaction: discord.Interaction, quiz_id: int):
        if await approval_ops.owner_only(self, interaction):
            await content_ops.quiz_delete(self, interaction, quiz_id)

    # ---- サーバー管理（/運営 サーバー） ---- #
    @server_group.command(name="一覧", description="[管理者] 許可・承認待ち・断ったサーバーを表示する")
    async def server_list(self, interaction: discord.Interaction):
        if await approval_ops.owner_only(self, interaction):
            await approval_ops.server_list(self, interaction)

    @server_group.command(name="許可", description="[管理者] サーバーIDを指定して、利用を許可する")
    @app_commands.rename(guild_id="サーバーid")
    @app_commands.describe(guild_id="許可するサーバーのID（承認待ちの一覧にあるもの）")
    async def server_allow(self, interaction: discord.Interaction, guild_id: str):
        if await approval_ops.owner_only(self, interaction):
            await approval_ops.server_allow(self, interaction, guild_id)

    @server_group.command(name="取消", description="[管理者] 許可を取り消し、Bot をそのサーバーから退出させる")
    @app_commands.rename(guild_id="サーバーid")
    @app_commands.describe(guild_id="取り消すサーバーのID")
    async def server_revoke(self, interaction: discord.Interaction, guild_id: str):
        if await approval_ops.owner_only(self, interaction):
            await approval_ops.server_revoke(self, interaction, guild_id)


async def setup(bot: "CasinoBot"):
    cog = ApprovalCog(
        bot,
        config=bot.config,
        guild_repo=bot.repos.guild,
        admin_svc=bot.services.admin,
        quiz_svc=bot.services.quiz,
        labor_svc=bot.services.labor,
        consult_svc=bot.services.consult,
        sessions=bot.sessions,
        karakuri_svc=bot.services.karakuri,
        governor_svc=bot.services.governor,
    )
    bot.bridges.register(IApprovalBridge, cog)
    await bot.add_cog(cog)
