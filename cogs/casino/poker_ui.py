"""テキサスホールデム卓（`/カジノ ポーカー`）の Discord 表示とボタン操作。"""

import logging

import discord

from cogs.casino import poker_engine as engine
from cogs.casino.common import CasinoDeps, signed, start_game
from cogs.casino.poker_engine import PokerTable
from cogs.shared import ui
from domain.games import poker as rules

_log = logging.getLogger(__name__)

TITLE = "🃏 テキサスホールデム"


def _board_cards_large(board: list[rules.Card]) -> str:
    """場札を大きく見やすく並べる（未公開カードは 🂠 で表示）。"""
    shown = [f"` {rules.card_text(c)} `" for c in board]
    hidden = ["` 🂠 `"] * (5 - len(board))
    return " ".join(shown + hidden)


def _seat_status(hand: rules.PokerHand, uid: int) -> str:
    p = hand.players[uid]
    mark = "▶" if hand.current_uid == uid else "　"
    if p.folded:
        badge = "🏳️ 降り"
    elif p.all_in:
        badge = "💥 ALL-IN"
    elif hand.current_uid == uid:
        badge = f"⏳ 手番（残 {p.stack:,}）"
    else:
        badge = f"残 {p.stack:,}"
    bet_part = f"　場 `{p.street_bet:,}`" if p.street_bet > 0 else ""
    return f"{mark} **{p.name}**　{badge}{bet_part}"


