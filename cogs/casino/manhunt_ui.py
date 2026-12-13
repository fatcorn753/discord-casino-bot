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


_ROOM_LABELS: dict[str, str] = {
    "room_1": "1号室",
    "room_2": "2号室",
    "room_3": "3号室",
    "room_4": "4号室",
}


def _room_name(rid: str) -> str:
    return _ROOM_LABELS.get(rid, rid)


def _title(match: ManhuntMatch, suffix: str = "") -> str:
    prefix = match.skin.title_prefix if match.skin else ""
    return prefix + MANHUNT_TITLE + suffix


def _phase_label(game: rules.ManhuntGame) -> str:
    if game.phase == rules.PHASE_RAISE:
        return f"💰 レイズ判定（現在 {game.bet_rate}倍）"
    if game.phase == rules.PHASE_RAISE_RESPONSE:
        by = MANHUNT_ROLE_LABEL.get(game.raise_by or "", "")
        return f"⚡ 倍プッシュ応答待ち（{by} が {game.bet_rate * 2}倍を宣言）"
    if game.phase == rules.PHASE_MOVE:
        return f"🏃 移動フェーズ（潜伏者が {rules.MOVE_SECONDS}秒以内に選択）"
    if game.phase == rules.PHASE_GUARD:
        return "🕶️ 黒服フェーズ（定員操作・狙撃・ターン終了）"
    return "🏁 決着"


def _next_action_line(match: ManhuntMatch, *, for_hider: bool) -> str:
    """いま誰がどのボタンを押せばよいかを 1 行で案内する。"""
    game = match.game
    if game is None:
        return "潜伏者がパネルを開くと試合開始です。"
    if game.phase == rules.PHASE_RAISE:
        role = rules.ROLE_HIDER if for_hider else rules.ROLE_GUARD
        if role in game.passed_raise:
            return "⏳ 相手のレイズ選択を待っています…"
        return "👉 `💰 倍プッシュ` でレート2倍を挑むか、`▶ レイズせず進む` を押してください"
    if game.phase == rules.PHASE_RAISE_RESPONSE:
        responder = rules.ROLE_GUARD if game.raise_by == rules.ROLE_HIDER else rules.ROLE_HIDER
        if (responder == rules.ROLE_HIDER) == for_hider:
            return f"👉 `✅ コール（{game.bet_rate * 2}倍）` で勝負を受けるか、`🏳️ フォールド` で降りてください"
        return "⏳ 相手のコール／フォールド応答を待っています…"
    if game.phase == rules.PHASE_MOVE:
        if for_hider:
            return "👉 あなたの番！ 下の **⬅️ 左 / ⏺️ 留まる / ➡️ 右** で移動先を選んでください"
        return "⏳ 潜伏者が移動先を選んでいます…（黒服は待機）"
    if game.phase == rules.PHASE_GUARD:
        if for_hider:
            return "⏳ 黒服が推理・操作中です…（結果が出るまで待機）"
        return "👉 黒服の番！ 必要なら `🔧 定員操作`・`🎯 狙撃` → 最後に `⏭️ ターン終了`（持ち時間が減ります！）"
    return ""


def _deadline_tag(match: ManhuntMatch) -> str:
    if match.phase_deadline is None:
        return ""
    return f"（締切 <t:{int(match.phase_deadline)}:R>）"


def _format_units(units: tuple[str, ...], hider_unit: str | None = None) -> str:
    if not units:
        return "（無人）"
    return " ".join(f"【★{u}】" if hider_unit and u == hider_unit else f"`{u}`" for u in units)


