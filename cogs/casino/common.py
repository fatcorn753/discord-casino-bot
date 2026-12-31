"""ゲーム共通の流れ: 賭け金の検証と預かり、精算、ボタンの持ち主確認、結果の表示。"""

import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

import discord

from cogs.casino.texts import JACKPOT_ART, big_win_line, streak_line
from cogs.shared import approval_guard, ui
from cogs.shared.bridges import IActivityBridge, NoOpActivityBridge, resolve_bridge
from cogs.shared.messages import format_notices
from domain import features, missions, teiai
from domain.games import jackpot
from domain.games.rtplevel import MIN_BET as MIN_BET
from domain.ports.contracts import PlayRecord
from domain.ports.repos import IGuildRepo
from services.casino import BeginGameResult, CasinoService
from services.teiai import TeiaiService

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class CasinoDeps:
    """カジノ UI / ゲーム実行に必要な明示依存コンテナ。"""

    casino: CasinoService
    teiai: TeiaiService
    guild_repo: IGuildRepo
    config: dict[str, Any]


def log_display_failure(game: str, step: str, exc: Exception) -> None:
    """演出の表示（メッセージの書き換え）に失敗したことを記録する。精算は済んでいるので結果には影響しないが、
    画面が途中で止まって見える原因（通信エラーなど）を、あとから調べられるようにする。"""
    status = getattr(exc, "status", "?")
    code = getattr(exc, "code", "?")
    _log.warning(f"演出の表示に失敗: {game}/{step}: {type(exc).__name__} status={status} code={code}: {exc}")


class GameContext:
    """1回のゲーム。賭け金は預かり済みで、settle() か abort() で必ず精算する。"""

    def __init__(
        self,
        deps: CasinoDeps,
        user_id: int,
        escrow_id: int,
        game: str,
        bet: int,
        guild_id: int,
        name: str = "",
    ):
        self.deps = deps
        self.casino = deps.casino
        self.name = name  # 遊んでいる人の表示名（タイトルに付けて、誰のゲームか分かるようにする）
        self.guild_id = guild_id
        self.user_id = user_id
        self.escrow_id = escrow_id
        self.game = game
        self.bet = bet
        self.done = False
        self.penalty_taken = 0  # チンチロの倍払いなどで、預かり金のほかに引いた額
        self.insured_refund = 0  # 保険券で戻った額
        self.event_bonus = 0  # 突発イベントで上乗せ／軽減された合計額
        self.event_loss_cut = 0  # 突発イベントの負け分軽減額（#337）
        self.event_cap = 0  # 適用された 1 回絶対上限（表示用）
        self.rtp_shift = 0  # 還元率レベルで増減した払い戻し（表示の払い戻しに足す。レベルそのものは見せない）
        self.events: PlayRecord | None = None  # 連勝・ミッションの結果（演出の表示に使う）
        self.skin: Any = None  # 装備中の、演出の変更品（domain/skins.py）。見た目だけが変わる
        self.notices: list[str] = []  # 精算で起きた、強制執行・種銭などの一言（infra/db/notices.py）
        self.jackpot_won = 0  # 共有ジャックポットを当てた額
        self.jackpot_pool = 0  # 精算のあとの、ジャックポットの積み立て

    def settle(
        self,
        payout: int,
        penalty: int = 0,
        keep_session: bool = False,
        tags: Iterable[str] = (),
        rtp_kind: str | None = None,
        rtp_done: bool = False,
        event_payouts: Sequence[tuple[int, int]] | None = None,
        jackpot_bet: int | None = None,
        pvp: bool = False,
    ) -> int:
        """払い戻し総額で精算し、損益を返す。二重に呼んでも一度しか払わない。"""
        if self.done:
            return 0
        res = self.casino.settle_game(
            self.guild_id,
            self.user_id,
            self.escrow_id,
            self.game,
            self.bet,
            payout,
            penalty=penalty,
            keep_session=keep_session,
            tags=tags,
            rtp_kind=rtp_kind,
            rtp_done=rtp_done,
            event_payouts=event_payouts,
            jackpot_bet=jackpot_bet,
            pvp=pvp,
            now=self.casino.clock.now(),
        )
        self.done = True
        if not rtp_done:
            self.rtp_shift = res.rtp_shift
        self.event_bonus = res.event_bonus
        self.event_loss_cut = res.event_loss_cut
        self.event_cap = res.event_cap
        if res.duplicate:
            return 0
        self.penalty_taken = res.penalty_taken
        self.insured_refund = res.insured_refund
        self.notices = format_notices(list(res.notices))
        if res.events is not None:
            self.events = res.events
        self.jackpot_won, self.jackpot_pool = res.jackpot_won, res.jackpot_pool
        return res.net

    def release(self) -> None:
        """keep_session=True で精算したあと、演出が終わったら呼ぶ。"""
        self.casino.sessions.end(self.user_id)

    def abort(self) -> None:
        """エラー時: まだ精算していなければ、預かっている賭け金（追加分も含む）を全額返す。"""
        if self.done:
            return
        self.done = True
        self.casino.abort_game(self.guild_id, self.user_id, self.escrow_id)


