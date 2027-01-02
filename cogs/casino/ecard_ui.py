"""Eカード（`/カジノ Eカード`）の Discord UI（募集ロビー・対人2戦交代＆利根川AI戦）。"""

from __future__ import annotations

import asyncio
import logging
import random
from typing import Any

import discord

from cogs.casino.common import (
    BeginFailure,
    CasinoDeps,
    GameContext,
    ReplayView,
    begin_context,
    game_title,
    is_display_lost,
    result_color,
    result_lines,
    signed,
    start_game,
)
from cogs.casino.visuals import render_ecard_table
from cogs.shared import approval_guard, ui
from domain.games.ecard import (
    AI_MAX_BET,
    CARD_LABEL,
    CITIZEN,
    EMPEROR,
    EMPEROR_MULT,
    LOBBY_SECONDS,
    PVP_RAKE,
    SIDE_EMPEROR,
    SIDE_LABEL,
    SIDE_SLAVE,
    SLAVE_MULT,
    SLAVE_WATCH_MULT,
    TONEGAWA_LINES,
    TONEGAWA_NAME,
    TONEGAWA_UID,
    ECardMatch,
    ECardRound,
    ai_payout,
    pvp_payout,
    tonegawa_pick,
)

_log = logging.getLogger(__name__)
GAME_NAME = "Eカード"
TURN_TIMEOUT = 120.0
AI_THINK_DELAY = 1.2  # プレイヤー先攻時、利根川が考え込むタメ（秒）
REVEAL_DELAY = 1.6  # 両者セット完了→オープンまでのタメ（秒）
ROUND_GAP_DELAY = 2.2  # 対人戦で第1戦決着→第2戦開始までの余韻（秒）


def _pick_quote(rng: random.Random, key: str) -> str:
    lines = TONEGAWA_LINES[key]
    return lines[rng.randrange(len(lines))]


def _name_of(uid: int, host_ctx: GameContext, guest_ctx: GameContext | None) -> str:
    if uid == TONEGAWA_UID:
        return TONEGAWA_NAME
    if uid == host_ctx.user_id:
        return host_ctx.name or f"<@{uid}>"
    if guest_ctx is not None and uid == guest_ctx.user_id:
        return guest_ctx.name or f"<@{uid}>"
    return f"<@{uid}>"


def _hand_text(rnd: ECardRound, uid: int) -> str:
    trump_icon = "👑" if uid == rnd.emperor_uid else "⛓️"
    trump_part = f"{trump_icon}×1" if rnd.has_trump(uid) else f"{trump_icon}×0"
    return f"{trump_part} / 👤×{rnd.citizens_left(uid)}"


def _history_lines(rnd: ECardRound) -> str:
    if not rnd.history:
        return "（まだカードは伏せられていません）"
    lines: list[str] = []
    for turn, emp_c, slv_c, outcome in rnd.history:
        if outcome == "draw":
            mark = "引き分け"
        elif outcome == SIDE_EMPEROR:
            mark = "👑 皇帝側 勝利！"
        else:
            mark = "⛓️ 奴隷側 下剋上！"
        lines.append(f"T{turn}: {CARD_LABEL[emp_c]} vs {CARD_LABEL[slv_c]} → **{mark}**")
    return "\n".join(lines)


def _lobby_embed(ctx: GameContext, side: str) -> discord.Embed:
    ai_ok = ctx.bet <= AI_MAX_BET
    mult = SLAVE_MULT if side == SIDE_SLAVE else EMPEROR_MULT
    ai_note = (
        f"相手が来なければ {LOBBY_SECONDS}秒後に **{TONEGAWA_NAME}** と自動開戦（{SIDE_LABEL[side]} / 勝利で **×{mult:g}**）"
        if ai_ok
        else f"賭け金が {ui.pelica(AI_MAX_BET)} 超のため対人戦専用（締切時に相手不在なら全額返金）"
    )
    desc = (
        f"主催: **{ctx.name or f'<@{ctx.user_id}>'}** ｜ 賭け金: **{ui.pelica(ctx.bet)}**\n\n"
        "⚔️ **対人戦（2戦交代マッチ）**\n"
        f"第1戦（主催=👑皇帝 / 挑戦者=⛓️奴隷）＋ 第2戦（陣営交代）\n"
        f"2勝0敗で **{ui.pelica(pvp_payout(ctx.bet))}** 獲得（場代 {int(PVP_RAKE * 100)}%）、1勝1敗は全額返金\n\n"
        f"🕴️ **利根川AI戦（1戦勝負）**\n{ai_note}\n\n"
        f"⌚ **利根川の時計（奴隷側・1戦1回限定）**\n"
        f"皇帝側が先に伏せたターン（1T・3T）に伏せ札を覗き見可能（AI戦で使用時は勝利倍率 **×{SLAVE_WATCH_MULT:g}**）"
    )
    emb = ui.embed(game_title("🃏 Eカード — 対戦相手を募集中", ctx), desc, ui.GOLD)
    emb.set_footer(text=f"受付は {LOBBY_SECONDS}秒間 ｜ 皇帝 ＞ 市民 ＞ 奴隷 ＞ 皇帝")
    return emb


