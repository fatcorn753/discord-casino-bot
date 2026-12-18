"""黒服狙撃（`/カジノ 黒服狙撃`）の Discord Embed と操作 UI。進行管理は cogs/casino/manhunt_engine.py。"""

import logging
from collections.abc import Awaitable, Callable
from typing import Any

import discord

from cogs.casino import manhunt_engine as engine
from cogs.casino.common import BeginFailure, CasinoDeps, signed, start_game
from cogs.casino.manhunt_engine import ManhuntMatch
from cogs.casino.texts import MANHUNT_END_REASON, MANHUNT_ROLE_LABEL, MANHUNT_TITLE
from cogs.shared import ui
from domain.games import manhunt as rules

_log = logging.getLogger(__name__)


def _title(match: ManhuntMatch, suffix: str = "") -> str:
    prefix = match.skin.title_prefix if match.skin else ""
    return prefix + MANHUNT_TITLE + suffix


def _short_room(room_id: str) -> str:
    return rules.short_room(room_id)


def _phase_label(game: rules.ManhuntGame) -> str:
    if game.phase == rules.PHASE_RAISE_RESPONSE:
        by = MANHUNT_ROLE_LABEL.get(game.raise_by or "", "")
        return f"⚡ 倍プッシュ応答待ち（{by} が {game.bet_rate * 2}倍を宣言）"
    if game.phase == rules.PHASE_MOVE:
        return f"🏃 移動フェーズ（潜伏者が {rules.MOVE_SECONDS}秒以内に選択）"
    if game.phase == rules.PHASE_GUARD:
        return "🕶️ 黒服フェーズ（定員操作・狙撃・ターン終了）"
    return "🏁 決着"


def _deadline_tag(match: ManhuntMatch, *, skip_in_guard: bool = False) -> str:
    if match.phase_deadline is None:
        return ""
    if skip_in_guard and match.game is not None and match.game.phase == rules.PHASE_GUARD:
        return ""
    return f"（締切 <t:{int(match.phase_deadline)}:R>）"


def _guard_clock_text(match: ManhuntMatch, game: rules.ManhuntGame) -> str:
    """黒服の残り時間表示。黒服フェーズ中は動的カウントダウン、停止中は静的秒数を出す（#436）。"""
    if game.phase == rules.PHASE_GUARD and match.phase_deadline is not None:
        return f"⏱️ 黒服残時間: 終了 <t:{int(match.phase_deadline)}:R>"
    return f"⏱️ 黒服残時間: **{int(match.live_guard_clock())}秒**（停止中）"


def _board_block(game: rules.ManhuntGame, *, dir_map: dict[str, str] | None = None) -> str:
    """等幅コードブロックで4部屋表を整形する（全角2桁・半角1桁で列幅固定、可変幅絵文字不使用。#436）。"""
    latest = game.latest_turn()
    summary_by_id = {s.room_id: s for s in latest.summaries} if latest and latest.turn == game.turn else {}
    header = "方向  部屋  報  定員  状態" if dir_map else "部屋  報  定員  状態"
    rows = [header]
    occ_lines: list[str] = []
    for rid in rules.ROOM_IDS:
        room = game.rooms[rid]
        sr = _short_room(rid)
        mod = "+" if room.capacity_mod > 0 else ("-" if room.capacity_mod < 0 else " ")
        summary = summary_by_id.get(rid)
        if summary is not None:
            units = summary.units
            state = "バースト" if summary.burst else (f"生存 {summary.reward_per_unit:.2f}" if units else "空室")
        else:
            units = tuple(uid for uid in game.alive_units() if game.positions[uid] == rid)
            state = "待機"
        dir_col = f"{dir_map.get(rid, '    ')}  " if dir_map else ""
        rows.append(f"{dir_col}{sr}    {room.reward}   {len(units)}/{room.capacity}{mod}  {state}")
        members = ", ".join(units) if units else "無人"
        prefix = "👉 " if dir_map and rid in dir_map else ""
        occ_lines.append(f"{prefix}**{sr}** `{members}`")
    return "```\n" + "\n".join(rows) + "\n```\n" + "\n".join(occ_lines)


def _fmt_move(move: rules.MoveLog) -> str:
    src, dst = _short_room(move.src), _short_room(move.dst)
    if move.src != move.dst:
        return f"**`{move.unit_id}:{src}→{dst}`**"
    return f"`{move.unit_id}:{src}(留)`"


def _recent_move_lines(game: rules.ManhuntGame) -> list[str]:
    latest = game.latest_turn()
    if latest is None:
        return ["（まだ移動ログはありません）"]
    formatted = [_fmt_move(m) for m in latest.moves]
    return [" ｜ ".join(formatted[i : i + 2]) for i in range(0, len(formatted), 2)]


def _shot_lines(game: rules.ManhuntGame) -> list[str]:
    latest = game.latest_turn()
    if latest is None or not latest.shots:
        return []
    return [f"{'🎯 命中' if hit else '💨 外れ'}: `{uid}`" for uid, hit in latest.shots]


def _next_rooms_lines(game: rules.ManhuntGame, *, dir_map: dict[str, str] | None = None) -> list[str]:
    items: list[str] = []
    for rid in rules.ROOM_IDS:
        room = game.next_rooms[rid]
        mod = f"({room.capacity_mod:+d})" if room.capacity_mod else ""
        tag = f"{dir_map[rid]} " if dir_map and rid in dir_map else ""
        items.append(f"{tag}**{_short_room(rid)}** 報`{room.reward}` 定`{room.capacity}`{mod}")
    return [" ｜ ".join(items[:2]), " ｜ ".join(items[2:])]