def _room_lines(
    match: ManhuntMatch,
    game: rules.ManhuntGame,
    *,
    dir_tags: dict[str, str] | None = None,
    hider_unit: str | None = None,
) -> list[str]:
    latest = game.latest_turn()
    summary_by_id = {s.room_id: s for s in latest.summaries} if latest and latest.turn == game.turn else {}
    lines: list[str] = []
    for rid in rules.ROOM_IDS:
        room = game.rooms[rid]
        rname = _room_name(rid)
        mod_note = f" (操作{room.capacity_mod:+d})" if room.capacity_mod else ""
        tag = f"{dir_tags[rid]} " if dir_tags and rid in dir_tags else "🚪 "
        summary = summary_by_id.get(rid)
        if summary is not None:
            members = _format_units(summary.units, hider_unit)
            if summary.burst:
                state = "💥 **バースト!**"
            elif summary.units:
                state = f"✅ 生存（1人あたり報酬 {summary.reward_per_unit:.1f}）"
            else:
                state = "— 空室"
            lines.append(
                f"{tag}**{rname}**｜💰報酬 `{room.reward}`｜👥 `{len(summary.units)}/{room.capacity}`{mod_note}｜{state}\n"
                f"　滞在: {members}"
            )
        else:
            occupants = tuple(uid for uid in game.alive_units() if game.positions[uid] == rid)
            members = _format_units(occupants, hider_unit)
            lines.append(
                f"{tag}**{rname}**｜💰報酬 `{room.reward}`｜定員 `{room.capacity}`{mod_note}｜現在 `{len(occupants)}体`\n"
                f"　滞在: {members}"
            )
    return lines


def _recent_move_lines(game: rules.ManhuntGame) -> list[str]:
    latest = game.latest_turn()
    if latest is None:
        return ["（まだ移動ログはありません）"]
    entries = [
        f"`{m.unit_id}` {_room_name(m.src)}(滞在)"
        if m.src == m.dst
        else f"`{m.unit_id}` {_room_name(m.src)}→{_room_name(m.dst)}"
        for m in latest.moves
    ]
    return [
        f"{entries[i]}　｜　{entries[i + 1]}" if i + 1 < len(entries) else entries[i] for i in range(0, len(entries), 2)
    ]


def _shot_lines(game: rules.ManhuntGame) -> list[str]:
    latest = game.latest_turn()
    if latest is None or not latest.shots:
        return []
    return [f"{'🎯 命中' if hit else '💨 外れ'}: `{uid}`" for uid, hit in latest.shots]


def _next_rooms_lines(game: rules.ManhuntGame) -> list[str]:
    lines: list[str] = []
    for rid in rules.ROOM_IDS:
        room = game.next_rooms[rid]
        mod_note = f" (予約{room.capacity_mod:+d})" if room.capacity_mod else ""
        lines.append(f"🚪 **{_room_name(rid)}**｜💰報酬 `{room.reward}`｜定員 `{room.capacity}`{mod_note}")
    return lines