def _player_status(rnd: ECardRound, uid: int) -> str:
    order = "先攻" if uid == rnd.first_uid else "後攻"
    if uid in rnd.picks:
        return f"🃏 伏せ済み（{order}）"
    if uid == rnd.expected_uid:
        return f"⏳ **伏せる番（{order}）**"
    return f"🕒 待機中（{order}）"


def _ecard_image(
    host_ctx: GameContext,
    guest_ctx: GameContext | None,
    match: ECardMatch,
    *,
    reveal_last: bool = False,
    both_locked: bool = False,
    banner: str = "",
    animated: bool = False,
) -> bytes:
    rnd = match.current
    header = "利根川AI戦" if match.vs_ai else f"第{match.round_num}戦 / 全2戦"
    emp_card: str | None = None
    slv_card: str | None = None
    if reveal_last and rnd.history:
        _, emp_card, slv_card, _ = rnd.history[-1]
    emp_locked = both_locked or (rnd.emperor_uid in rnd.picks and not reveal_last)
    slv_locked = both_locked or (rnd.slave_uid in rnd.picks and not reveal_last)
    return render_ecard_table(
        header=header,
        turn=rnd.turn,
        emperor_name=_name_of(rnd.emperor_uid, host_ctx, guest_ctx),
        slave_name=_name_of(rnd.slave_uid, host_ctx, guest_ctx),
        emp_has_trump=rnd.has_trump(rnd.emperor_uid),
        emp_citizens=rnd.citizens_left(rnd.emperor_uid),
        slv_has_trump=rnd.has_trump(rnd.slave_uid),
        slv_citizens=rnd.citizens_left(rnd.slave_uid),
        emp_status="公開" if reveal_last else ("伏せ済み" if emp_locked else "選択待ち"),
        slv_status="公開" if reveal_last else ("伏せ済み" if slv_locked else "選択待ち"),
        history=rnd.history,
        emp_card=emp_card,
        slv_card=slv_card,
        emp_locked=emp_locked,
        slv_locked=slv_locked,
        show_watch=(rnd.slave_uid != TONEGAWA_UID),
        watch_used=rnd.watch_used,
        banner=banner,
        animated=animated,
    )


def _board_embed(
    host_ctx: GameContext,
    guest_ctx: GameContext | None,
    match: ECardMatch,
    quote: str,
    last_round_banner: str = "",
) -> discord.Embed:
    rnd = match.current
    emp_name = _name_of(rnd.emperor_uid, host_ctx, guest_ctx)
    slv_name = _name_of(rnd.slave_uid, host_ctx, guest_ctx)
    first_name = _name_of(rnd.first_uid, host_ctx, guest_ctx)
    second_name = _name_of(rnd.second_uid, host_ctx, guest_ctx)

    header = (
        f"🕴️ **利根川AI戦**（賭け金: **{ui.pelica(host_ctx.bet)}**）"
        if match.vs_ai
        else f"⚔️ **第{match.round_num}戦 / 全2戦**（賭け金: 各 **{ui.pelica(host_ctx.bet)}**）"
    )
    parts: list[str] = [header]
    if last_round_banner:
        parts.append(f"> {last_round_banner}")
    if match.vs_ai and quote:
        parts.append(f"*{quote}*")

    emp_status = _player_status(rnd, rnd.emperor_uid)
    slv_status = _player_status(rnd, rnd.slave_uid)

    parts.append(
        f"\n**ターン {rnd.turn} / 5**（先攻: {first_name} → 後攻: {second_name}）\n"
        f"👑 皇帝側: **{emp_name}**（残: {_hand_text(rnd, rnd.emperor_uid)}）— {emp_status}\n"
        f"⛓️ 奴隷側: **{slv_name}**（残: {_hand_text(rnd, rnd.slave_uid)}）— {slv_status}"
    )
    if rnd.slave_uid != TONEGAWA_UID:
        watch_line = (
            "⌚ 利根川の時計: **使用済み**" + (f"（勝利倍率 ×{SLAVE_WATCH_MULT:g}）" if match.vs_ai else "")
            if rnd.watch_used
            else "⌚ 利根川の時計: **残り1回**（皇帝が先に伏せた1T・3Tに覗き見可）"
        )
        parts.append(watch_line)
    parts.append(f"\n**これまでの盤面**\n{_history_lines(rnd)}")
    if not match.vs_ai and match.round_results:
        parts.append("\n**対戦スコア**\n" + "\n".join(match.round_results))

    footer = f"先攻→後攻の順に伏せます（ターンごとに交代）｜ {TURN_TIMEOUT:g}秒操作がないと、手番の人の棄権負け"
    emb = ui.embed(game_title("🃏 Eカード", host_ctx), "\n".join(parts), ui.INFO)
    emb.set_footer(text=footer)
    return emb