def guide_embed() -> discord.Embed:
    """試合中いつでも開ける初心者向けルール＆コツのカンペ（Ephemeral）。"""
    e = ui.embed(
        "❓ 黒服狙撃 — ルールとコツ",
        f"7体のNPCに紛れた**潜伏者1体**（`α`〜`θ` の8体）を、**黒服**が全{rules.MAX_TURNS}ターンで見破って撃ち抜く 1on1 心理戦です。\n"
        "4つの部屋は輪のように繋がっています：**R1 ↔ R2 ↔ R3 ↔ R4 ↔ R1**",
        ui.INFO,
    )
    e.add_field(
        name="🏆 勝ち方",
        value=(
            f"• **🕶️ 黒服の勝ち**: 持ち時間 **{rules.GUARD_CLOCK_SECONDS}秒**・弾 **{rules.BULLETS}発**（1T最大1発・撃ち切ると即敗北）で潜伏者を撃ち抜く／裏ノルマ未達のまま最終ターンを終える\n"
            f"• **🎭 潜伏者の勝ち**: 自分のいる部屋で**バースト（定員超過）を{rules.HIDER_BURST_QUOTA}回**起こして生存、または黒服の時間切れ・残弾切れ\n"
            "• 💎 **部屋報酬と精算**: 潜伏者がバーストせずに稼いだ報酬pt（1pt=3%・上限30%）に応じて、総ポット内で精算額が変動（途中自滅・降参時は満額）"
        ),
        inline=False,
    )
    e.add_field(
        name="🔄 1ターンの流れ（倍プッシュは予約式）",
        value=(
            f"1. **🏃 潜伏者の移動**: 潜伏者が専用パネルから **⬅️左 / ⏺️留まる / ➡️右** を選ぶ（{rules.MOVE_SECONDS}秒以内）→ 全8体が一斉移動\n"
            "2. **🕶️ 黒服の操作**: 必要なら `🔧 定員操作`（次ターンの定員±1）や `🎯 狙撃` を行い、`⏭️ ターン終了` で次へ\n"
            "3. **💰 倍プッシュ予約**: ターン1〜5の間に次ターンの倍プッシュを予約可能。片方予約ならターン終了時に相手へコール/フォールド要求、**両者同時予約（相打ち）なら確認なしで即レート2倍**！"
        ),
        inline=False,
    )
    e.add_field(
        name="💡 初心者のコツ（NPC のクセ）",
        value=(
            "• NPC は**「報酬が高く、バーストしにくい部屋」**に集まりやすいです\n"
            "• **黒服のコツ**: 狙撃ボタンの `★💥N`（バースト履歴）や移動ログから不自然な動きを追い、`🔧 定員操作` で追い詰めよう\n"
            "• **潜伏者のコツ**: NPC の流れに紛れつつ人が集まる部屋でバーストを狙おう（裏ノルマ達成後は全員に通知されるので、そこから逃げ切り勝負！）"
        ),
        inline=False,
    )
    return e


def _jackpot_lines(match: ManhuntMatch) -> list[str]:
    lines = [
        f"# 💰 共有ジャックポット！！ 💰\n**{match.name_of(c.user_id)}** が **+{ui.pelica(c.jackpot_won)}** を総取り！"
        for c in match.seats.values()
        if c.jackpot_won
    ]
    pools = [c.jackpot_pool for c in match.seats.values() if c.jackpot_pool]
    if pools and not lines:
        lines.append(f"💰 共有ジャックポット: いま **{ui.pelica(pools[-1])}**")
    return lines


# --------------------------- Embed 描画 --------------------------- #
def lobby_embed(match: ManhuntMatch) -> discord.Embed:
    role_pref = {
        "random": "おまかせ（ランダム）",
        rules.ROLE_GUARD: "募集主が黒服",
        rules.ROLE_HIDER: "募集主が潜伏者",
    }[match.preferred_role]
    body = (
        f"対戦相手を募集中です（1on1・全{rules.MAX_TURNS}ターン）。\n\n"
        f"👤 募集主: **{match.name_of(match.host_id)}**\n"
        f"💴 初期賭け金: **{ui.pelica(match.base_bet)}**（場代: 合計の{rules.RAKE * 50:g}%）\n"
        f"🎭 役職希望: **{role_pref}**\n"
        f"⏱️ 締切: <t:{int(match.closes_at)}:R>\n\n"
        f"**ざっくりルール**（詳しくは下の `❓ ルール` ボタン）\n"
        f"• 8体（`α`〜`θ`：NPC 7体＋潜伏者 1体）が環状の4部屋（R1〜R4）を移動\n"
        f"• 🎭 **潜伏者**: 自分の部屋で**定員超過バーストを{rules.HIDER_BURST_QUOTA}回**起こして生き残れば勝ち\n"
        f"• 🕶️ **黒服**: 持ち時間**{rules.GUARD_CLOCK_SECONDS}秒**・弾**{rules.BULLETS}発**（撃ち切ると即敗北）・定員±1操作で撃ち抜けば勝ち"
    )
    return ui.embed(_title(match, " — 対戦募集"), body, ui.DARK)


def host_waiting_embed(match: ManhuntMatch) -> discord.Embed:
    """募集主向けに先出しする Ephemeral 待機パネル（#435）。"""
    return ui.embed(
        "🎭 黒服狙撃 — 対戦相手待ち（あなただけに見えています）",
        f"公開チャンネルに対戦募集を出しました（賭け金 **{ui.pelica(match.base_bet)}**）。\n"
        "対戦相手が参加すると、あなたが **潜伏者** の場合はこの画面が自動で専用パネルへ切り替わります。\n"
        "（そのまま閉じてしまっても、公開パネルの「🎭 潜伏者パネル」ボタンからいつでも開けます）",
        ui.INFO,
    )


