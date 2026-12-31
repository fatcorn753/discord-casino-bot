"""テキサスホールデム卓（`/カジノ ポーカー`）の Discord 表示とボタン操作。"""

import asyncio
import logging

import discord

from cogs.casino import poker_engine as engine
from cogs.casino.common import CasinoDeps, signed, start_game
from cogs.casino.poker_engine import PokerTable
from cogs.casino.visuals import render_poker_hand, render_poker_table
from cogs.shared import approval_guard, ui
from domain.games import poker as rules

_log = logging.getLogger(__name__)

TITLE = "🃏 テキサスホールデム"
RUNOUT_SECONDS = 2.0  # オールインのあと、場札を開く間隔


def _board_cards_large(board: list[rules.Card]) -> str:
    """場札を大きく見やすく並べる（未公開カードは 🂠 で表示）。"""
    shown = [f"` {rules.card_text(c)} `" for c in board]
    hidden = ["` 🂠 `"] * (5 - len(board))
    return " ".join(shown + hidden)


def _seat_status(hand: rules.PokerHand, uid: int) -> str:
    p = hand.players[uid]
    mark = "▶" if hand.current_uid == uid else "　"
    if p.folded:
        state = "🏳️ 降り"
    elif p.all_in:
        state = "💥 ALL-IN"
    elif hand.current_uid == uid:
        state = "⏳ 手番"
    else:
        state = "待機"
    street_part = f"（この周 `{p.street_bet:,}`）" if p.street_bet > 0 else ""
    return f"{mark} **{p.name}** [{state}]　持ち **{p.stack:,}** ｜ 掛金計 **{p.total_bet:,}**{street_part}"


def _hand_tag(table: PokerTable) -> str:
    return f"第 {table.hand_num}/{table.total_hands} 局" if table.total_hands > 1 else "1局勝負"