def _tension_embed(
    host_ctx: GameContext,
    guest_ctx: GameContext | None,
    match: ECardMatch,
    stage_text: str,
    *,
    both_locked: bool,
) -> discord.Embed:
    """カードオープン前の緊張（タメ）を演出する盤面。"""
    rnd = match.current
    emp_name = _name_of(rnd.emperor_uid, host_ctx, guest_ctx)
    slv_name = _name_of(rnd.slave_uid, host_ctx, guest_ctx)
    emp_st = "🃏 伏せ済み" if both_locked or rnd.emperor_uid in rnd.picks else "🤔 思考中…"
    slv_st = "🃏 伏せ済み" if both_locked or rnd.slave_uid in rnd.picks else "🤔 思考中…"
    header = (
        f"🕴️ **利根川AI戦**（賭け金: **{ui.pelica(host_ctx.bet)}**）"
        if match.vs_ai
        else f"⚔️ **第{match.round_num}戦 / 全2戦**（賭け金: 各 **{ui.pelica(host_ctx.bet)}**）"
    )
    desc = (
        f"{header}\n\n"
        f"**ターン {rnd.turn} / 5**\n"
        f"👑 皇帝側: **{emp_name}**（残: {_hand_text(rnd, rnd.emperor_uid)}）— {emp_st}\n"
        f"⛓️ 奴隷側: **{slv_name}**（残: {_hand_text(rnd, rnd.slave_uid)}）— {slv_st}\n\n"
        f"### {stage_text}\n"
        f"\n**これまでの盤面**\n{_history_lines(rnd)}"
    )
    emb = ui.embed(game_title("🃏 Eカード", host_ctx), desc, ui.GOLD)
    emb.set_footer(text="ざわ…… ざわ……")
    return emb


def _ai_result_embed(
    host_ctx: GameContext,
    match: ECardMatch,
    payout: int,
    net: int,
    quote: str,
) -> discord.Embed:
    rnd = match.current
    won = match.winner_uid == host_ctx.user_id
    headline = "🎉 **勝利！！** 利根川を打ち破った！" if won else "💀 **敗北…** 帝愛の壁は厚い…"
    extra = f"{headline}\n*{quote}*\n\n**最終盤面**\n{_history_lines(rnd)}\n"
    body = result_lines(host_ctx, payout, net, extra=extra)
    color = result_color(host_ctx, net, ui.OK if won else ui.ERROR)
    return ui.embed(game_title("🃏 Eカード（決着）", host_ctx), body, color)


def _pvp_result_embed(
    host_ctx: GameContext,
    guest_ctx: GameContext,
    match: ECardMatch,
    payout: int,
) -> discord.Embed:
    host_name = _name_of(host_ctx.user_id, host_ctx, guest_ctx)
    guest_name = _name_of(guest_ctx.user_id, host_ctx, guest_ctx)
    if match.winner_uid is None:
        title_line = "🤝 **1勝1敗 — 引き分け！**（両者に賭け金を全額返金しました）"
        color = ui.GOLD
    else:
        win_name = _name_of(match.winner_uid, host_ctx, guest_ctx)
        net = payout - host_ctx.bet
        title_line = f"🏆 **{win_name} の完全勝利（2勝0敗）！**\n獲得: **{ui.pelica(payout)}**（純損益 **{signed(net)}ペリカ** / 場代{int(PVP_RAKE * 100)}%）"
        color = ui.OK
    rounds_text = "\n".join(f"・{line}" for line in match.round_results)
    final_board = _history_lines(match.current)
    desc = (
        f"{title_line}\n\n"
        f"**対戦カード**: {host_name} vs {guest_name}（各 {ui.pelica(host_ctx.bet)}）\n"
        f"**試合経過**\n{rounds_text}\n\n"
        f"**第2戦 盤面**\n{final_board}"
    )
    return ui.embed("🃏 Eカード（対人戦 決着）", desc, color)