def public_embed(match: ManhuntMatch) -> discord.Embed:
    """共有チャンネル用の Embed。試合決着前は潜伏者番号・秘匿進捗を絶対に露出しない。"""
    if match.stage == engine.STAGE_LOBBY:
        return lobby_embed(match)
    if match.stage == engine.STAGE_FOLDED:
        return ui.embed(_title(match, " — 解散"), match.status_line or "対戦は解散しました。", ui.INFO)
    if match.stage == engine.STAGE_FAILED:
        return ui.embed(_title(match, " — 中断"), match.status_line or "試合を中断し返金しました。", ui.ERROR)
    if match.stage == engine.STAGE_DONE:
        return result_embed(match)
    assert match.game is not None
    game = match.game
    guard_name = match.name_of(match.guard_id) if match.guard_id else "?"
    hider_name = match.name_of(match.hider_id) if match.hider_id else "?"
    clock_text = _guard_clock_text(match, game)
    quota_text = (
        "🚨 **裏ノルマ達成済み！**（潜伏者は最終ターン生存で勝利）"
        if game.quota_achieved
        else "🔒 裏ノルマ: 未達成（達成時に全員へ通知）"
    )
    pending_note = (
        f"\n🔧 次ターン定員予約: `{_short_room(game.pending_capacity_mod[0])}` ({game.pending_capacity_mod[1]:+d})"
        if game.pending_capacity_mod
        else ""
    )
    guard_raise_note = (
        f"　｜　💰 黒服が次T倍プッシュ({game.bet_rate * 2}倍)予約"
        if rules.ROLE_GUARD in game.raise_reservations
        else ""
    )
    desc = (
        f"🕶️ 黒服: **{guard_name}**　vs　🎭 潜伏者: **{hider_name}**\n"
        f"ターン: **{game.turn}/{rules.MAX_TURNS}**　｜　倍率: **{game.bet_rate}倍**（**{ui.pelica(match.current_stake)}**）\n"
        f"{clock_text}　｜　🔫 残弾: **{game.bullets}/{rules.BULLETS}**（1T最大{rules.MAX_SHOTS_PER_TURN}発）\n"
        f"{quota_text}{guard_raise_note}{pending_note}\n"
        f"状態: {_phase_label(game)}{_deadline_tag(match, skip_in_guard=True)}\n"
    )
    if match.status_line:
        desc += f"\n> {match.status_line}"
    embed = ui.embed(_title(match), desc, ui.DARK)
    embed.add_field(
        name="🏠 4部屋の状況（環状: R1↔R2↔R3↔R4↔R1）",
        value=_board_block(game),
        inline=False,
    )
    embed.add_field(name="📜 直近の移動ログ", value="\n".join(_recent_move_lines(game)), inline=False)
    shots = _shot_lines(game)
    if shots:
        embed.add_field(name="🔫 このターンの狙撃", value=" / ".join(shots), inline=False)
    if game.next_rooms and game.phase == rules.PHASE_GUARD:
        embed.add_field(
            name="🔮 次ターン予告（定員操作の対象）", value="\n".join(_next_rooms_lines(game)), inline=False
        )
    return embed


def hider_embed(match: ManhuntMatch) -> discord.Embed:
    """潜伏者本人専用の秘匿 Embed（自分の番号・現在地・フェーズ別最適化盤面・裏ノルマ進捗。#436）。"""
    game = match.game
    if game is None:
        return ui.embed("🎭 潜伏者パネル", "試合開始待ちです。", ui.INFO)
    cur = game.hider_room()
    stay, left, right = game.hider_reachable()
    clock_text = _guard_clock_text(match, game)
    quota_status = "達成済み！（最終ターン生存で勝利）" if game.quota_achieved else "未達成"
    loot_pct = int(round(rules.loot_ratio(game.hider_reward_score) * 100))
    max_pct = int(round(rules.LOOT_MAX_RATE * 100))
    reserve_note = (
        f"\n💰 **次ターン倍プッシュ（{game.bet_rate * 2}倍）予約済み**（相手には非公開）"
        if rules.ROLE_HIDER in game.raise_reservations
        else ""
    )
    desc = (
        f"あなたの正体: **`{game.hider_unit}`**（現在地 `{_short_room(cur)}`）\n"
        f"裏ノルマ進捗: **{game.hider_bursts}/{rules.HIDER_BURST_QUOTA}**（{quota_status}）　｜　💎 報酬: **{game.hider_reward_score:.2f}pt**（戦利品 {loot_pct}%/{max_pct}%）\n"
        f"ターン: **{game.turn}/{rules.MAX_TURNS}**　｜　倍率: **{game.bet_rate}倍**（**{ui.pelica(match.current_stake)}**）\n"
        f"{clock_text}　｜　残弾: **{game.bullets}/{rules.BULLETS}**"
        f"{reserve_note}\n"
        f"フェーズ: {_phase_label(game)}{_deadline_tag(match, skip_in_guard=True)}"
    )
    if match.status_line:
        desc += f"\n\n> {match.status_line}"
    embed = ui.embed(
        "🎭 潜伏者専用パネル（あなただけに見えています）", desc, ui.GOLD if game.quota_achieved else ui.INFO
    )
    dir_map = {left: "[左]", stay: "[留]", right: "[右]"}
    if game.phase == rules.PHASE_GUARD and game.next_rooms:
        embed.add_field(
            name="🔮 次ターン予告（現在地から移動可能な方向つき）",
            value="\n".join(_next_rooms_lines(game, dir_map=dir_map)),
            inline=False,
        )
        embed.add_field(
            name="🏠 今ターンの結果",
            value=_board_block(game),
            inline=False,
        )
    else:
        embed.add_field(
            name="🧭 盤面と移動候補（[左]/[留]/[右] が移動可能）",
            value=_board_block(game, dir_map=dir_map),
            inline=False,
        )
    return embed