@dataclass(frozen=True)
class BeginFailure:
    """ゲームを始められなかった理由（返信のタイトルと本文）。Discord の返信に使う。"""

    title: str
    text: str


def _begin_failure(res: BeginGameResult, bet: int, balance_factor: int, factor_reason: str) -> BeginFailure:
    match res.reason_kind:
        case "session":
            return BeginFailure("まだ始められません", res.reason)
        case "min_bet":
            return BeginFailure("賭け金が少なすぎます", f"{ui.pelica(MIN_BET)} 以上で指定してください。")
        case "balance_factor":
            msg = (
                f"{factor_reason}賭け金の **{balance_factor}倍**（{ui.pelica(bet * balance_factor)}）以上の残高が必要です（いまの残高: {ui.pelica(res.balance)}）。\n"
                f"いまの残高なら、**{ui.pelica(res.balance // balance_factor)}** まで賭けられます。"
            )
            return BeginFailure("ペリカが足りません", msg)
        case "balance":
            top = f"いまの残高なら、**{ui.pelica(res.balance)}** まで賭けられます。\n" if res.balance >= MIN_BET else ""
            msg = (
                f"賭け金 {ui.pelica(bet)} に対して、残高は {ui.pelica(res.balance)} です。\n{top}"
                "`/ペリカ デイリー` で6時間ごとにもらえます。`/地下 作業` なら、元手なしで稼げます。"
            )
            return BeginFailure("ペリカが足りません", msg)
        case _:
            return BeginFailure(
                "ペリカが足りません", f"賭け金 {ui.pelica(bet)} に対して、残高は {ui.pelica(res.balance)} です。"
            )


def begin_context(
    deps: CasinoDeps,
    guild_id: int,
    user_id: int,
    name: str,
    bet: int,
    game: str,
    balance_factor: int = 1,
    factor_reason: str = "",
) -> GameContext | BeginFailure:
    """賭け金を検証して預かる（Discord の操作に依存しない入口）。成功すれば GameContext、失敗すれば理由。"""
    key = features.CASINO_GAMES.get(game)
    if key is not None and approval_guard.feature_off(deps.guild_repo, guild_id, key):
        # 管理者が止めたゲーム（「もう一度」のボタンからも始めさせない）
        return BeginFailure(approval_guard.STOPPED_TITLE, approval_guard.stopped_text(key))
    res = deps.casino.begin_game(guild_id, user_id, bet, game, balance_factor=balance_factor)
    if not res.ok:
        return _begin_failure(res, bet, balance_factor, factor_reason)
    ctx = GameContext(deps, user_id, res.escrow_id, game, bet, guild_id, name)
    ctx.skin = res.skin
    return ctx