class ECardGameView(discord.ui.View):
    """Eカード対戦中の盤面 View（AI 1戦勝負 / PvP 2戦交代）。"""

    def __init__(
        self,
        host_ctx: GameContext,
        guest_ctx: GameContext | None,
        match: ECardMatch,
        message: discord.Message,
        host_side: str,
    ) -> None:
        super().__init__(timeout=TURN_TIMEOUT)
        self.host_ctx = host_ctx
        self.guest_ctx = guest_ctx
        self.match = match
        self.message = message
        self.host_side = host_side
        self.rng = random.Random()
        self.lock = asyncio.Lock()
        self.closed = False
        self.quote = ""
        self._last_img: bytes | None = None
        self._prepare_ai_turn(after_draw=False)
        self._sync_buttons()

    def _board_file(self, embed: discord.Embed, img_bytes: bytes) -> discord.File | None:
        if img_bytes == self._last_img:
            ui.keep_embed_image(embed, "ecard_table.webp")
            return None
        self._last_img = img_bytes
        return ui.attach_embed_image(embed, img_bytes, "ecard_table.webp")

    def _prepare_ai_turn(self, *, after_draw: bool) -> None:
        """AI 戦で利根川が先攻のターンなら、先にカードを伏せてセリフを整える。"""
        if not self.match.vs_ai:
            return
        rnd = self.match.current
        if rnd.expected_uid == TONEGAWA_UID:
            ai_side = rnd.side_of(TONEGAWA_UID) or SIDE_EMPEROR
            ai_card = tonegawa_pick(
                ai_side,
                rnd.citizens_left(TONEGAWA_UID),
                rnd.has_trump(TONEGAWA_UID),
                self.rng,
            )
            rnd.submit(TONEGAWA_UID, ai_card)
            self.quote = _pick_quote(self.rng, "ai_first")
        else:
            self.quote = _pick_quote(self.rng, "draw" if after_draw else "player_first")

    def _sync_buttons(self, *, disabled: bool = False) -> None:
        rnd = self.match.current
        if self.match.vs_ai:
            trump = rnd.trump_of(self.host_ctx.user_id)
            self.play_trump.label = f"{CARD_LABEL[trump]} を伏せる"
        else:
            self.play_trump.label = "🃏 切り札（皇帝／奴隷）を伏せる"
        self.play_trump.disabled = disabled
        self.play_citizen.disabled = disabled or (rnd.emp_citizens <= 0 and rnd.slv_citizens <= 0)
        can_watch = rnd.slave_uid != TONEGAWA_UID and rnd.can_use_watch(rnd.slave_uid)
        self.use_watch_btn.disabled = disabled or not can_watch

    def _abort_all(self) -> None:
        self.host_ctx.abort()
        if self.guest_ctx is not None:
            self.guest_ctx.abort()

    def _round_summary(self, rnd: ECardRound, round_num: int) -> str:
        assert rnd.winner_uid is not None and rnd.winner_side is not None
        win_name = _name_of(rnd.winner_uid, self.host_ctx, self.guest_ctx)
        turn, emp_c, slv_c, _ = rnd.history[-1]
        return f"第{round_num}戦: **{win_name}**（{SIDE_LABEL[rnd.winner_side]}）勝利 [{turn}T: {CARD_LABEL[emp_c]} vs {CARD_LABEL[slv_c]}]"

    def _settle_ai(self) -> tuple[discord.Embed, discord.ui.View | None]:
        won = self.match.winner_uid == self.host_ctx.user_id
        payout = ai_payout(self.host_ctx.bet, self.host_side, won, used_watch=self.match.current.watch_used)
        slave_win = won and self.host_side == SIDE_SLAVE
        net = self.host_ctx.settle(payout, tags={"ecard_slave"} if slave_win else set())
        quote = _pick_quote(self.rng, "ai_lose" if won else "ai_win")
        embed = _ai_result_embed(self.host_ctx, self.match, payout, net, quote)
        deps = self.host_ctx.deps
        side = self.host_side

        async def _replay(inter: discord.Interaction, bet: int) -> None:
            await open_ecard(inter, deps, bet, side)

        replay_view = ReplayView(
            deps,
            self.host_ctx.user_id,
            self.host_ctx.bet,
            _replay,
            guild_id=self.host_ctx.guild_id,
            activity_game="ecard",
        )
        return embed, replay_view

    def _settle_pvp(self) -> discord.Embed:
        assert self.guest_ctx is not None
        if self.match.winner_uid is None:
            self._abort_all()
            return _pvp_result_embed(self.host_ctx, self.guest_ctx, self.match, 0)
        payout = pvp_payout(self.host_ctx.bet)
        if self.match.winner_uid == self.host_ctx.user_id:
            self.host_ctx.settle(payout, tags={"ecard_slave"}, pvp=True)
            self.guest_ctx.settle(0, pvp=True)
        else:
            self.host_ctx.settle(0, pvp=True)
            # 対人は1勝1敗が引き分けなので、勝者は必ず奴隷側で1勝している
            self.guest_ctx.settle(payout, tags={"ecard_slave"}, pvp=True)
        return _pvp_result_embed(self.host_ctx, self.guest_ctx, self.match, payout)

    async def _finish(self, interaction: discord.Interaction) -> None:
        self.closed = True
        self.stop()
        if self.match.vs_ai:
            embed, view = self._settle_ai()
        else:
            embed, view = self._settle_pvp(), None
        efile = self._board_file(
            embed,
            _ecard_image(
                self.host_ctx,
                self.guest_ctx,
                self.match,
                reveal_last=True,
                banner="決着",
            ),
        )
        await ui.edit_message_with_file(self.message, embed=embed, view=view, file=efile, keep_attachment=efile is None)
        if isinstance(view, ReplayView):
            view.origin = interaction

    async def _play_reveal_suspense(
        self,
        interaction: discord.Interaction,
        ai_responded_second: bool,
    ) -> None:
        """両者のカードが揃う瞬間〜オープンまでの「ざわ…ざわ…」タメ演出。"""
        self._sync_buttons(disabled=True)
        if ai_responded_second:
            emb = _tension_embed(
                self.host_ctx,
                self.guest_ctx,
                self.match,
                "ざわ…ざわ… 利根川がじっとこちらを見つめている……",
                both_locked=False,
            )
            ef1 = self._board_file(
                emb,
                await ui.render_off_loop(
                    _ecard_image,
                    self.host_ctx,
                    self.guest_ctx,
                    self.match,
                    both_locked=False,
                    banner="ざわ…ざわ…",
                    animated=True,
                ),
            )
            await ui.safe_edit_message(
                interaction,
                embed=emb,
                view=self,
                attachments=[ef1] if ef1 is not None else discord.utils.MISSING,
            )
            await asyncio.sleep(AI_THINK_DELAY)
            emb2 = ui.keep_embed_image(
                _tension_embed(
                    self.host_ctx,
                    self.guest_ctx,
                    self.match,
                    "🃏 両者セット完了……！ オープンっ……！！",
                    both_locked=True,
                ),
                "ecard_table.webp",
            )
            await ui.edit_message_with_file(self.message, embed=emb2, view=self, file=None, keep_attachment=True)
        else:
            emb = _tension_embed(
                self.host_ctx,
                self.guest_ctx,
                self.match,
                "🃏 両者セット完了……！ ざわ…ざわ… オープンっ……！！",
                both_locked=True,
            )
            ef = self._board_file(
                emb,
                await ui.render_off_loop(
                    _ecard_image,
                    self.host_ctx,
                    self.guest_ctx,
                    self.match,
                    both_locked=True,
                    banner="オープンっ……！！",
                    animated=True,
                ),
            )
            await ui.safe_edit_message(
                interaction,
                embed=emb,
                view=self,
                attachments=[ef] if ef is not None else discord.utils.MISSING,
            )
        await asyncio.sleep(REVEAL_DELAY)

    async def _handle_pick(self, interaction: discord.Interaction, is_trump: bool) -> None:
        uid = interaction.user.id
        participants = (self.host_ctx.user_id, self.match.guest_uid)
        if uid not in participants:
            await ui.reply_error(interaction, "この対戦の参加者ではありません。", title="操作できません")
            return

        async with self.lock:
            if self.closed or self.match.finished:
                await ui.reply_error(interaction, "この勝負はすでに終了しています。", title="終了済み")
                return
            rnd = self.match.current
            if uid != rnd.expected_uid:
                exp = rnd.expected_uid
                exp_name = _name_of(exp, self.host_ctx, self.guest_ctx) if exp is not None else "相手"
                order = "先攻" if exp == rnd.first_uid else "後攻"
                await ui.reply_error(
                    interaction,
                    f"いまは **{exp_name}（{order}）** がカードを伏せる番です。",
                    title="相手の手番です",
                )
                return
            card = rnd.trump_of(uid) if is_trump else CITIZEN
            if not rnd.can_play(uid, card):
                await ui.reply_error(interaction, "そのカードはもう残っていません。", title="出せません")
                return

            if not self.match.vs_ai and uid == rnd.first_uid:
                rnd.submit(uid, card)
                self._sync_buttons()
                await interaction.response.send_message(
                    f"✅ 先攻として **{CARD_LABEL[card]}** を伏せました。後攻の選択を待っています…",
                    ephemeral=True,
                )
                emb_b = _board_embed(self.host_ctx, self.guest_ctx, self.match, self.quote)
                efb = self._board_file(emb_b, _ecard_image(self.host_ctx, self.guest_ctx, self.match))
                await ui.edit_message_with_file(
                    self.message, embed=emb_b, view=self, file=efb, keep_attachment=efb is None
                )
                return

            ai_responded_second = self.match.vs_ai and uid == rnd.first_uid
            if ai_responded_second:
                rnd.submit(uid, card)

            await self._play_reveal_suspense(interaction, ai_responded_second)

            if ai_responded_second:
                ai_side = rnd.side_of(TONEGAWA_UID) or SIDE_EMPEROR
                ai_card = tonegawa_pick(
                    ai_side,
                    rnd.citizens_left(TONEGAWA_UID),
                    rnd.has_trump(TONEGAWA_UID),
                    self.rng,
                )
                rnd.submit(TONEGAWA_UID, ai_card)
            else:
                rnd.submit(uid, card)

            if rnd.winner_side is None:
                self._prepare_ai_turn(after_draw=True)
                self._sync_buttons()
                emb_d = _board_embed(self.host_ctx, self.guest_ctx, self.match, self.quote)
                efd = self._board_file(
                    emb_d,
                    _ecard_image(self.host_ctx, self.guest_ctx, self.match, reveal_last=True, banner="引き分け"),
                )
                await ui.edit_message_with_file(
                    self.message, embed=emb_d, view=self, file=efd, keep_attachment=efd is None
                )
                return

            banner = self._round_summary(rnd, self.match.round_num)
            self.match.advance_after_round(banner)
            if self.match.finished:
                await self._finish(interaction)
                return

            emb_r1 = ui.embed(
                game_title("🃏 Eカード（第1戦 決着）", self.host_ctx),
                f"### {banner}\n\n**第1戦 盤面**\n{_history_lines(rnd)}\n\n*陣営を交代して第2戦を開始します……*",
                ui.GOLD,
            )
            ef_r1 = self._board_file(
                emb_r1,
                _ecard_image(self.host_ctx, self.guest_ctx, self.match, reveal_last=True, banner="第1戦 決着"),
            )
            await ui.edit_message_with_file(
                self.message, embed=emb_r1, view=self, file=ef_r1, keep_attachment=ef_r1 is None
            )
            await asyncio.sleep(ROUND_GAP_DELAY)
            self._sync_buttons()
            emb_r2 = _board_embed(self.host_ctx, self.guest_ctx, self.match, self.quote, last_round_banner=banner)
            ef_r2 = self._board_file(
                emb_r2,
                _ecard_image(self.host_ctx, self.guest_ctx, self.match, banner="第2戦 開始"),
            )
            await ui.edit_message_with_file(
                self.message, embed=emb_r2, view=self, file=ef_r2, keep_attachment=ef_r2 is None
            )

    @discord.ui.button(label="🃏 切り札を伏せる", style=discord.ButtonStyle.danger)
    async def play_trump(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        await self._handle_pick(interaction, is_trump=True)

    @discord.ui.button(label="👤 市民を伏せる", style=discord.ButtonStyle.secondary)
    async def play_citizen(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        await self._handle_pick(interaction, is_trump=False)

    @discord.ui.button(label="⌚ 利根川の時計", style=discord.ButtonStyle.primary)
    async def use_watch_btn(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        uid = interaction.user.id
        if uid not in (self.host_ctx.user_id, self.match.guest_uid):
            await ui.reply_error(interaction, "この対戦の参加者ではありません。", title="操作できません")
            return
        async with self.lock:
            if self.closed or self.match.finished:
                await ui.reply_error(interaction, "この勝負はすでに終了しています。", title="終了済み")
                return
            rnd = self.match.current
            if uid != rnd.slave_uid:
                await ui.reply_error(
                    interaction,
                    "⌚ 利根川の時計を使えるのは、⛓️ 奴隷側のプレイヤーだけです。",
                    title="使えません",
                )
                return
            if rnd.watch_used:
                await ui.reply_error(interaction, "このラウンドではすでに時計を使っています。", title="使用済み")
                return
            peeked = rnd.use_watch(uid)
            if peeked is None:
                await ui.reply_error(
                    interaction,
                    "皇帝側が先にカードを伏せたターン（1T・3T）の後攻時だけ使えます。",
                    title="いまは使えません",
                )
                return
            self._sync_buttons()
            hint = (
                "今なら **⛓️ 奴隷** を伏せれば下剋上できる！！"
                if peeked == EMPEROR
                else "ここは **👤 市民** で回避せよ……！"
            )
            ai_note = (
                f"\n※ 時計を使用したため、この戦いの勝利倍率は **×{SLAVE_WATCH_MULT:g}** になります。"
                if self.match.vs_ai
                else ""
            )
            await interaction.response.send_message(
                f"⌚ **利根川の時計が光を反射した……！**\n"
                f"皇帝側が伏せたカードは…… **{CARD_LABEL[peeked]}** だ！！\n{hint}{ai_note}",
                ephemeral=True,
            )
            emb_w = _board_embed(self.host_ctx, self.guest_ctx, self.match, self.quote)
            ef_w = self._board_file(emb_w, _ecard_image(self.host_ctx, self.guest_ctx, self.match))
            await ui.edit_message_with_file(
                self.message, embed=emb_w, view=self, file=ef_w, keep_attachment=ef_w is None
            )

    def _forfeit(self) -> discord.Embed:
        """手番の人の負けとして精算する。

        返金にすると、時計で伏せ札を見たあとや負けが見えたあとに放置するだけで、賭けを取り消せてしまう。
        """
        loser = self.host_ctx.user_id if self.match.vs_ai else self.match.current.expected_uid
        self.match.finished = True
        if self.guest_ctx is None:
            self.match.winner_uid = self.match.guest_uid
            payout = 0
            net = self.host_ctx.settle(0)
            body = f"*{TONEGAWA_LINES['timeout'][0]}*\n\n" + result_lines(self.host_ctx, payout, net)
        else:
            guest_lost = loser == self.guest_ctx.user_id
            win_ctx, lose_ctx = (self.host_ctx, self.guest_ctx) if guest_lost else (self.guest_ctx, self.host_ctx)
            self.match.winner_uid = win_ctx.user_id
            payout = pvp_payout(self.host_ctx.bet)
            net = win_ctx.settle(payout, pvp=True)
            lose_ctx.settle(0, pvp=True)
            win_name = _name_of(win_ctx.user_id, self.host_ctx, self.guest_ctx)
            body = f"🏆 **{win_name} の不戦勝！** 獲得: **{ui.pelica(payout)}**（純損益 **{signed(net)}ペリカ**）"
        name = _name_of(loser, self.host_ctx, self.guest_ctx) if loser is not None else "手番の人"
        return ui.embed(
            "🃏 Eカード（時間切れ）",
            f"**{name}** が時間内にカードを伏せなかったため、棄権として決着しました。\n\n{body}",
            ui.DARK,
        )

    async def on_timeout(self) -> None:
        async with self.lock:
            if self.closed:
                return
            self.closed = True
            embed = self._forfeit()
        try:
            efile = self._board_file(
                embed,
                _ecard_image(self.host_ctx, self.guest_ctx, self.match, reveal_last=False, banner="時間切れ"),
            )
            await ui.edit_message_with_file(
                self.message, embed=embed, view=None, file=efile, keep_attachment=efile is None
            )
        except discord.HTTPException:
            pass

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item[Any]) -> None:
        if isinstance(error, discord.NotFound) and error.code == 10062:
            _log.info("Eカード操作が3秒超過で失効しました（ゲームは続行）")
            return
        _log.warning("Eカード中のエラー: %r", error)
        async with self.lock:
            if not self.closed:
                self.closed = True
                if self.match.vs_ai and is_display_lost(error):
                    self._forfeit()  # 伏せ札を見たあとに盤面を消して、賭けを取り消すのを防ぐ
                else:
                    self._abort_all()
        self.stop()
        try:
            await ui.send_channel(
                interaction.channel,
                embed=ui.error_embed(
                    "エラーが発生しました",
                    "Eカードを中止しました。精算前なら賭け金はお返ししています（`/ペリカ 履歴` で確認できます）。",
                ),
            )
        except discord.HTTPException:
            pass


class ECardLobbyView(discord.ui.View):
    """対戦相手を募集するロビー View（対人参加 / 利根川AI即開始 / キャンセル）。"""

    def __init__(self, host_ctx: GameContext, host_side: str) -> None:
        super().__init__(timeout=float(LOBBY_SECONDS))
        self.host_ctx = host_ctx
        self.host_side = host_side
        self.message: discord.Message | None = None
        self.lock = asyncio.Lock()
        self.closed = False
        if host_ctx.bet > AI_MAX_BET:
            self.start_ai.disabled = True

    async def _launch_game(
        self,
        guest_ctx: GameContext | None,
        interaction: discord.Interaction | None,
    ) -> None:
        assert self.message is not None
        vs_ai = guest_ctx is None
        match = ECardMatch(
            host_uid=self.host_ctx.user_id,
            guest_uid=TONEGAWA_UID if vs_ai else guest_ctx.user_id,
            vs_ai=vs_ai,
            host_initial_side=self.host_side,
        )
        view = ECardGameView(self.host_ctx, guest_ctx, match, self.message, self.host_side)
        embed = _board_embed(self.host_ctx, guest_ctx, match, view.quote)
        init_img = _ecard_image(self.host_ctx, guest_ctx, match)
        view._last_img = init_img
        efile = ui.attach_embed_image(embed, init_img, "ecard_table.webp")
        if interaction is not None:
            await ui.safe_edit_message(
                interaction,
                embed=embed,
                view=view,
                attachments=[efile] if efile is not None else discord.utils.MISSING,
            )
        else:
            await ui.edit_message_with_file(
                self.message, embed=embed, view=view, file=efile, keep_attachment=efile is None
            )

    @discord.ui.button(label="⚔️ 対戦に参加", style=discord.ButtonStyle.primary)
    async def join_pvp(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        if interaction.user.id == self.host_ctx.user_id:
            await ui.reply_error(interaction, "自分の募集には参加できません。", title="参加できません")
            return
        if not await approval_guard.allow_component(
            interaction,
            self.host_ctx.deps.guild_repo,
            self.host_ctx.deps.config,
            title="使えません",
            text="このサーバーでは、いまは遊べません。",
        ):
            return
        async with self.lock:
            if self.closed:
                await ui.reply_error(interaction, "この募集はすでに締め切られました。", title="締切済み")
                return
            got = begin_context(
                self.host_ctx.deps,
                self.host_ctx.guild_id,
                interaction.user.id,
                getattr(interaction.user, "display_name", "") or "",
                self.host_ctx.bet,
                GAME_NAME,
            )
            if isinstance(got, BeginFailure):
                await ui.reply_error(interaction, got.text, title=got.title)
                return
            self.closed = True
            self.stop()
        await self._launch_game(got, interaction)

    @discord.ui.button(label="🕴️ 利根川AIと今すぐ対戦", style=discord.ButtonStyle.secondary)
    async def start_ai(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        if interaction.user.id != self.host_ctx.user_id:
            await ui.reply_error(interaction, "AI戦の開始は主催者だけが押せます。", title="操作できません")
            return
        if self.host_ctx.bet > AI_MAX_BET:
            await ui.reply_error(
                interaction,
                f"利根川AI戦の賭け金上限は **{ui.pelica(AI_MAX_BET)}** です。",
                title="上限超過",
            )
            return
        async with self.lock:
            if self.closed:
                await ui.reply_error(interaction, "この募集はすでに終了しています。", title="終了済み")
                return
            self.closed = True
            self.stop()
        await self._launch_game(None, interaction)

    @discord.ui.button(label="❌ キャンセル", style=discord.ButtonStyle.danger)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        if interaction.user.id != self.host_ctx.user_id:
            await ui.reply_error(interaction, "キャンセルできるのは主催者だけです。", title="操作できません")
            return
        async with self.lock:
            if self.closed:
                return
            self.closed = True
            self.stop()
            self.host_ctx.abort()
        await ui.safe_edit_message(
            interaction,
            embed=ui.embed("🃏 Eカード（キャンセル）", "募集をキャンセルし、賭け金を返金しました。", ui.DARK),
            view=None,
        )

    async def on_timeout(self) -> None:
        async with self.lock:
            if self.closed:
                return
            self.closed = True
            start_ai = self.host_ctx.bet <= AI_MAX_BET
            if not start_ai:
                self.host_ctx.abort()
        if self.message is None:
            return
        try:
            if start_ai:
                await self._launch_game(None, None)
            else:
                await self.message.edit(
                    embed=ui.embed(
                        "🃏 Eカード（募集終了）",
                        "対戦相手が集まらなかったため中止し、賭け金を返金しました。",
                        ui.DARK,
                    ),
                    view=None,
                )
        except discord.HTTPException:
            if start_ai:
                self.host_ctx.abort()


async def open_ecard(
    interaction: discord.Interaction,
    deps: CasinoDeps,
    bet: int,
    side: str = SIDE_SLAVE,
) -> None:
    """/カジノ Eカード の入口。"""
    ctx = await start_game(interaction, deps, bet, GAME_NAME)
    if ctx is None:
        return
    view = ECardLobbyView(ctx, side)
    await interaction.response.send_message(embed=_lobby_embed(ctx, side), view=view)
    view.message = await interaction.original_response()