def history_embed(match: ManhuntMatch) -> discord.Embed:
    """全ターンの公開ログ（潜伏者 ID や秘匿進捗は出さない。全 6 ターン表示。#436）。"""
    game = match.game
    if game is None or not game.history:
        return ui.embed("📜 試合ログ", "まだ移動結果が確定したターンはありません。", ui.INFO)
    embed = ui.embed("📜 過去ターンログ（公開情報）", f"現在ターン: {game.turn}/{rules.MAX_TURNS}", ui.DARK)
    for rec in game.history:
        burst_rooms = [_short_room(s.room_id) for s in rec.summaries if s.burst]
        burst_str = ", ".join(burst_rooms) if burst_rooms else "なし"
        shot_str = ", ".join(f"{u}({'命中' if h else '外れ'})" for u, h in rec.shots) if rec.shots else "なし"
        moves_str = " / ".join(f"{m.unit_id}:{_short_room(m.src)}→{_short_room(m.dst)}" for m in rec.moves)
        embed.add_field(
            name=f"Turn {rec.turn}（バースト: {burst_str}｜狙撃: {shot_str}）",
            value=moves_str[:1024],
            inline=False,
        )
    return embed


def result_embed(match: ManhuntMatch) -> discord.Embed:
    """決着時の結果 Embed（潜伏者の正体と全ログを公開）。"""
    assert match.game is not None
    game = match.game
    reason = MANHUNT_END_REASON.get(game.end_reason, "試合終了")
    winner_label = MANHUNT_ROLE_LABEL.get(game.winner or "", "")
    hider_path = " → ".join(
        _short_room(m.dst) for rec in game.history for m in rec.moves if m.unit_id == game.hider_unit
    ) or _short_room(game.hider_room())
    lines: list[str] = []
    for r in match.results:
        mark = "👑" if r.won else "　"
        role_txt = MANHUNT_ROLE_LABEL.get(r.role, r.role)
        extra = "".join(f"\n　{n}" for n in r.notices)
        lines.append(f"{mark} {role_txt} **{r.name}**　**{signed(r.net)}ペリカ**{extra}")
    jp = "\n".join(_jackpot_lines(match))
    _, lose_pay = rules.pvp_payouts(
        match.current_stake,
        winner=game.winner,
        end_reason=game.end_reason,
        hider_reward_score=game.hider_reward_score,
    )
    loot_pct = int(round(rules.loot_ratio(game.hider_reward_score) * 100))
    if game.end_reason not in rules.LOOT_APPLIED_REASONS:
        loot_line = f"💎 潜伏者の獲得報酬: **{game.hider_reward_score:.2f}pt**（途中決着のため戦利品補正なし）\n"
    elif game.winner == rules.ROLE_HIDER:
        loot_line = f"💎 潜伏者の獲得報酬: **{game.hider_reward_score:.2f}pt**（戦利品 {loot_pct}% / 黒服防衛返還 **{ui.pelica(lose_pay)}**）\n"
    else:
        loot_line = f"💎 潜伏者の獲得報酬: **{game.hider_reward_score:.2f}pt**（潜伏者戦利品回収 **{ui.pelica(lose_pay)}** = {loot_pct}%）\n"
    body = (
        f"🏆 **勝者: {winner_label}**\n"
        f"{reason}\n\n"
        f"🎭 潜伏者の正体: **`{game.hider_unit}`**（最終位置 `{_short_room(game.hider_room())}`）\n"
        f"💥 裏ノルマ達成回数: **{game.hider_bursts}/{rules.HIDER_BURST_QUOTA}**\n"
        f"{loot_line}"
        f"🧭 移動経路: `{hider_path}`\n"
        f"💰 最終倍率: **{game.bet_rate}倍**（賭け額 **{ui.pelica(match.current_stake)}** / 場代 合計{rules.RAKE * 50:g}% / 黒服残時間 {int(game.guard_clock)}秒）\n\n"
        + "\n".join(lines)
    )
    if jp:
        body += f"\n\n{jp}"
    return ui.embed(_title(match, " — 決着"), body, ui.GOLD)


async def _say(interaction: discord.Interaction, text: str) -> None:
    if interaction.response.is_done():
        await interaction.followup.send(text, ephemeral=True)
    else:
        await interaction.response.send_message(text, ephemeral=True)


async def _handle_result(interaction: discord.Interaction, err: str | None) -> None:
    if err:
        await _say(interaction, err)


# --------------------------- 部品ボタン --------------------------- #
class ActionButton(discord.ui.Button[Any]):
    """コールバックをコンストラクタで受け取る汎用ボタン。"""

    def __init__(
        self,
        label: str,
        style: discord.ButtonStyle,
        row: int,
        handler: Callable[[discord.Interaction], Awaitable[None]],
        *,
        disabled: bool = False,
    ) -> None:
        super().__init__(label=label, style=style, row=row, disabled=disabled)
        self._handler = handler

    async def callback(self, interaction: discord.Interaction) -> None:
        await self._handler(interaction)