def guide_embed() -> discord.Embed:
    """試合中いつでも開ける初心者向けルール＆コツのカンペ（Ephemeral）。"""
    e = ui.embed(
        "❓ 黒服狙撃 — ルールとコツ",
        f"7体のNPCに紛れた**潜伏者1体**を、**黒服**が全{rules.MAX_TURNS}ターンで見破って撃ち抜く 1on1 心理戦です。\n"
        "4つの部屋は輪のように繋がっています：**1号室 ↔ 2号室 ↔ 3号室 ↔ 4号室 ↔ 1号室**",
        ui.INFO,
    )
    e.add_field(
        name="🏆 勝ち方",
        value=(
            f"• **🕶️ 黒服の勝ち**: 持ち時間 **{rules.GUARD_CLOCK_SECONDS}秒**・弾 **{rules.BULLETS}発**（1ターン最大1発）で潜伏者を撃ち抜く／潜伏者が裏ノルマ未達のまま最終ターンを終える\n"
            f"• **🎭 潜伏者の勝ち**: 自分のいる部屋で**バースト（定員超過）を{rules.HIDER_BURST_QUOTA}回**起こし、最終ターン終了まで生き残る"
        ),
        inline=False,
    )
    e.add_field(
        name="🔄 1ターンの流れ",
        value=(
            "1. **💰 レイズ判定**: 両者とも「倍プッシュ（レート2倍）」か「レイズせず進む」を選ぶ\n"
            f"2. **🏃 潜伏者の移動**: 潜伏者が専用パネルから **⬅️左 / ⏺️留まる / ➡️右** を選ぶ（{rules.MOVE_SECONDS}秒以内）→ 全8体が一斉移動\n"
            "3. **🕶️ 黒服の操作**: 必要なら `🔧 定員操作`（次ターンの部屋定員を±1）や `🎯 狙撃` を行い、`⏭️ ターン終了` で次へ"
        ),
        inline=False,
    )
    e.add_field(
        name="💡 初心者のコツ（NPC のクセ）",
        value=(
            "• NPC は**「報酬が高く、バーストしにくい部屋」**に集まりやすいです\n"
            "• **黒服のコツ**: バーストしそうな部屋へあえて突っ込む動きや、不自然な待機を見逃さない！ `🔧 定員操作` で定員を減らすと潜伏者の狙いが見えやすくなります\n"
            "• **潜伏者のコツ**: NPC の流れに乗りつつ、人が集まる部屋へ飛び込んでバーストを狙おう（裏ノルマ達成後は全員に通知されるので、そこから逃げ切り勝負！）"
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
        f"💴 初期賭け金: **{ui.pelica(match.base_bet)}**（負けた側の賭け金から場代{int(rules.RAKE * 100)}%）\n"
        f"🎭 役職希望: **{role_pref}**\n"
        f"⏱️ 締切: <t:{int(match.closes_at)}:R>\n\n"
        f"**ざっくりルール**（詳しくは下の `❓ ルール` ボタン）\n"
        f"• 8体（NPC 7体＋潜伏者 1体）が環状の4部屋（1号室〜4号室）を移動\n"
        f"• 🎭 **潜伏者**: 自分の部屋で**定員超過バーストを{rules.HIDER_BURST_QUOTA}回**起こして生き残れば勝ち\n"
        f"• 🕶️ **黒服**: 持ち時間**{rules.GUARD_CLOCK_SECONDS}秒**・弾**{rules.BULLETS}発**・定員±1操作で潜伏者を撃ち抜けば勝ち"
    )
    return ui.embed(_title(match, " — 対戦募集"), body, ui.DARK)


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
    clock_rem = int(match.live_guard_clock())
    quota_text = (
        "🚨 **裏ノルマ達成済み！**（潜伏者は最終ターン生存で勝利）"
        if game.quota_achieved
        else "🔒 裏ノルマ: 未達成（達成時に全員へ通知）"
    )
    pending_note = (
        f"\n🔧 次ターン定員予約: **{_room_name(game.pending_capacity_mod[0])}** ({game.pending_capacity_mod[1]:+d})"
        if game.pending_capacity_mod
        else ""
    )
    action_guide = _next_action_line(match, for_hider=False)
    desc = (
        f"🕶️ 黒服: **{guard_name}**　vs　🎭 潜伏者: **{hider_name}**\n"
        f"ターン: **{game.turn} / {rules.MAX_TURNS}**　｜　倍率: **{game.bet_rate}倍**（賭け金 **{ui.pelica(match.current_stake)}**）\n"
        f"⏱️ 黒服残り時間: **{clock_rem}秒**　｜　🔫 残弾: **{game.bullets}/{rules.BULLETS}**\n"
        f"{quota_text}{pending_note}\n"
        f"状態: {_phase_label(game)}{_deadline_tag(match)}\n"
        f"{action_guide}\n"
    )
    if match.status_line:
        desc += f"\n> {match.status_line}"
    embed = ui.embed(_title(match), desc, ui.DARK)
    embed.add_field(
        name="🏠 4部屋の状況（環状: 1号室 ↔ 2号室 ↔ 3号室 ↔ 4号室 ↔ 1号室）",
        value="\n".join(_room_lines(match, game)),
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
    """潜伏者本人専用の秘匿 Embed（自分の番号・現在地・裏ノルマ進捗）。"""
    game = match.game
    if game is None:
        return ui.embed("🎭 潜伏者パネル", "試合開始待ちです。", ui.INFO)
    cur = game.hider_room()
    stay, left, right = game.hider_reachable()
    clock_rem = int(match.live_guard_clock())
    quota_status = "達成済み！（最終ターン終了まで逃げ切れ！）" if game.quota_achieved else "未達成"
    action_guide = _next_action_line(match, for_hider=True)
    desc = (
        f"あなたの正体: **【★`{game.hider_unit}`】**\n"
        f"現在地: **{_room_name(cur)}**（⬅️左: {_room_name(left)} ／ ⏺️留: {_room_name(stay)} ／ ➡️右: {_room_name(right)}）\n"
        f"裏ノルマ進捗（バースト発生）: **{game.hider_bursts}/{rules.HIDER_BURST_QUOTA}**（{quota_status}）\n"
        f"ターン: **{game.turn}/{rules.MAX_TURNS}**　｜　倍率: **{game.bet_rate}倍**（**{ui.pelica(match.current_stake)}**）\n"
        f"黒服残時間: **{clock_rem}秒**　｜　残弾: **{game.bullets}/{rules.BULLETS}**\n"
        f"フェーズ: {_phase_label(game)}{_deadline_tag(match)}\n"
        f"{action_guide}"
    )
    if match.status_line:
        desc += f"\n\n> {match.status_line}"
    embed = ui.embed(
        "🎭 潜伏者専用パネル（あなただけに見えています）", desc, ui.GOLD if game.quota_achieved else ui.INFO
    )
    dir_tags = {left: "⬅️", stay: "⏺️", right: "➡️"}
    embed.add_field(
        name="🏠 各部屋の報酬と定員（⬅️/⏺️/➡️ が移動候補・★があなた）",
        value="\n".join(_room_lines(match, game, dir_tags=dir_tags, hider_unit=game.hider_unit)),
        inline=False,
    )
    if game.next_rooms and game.phase == rules.PHASE_GUARD:
        embed.add_field(
            name="🔮 次ターン予告（定員操作の対象）", value="\n".join(_next_rooms_lines(game)), inline=False
        )
    return embed


def history_embed(match: ManhuntMatch) -> discord.Embed:
    """全ターンの公開ログ（潜伏者 ID や秘匿進捗は出さない）。"""
    game = match.game
    if game is None or not game.history:
        return ui.embed("📜 試合ログ", "まだ移動結果が確定したターンはありません。", ui.INFO)
    embed = ui.embed("📜 過去ターンログ（公開情報）", f"現在ターン: {game.turn}/{rules.MAX_TURNS}", ui.DARK)
    for rec in game.history[-4:]:
        burst_rooms = [_room_name(s.room_id) for s in rec.summaries if s.burst]
        burst_str = ", ".join(burst_rooms) if burst_rooms else "なし"
        shot_str = ", ".join(f"{u}({'命中' if h else '外れ'})" for u, h in rec.shots) if rec.shots else "なし"
        moves_str = " / ".join(f"{m.unit_id}:{_room_name(m.src)}→{_room_name(m.dst)}" for m in rec.moves)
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
        _room_name(m.dst) for rec in game.history for m in rec.moves if m.unit_id == game.hider_unit
    ) or _room_name(game.hider_room())
    lines: list[str] = []
    for r in match.results:
        mark = "👑" if r.won else "　"
        role_txt = MANHUNT_ROLE_LABEL.get(r.role, r.role)
        extra = "".join(f"\n　{n}" for n in r.notices)
        lines.append(f"{mark} {role_txt} **{r.name}**　**{signed(r.net)}ペリカ**{extra}")
    jp = "\n".join(_jackpot_lines(match))
    body = (
        f"🏆 **勝者: {winner_label}**\n"
        f"{reason}\n\n"
        f"🎭 潜伏者の正体: **`{game.hider_unit}`**（最終位置 **{_room_name(game.hider_room())}**）\n"
        f"💥 裏ノルマ達成回数: **{game.hider_bursts}/{rules.HIDER_BURST_QUOTA}**\n"
        f"🧭 移動経路: `{hider_path}`\n"
        f"💰 最終倍率: **{game.bet_rate}倍**（賭け額 **{ui.pelica(match.current_stake)}** / 場代{int(rules.RAKE * 100)}% / 黒服残時間 {int(game.guard_clock)}秒）\n\n"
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
        next_rooms = match.game.next_rooms if match.game is not None else {}
        for rid in rules.ROOM_IDS:
            rname = _room_name(rid)
            nr = next_rooms.get(rid)
            if nr is not None:
                plus_cap = min(rules.CAPACITY_MOD_MAX, nr.capacity + 1)
                minus_cap = max(rules.CAPACITY_MOD_MIN, nr.capacity - 1)
                plus_lbl = f"{rname} 報{nr.reward} ({nr.capacity}→{plus_cap})"
                minus_lbl = f"{rname} 報{nr.reward} ({nr.capacity}→{minus_cap})"
            else:
                plus_lbl = f"{rname} +1"
                minus_lbl = f"{rname} -1"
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
                content=f"🔧 次ターンの **{_room_name(room_id)}** の定員を **{sign}** 操作予約しました。",
                view=None,
            )

        return on_click


class ShootUnitView(discord.ui.View):
    """黒服の `shoot_unit` 対象選択パネル（unit_01〜unit_08）。"""

    def __init__(self, match: ManhuntMatch) -> None:
        super().__init__(timeout=45)
        self.match = match
        assert match.game is not None
        for idx, uid in enumerate(rules.UNIT_IDS):
            alive = uid in match.game.alive
            room = _room_name(match.game.positions[uid])
            label = f"🎯 {uid} ({room})" if alive else f"💀 {uid} (済)"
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
        can_move = self.match.stage == engine.STAGE_PLAYING and game.phase == rules.PHASE_MOVE
        self.add_item(
            ActionButton(
                f"⬅️ 左へ ({_room_name(left)})",
                discord.ButtonStyle.primary,
                0,
                self._move(rules.MOVE_LEFT),
                disabled=not can_move,
            )
        )
        self.add_item(
            ActionButton(
                f"⏺️ 留まる ({_room_name(stay)})",
                discord.ButtonStyle.secondary,
                0,
                self._move(rules.MOVE_STAY),
                disabled=not can_move,
            )
        )
        self.add_item(
            ActionButton(
                f"➡️ 右へ ({_room_name(right)})",
                discord.ButtonStyle.primary,
                0,
                self._move(rules.MOVE_RIGHT),
                disabled=not can_move,
            )
        )
        if game.phase == rules.PHASE_RAISE_RESPONSE and game.raise_by == rules.ROLE_GUARD:
            self.add_item(
                ActionButton(f"✅ コール（{game.bet_rate * 2}倍）", discord.ButtonStyle.success, 1, self._respond(True))
            )
            self.add_item(ActionButton("🏳️ フォールド", discord.ButtonStyle.danger, 1, self._respond(False)))
            self.add_item(ActionButton("❓ ルール", discord.ButtonStyle.secondary, 1, self._show_guide))
            return
        can_raise = (
            self.match.stage == engine.STAGE_PLAYING
            and game.phase == rules.PHASE_RAISE
            and not game.raise_used_this_turn
            and game.bet_rate * 2 <= rules.MAX_BET_RATE
        )
        can_pass = (
            self.match.stage == engine.STAGE_PLAYING
            and game.phase == rules.PHASE_RAISE
            and rules.ROLE_HIDER not in game.passed_raise
        )
        self.add_item(
            ActionButton(
                f"💰 倍プッシュ（{game.bet_rate * 2}倍）",
                discord.ButtonStyle.danger,
                1,
                self._double_bet,
                disabled=not can_raise,
            )
        )
        self.add_item(
            ActionButton("▶ レイズせず進む", discord.ButtonStyle.secondary, 1, self._pass_raise, disabled=not can_pass)
        )
        self.add_item(ActionButton("❓ ルール", discord.ButtonStyle.secondary, 1, self._show_guide))

    def _move(self, move_kind: str) -> Callable[[discord.Interaction], Awaitable[None]]:
        async def on_click(interaction: discord.Interaction) -> None:
            if interaction.user.id != self.match.hider_id:
                return await _say(interaction, "潜伏者専用の操作です。")
            await interaction.response.defer()
            await _handle_result(interaction, await self.match.submit_hider_move(interaction.user.id, move_kind))

        return on_click

    async def _double_bet(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.match.hider_id:
            return await _say(interaction, "潜伏者専用の操作です。")
        await interaction.response.defer()
        await _handle_result(interaction, await self.match.declare_double_bet(interaction.user.id))

    async def _pass_raise(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.match.hider_id:
            return await _say(interaction, "潜伏者専用の操作です。")
        await interaction.response.defer()
        await _handle_result(interaction, await self.match.pass_raise(interaction.user.id))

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
            msg = await interaction.followup.send(
                embed=hider_embed(self.match),
                view=hview,
                ephemeral=True,
                wait=True,
            )
            self.post.hider_message = msg
        else:
            await _say(interaction, "🕶️ あなたは **黒服（捜査官）** です！ 潜伏者が開始するのを待っています。")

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
                ActionButton("🕶️ 潜伏者パネルを開いて開始", discord.ButtonStyle.primary, 0, self._open_hider_panel)
            )
            return
        can_mod = (
            game.phase == rules.PHASE_GUARD and not game.capacity_mod_used_this_turn and game.turn < rules.MAX_TURNS
        )
        can_shoot = (
            game.phase == rules.PHASE_GUARD and game.bullets > 0 and game.shots_this_turn < rules.MAX_SHOTS_PER_TURN
        )
        can_raise = (
            game.phase == rules.PHASE_RAISE
            and not game.raise_used_this_turn
            and game.bet_rate * 2 <= rules.MAX_BET_RATE
        )
        can_end = game.phase == rules.PHASE_GUARD
        self.add_item(
            ActionButton("🔧 定員操作", discord.ButtonStyle.primary, 0, self._open_modify_cap, disabled=not can_mod)
        )
        self.add_item(ActionButton("🎯 狙撃", discord.ButtonStyle.danger, 0, self._open_shoot, disabled=not can_shoot))
        self.add_item(
            ActionButton(
                f"💰 倍プッシュ（{game.bet_rate * 2}倍）",
                discord.ButtonStyle.danger,
                0,
                self._double_bet,
                disabled=not can_raise,
            )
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
        elif game.phase == rules.PHASE_RAISE:
            can_pass = rules.ROLE_GUARD not in game.passed_raise
            self.add_item(
                ActionButton(
                    "▶ レイズせず進む", discord.ButtonStyle.secondary, 1, self._pass_raise, disabled=not can_pass
                )
            )
        self.add_item(ActionButton("🕶️ 潜伏者パネル", discord.ButtonStyle.primary, 1, self._open_hider_panel))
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
        await interaction.response.send_message(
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
        await interaction.response.send_message(
            f"狙撃対象を選択してください（残弾 {game.bullets}/{rules.BULLETS}）。",
            view=ShootUnitView(self.match),
            ephemeral=True,
        )

    async def _double_bet(self, interaction: discord.Interaction) -> None:
        if not await self._require_guard(interaction):
            return
        await interaction.response.defer()
        await _handle_result(interaction, await self.match.declare_double_bet(interaction.user.id))

    async def _pass_raise(self, interaction: discord.Interaction) -> None:
        if not await self._require_guard(interaction):
            return
        await interaction.response.defer()
        await _handle_result(interaction, await self.match.pass_raise(interaction.user.id))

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
        msg = await interaction.followup.send(
            embed=hider_embed(self.match),
            view=hview,
            ephemeral=True,
            wait=True,
        )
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


async def open_match(
    interaction: discord.Interaction,
    deps: CasinoDeps,
    bet: int,
    preferred_role: str = "random",
    join_seconds: int | None = None,
) -> ManhuntMatch | None:
    """対戦募集を開始し、募集主の賭け金を預かって公開募集パネルを投稿する。"""
    if join_seconds not in rules.JOIN_CHOICES:
        join_seconds = rules.JOIN_SECONDS
    closes_at = deps.casino.clock.now().timestamp() + join_seconds
    ctx = await start_game(interaction, deps, bet, engine.GAME)
    if ctx is None:
        return None
    match = ManhuntMatch(deps, ctx.guild_id, bet, interaction.user.id, closes_at, preferred_role, join_seconds)
    match.seat_host(ctx)
    post = MatchPost(match)
    try:
        await interaction.response.send_message(embed=lobby_embed(match), view=post.lobby)
        post.message = await interaction.original_response()
    except Exception:
        ctx.abort()
        raise
    match.listeners.append(post)
    engine.register(match, interaction.channel_id or 0)
    match.schedule_lobby_timeout()
    return match