def lobby_embed(table: PokerTable) -> discord.Embed:
    names = "\n".join(f"🪑 {table.name_of(uid)}" for uid in table.seats) or "（まだ誰もいません）"
    sb = max(1, table.buyin // 20)
    bb = max(2, table.buyin // 10)
    dealer_note = (
        f"※ 締切時に1人なら自動で **{rules.DEALER_NAME}** と 1on1 になります。"
        if table.buyin <= rules.DEALER_MAX_BUYIN
        else f"※ バイインが {rules.DEALER_MAX_BUYIN:,} 超のため、2人以上で開始します（1人のまま締切なら返金）。"
    )
    return ui.embed(
        TITLE,
        f"バイイン: **{ui.pelica(table.buyin)}**（SB {sb:,} / BB {bb:,}・場代 {int(rules.TABLE_RAKE * 100)}%）　"
        f"席: **{len(table.seats)}/{rules.MAX_SEATS}**\n"
        f"締切: <t:{int(table.closes_at)}:R>\n\n"
        f"{names}\n\n{dealer_note}",
        ui.DARK,
    )


def playing_embed(table: PokerTable) -> discord.Embed:
    hand = table.hand
    assert hand is not None
    street = rules.STREET_LABEL[hand.street]
    mode = f"vs {rules.DEALER_NAME}" if table.vs_dealer else f"{len(hand.seats)}人対人戦"
    seats_text = "\n".join(_seat_status(hand, uid) for uid in hand.seats)
    recent_logs = "\n".join(f"・{line}" for line in hand.logs[-4:])
    turn_line = ""
    if hand.current_uid is not None:
        if hand.current_uid == rules.DEALER_UID:
            turn_line = f"🤖 **{rules.DEALER_NAME}** が考えています…"
        else:
            need = hand.to_call(hand.current_uid)
            need_text = "チェック可" if need == 0 else f"コール必要額 **{need:,}**"
            deadline = f"（<t:{int(table.turn_deadline)}:R>まで）" if table.turn_deadline else ""
            turn_line = f"▶ **{hand.names[hand.current_uid]}** の番（{need_text}）{deadline}"
    e = ui.embed(
        f"{TITLE} — {street}（{mode}）",
        f"### 🃏 場札\n# {_board_cards_large(hand.board)}\n"
        f"💰 ポット: **{ui.pelica(hand.pot)}**　｜　バイイン {table.buyin:,}（場代 {int(rules.TABLE_RAKE * 100)}%）\n\n"
        f"{turn_line}",
        ui.GOLD,
    )
    e.add_field(name="🪑 参加者", value=seats_text, inline=False)
    if recent_logs:
        e.add_field(name="📜 直近の動き", value=recent_logs, inline=False)
    e.set_footer(text="「🃏 手札を見る」で自分の2枚（自分だけに見えます）を確認できます")
    return e


def result_embed(table: PokerTable) -> discord.Embed:
    hand = table.hand
    assert hand is not None and hand.summary is not None
    s = hand.summary
    winner_names = "・".join(f"**{table.name_of(u)}**" for u in s.winners)
    head = (
        f"👑 {winner_names} の勝利！（ショーダウン）"
        if s.showdown
        else f"👑 {winner_names} の勝利！（他全員フォールド）"
    )
    lines = []
    for uid in hand.seats:
        p = hand.players[uid]
        mark = "👑" if uid in s.winners else "　"
        net = s.net[uid]
        if s.showdown and not p.folded:
            hand_info = f"　{rules.cards_text(p.hole)}（**{s.hand_labels[uid]}**）"
        elif p.folded:
            hand_info = "　（フォールド）"
        else:
            hand_info = ""
        notice_lines = "".join(f"\n　{n}" for n in table.notices.get(uid, ()))
        lines.append(f"{mark} **{p.name}**　**{signed(net)}ペリカ**{hand_info}{notice_lines}")
    e = ui.embed(
        f"{TITLE} — 決着！",
        f"### 🃏 最終場札\n# {_board_cards_large(hand.board)}\n"
        f"{head}\n"
        f"💰 ポット: **{ui.pelica(hand.pot)}**（場代 {s.rake:,}ペリカ）",
        ui.OK,
    )
    e.add_field(name="🏁 結果", value="\n".join(lines), inline=False)
    return e


def folded_embed(table: PokerTable) -> discord.Embed:
    return ui.embed(TITLE, table.fold_reason or "卓を閉じました。", ui.INFO)


def table_embed(table: PokerTable) -> discord.Embed:
    if table.phase == engine.OPEN:
        return lobby_embed(table)
    if table.phase == engine.PLAYING:
        return playing_embed(table)
    if table.phase == engine.FINISHED:
        return result_embed(table)
    return folded_embed(table)


# --------------------------- Views --------------------------- #
class LobbyView(discord.ui.View):
    def __init__(self, table: PokerTable) -> None:
        super().__init__(timeout=table.join_seconds + 30)
        self.table = table
        can_dealer = len(table.seats) == 1 and table.buyin <= rules.DEALER_MAX_BUYIN
        if not can_dealer:
            self.remove_item(self.start_dealer)
        if len(table.seats) < rules.MIN_SEATS and not can_dealer:
            self.start_game.disabled = True

    @discord.ui.button(label="参加する", emoji="🪑", style=discord.ButtonStyle.primary)
    async def join(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        err = await self.table.join(interaction, interaction.user.id, interaction.user.display_name)
        if err is not None:
            await ui.reply_error(interaction, err, title="参加できません")
            return
        await interaction.response.defer()

    @discord.ui.button(label="席を立つ", emoji="🚪", style=discord.ButtonStyle.secondary)
    async def stand(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        if not await self.table.stand(interaction.user.id):
            await ui.reply_warn(interaction, "席を立てませんでした。", title="操作できません")
            return
        await interaction.response.defer()

    @discord.ui.button(label="始める", emoji="▶️", style=discord.ButtonStyle.success)
    async def start_game(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        if interaction.user.id != self.table.host_id:
            await ui.reply_warn(interaction, "卓を立てた人だけが早く始められます。", title="操作できません")
            return
        await interaction.response.defer()
        await self.table.start()

    @discord.ui.button(label="今すぐディーラーと勝負", emoji="🤖", style=discord.ButtonStyle.success)
    async def start_dealer(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        if interaction.user.id != self.table.host_id:
            await ui.reply_warn(interaction, "卓を立てた人だけが押せます。", title="操作できません")
            return
        await interaction.response.defer()
        await self.table.start()


class PlayingView(discord.ui.View):
    def __init__(self, table: PokerTable) -> None:
        super().__init__(timeout=300)
        self.table = table
        hand = table.hand
        assert hand is not None
        uid = hand.current_uid
        human_turn = uid is not None and uid != rules.DEALER_UID
        if human_turn and uid is not None:
            need = hand.to_call(uid)
            self.check_call.label = "チェック" if need == 0 else f"コール {need:,}"
            if hand.can_raise(uid):
                target = hand.suggested_raise_to(uid)
                self.raise_btn.label = f"レイズ {target:,}"
            else:
                self.raise_btn.disabled = True
            if hand.players[uid].stack <= 0:
                self.all_in.disabled = True
        else:
            self.check_call.disabled = True
            self.raise_btn.disabled = True
            self.all_in.disabled = True
            self.fold.disabled = True

    @discord.ui.button(label="手札を見る", emoji="🃏", style=discord.ButtonStyle.secondary, row=0)
    async def peek(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        hand = self.table.hand
        uid = interaction.user.id
        if hand is None or uid not in hand.players:
            await ui.reply_warn(interaction, "この卓に参加していません。", title="確認できません")
            return
        p = hand.players[uid]
        extra = ""
        if len(hand.board) >= 3:
            sc = rules.best_hand(list(p.hole) + hand.board)
            extra = f"\n✨ いまの役: **{rules.hand_name(sc)}**"
        board_note = f"\n場札: {_board_cards_large(hand.board)}" if hand.board else ""
        await interaction.response.send_message(
            embed=ui.embed(
                "🃏 あなたの手札（自分だけに見えます）",
                f"# ` {rules.card_text(p.hole[0])} ` ` {rules.card_text(p.hole[1])} `{extra}{board_note}\n"
                f"残りスタック: **{ui.pelica(p.stack)}**",
                ui.INFO,
            ),
            ephemeral=True,
        )

    @discord.ui.button(label="チェック", emoji="✅", style=discord.ButtonStyle.primary, row=0)
    async def check_call(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        await self._do_action(interaction, "check_call")

    @discord.ui.button(label="レイズ", emoji="📈", style=discord.ButtonStyle.success, row=0)
    async def raise_btn(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        await self._do_action(interaction, "raise")

    @discord.ui.button(label="オールイン", emoji="💥", style=discord.ButtonStyle.danger, row=0)
    async def all_in(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        await self._do_action(interaction, "all_in")

    @discord.ui.button(label="フォールド", emoji="🏳️", style=discord.ButtonStyle.secondary, row=0)
    async def fold(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        await self._do_action(interaction, "fold")

    async def _do_action(self, interaction: discord.Interaction, action: str) -> None:
        err = await self.table.act(interaction.user.id, action)
        if err is not None:
            await ui.reply_warn(interaction, err, title="操作できません")
            return
        await interaction.response.defer()


def table_view(table: PokerTable) -> discord.ui.View | None:
    if table.phase == engine.OPEN:
        return LobbyView(table)
    if table.phase == engine.PLAYING:
        return PlayingView(table)
    return None


async def open_poker_table(
    interaction: discord.Interaction,
    deps: CasinoDeps,
    buyin: int,
    join_seconds: int | None = None,
) -> None:
    got = await start_game(interaction, deps, buyin, "ポーカー")
    if got is None:
        return
    table = PokerTable(deps, interaction.user.id, buyin, join_seconds or rules.JOIN_SECONDS)
    table.add_host(got, interaction.user.display_name)
    await interaction.response.send_message(
        embed=table_embed(table),
        view=LobbyView(table),
        allowed_mentions=discord.AllowedMentions.none(),
    )
    msg = await interaction.original_response()

    async def _update(t: PokerTable) -> None:
        try:
            await msg.edit(embed=table_embed(t), view=table_view(t))
        except discord.HTTPException as exc:
            _log.warning("ポーカー卓メッセージ更新失敗: %r", exc)

    table.add_listener(_update)
    table.schedule_start()