# --------------------------- サブ操作パネル --------------------------- #
class ModifyCapacityView(discord.ui.View):
    """黒服の `modify_capacity` 選択パネル（+1 / -1）。"""

    def __init__(self, match: ManhuntMatch) -> None:
        super().__init__(timeout=45)
        self.match = match
        game = match.game
        next_rooms = game.next_rooms if game is not None else {}
        for rid in rules.ROOM_IDS:
            nr = next_rooms.get(rid)
            sr = _short_room(rid)
            occ = sum(1 for u in game.alive_units() if game.positions[u] == rid) if game is not None else 0
            if nr is not None:
                plus_cap = min(rules.CAPACITY_MOD_MAX, nr.capacity + 1)
                minus_cap = max(rules.CAPACITY_MOD_MIN, nr.capacity - 1)
                plus_lbl = f"{sr} 報{nr.reward} {nr.capacity}→{plus_cap} (現{occ}体)"
                minus_lbl = f"{sr} 報{nr.reward} {nr.capacity}→{minus_cap} (現{occ}体)"
            else:
                plus_lbl = f"{sr} +1"
                minus_lbl = f"{sr} -1"
            self.add_item(ActionButton(plus_lbl, discord.ButtonStyle.success, 0, self._make_handler(rid, 1)))
            self.add_item(ActionButton(minus_lbl, discord.ButtonStyle.danger, 1, self._make_handler(rid, -1)))

    def _make_handler(self, room_id: str, delta: int) -> Callable[[discord.Interaction], Awaitable[None]]:
        async def on_click(interaction: discord.Interaction) -> None:
            if interaction.user.id != self.match.guard_id:
                return await _say(interaction, "黒服専用の操作です。")
            await interaction.response.defer()
            err = await self.match.modify_capacity(interaction.user.id, room_id, delta)
            if err:
                return await ui.reply_error(interaction, err)
            self.stop()
            sign = "+1" if delta > 0 else "-1"
            await interaction.edit_original_response(
                content=f"🔧 次ターンの **{_short_room(room_id)}** の定員を **{sign}** 操作予約しました。",
                view=None,
            )

        return on_click


class ShootUnitView(discord.ui.View):
    """黒服の `shoot_unit` 対象選択パネル（α〜θ）。"""

    def __init__(self, match: ManhuntMatch) -> None:
        super().__init__(timeout=45)
        self.match = match
        assert match.game is not None
        game = match.game
        burst_counts = rules.unit_burst_counts(game.history)
        latest = game.latest_turn()
        latest_burst_units = {u for s in latest.summaries if s.burst for u in s.units} if latest else set()
        for idx, uid in enumerate(rules.UNIT_IDS):
            alive = uid in game.alive
            room = _short_room(game.positions[uid])
            cnt = burst_counts[uid]
            star = "★" if uid in latest_burst_units else ""
            burst_tag = f" {star}💥{cnt}" if cnt else ""
            label = f"🎯 {uid} {room}{burst_tag}" if alive else f"💀 {uid} (済)"
            self.add_item(
                ActionButton(
                    label,
                    discord.ButtonStyle.danger if alive else discord.ButtonStyle.secondary,
                    idx // 4,
                    self._make_handler(uid),
                    disabled=not alive,
                )
            )

    def _make_handler(self, unit_id: str) -> Callable[[discord.Interaction], Awaitable[None]]:
        async def on_click(interaction: discord.Interaction) -> None:
            if interaction.user.id != self.match.guard_id:
                return await _say(interaction, "黒服専用の操作です。")
            await interaction.response.defer()
            err = await self.match.shoot_unit(interaction.user.id, unit_id)
            if err:
                return await ui.reply_error(interaction, err)
            self.stop()
            await interaction.edit_original_response(
                content=f"🔫 `{unit_id}` を狙撃しました。公開パネルで結果を確認してください。",
                view=None,
            )

        return on_click