async def start_game(
    interaction: discord.Interaction,
    deps: CasinoDeps,
    bet: int,
    game: str,
    balance_factor: int = 1,
    factor_reason: str = "",
) -> GameContext | None:
    """賭け金を検証して預かる。成功すれば GameContext、失敗すれば理由を返信して None。"""
    got = begin_context(
        deps,
        ui.guild_id_of(interaction),
        interaction.user.id,
        getattr(interaction.user, "display_name", "") or "",
        bet,
        game,
        balance_factor,
        factor_reason,
    )
    if isinstance(got, BeginFailure):
        await ui.reply_error(interaction, got.text, title=got.title)
        return None
    return got


def game_title(base: str, ctx: GameContext) -> str:
    """ゲームの見出しに、遊んでいる人の名前を付ける（例: 🃏 ブラックジャック（たろう））。変更品を装備していれば、飾りが先頭に付く。"""
    prefix = ctx.skin.title_prefix if ctx.skin else ""
    return prefix + (f"{base}（{ctx.name}）" if ctx.name else base)


def signed(n: int) -> str:
    return f"+{n:,}" if n > 0 else f"{n:,}"


def title_net(ctx: GameContext, net: int) -> str:
    """結果の見出しに出す損益。ジャックポットを当てたら、その額も足す（見出しだけ小さい数字のままにしない）。"""
    return f"{signed(net + ctx.jackpot_won)}ペリカ"


def _event_lines(ctx: GameContext) -> list[str]:
    """突発イベントのボーナス／負け分軽減の行（#337, #449）。"""
    if not ctx.event_bonus:
        return []
    cap_note = f"（1回上限 {ui.pelica(ctx.event_cap)}）" if ctx.event_cap else ""
    win_bonus = ctx.event_bonus - ctx.event_loss_cut
    lines: list[str] = []
    if win_bonus > 0:
        lines.append(f"🔥 **突発イベント 勝ち分ボーナス +{ui.pelica(win_bonus)}**{cap_note}")
    if ctx.event_loss_cut > 0:
        loss_note = "" if win_bonus > 0 else cap_note
        lines.append(f"🛡️ **突発イベント 負け分軽減 +{ui.pelica(ctx.event_loss_cut)}**{loss_note}")
    return lines


def result_lines(ctx: GameContext, payout: int, net: int, extra: str = "", skin_line: bool = True) -> str:
    """結果の共通表示。出目や役（extra）が先頭、そのあとに大勝ち・連勝の演出、賭け金・払い戻し・損益・残高、最後にミッション達成。
    skin_line=False なら、変更品の勝ち負けの一言を出さない（extra がすでに変更品の文で、セリフが重なるとき）。"""
    balance = ctx.casino.balance_of(ctx.guild_id, ctx.user_id)
    top = [extra] if extra else []
    if ctx.skin and skin_line and net != 0:  # 演出の変更品の一言（勝ったとき・負けたとき）
        top.append(ctx.skin.win_line if net > 0 else ctx.skin.lose_line)
    if ctx.insured_refund:
        top.append(f"🎟️ 保険券を使った！ 賭け金の半分（{ui.pelica(ctx.insured_refund)}）が戻った")
    event = _event_lines(ctx)
    stats = event + [
        f"賭け金: **{ui.pelica(ctx.bet)}**",
        f"払い戻し: **{ui.pelica(payout + ctx.rtp_shift + ctx.insured_refund)}**",
        f"損益: **{signed(net)}ペリカ**"
        + (f"（ジャックポット込み **{signed(net + ctx.jackpot_won)}ペリカ**）" if ctx.jackpot_won else ""),
        f"残高: **{ui.pelica(balance)}**",
    ]
    debt = ctx.deps.teiai.debt_of(ctx.guild_id, ctx.user_id)
    if debt:
        stats.append(f"借金: **{ui.pelica(debt)}**（収入の{int(teiai.REPAY_RATE * 100)}%が天引きで返済されます）")
    stats += ctx.notices  # 強制執行・種銭の一言
    if balance < MIN_BET:  # もう賭けられない。次にできることを出す
        stats.append("💡 `/ペリカ デイリー`（6時間ごと）か、元手のいらない `/地下 作業` で、また始められます")
    if ctx.jackpot_pool and not ctx.jackpot_won:  # 当てたときは、上の演出で出す
        stats.append(jackpot_line(ctx.jackpot_pool))
    head, tail = _celebration(ctx, net)
    if top and head:
        top.append("")
    return "\n".join(top + head + stats + tail)


