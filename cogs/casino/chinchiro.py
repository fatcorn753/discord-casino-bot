"""チンチロ（地下カジノ風）。親（ディーラー）が先に振り、そのあと子（あなた）がボタンで振る。

世界観は「賭博もの」の雰囲気（ざわ…ざわ…）。原作のセリフそのものは使わず、雰囲気の言い回しだけにしている。
"""

import asyncio
import random

import discord

from cogs.casino.common import (
    CasinoDeps,
    GameContext,
    GameOwnerView,
    ReplayView,
    game_title,
    is_display_lost,
    log_display_failure,
    result_color,
    result_lines,
    start_game,
    title_net,
)
from cogs.casino.texts import (
    CHINCHIRO_LOSE_LINE as LOSE_LINE,
)
from cogs.casino.texts import (
    CHINCHIRO_ROLL_LINES as ROLL_LINES,
)
from cogs.casino.texts import (
    CHINCHIRO_RULES as RULES,
)
from cogs.casino.texts import (
    CHINCHIRO_STEP_SECONDS as STEP,
)
from cogs.casino.texts import (
    CHINCHIRO_TITLE as TITLE,
)
from cogs.casino.texts import (
    CHINCHIRO_WIN_LINE as WIN_LINE,
)
from cogs.casino.texts import (
    skin_dice_text,
)
from cogs.casino.visuals import render_chinchiro_solo
from cogs.shared import ui
from domain.games import chinchiro as rules

RNG = random.SystemRandom()
TIMEOUT = 60  # ボタンを待つ秒数。過ぎたら、代わりに振る


def roll_comment(skin, hand: rules.Hand) -> str:
    if skin is None:
        return ""
    if skin.roll_speaker:
        return f"\u3000{skin.roll_speaker}{ROLL_LINES[hand.kind]}"
    if skin.roll_mark:
        return f"\u3000{skin.roll_mark}"
    return ""


def _rolls_text(rolls: list, who: str, skin=None) -> str:
    lines = []
    for i, (dice, hand) in enumerate(rolls, 1):
        again = "　→ 振り直し" if hand.kind == rules.MENASHI and i < rules.MAX_ROLLS else ""
        comment = roll_comment(skin, hand)  # 演出の変更品の実況
        lines.append(f"{i}回目: {skin_dice_text(dice, skin)} **{hand.name}**{again}{comment}")
    return f"**{who}**\n" + "\n".join(lines)


def _rolling_text(skin=None) -> str:
    return skin_dice_text([RNG.randint(1, 6) for _ in range(3)], skin) + "　カラカラカラ…"


def _first_role_line(skin_table: dict | None, keys: tuple[str, ...]) -> tuple[str, bool]:
    """演出の変更品の、役ごとの地の文（keys の先のものから探す）と、見つかったか。"""
    for key in keys:
        if text := (skin_table or {}).get(key):
            return text, True
    return "", False


async def play_chinchiro(interaction: discord.Interaction, deps: CasinoDeps, bet: int):
    # 負けの倍払い（最大10倍）が残高を超えた分は借金になり、次の入金から強制で返済する
    ctx = await start_game(interaction, deps, bet, "チンチロ")
    if ctx is None:
        return
    try:
        dealer_rolls = rules.play_hand(RNG)
        start_emb = ui.embed(
            game_title(TITLE, ctx),
            f"賭け金: **{ui.pelica(bet)}**\n\nざわ… ざわ…\n親（ディーラー）が丼にサイコロを放る…"
            + (f"\n{ctx.skin.start_line}" if ctx.skin else ""),
            ui.DARK,
        )
        start_file = ui.attach_embed_image(
            start_emb,
            await ui.render_off_loop(render_chinchiro_solo, [], [], bet, skin=ctx.skin, rolling=True, animated=True),
            "chinchiro.webp",
        )
        await ui.send_response_with_file(interaction, embed=start_emb, file=start_file)
    except Exception:
        ctx.abort()
        raise
    try:
        shown = []
        for idx, (dice, hand) in enumerate(dealer_rolls):
            await asyncio.sleep(STEP)
            roll_emb = ui.keep_embed_image(
                ui.embed(
                    game_title(TITLE, ctx),
                    ((_rolls_text(shown, "親", ctx.skin) + "\n\n") if shown else "") + _rolling_text(ctx.skin),
                    ui.DARK,
                ),
                "chinchiro.webp",
            )
            await interaction.edit_original_response(embed=roll_emb)
            await asyncio.sleep(STEP)
            shown.append((dice, hand))
            land_emb = ui.embed(game_title(TITLE, ctx), _rolls_text(shown, "親", ctx.skin), ui.DARK)
            if idx < len(dealer_rolls) - 1:
                await ui.edit_original_with_file(
                    interaction,
                    embed=ui.keep_embed_image(land_emb, "chinchiro.webp"),
                    file=None,
                    keep_attachment=True,
                )
            else:
                land_file = ui.attach_embed_image(
                    land_emb,
                    render_chinchiro_solo(shown, [], bet, skin=ctx.skin),
                    "chinchiro.webp",
                )
                await ui.edit_original_with_file(interaction, embed=land_emb, file=land_file)
        view = ChinchiroView(ctx, interaction, dealer_rolls)
        await asyncio.sleep(STEP)
        turn_emb = ui.keep_embed_image(view.embed(), "chinchiro.webp")
        await ui.edit_original_with_file(interaction, embed=turn_emb, view=view, file=None, keep_attachment=True)
    except discord.HTTPException as exc:
        if not is_display_lost(exc):
            ctx.abort()
            raise
        # 親の出目が見えたあとにメッセージを消して、賭けや倍払いを無かったことにするのを防ぐ（目なしで振ったものとして精算）
        payout, extra = rules.payout(bet, rules.compare(rules.Hand(rules.MENASHI), dealer_rolls[-1][1]))
        ctx.settle(payout, penalty=extra)
    except Exception:
        ctx.abort()
        raise