# --------------------------- 潜伏者専用パネル --------------------------- #
class HiderConsoleView(discord.ui.View):
    """潜伏者本人向けの Ephemeral 操作コンソール（移動 + レイズ操作）。"""

    def __init__(self, match: ManhuntMatch) -> None:
        super().__init__(timeout=600)
        self.match = match
        self.sync()

    def sync(self) -> None:
        self.clear_items()
        game = self.match.game
        if self.match.finished or game is None:
            return
        stay, left, right = game.hider_reachable()
        r_left, r_stay, r_right = game.rooms[left], game.rooms[stay], game.rooms[right]
        alive = game.alive_units()
        c_left = sum(1 for u in alive if game.positions[u] == left)
        c_stay = sum(1 for u in alive if game.positions[u] == stay)
        c_right = sum(1 for u in alive if game.positions[u] == right)
        can_move = self.match.stage == engine.STAGE_PLAYING and game.phase == rules.PHASE_MOVE
        lbl_left = (
            f"⬅️ 左 {_short_room(left)} 報{r_left.reward} 定{r_left.capacity} 現{c_left}"
            if can_move
            else f"⏳ 移動待ち ({_short_room(left)})"
        )
        lbl_stay = (
            f"⏺️ 留 {_short_room(stay)} 報{r_stay.reward} 定{r_stay.capacity} 現{c_stay}"
            if can_move
            else f"⏳ 移動待ち ({_short_room(stay)})"
        )
        lbl_right = (
            f"➡️ 右 {_short_room(right)} 報{r_right.reward} 定{r_right.capacity} 現{c_right}"
            if can_move
            else f"⏳ 移動待ち ({_short_room(right)})"
        )
        self.add_item(
            ActionButton(lbl_left, discord.ButtonStyle.primary, 0, self._move(rules.MOVE_LEFT), disabled=not can_move)
        )
        self.add_item(
            ActionButton(lbl_stay, discord.ButtonStyle.secondary, 0, self._move(rules.MOVE_STAY), disabled=not can_move)
        )
        self.add_item(
            ActionButton(lbl_right, discord.ButtonStyle.primary, 0, self._move(rules.MOVE_RIGHT), disabled=not can_move)
        )
        if game.phase == rules.PHASE_RAISE_RESPONSE and game.raise_by == rules.ROLE_GUARD:
            self.add_item(
                ActionButton(f"✅ コール（{game.bet_rate * 2}倍）", discord.ButtonStyle.success, 1, self._respond(True))
            )
            self.add_item(ActionButton("🏳️ フォールド", discord.ButtonStyle.danger, 1, self._respond(False)))
            self.add_item(ActionButton("❓ ルール", discord.ButtonStyle.secondary, 1, self._show_guide))
            return
        reserved = rules.ROLE_HIDER in game.raise_reservations
        can_reserve = (
            self.match.stage == engine.STAGE_PLAYING
            and game.phase in (rules.PHASE_MOVE, rules.PHASE_GUARD)
            and game.turn < rules.MAX_TURNS
            and not reserved
            and game.bet_rate * 2 <= rules.MAX_BET_RATE
        )
        lbl = "✅ 倍プッシュ予約済" if reserved else f"💰 次T倍プッシュ予約 ({game.bet_rate * 2}倍)"
        self.add_item(
            ActionButton(lbl, discord.ButtonStyle.danger, 1, self._reserve_double_bet, disabled=not can_reserve)
        )
        self.add_item(ActionButton("❓ ルール", discord.ButtonStyle.secondary, 1, self._show_guide))

    def _move(self, move_kind: str) -> Callable[[discord.Interaction], Awaitable[None]]:
        async def on_click(interaction: discord.Interaction) -> None:
            if interaction.user.id != self.match.hider_id:
                return await _say(interaction, "潜伏者専用の操作です。")
            await interaction.response.defer()
            await _handle_result(interaction, await self.match.submit_hider_move(interaction.user.id, move_kind))

        return on_click

    async def _reserve_double_bet(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.match.hider_id:
            return await _say(interaction, "潜伏者専用の操作です。")
        await interaction.response.defer()
        await _handle_result(interaction, await self.match.reserve_double_bet(interaction.user.id))

    def _respond(self, call: bool) -> Callable[[discord.Interaction], Awaitable[None]]:
        async def on_click(interaction: discord.Interaction) -> None:
            if interaction.user.id != self.match.hider_id:
                return await _say(interaction, "潜伏者専用の操作です。")
            await interaction.response.defer()
            await _handle_result(interaction, await self.match.respond_raise(interaction.user.id, call))

        return on_click

    async def _show_guide(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(embed=guide_embed(), ephemeral=True)


# --------------------------- 共有チャンネル操作パネル --------------------------- #
class LobbyView(discord.ui.View):
    """対戦募集中の View（参加 / 取消）。"""

    def __init__(self, match: ManhuntMatch, post: "MatchPost") -> None:
        super().__init__(timeout=match.join_seconds + 30)
        self.match = match
        self.post = post

    @discord.ui.button(label="⚔️ 対戦を受ける", style=discord.ButtonStyle.success)
    async def join_btn(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        await interaction.response.defer()
        name = getattr(interaction.user, "display_name", "") or ""
        err, assigned = await self.match.join(interaction.user.id, name)
        if isinstance(err, BeginFailure):
            await ui.reply_error(interaction, err.text, title=err.title)
        elif err:
            await _say(interaction, err)
        elif assigned == rules.ROLE_HIDER:
            await self.match.mark_hider_ready(interaction.user.id)
            hview = self.post.ensure_hider_view()
            hembed = hider_embed(self.match)
            msg = await interaction.followup.send(
                embed=hembed,
                view=hview,
                ephemeral=True,
                wait=True,
            )
            await ui.pre_edit_message(msg, embed=hembed, view=hview)
            self.post.hider_message = msg
            await self.post.notify_host_matched(getattr(interaction, "channel", None), host_is_hider=False)
        else:
            opened = await self.post.auto_open_host_hider_panel()
            await self.post.notify_host_matched(getattr(interaction, "channel", None), host_is_hider=True)
            note = (
                "🕶️ あなたは **黒服（捜査官）** です！ 試合を開始しました。"
                if opened
                else "🕶️ あなたは **黒服（捜査官）** です！ 潜伏者が開始するのを待っています。"
            )
            await _say(interaction, note)

    @discord.ui.button(label="🚪 募集を取り消す", style=discord.ButtonStyle.secondary)
    async def cancel_btn(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        await interaction.response.defer()
        await _handle_result(interaction, await self.match.cancel_lobby(interaction.user.id))

    @discord.ui.button(label="❓ ルール", style=discord.ButtonStyle.secondary)
    async def guide_btn(self, interaction: discord.Interaction, button: discord.ui.Button[Any]) -> None:
        await interaction.response.send_message(embed=guide_embed(), ephemeral=True)


class PublicMatchView(discord.ui.View):
    """共有チャンネルの操作 View（黒服操作・レイズ応答・潜伏者パネル再表示・過去ログ）。"""

    def __init__(self, match: ManhuntMatch, post: "MatchPost") -> None:
        super().__init__(timeout=600)
        self.match = match
        self.post = post
        self.sync()

    def sync(self) -> None:
        self.clear_items()
        game = self.match.game
        if self.match.finished or game is None:
            return
        if self.match.stage == engine.STAGE_AWAITING_HIDER:
            self.add_item(
                ActionButton("🎭 潜伏者パネルを開いて開始", discord.ButtonStyle.primary, 0, self._open_hider_panel)
            )
            return
        can_mod = (
            game.phase == rules.PHASE_GUARD and not game.capacity_mod_used_this_turn and game.turn < rules.MAX_TURNS
        )
        can_shoot = (
            game.phase == rules.PHASE_GUARD and game.bullets > 0 and game.shots_this_turn < rules.MAX_SHOTS_PER_TURN
        )
        reserved = rules.ROLE_GUARD in game.raise_reservations
        can_reserve = (
            game.phase in (rules.PHASE_MOVE, rules.PHASE_GUARD)
            and game.turn < rules.MAX_TURNS
            and not reserved
            and game.bet_rate * 2 <= rules.MAX_BET_RATE
        )
        can_end = game.phase == rules.PHASE_GUARD
        self.add_item(
            ActionButton("🔧 定員操作", discord.ButtonStyle.primary, 0, self._open_modify_cap, disabled=not can_mod)
        )
        self.add_item(ActionButton("🎯 狙撃", discord.ButtonStyle.danger, 0, self._open_shoot, disabled=not can_shoot))
        raise_lbl = "✅ 倍プッシュ予約済" if reserved else "💰 次T倍プッシュ予約"
        self.add_item(
            ActionButton(raise_lbl, discord.ButtonStyle.danger, 0, self._reserve_double_bet, disabled=not can_reserve)
        )
        self.add_item(
            ActionButton("⏭️ ターン終了", discord.ButtonStyle.success, 0, self._end_turn, disabled=not can_end)
        )
        self._add_row1_items(game)

    def _add_row1_items(self, game: rules.ManhuntGame) -> None:
        if game.phase == rules.PHASE_RAISE_RESPONSE and game.raise_by == rules.ROLE_HIDER:
            self.add_item(
                ActionButton(f"✅ コール（{game.bet_rate * 2}倍）", discord.ButtonStyle.success, 1, self._respond(True))
            )
            self.add_item(ActionButton("🏳️ フォールド", discord.ButtonStyle.danger, 1, self._respond(False)))
        self.add_item(ActionButton("🎭 潜伏者パネル", discord.ButtonStyle.primary, 1, self._open_hider_panel))
        self.add_item(ActionButton("📜 過去ログ", discord.ButtonStyle.secondary, 1, self._show_history))
        self.add_item(ActionButton("❓ ルール", discord.ButtonStyle.secondary, 1, self._show_guide))

    async def _require_guard(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.match.guard_id:
            await _say(interaction, "この操作は黒服（捜査官）専用です。")
            return False
        return True

    async def _open_modify_cap(self, interaction: discord.Interaction) -> None:
        if not await self._require_guard(interaction):
            return
        game = self.match.game
        if game is None or game.phase != rules.PHASE_GUARD:
            return await _say(interaction, "定員操作は黒服フェーズ中のみ行えます。")
        if game.turn >= rules.MAX_TURNS:
            return await _say(interaction, "最終ターンのため、次ターンの定員操作はできません。")
        if game.capacity_mod_used_this_turn:
            return await _say(interaction, "このターンはすでに定員操作を使用済みです。")
        await ui.send_pre_edited(
            interaction,
            "次ターンに適用する部屋定員の変更（±1）を選んでください。",
            view=ModifyCapacityView(self.match),
            ephemeral=True,
        )

    async def _open_shoot(self, interaction: discord.Interaction) -> None:
        if not await self._require_guard(interaction):
            return
        game = self.match.game
        if game is None or game.phase != rules.PHASE_GUARD:
            return await _say(interaction, "狙撃は黒服フェーズ中のみ行えます。")
        if game.shots_this_turn >= rules.MAX_SHOTS_PER_TURN:
            return await _say(
                interaction, f"このターンはすでに発砲済みです（1ターン最大{rules.MAX_SHOTS_PER_TURN}発）。"
            )
        if game.bullets <= 0:
            return await _say(interaction, "残弾がありません。")
        await ui.send_pre_edited(
            interaction,
            f"狙撃対象を選択してください（残弾 {game.bullets}/{rules.BULLETS}）。",
            view=ShootUnitView(self.match),
            ephemeral=True,
        )

    async def _reserve_double_bet(self, interaction: discord.Interaction) -> None:
        if not await self._require_guard(interaction):
            return
        await interaction.response.defer()
        await _handle_result(interaction, await self.match.reserve_double_bet(interaction.user.id))

    def _respond(self, call: bool) -> Callable[[discord.Interaction], Awaitable[None]]:
        async def on_click(interaction: discord.Interaction) -> None:
            if not await self._require_guard(interaction):
                return
            await interaction.response.defer()
            await _handle_result(interaction, await self.match.respond_raise(interaction.user.id, call))

        return on_click

    async def _end_turn(self, interaction: discord.Interaction) -> None:
        if not await self._require_guard(interaction):
            return
        await interaction.response.defer()
        await _handle_result(interaction, await self.match.end_turn(interaction.user.id))

    async def _open_hider_panel(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.match.hider_id:
            if interaction.user.id == self.match.guard_id:
                return await _say(interaction, "あなたは **🕶️ 黒服** です。公開パネルで操作してください。")
            return await _say(interaction, "このパネルは潜伏者本人だけが閲覧できます。")
        await interaction.response.defer()
        await self.match.mark_hider_ready(interaction.user.id)
        hview = self.post.ensure_hider_view()
        hembed = hider_embed(self.match)
        msg = await interaction.followup.send(
            embed=hembed,
            view=hview,
            ephemeral=True,
            wait=True,
        )
        await ui.pre_edit_message(msg, embed=hembed, view=hview)
        self.post.hider_message = msg

    async def _show_history(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(embed=history_embed(self.match), ephemeral=True)

    async def _show_guide(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(embed=guide_embed(), ephemeral=True)


# --------------------------- 投稿管理 --------------------------- #
class MatchPost:
    """試合状態の変化に追従して公開メッセージと潜伏者用 Ephemeral パネルを同期更新する。"""

    def __init__(self, match: ManhuntMatch) -> None:
        self.match = match
        self.message: discord.Message | None = None
        self.lobby: LobbyView = LobbyView(match, self)
        self.public_view: PublicMatchView | None = None
        self.hider_view: HiderConsoleView | None = None
        self.hider_message: Any = None
        self.host_message: Any = None

    async def auto_open_host_hider_panel(self) -> bool:
        """募集主が潜伏者になった際、先出し Ephemeral を専用パネルへ自動昇格させる（#435）。"""
        if self.host_message is None or self.match.hider_id != self.match.host_id:
            return False
        self.hider_message = self.host_message
        self.host_message = None
        try:
            await self.match.mark_hider_ready(self.match.host_id)
            await self.hider_message.edit(embed=hider_embed(self.match), view=self.ensure_hider_view())
            return True
        except discord.HTTPException as exc:
            _log.warning("募集主の潜伏者パネル自動オープンに失敗（フォールバックへ）: %r", exc)
            self.hider_message = None
            return False

    async def notify_host_matched(self, channel: Any, *, host_is_hider: bool) -> None:
        """マッチング成立時に募集主へ短時間自動削除のメンション通知を送る（#436）。"""
        if not host_is_hider and self.host_message is not None:
            try:
                await self.host_message.edit(
                    embed=ui.embed(
                        "🕶️ あなたは黒服です",
                        "対戦相手が参加しました！共有チャンネルの公開パネルで操作してください。",
                        ui.INFO,
                    ),
                    view=None,
                )
            except discord.HTTPException:
                pass
            self.host_message = None
        if channel is None or not hasattr(channel, "send"):
            return
        try:
            role_txt = "🎭 **潜伏者**" if host_is_hider else "🕶️ **黒服**"
            await channel.send(
                f"<@{self.match.host_id}> 対戦相手が見つかりました！（あなたは {role_txt} です）",
                allowed_mentions=discord.AllowedMentions(users=True),
                delete_after=10,
            )
        except discord.HTTPException:
            pass

    def ensure_hider_view(self) -> HiderConsoleView:
        if self.hider_view is None:
            self.hider_view = HiderConsoleView(self.match)
        else:
            self.hider_view.sync()
        return self.hider_view

    def view(self) -> discord.ui.View | None:
        if self.match.stage == engine.STAGE_LOBBY:
            return self.lobby
        self.lobby.stop()
        if self.match.stage in (engine.STAGE_AWAITING_HIDER, engine.STAGE_PLAYING):
            if self.public_view is None:
                self.public_view = PublicMatchView(self.match, self)
            self.public_view.sync()
            return self.public_view
        if self.public_view is not None:
            self.public_view.stop()
        return None

    async def __call__(self, match: ManhuntMatch) -> None:
        if self.message is not None:
            try:
                await self.message.edit(embed=public_embed(match), view=self.view())
            except discord.HTTPException as exc:
                _log.warning("黒服狙撃の公開パネル更新に失敗: %r", exc)
        if self.hider_message is not None:
            try:
                hv = self.ensure_hider_view() if not match.finished else None
                if hv is None and self.hider_view is not None:
                    self.hider_view.stop()
                await self.hider_message.edit(embed=hider_embed(match), view=hv)
            except discord.HTTPException as exc:
                _log.warning("黒服狙撃の潜伏者パネル更新に失敗: %r", exc)
        if match.finished and self.host_message is not None and self.host_message is not self.hider_message:
            try:
                await self.host_message.edit(
                    embed=ui.embed("🚪 募集終了", match.status_line or "対戦募集は終了しました。", ui.INFO),
                    view=None,
                )
            except discord.HTTPException:
                pass
            self.host_message = None


async def open_match(
    interaction: discord.Interaction,
    deps: CasinoDeps,
    bet: int,
    preferred_role: str = "random",
    join_seconds: int | None = None,
) -> ManhuntMatch | None:
    """対戦募集を開始し、募集主の賭け金を預かって公開募集パネルを投稿する（#435: 募集主 Ephemeral 先出し対応）。"""
    if join_seconds not in rules.JOIN_CHOICES:
        join_seconds = rules.JOIN_SECONDS
    closes_at = deps.casino.clock.now().timestamp() + join_seconds
    ctx = await start_game(interaction, deps, bet, engine.GAME)
    if ctx is None:
        return None
    match = ManhuntMatch(deps, ctx.guild_id, bet, interaction.user.id, closes_at, preferred_role, join_seconds)
    match.seat_host(ctx)
    post = MatchPost(match)
    channel = getattr(interaction, "channel", None)
    try:
        if channel is not None and hasattr(channel, "send"):
            try:
                lembed = lobby_embed(match)
                sent = await channel.send(embed=lembed, view=post.lobby)
                post.message = sent
                await ui.pre_edit_message(sent, embed=lembed, view=post.lobby)
                await interaction.response.send_message(embed=host_waiting_embed(match), ephemeral=True)
                post.host_message = await interaction.original_response()
            except discord.HTTPException:
                post.message = None
        if post.message is None:
            await ui.send_pre_edited(interaction, embed=lobby_embed(match), view=post.lobby)
            post.message = await interaction.original_response()
    except Exception:
        ctx.abort()
        raise
    match.listeners.append(post)
    engine.register(match, interaction.channel_id or 0)
    match.schedule_lobby_timeout()
    return match