def jackpot_line(pool: int) -> str:
    """いまの積み立て。まだ当たらない額のうちは、解放までの残りも出す。"""
    line = f"💰 共有ジャックポット: いま **{ui.pelica(pool)}**"
    if pool < jackpot.MIN_POOL:
        line += f"（あと {ui.pelica(jackpot.MIN_POOL - pool)} で抽選スタート）"
    return line


def result_color(ctx: GameContext, net: int, base: int) -> int:
    """特大勝ち（賭け金の10倍以上の利益）とジャックポットは、金色にして目立たせる。"""
    return ui.GOLD if ctx.jackpot_won or (ctx.bet > 0 and net >= ctx.bet * 10) else base


def _celebration(ctx: GameContext, net: int) -> tuple[list[str], list[str]]:
    """(結果の数字の前に出す、大勝ち・連勝の演出, 最後に出す、ミッション達成の通知)。"""
    ev, head, tail = ctx.events, [], []
    if ctx.jackpot_won:
        head.append(f"# 💰 共有ジャックポット！！ 💰\n**+{ui.pelica(ctx.jackpot_won)}** を総取り！")
    if missions.is_jackpot(ctx.bet, net):
        head.append(JACKPOT_ART)
    if line := big_win_line(ctx.bet, net):
        head.append(line)
    if ev and (line := streak_line(ev["streak"], ev["new_best"])):
        head.append(line)
    if head:
        head.append("")
    for m, reward in ev.get("completed", []) if ev else []:
        tail.append(f"📜 ミッション達成！ 「{m.name}」 **+{ui.pelica(reward)}**")
    if ev and ev.get("bonus"):
        tail.append(f"🎁 **今日のミッションを全部達成！** ボーナス **+{ui.pelica(ev['bonus'])}**")
    if tail:
        tail.insert(0, "")
    return head, tail