class ChinchiroView(GameOwnerView):
    def __init__(self, ctx: GameContext, origin: discord.Interaction, dealer_rolls: list):
        super().__init__(ctx, timeout=TIMEOUT)
        self.origin = origin
        self.base_bet = ctx.bet
        self.dealer_rolls = dealer_rolls
        self.player_rolls = []
        self._busy = False
        self._roll_finished = asyncio.Event()  # 振りの演出が終わったことを、タイムアウト処理へ伝える
        self._roll_finished.set()
        self._timed_out = False
        self._final = None  # 精算した結果の表示。精算は一度きりなので、2回目以降はこれを返す
        self._final_png: bytes | None = None

    # --------------------------- 表示 --------------------------- #
    def play_payload(self, rolling: bool = False) -> tuple[discord.Embed, discord.File | None]:
        emb = self.embed(rolling=rolling)
        png = render_chinchiro_solo(
            self.dealer_rolls,
            self.player_rolls,
            self.ctx.bet,
            skin=self.ctx.skin,
        )
        return emb, ui.attach_embed_image(emb, png, "chinchiro.webp")

    def final_payload(self) -> tuple[discord.Embed, discord.File | None]:
        emb = self.final_embed()
        return emb, ui.attach_embed_image(emb, self._final_png, "chinchiro.webp")

    def embed(self, rolling: bool = False) -> discord.Embed:
        parts = [f"賭け金: **{ui.pelica(self.ctx.bet)}**", _rolls_text(self.dealer_rolls, "親", self.ctx.skin)]
        if self.player_rolls:
            parts.append(_rolls_text(self.player_rolls, "あなた", self.ctx.skin))
        if rolling:
            parts.append(_rolling_text(self.ctx.skin))
        else:
            left = rules.MAX_ROLLS - len(self.player_rolls)
            hint = (
                "あなたの番。ボタンで振る（目が出なければ振り直せる）"
                if not self.player_rolls
                else f"目なし…！ あと **{left}回** 振れる"
            )
            parts.append(f"ざわ…ざわ…\n{hint}")
            if not self.player_rolls:
                parts.append(f"{RULES}\n⏱️ {TIMEOUT}秒たつと、代わりに振ります")
        return ui.embed(game_title(TITLE, self.ctx), "\n\n".join(parts), ui.DARK)

    def replay_view(self) -> ReplayView:
        """結果の下に付ける「もう一度」ボタン。"""
        view = ReplayView(
            self.ctx.deps,
            self.ctx.user_id,
            self.base_bet,
            lambda it, b: play_chinchiro(it, self.ctx.deps, b),
            guild_id=self.ctx.guild_id,
            activity_game="chinchiro",
        )
        view.origin = self.origin
        return view

    def final_embed(self) -> discord.Embed:
        """精算して結果を作る。タイムアウトとボタン操作が重なっても、精算は一度だけ。"""
        if self._final is not None:
            return self._final
        player = self.player_rolls[-1][1] if self.player_rolls else rules.Hand(rules.MENASHI)
        dealer = self.dealer_rolls[-1][1]
        outcome = rules.compare(player, dealer)
        skin = self.ctx.skin
        payout, extra = rules.payout(self.ctx.bet, outcome)
        # 負けの倍払い（預かり金で足りない分）は、精算と同じ1回の処理で、残高の範囲まで引く
        zorome = outcome.result == "win" and player.kind in (rules.PINZORO, rules.ARASHI)
        net = self.ctx.settle(payout, penalty=extra, tags={"zorome"} if zorome else set())
        skin_text = False  # 役の文が変更品のものなら、変更品の勝ち負けの一言は重ねない（セリフが2回になる）
        match outcome.result:
            case "win":
                # 親のヒフミで勝つときも、変更品の文（ヒフミ用 → 自分の役の文の順）を、いつもの文より優先する
                keys = (rules.HIFUMI, player.kind) if dealer.kind == rules.HIFUMI else (player.kind,)
                line, skin_text = _first_role_line(skin.role_win if skin else None, keys)
                if not skin_text:
                    line = (
                        "親がヒフミ…！ 倍もらう…！"
                        if dealer.kind == rules.HIFUMI
                        else WIN_LINE.get(player.kind, WIN_LINE[rules.ME])
                    )
                color = ui.OK
            case "lose":
                key = rules.HIFUMI if player.kind == rules.HIFUMI else dealer.kind
                line, skin_text = _first_role_line(skin.role_lose if skin else None, (key,))
                if not skin_text:
                    line = LOSE_LINE.get(key, LOSE_LINE[rules.ME])
                color = ui.ERROR
                if extra and self.ctx.deps.teiai.debt_of(self.ctx.guild_id, self.ctx.user_id) > 0:
                    line += "\n払い切れない…！ 残りは借金になった…"
            case _:
                line, color = "引き分け…。ざわ……何も動かない…", ui.INFO
        mult = f"（{outcome.multiplier}倍）" if outcome.result != "draw" and outcome.multiplier > 1 else ""
        body = "\n\n".join(
            [
                _rolls_text(self.dealer_rolls, "親", skin),
                _rolls_text(self.player_rolls, "あなた", skin)
                if self.player_rolls
                else "**あなた**\n時間切れ…（目なし扱い）",
                *(["⏱️ 時間がたったので、代わりに振りました。"] if self._timed_out else []),
                f"**{line}**{mult}",
                result_lines(self.ctx, payout, net, skin_line=not skin_text),
            ]
        )
        color = result_color(self.ctx, net, color)
        self._final = ui.embed(f"{game_title(TITLE, self.ctx)} — {title_net(self.ctx, net)}", body, color)
        self._final_png = render_chinchiro_solo(
            self.dealer_rolls,
            self.player_rolls,
            self.ctx.bet,
            outcome=outcome.result,
            net=net + self.ctx.jackpot_won,
            headline=line,
            skin=skin,
        )
        return self._final

    def settle_abandoned(self) -> None:
        self.final_embed()

    # --------------------------- 操作 --------------------------- #
    @discord.ui.button(label="🎲 サイコロを振る", style=discord.ButtonStyle.danger)
    async def roll(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self._busy or self.ctx.done:
            return await interaction.response.send_message("処理中です。少し待ってください。", ephemeral=True)
        self._busy = True
        try:
            await self._roll(interaction)
        except discord.NotFound:
            # 振っている途中でメッセージを消されても、いまの出目で精算する（消して返金を受ける抜けを防ぐ）
            self.stop()
            self.final_embed()
        finally:
            self._busy = False

    async def _roll(self, interaction: discord.Interaction):
        self._roll_finished.clear()
        try:
            dice = rules.roll_dice(RNG)
            hand = rules.classify(dice)
            roll_emb = ui.keep_embed_image(self.embed(rolling=True), "chinchiro.webp")
            await ui.safe_edit_message(interaction, embed=roll_emb, view=None)
            await asyncio.sleep(STEP)
            if self.ctx.done:  # 振っている間に時間切れで精算された
                emb, cfile = self.final_payload()
                return await ui.safe_edit_message(
                    interaction,
                    embed=emb,
                    view=self.replay_view(),
                    attachments=[cfile] if cfile is not None else discord.utils.MISSING,
                )
            self.player_rolls.append((dice, hand))
            if hand.kind == rules.MENASHI and len(self.player_rolls) < rules.MAX_ROLLS:
                emb, cfile = self.play_payload()
                await ui.safe_edit_message(
                    interaction,
                    embed=emb,
                    view=self,
                    attachments=[cfile] if cfile is not None else discord.utils.MISSING,
                )
            else:
                self.stop()
                emb, cfile = self.final_payload()
                await ui.safe_edit_message(
                    interaction,
                    embed=emb,
                    view=self.replay_view(),
                    attachments=[cfile] if cfile is not None else discord.utils.MISSING,
                )
        finally:
            self._roll_finished.set()

    async def on_timeout(self) -> None:
        """振らずに放置したら、残りを代わりに振って精算する（賭け金を預かったままにしない）。
        目なし扱いにすると、席を外しただけで、最弱の役で倍払いになってしまう。"""
        # 振りの演出中は、その結果が出るまで待ってから精算する（期限内に押された最後の一振りを目なし扱いで潰さない）
        await self._roll_finished.wait()
        if self.ctx.done:
            return
        self._timed_out = True
        while len(self.player_rolls) < rules.MAX_ROLLS and (
            not self.player_rolls or self.player_rolls[-1][1].kind == rules.MENASHI
        ):
            dice = rules.roll_dice(RNG)
            self.player_rolls.append((dice, rules.classify(dice)))
        try:
            emb, cfile = self.final_payload()
            await ui.edit_original_with_file(self.origin, embed=emb, view=self.replay_view(), file=cfile)
        except discord.HTTPException as exc:
            log_display_failure(
                "チンチロ", "時間切れの表示", exc
            )  # 表示の更新に失敗しても、精算は final_embed の中で済んでいる
