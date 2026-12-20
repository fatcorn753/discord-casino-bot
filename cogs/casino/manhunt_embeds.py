"""黒服狙撃（`/カジノ 黒服狙撃`）の Discord Embed 整形（cogs/casino/manhunt_ui.py から利用・再エクスポート）。"""

import discord

from cogs.casino import manhunt_engine as engine
from cogs.casino.common import signed
from cogs.casino.manhunt_engine import ManhuntMatch
from cogs.casino.texts import MANHUNT_END_REASON, MANHUNT_ROLE_LABEL, MANHUNT_TITLE
from cogs.shared import ui
from domain.games import manhunt as rules


def _title(match: ManhuntMatch, suffix: str = "") -> str:
    prefix = match.skin.title_prefix if match.skin else ""
    return prefix + MANHUNT_TITLE + suffix


def short_room(room_id: str) -> str:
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
        sr = short_room(rid)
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
    src, dst = short_room(move.src), short_room(move.dst)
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
        items.append(f"{tag}**{short_room(rid)}** 報`{room.reward}` 定`{room.capacity}`{mod}")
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
        f"\n🔧 次ターン定員予約: `{short_room(game.pending_capacity_mod[0])}` ({game.pending_capacity_mod[1]:+d})"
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
        f"あなたの正体: **`{game.hider_unit}`**（現在地 `{short_room(cur)}`）\n"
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
        burst_rooms = [short_room(s.room_id) for s in rec.summaries if s.burst]
        burst_str = ", ".join(burst_rooms) if burst_rooms else "なし"
        shot_str = ", ".join(f"{u}({'命中' if h else '外れ'})" for u, h in rec.shots) if rec.shots else "なし"
        moves_str = " / ".join(f"{m.unit_id}:{short_room(m.src)}→{short_room(m.dst)}" for m in rec.moves)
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
        short_room(m.dst) for rec in game.history for m in rec.moves if m.unit_id == game.hider_unit
    ) or short_room(game.hider_room())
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
        f"🎭 潜伏者の正体: **`{game.hider_unit}`**（最終位置 `{short_room(game.hider_room())}`）\n"
        f"💥 裏ノルマ達成回数: **{game.hider_bursts}/{rules.HIDER_BURST_QUOTA}**\n"
        f"{loot_line}"
        f"🧭 移動経路: `{hider_path}`\n"
        f"💰 最終倍率: **{game.bet_rate}倍**（賭け額 **{ui.pelica(match.current_stake)}** / 場代 合計{rules.RAKE * 50:g}% / 黒服残時間 {int(game.guard_clock)}秒）\n\n"
        + "\n".join(lines)
    )
    if jp:
        body += f"\n\n{jp}"
    return ui.embed(_title(match, " — 決着"), body, ui.GOLD)