class ReplayView(ui.OwnerView):
    """結果の下に出す「もう一度」ボタン。遊んだ本人だけが押せて、押すと新しいゲームが始まる。"""

    def __init__(
        self,
        deps: CasinoDeps,
        user_id: int,
        bet: int,
        replay: Any,
        timeout: float = 90,
        *,
        guild_id: int | None = None,
        activity_game: str | None = None,
    ):
        super().__init__(
            user_id,
            timeout=timeout,
            owner_message="これは他の人のゲームです。`/カジノ` で自分も遊べます。",
        )
        self.deps, self.user_id, self.bet, self.replay = deps, user_id, bet, replay
        self.activity_game = activity_game
        self.origin: discord.Interaction | None = (
            None  # この結果を出したメッセージの元になった interaction（時間切れでボタンを消すのに使う）
        )
        withheld = guild_id is not None and deps.teiai.status_of(guild_id, user_id) != teiai.KATAGI
        self.double_mult = (2.0 - teiai.REPAY_RATE) if withheld else 2.0
        self.double_bet = max(bet, int(bet * self.double_mult)) if withheld else bet * 2
        # 結果を出した時点の残高。足りないボタンは押せなくする（押してから断らない）
        self.balance = None if guild_id is None else deps.casino.balance_of(guild_id, user_id)
        self._refresh_labels()
        if bool((deps.config.get("activity") or {}).get("enabled")):
            launch_btn = discord.ui.Button(label="カジノで開く", emoji="🎰", style=discord.ButtonStyle.secondary)
            launch_btn.callback = self._open_activity
            self.add_item(launch_btn)

    async def _open_activity(self, interaction: discord.Interaction) -> None:
        bridge = resolve_bridge(interaction.client, IActivityBridge) or NoOpActivityBridge()
        await bridge.launch(interaction, game=self.activity_game or "lobby", bet=self.bet)

    def _refresh_labels(self) -> None:
        self.again.label = f"🔁 同じ額でもう一度（{self.bet:,}）"
        if self.double_mult == 2.0:
            self.double.label = f"⏫ 倍にして（{self.double_bet:,}）"
        else:
            self.double.label = f"⏫ {self.double_mult:g}倍にして（{self.double_bet:,}）"
        self.again.disabled = not self._can_afford(self.bet)
        self.double.disabled = not self._can_afford(self.double_bet)

    def _can_afford(self, bet: int) -> bool:
        return self.balance is None or self.balance >= bet

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not await super().interaction_check(interaction):
            return False
        return await approval_guard.allow_component(
            interaction,
            self.deps.guild_repo,
            self.deps.config,
            title="使えません",
            text="このサーバーでは、いまは遊べません。",
        )

    @discord.ui.button(style=discord.ButtonStyle.primary)
    async def again(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.replay(interaction, self.bet)

    @discord.ui.button(style=discord.ButtonStyle.danger)
    async def double(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.replay(interaction, self.double_bet)

    async def on_timeout(self) -> None:
        if self.origin is not None:
            try:
                await self.origin.edit_original_response(view=None)
            except discord.HTTPException as exc:
                log_display_failure("ボタンの片付け", "時間切れ", exc)


def is_display_lost(error: BaseException) -> bool:
    """盤面のメッセージが消えた・書き込めなくなった失敗か（Discord 側の障害や、二重応答などは含めない）。

    利用者の操作（メッセージの削除・スレッドを閉じるなど）で起こせるので、返金すると、負けが見えたゲームを取り消す手段になる。
    """
    if isinstance(error, discord.NotFound | discord.Forbidden):
        return True
    return isinstance(error, discord.HTTPException) and error.code == THREAD_ARCHIVED


THREAD_ARCHIVED = 50083  # Discord のエラーコード「Thread is archived」


class GameOwnerView(ui.OwnerView):
    """賭けた本人だけが押せるボタン。エラーでは返金し、盤面が消えたときは settle_abandoned に任せる。"""

    def __init__(self, ctx: GameContext, timeout: float = 90):
        super().__init__(
            ctx.user_id,
            timeout=timeout,
            owner_message="これは他の人のゲームです。`/カジノ` で自分も遊べます。",
        )
        self.ctx = ctx

    def settle_abandoned(self) -> None:
        """盤面が消えたときに、放置と同じ扱いで精算する。何もしなければ返金になる。"""

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item[Any]) -> None:
        if isinstance(error, discord.NotFound) and error.code == 10062:
            _log.info(f"ゲーム中のボタン応答が3秒超過で失効しました（ゲームは続行）: {self.ctx.game}")
            return
        _log.warning(f"ゲーム中のエラー: {self.ctx.game}: {error!r}")
        if is_display_lost(error) and not self.ctx.done:
            self.settle_abandoned()
        self.ctx.abort()  # 精算していなければ、賭け金を返す
        try:
            await ui.send_channel(
                interaction.channel,
                embed=ui.error_embed(
                    "エラーが発生しました",
                    "ゲームを中止しました。精算前なら賭け金はお返ししています（`/ペリカ 履歴` で確認できます）。",
                ),
            )
        except discord.HTTPException:
            pass
        self.stop()