def lobby_embed(table: PokerTable) -> discord.Embed:
    names = "\n".join(f"🪑 {table.name_of(uid)}" for uid in table.seats) or "（まだ誰もいません）"
    sb = max(1, table.buyin // 20)
    bb = max(2, table.buyin // 10)
    dealer_note = (
        f"※ 締切時に1人なら自動で **{rules.DEALER_NAME}** と 1on1 になります。"
        if table.buyin <= rules.DEALER_MAX_BUYIN
        else f"※ バイインが {rules.DEALER_MAX_BUYIN:,} 超のため、2人以上で開始します（1人のまま締切なら返金）。"
    )
    carry_note = (
        "持ちペリカは次の局へ持ち越され、全ゲーム終了時にまとめて精算されます。" if table.total_hands > 1 else ""
    )
    return ui.embed(
        f"{TITLE}（全 {table.total_hands} 局）",
        f"バイイン: **{ui.pelica(table.buyin)}**（SB {sb:,} / BB {bb:,}・場代 {int(rules.TABLE_RAKE * 100)}%）　"
        f"席: **{len(table.seats)}/{rules.MAX_SEATS}**\n"
        f"締切: <t:{int(table.closes_at)}:R>\n\n"
        f"{names}\n\n{carry_note}\n{dealer_note}".strip(),
        ui.DARK,
    )


def playing_embed(table: PokerTable) -> discord.Embed:
    hand = table.hand
    assert hand is not None
    street = rules.STREET_LABEL[hand.street]
    mode = f"vs {rules.DEALER_NAME}" if table.vs_dealer else f"{len(hand.seats)}人対人戦"
    seats_text = "\n".join(_seat_status(hand, uid) for uid in hand.seats)
    recent_logs = "\n".join(f"・{line}" for line in hand.logs[-4:])
    bet_summary = f"💰 ポット: **{ui.pelica(hand.pot)}**　｜　現在のベット: **{hand.current_bet:,}**"
    turn_line = ""
    if hand.current_uid is not None:
        if hand.current_uid == rules.DEALER_UID:
            turn_line = f"🤖 **{rules.DEALER_NAME}** が考えています…"
        else:
            uid = hand.current_uid
            need = hand.to_call(uid)
            call_part = "チェック可" if need == 0 else f"コール **+{need:,}**"
            raise_part = ""
            if hand.can_raise(uid):
                target = hand.suggested_raise_to(uid)
                add = target - hand.players[uid].street_bet
                raise_part = f" ／ レイズ目安 **計{target:,}（+{add:,}）**"
            deadline = f"（<t:{int(table.turn_deadline)}:R>まで）" if table.turn_deadline else ""
            turn_line = f"▶ **{hand.names[uid]}** の番　{call_part}{raise_part}{deadline}"
    e = ui.embed(
        f"{TITLE} — {_hand_tag(table)}・{street}（{mode}）",
        f"### 🃏 場札\n# {_board_cards_large(hand.board)}\n{bet_summary}\n\n{turn_line}",
        ui.GOLD,
    )
    e.add_field(name="🪑 参加者（持ちペリカ / この局の掛金）", value=seats_text, inline=False)
    if recent_logs:
        e.add_field(name="📜 直近の動き", value=recent_logs, inline=False)
    e.set_footer(text="「🃏 手札を見る」で自分の2枚と現在の役を確認できます（自分だけに見えます）")
    return e


def runout_embeds(table: PokerTable) -> list[discord.Embed]:
    """オールインで残りの場札を開くときのコマ。手札を見せてから、フロップ・ターンと順に開く。最後の1枚は、結果の画面で開く。"""
    hand = table.hand
    if hand is None or not hand.finished or hand.runout_from is None:
        return []
    start = hand.runout_from
    holes = "\n".join(
        f"**{p.name}**　{rules.cards_text(p.hole)}" for p in (hand.players[u] for u in hand.seats) if not p.folded
    )
    embeds = []
    for shown in [start, *(n for n in (3, 4) if n > start)]:
        note = "💥 オールイン！ 手札を開いて、残りの場札をめくります…" if shown == start else "…次の1枚…"
        embeds.append(
            ui.embed(
                f"{TITLE} — {_hand_tag(table)}・オールイン勝負",
                f"### 🃏 場札\n# {_board_cards_large(hand.board[:shown])}\n"
                f"💰 ポット: **{ui.pelica(hand.pot)}**\n\n{holes}\n\n{note}",
                ui.GOLD,
            )
        )
    return embeds


def _hand_result_lines(table: PokerTable) -> list[str]:
    hand = table.hand
    assert hand is not None and hand.summary is not None
    s = hand.summary
    lines = []
    for uid in hand.seats:
        p = hand.players[uid]
        mark = "👑" if uid in s.winners else "　"
        net = s.net[uid]
        after = s.payouts[uid]
        if s.showdown and not p.folded:
            hand_info = f"　{rules.cards_text(p.hole)}（**{s.hand_labels[uid]}**）"
        elif p.folded:
            hand_info = "　（フォールド）"
        else:
            hand_info = ""
        lines.append(f"{mark} **{p.name}**　{signed(net)}（持ち **{after:,}**）{hand_info}")
    return lines


def between_hands_embed(table: PokerTable) -> discord.Embed:
    hand = table.hand
    assert hand is not None and hand.summary is not None
    s = hand.summary
    winner_names = "・".join(f"**{table.name_of(u)}**" for u in s.winners)
    head = (
        f"👑 {winner_names} が第 {table.hand_num} 局を獲得！（ショーダウン）"
        if s.showdown
        else f"👑 {winner_names} が第 {table.hand_num} 局を獲得！（フォールド勝ち）"
    )
    e = ui.embed(
        f"{TITLE} — 第 {table.hand_num}/{table.total_hands} 局 結果",
        f"### 🃏 場札\n# {_board_cards_large(hand.board)}\n"
        f"{head}\n"
        f"💰 ポット: **{ui.pelica(hand.pot)}**（場代 {s.rake:,}ペリカ）",
        ui.INFO,
    )
    e.add_field(
        name="📊 この局の結果（持ちペリカは次局へ持ち越し）", value="\n".join(_hand_result_lines(table)), inline=False
    )
    e.set_footer(text=f"まもなく第 {table.hand_num + 1} 局へ進みます（「▶ 次の局へ」ですぐ進めます）")
    return e


def result_embed(table: PokerTable) -> discord.Embed:
    hand = table.hand
    assert hand is not None and hand.summary is not None
    s = hand.summary
    # 通算最終結果（最終スタックの多い順）
    ranked = sorted(table.seat_order, key=lambda u: -table.stacks.get(u, 0))
    top_stack = table.stacks.get(ranked[0], 0)
    champs = [u for u in ranked if table.stacks.get(u, 0) == top_stack]
    champ_names = "・".join(f"**{table.name_of(u)}**" for u in champs)

    final_lines = []
    for uid in ranked:
        final_stack = table.stacks.get(uid, 0)
        total_net = final_stack - table.buyin
        mark = "🏆" if uid in champs else "　"
        notice_lines = "".join(f"\n　{n}" for n in table.notices.get(uid, ()))
        final_lines.append(
            f"{mark} **{table.name_of(uid)}**　最終 **{final_stack:,}ペリカ**（通算 **{signed(total_net)}**）{notice_lines}"
        )

    e = ui.embed(
        f"{TITLE} — 最終決着！（全 {table.hand_num} 局）",
        f"### 🃏 最終局の場札\n# {_board_cards_large(hand.board)}\n"
        f"🏆 {champ_names} の勝利！\n"
        f"バイイン: {table.buyin:,}ペリカ　｜　通算場代: {table.total_rake:,}ペリカ",
        ui.OK,
    )
    e.add_field(name="🏁 最終精算結果", value="\n".join(final_lines), inline=False)
    if table.total_hands > 1 or s.showdown:
        e.add_field(
            name=f"📜 最終局（第 {table.hand_num} 局）の内訳", value="\n".join(_hand_result_lines(table)), inline=False
        )
    return e


def folded_embed(table: PokerTable) -> discord.Embed:
    return ui.embed(TITLE, table.fold_reason or "卓を閉じました。", ui.INFO)


def table_embed_and_bytes(table: PokerTable) -> tuple[discord.Embed, bytes | None]:
    emb = table_embed(table)
    hand = table.hand
    if table.phase == engine.OPEN or hand is None:
        return emb, None
    showdown = bool(hand.summary is not None and hand.summary.showdown)
    winners = hand.summary.winners if hand.summary is not None else ()
    hand_labels = hand.summary.hand_labels if hand.summary is not None else {}
    seats_payload = [
        {
            "uid": uid,
            "name": hand.players[uid].name,
            "stack": table.stacks.get(uid, hand.players[uid].stack)
            if table.phase == engine.FINISHED
            else hand.players[uid].stack,
            "total_bet": hand.players[uid].total_bet,
            "folded": hand.players[uid].folded,
            "all_in": hand.players[uid].all_in,
            "active": hand.current_uid == uid and table.phase == engine.PLAYING,
            "hole": hand.players[uid].hole if showdown and not hand.players[uid].folded else (),
            "hand_label": hand_labels.get(uid, "") if showdown and not hand.players[uid].folded else "",
        }
        for uid in hand.seats
    ]
    img_bytes = render_poker_table(
        hand.board,
        hand.pot,
        rules.STREET_LABEL[hand.street],
        seats_payload,
        hand_tag=_hand_tag(table),
        showdown=showdown,
        winners=winners,
    )
    return emb, img_bytes


def table_embed_and_file(table: PokerTable) -> tuple[discord.Embed, discord.File | None]:
    emb, img_bytes = table_embed_and_bytes(table)
    return emb, ui.attach_embed_image(emb, img_bytes, "poker_table.webp")


def runout_payloads(table: PokerTable) -> list[tuple[discord.Embed, discord.File | None]]:
    """オールインで残りの場札を開くコマに、5枚目と勝者を漏らさない卓画像を添えて返す。"""
    hand = table.hand
    embeds = runout_embeds(table)
    if hand is None or hand.runout_from is None or not embeds:
        return []
    shown_counts = [hand.runout_from, *(n for n in (3, 4) if n > hand.runout_from)]
    seats_payload = [
        {
            "uid": uid,
            "name": hand.players[uid].name,
            "stack": hand.players[uid].stack,
            "total_bet": hand.players[uid].total_bet,
            "folded": hand.players[uid].folded,
            "all_in": hand.players[uid].all_in,
            "active": False,
            "hole": hand.players[uid].hole if not hand.players[uid].folded else (),
            "hand_label": "",
        }
        for uid in hand.seats
    ]
    payloads: list[tuple[discord.Embed, discord.File | None]] = []
    for emb, shown in zip(embeds, shown_counts, strict=True):
        png = render_poker_table(
            hand.board[:shown],
            hand.pot,
            "オールイン勝負",
            seats_payload,
            hand_tag=_hand_tag(table),
            showdown=True,
            winners=(),
        )
        payloads.append((emb, ui.attach_embed_image(emb, png, "poker_table.webp")))
    return payloads


def hand_embed_and_bytes(table: PokerTable, uid: int) -> tuple[discord.Embed, bytes | None]:
    emb = hand_embed(table, uid)
    hand = table.hand
    if table.phase in (engine.OPEN, engine.FOLDED) or hand is None or uid not in hand.players:
        return emb, None
    p = hand.players[uid]
    if len(hand.board) >= 3:
        sc, five = rules.best_hand_with_cards(list(p.hole) + hand.board)
        h_name = rules.hand_name(sc)
        h_hint = rules.hand_hint(sc)
        best_five: tuple[rules.Card, ...] = tuple(five)
    else:
        h_name = "プリフロップ"
        h_hint = rules.preflop_hint(p.hole)
        best_five = ()
    stack = table.stacks.get(uid, p.stack) if hand.finished else p.stack
    img_bytes = render_poker_hand(
        p.hole,
        hand.board,
        stack=stack,
        total_bet=p.total_bet,
        hand_name=h_name,
        hint=h_hint,
        best_five=best_five,
    )
    return emb, img_bytes


def hand_embed_and_file(table: PokerTable, uid: int) -> tuple[discord.Embed, discord.File | None]:
    emb, img_bytes = hand_embed_and_bytes(table, uid)
    return emb, ui.attach_embed_image(emb, img_bytes, "poker_hand.webp")


def table_embed(table: PokerTable) -> discord.Embed:
    if table.phase == engine.OPEN:
        return lobby_embed(table)
    if table.phase == engine.PLAYING:
        return playing_embed(table)
    if table.phase == engine.BETWEEN_HANDS:
        return between_hands_embed(table)
    if table.phase == engine.FINISHED:
        return result_embed(table)
    return folded_embed(table)


# --------------------------- Views --------------------------- #
class LobbyView(discord.ui.View):
    def __init__(
        self,
        table: PokerTable,
        hand_messages: dict[int, discord.InteractionMessage | discord.WebhookMessage] | None = None,
    ) -> None:
        super().__init__(timeout=table.join_seconds + 30)
        self.table = table
        self._hand_messages = hand_messages
        can_dealer = len(table.seats) == 1 and table.buyin <= rules.DEALER_MAX_BUYIN
        if not can_dealer:
            self.remove_item(self.start_dealer)
        if len(table.seats) < rules.MIN_SEATS and not can_dealer:
            self.start_game.disabled = True

    @discord.ui.button(label="参加する", emoji="🪑", style=discord.ButtonStyle.primary)
    async def join(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        uid = interaction.user.id
        err = await self.table.join(interaction, uid, interaction.user.display_name)
        if err is not None:
            await ui.reply_error(interaction, err, title="参加できません")
            return
        hemb, hfile = hand_embed_and_file(self.table, uid)
        await ui.send_response_with_file(interaction, embed=hemb, file=hfile, ephemeral=True)
        if self._hand_messages is not None:
            try:
                self._hand_messages[uid] = await interaction.original_response()
            except discord.HTTPException:
                pass

    @discord.ui.button(label="席を立つ", emoji="🚪", style=discord.ButtonStyle.secondary)
    async def stand(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        if not await self.table.stand(interaction.user.id):
            await ui.reply_warn(interaction, "席を立てませんでした。", title="操作できません")
            return
        if self._hand_messages is not None:
            panel = self._hand_messages.pop(interaction.user.id, None)
            if panel is not None:
                try:
                    await panel.edit(embed=ui.embed("🚪 席を立ちました", "バイインは全額戻っています。", ui.INFO))
                except discord.HTTPException:
                    pass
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


class BetweenHandsView(discord.ui.View):
    def __init__(self, table: PokerTable) -> None:
        super().__init__(timeout=30)
        self.table = table
        self.next_btn.label = f"次の局へ（第 {table.hand_num + 1}/{table.total_hands} 局）"

    @discord.ui.button(label="次の局へ", emoji="▶️", style=discord.ButtonStyle.primary)
    async def next_btn(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        if interaction.user.id not in self.table.seats:
            await ui.reply_warn(interaction, "参加者だけが押せます。", title="操作できません")
            return
        await interaction.response.defer()
        await self.table.next_hand()


def hand_embed(table: PokerTable, uid: int) -> discord.Embed:
    """プレイヤーごとの手札パネル（場札・役・スタックを自動更新で反映）。"""
    hand = table.hand
    if table.phase == engine.OPEN:
        e = ui.embed(
            "🃏 あなたの手札パネル（自分だけに見えます）",
            "⏳ ゲーム開始を待っています…\n始まるとここに **あなたの手札と現在の役** が自動で表示・更新されます！",
            ui.INFO,
        )
        e.set_footer(text="このメッセージは閉じずにそのままにしておくと便利です")
        return e
    if table.phase == engine.FOLDED:
        return ui.embed("🃏 あなたの手札", table.fold_reason or "卓を閉じました。", ui.INFO)
    if hand is None or uid not in hand.players:
        return ui.embed("🃏 あなたの手札", "現在は次の局を待っています。", ui.INFO)
    p = hand.players[uid]
    if len(hand.board) >= 3:
        sc, five = rules.best_hand_with_cards(list(p.hole) + hand.board)
        extra = (
            f"\n✨ いまの役: **{rules.hand_name(sc)}**（{rules.hand_hint(sc)}）\n"
            f"🧩 役を作る5枚: {rules.cards_text(five)}"
        )
    else:
        extra = f"\n💡 手札メモ: {rules.preflop_hint(p.hole)}"
    board_note = f"\n場札: {_board_cards_large(hand.board)}" if hand.board else ""
    # 局が終わったら、勝った分を足したあとの額を出す（手の中の額は、賭けて減ったまま）
    stack = table.stacks.get(uid, p.stack) if hand.finished else p.stack
    status_note = ""
    if table.phase == engine.FINISHED:
        status_note = "\n🏁 ゲーム終了（精算済み）"
    elif p.folded:
        status_note = "\n🏳️ この局はフォールド済み"
    e = ui.embed(
        f"🃏 あなたの手札（{_hand_tag(table)}・自分だけに見えます）",
        f"# ` {rules.card_text(p.hole[0])} ` ` {rules.card_text(p.hole[1])} `{extra}{board_note}{status_note}\n"
        f"持ちペリカ: **{ui.pelica(stack)}** ｜ この局の掛金計: **{p.total_bet:,}**",
        ui.INFO,
    )
    e.set_footer(text="場札や手札が変わると、この画面も自動で更新されます")
    return e


class PlayingView(discord.ui.View):
    def __init__(
        self,
        table: PokerTable,
        hand_messages: dict[int, discord.InteractionMessage | discord.WebhookMessage] | None = None,
    ) -> None:
        super().__init__(timeout=300)
        self.table = table
        self._hand_messages = hand_messages
        hand = table.hand
        assert hand is not None
        uid = hand.current_uid
        human_turn = uid is not None and uid != rules.DEALER_UID
        if human_turn and uid is not None:
            p = hand.players[uid]
            need = hand.to_call(uid)
            self.check_call.label = "チェック" if need == 0 else f"コール (+{need:,})"
            if hand.can_raise(uid):
                target = hand.suggested_raise_to(uid)
                add = target - p.street_bet
                self.raise_btn.label = f"レイズ 計{target:,} (+{add:,})"
            else:
                self.raise_btn.disabled = True
            if p.stack > 0:
                self.all_in.label = f"オールイン (+{p.stack:,})"
            else:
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
        hemb, hfile = hand_embed_and_file(self.table, uid)
        await ui.send_response_with_file(interaction, embed=hemb, file=hfile, ephemeral=True)
        if self._hand_messages is not None:
            try:
                self._hand_messages[uid] = await interaction.original_response()
            except discord.HTTPException:
                pass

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
        await interaction.response.defer()  # 先に応答する（オールインの演出は、応答の期限の3秒より長い）
        err = await self.table.act(interaction.user.id, action)
        if err is not None:
            await ui.reply_warn(interaction, err, title="操作できません")


class RematchView(discord.ui.View):
    """決着のあとの「もう一度」。座っていた人が押すと、同じ条件でその人が新しい卓を立てる。"""

    def __init__(self, table: PokerTable) -> None:
        super().__init__(timeout=90)
        self.table = table
        self.message: discord.Message | None = None
        self.again.label = f"同じ条件で、もう一度卓を立てる（{table.buyin:,}）"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id not in self.table.seats:
            await ui.reply_warn(interaction, "この卓に座っていた人だけが押せます。", title="操作できません")
            return False
        return await approval_guard.allow_component(
            interaction,
            self.table.deps.guild_repo,
            self.table.deps.config,
            title="使えません",
            text="このサーバーでは、いまは遊べません。",
        )

    async def _close(self) -> None:
        self.stop()
        if self.message is not None:
            try:
                await self.message.edit(view=None)
            except discord.HTTPException:
                pass

    @discord.ui.button(emoji="🔁", style=discord.ButtonStyle.primary)
    async def again(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        table = self.table
        if await open_poker_table(interaction, table.deps, table.buyin, table.join_seconds, table.total_hands):
            await self._close()

    async def on_timeout(self) -> None:
        await self._close()


def table_view(
    table: PokerTable, hand_messages: dict[int, discord.InteractionMessage | discord.WebhookMessage] | None = None
) -> discord.ui.View | None:
    if table.phase == engine.OPEN:
        return LobbyView(table, hand_messages)
    if table.phase == engine.PLAYING:
        return PlayingView(table, hand_messages)
    if table.phase == engine.BETWEEN_HANDS:
        return BetweenHandsView(table)
    if table.phase == engine.FINISHED:
        return RematchView(table)
    return None


async def _refresh_hand_messages(
    table: PokerTable,
    hand_messages: dict[int, discord.InteractionMessage | discord.WebhookMessage],
    last_hand_bytes: dict[int, bytes] | None = None,
) -> None:
    for uid, hmsg in list(hand_messages.items()):
        try:
            hemb, hbytes = hand_embed_and_bytes(table, uid)
            if last_hand_bytes is not None and hbytes is not None and last_hand_bytes.get(uid) == hbytes:
                ui.keep_embed_image(hemb, "poker_hand.webp")
                hfile = None
                keep_h = True
            else:
                if last_hand_bytes is not None and hbytes is not None:
                    last_hand_bytes[uid] = hbytes
                hfile = ui.attach_embed_image(hemb, hbytes, "poker_hand.webp")
                keep_h = False
            await ui.edit_message_with_file(hmsg, embed=hemb, file=hfile, keep_attachment=keep_h)
        except discord.HTTPException:
            hand_messages.pop(uid, None)


async def open_poker_table(
    interaction: discord.Interaction,
    deps: CasinoDeps,
    buyin: int,
    join_seconds: int | None = None,
    total_hands: int | None = None,
) -> bool:
    """卓を立てる。立てられたら True（賭けられないときは、理由を返信して False）。"""
    got = await start_game(interaction, deps, buyin, "ポーカー")
    if got is None:
        return False
    table = PokerTable(
        deps,
        interaction.user.id,
        buyin,
        join_seconds or rules.JOIN_SECONDS,
        total_hands=total_hands or rules.DEFAULT_HANDS,
    )
    table.add_host(got, interaction.user.display_name)
    hand_messages: dict[int, discord.InteractionMessage | discord.WebhookMessage] = {}
    await ui.send_pre_edited(
        interaction,
        embed=table_embed(table),
        view=LobbyView(table, hand_messages),
        allowed_mentions=discord.AllowedMentions.none(),
    )
    msg = await interaction.original_response()
    try:
        host_hand_msg = await interaction.followup.send(
            embed=hand_embed(table, interaction.user.id), ephemeral=True, wait=True
        )
        hand_messages[interaction.user.id] = host_hand_msg
    except discord.HTTPException:
        pass

    shown_runouts: set[int] = set()  # オールインの演出を見せた局
    last_table_bytes: list[bytes | None] = [None]
    last_hand_bytes: dict[int, bytes] = {}

    async def _update(t: PokerTable) -> None:
        try:
            if t.hand_num not in shown_runouts:
                for remb, rfile in runout_payloads(t):
                    shown_runouts.add(t.hand_num)
                    last_table_bytes[0] = None
                    await ui.edit_message_with_file(msg, embed=remb, view=None, file=rfile)
                    await asyncio.sleep(RUNOUT_SECONDS)
            view = table_view(t, hand_messages)
            if isinstance(view, RematchView):
                view.message = msg
            temb, tbytes = table_embed_and_bytes(t)
            if tbytes is not None and last_table_bytes[0] == tbytes:
                ui.keep_embed_image(temb, "poker_table.webp")
                tfile = None
                keep_t = True
            else:
                last_table_bytes[0] = tbytes
                tfile = ui.attach_embed_image(temb, tbytes, "poker_table.webp")
                keep_t = False
            await ui.edit_message_with_file(msg, embed=temb, view=view, file=tfile, keep_attachment=keep_t)
        except discord.HTTPException as exc:
            _log.warning("ポーカー卓メッセージ更新失敗: %r", exc)
        if hand_messages:
            await _refresh_hand_messages(t, hand_messages, last_hand_bytes)

    table.add_listener(_update)
    table.schedule_start()
    return True
