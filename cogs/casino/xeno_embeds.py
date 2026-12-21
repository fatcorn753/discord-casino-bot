"""XENO（`/カジノ xeno`）の Discord Embed 整形。"""

import discord

from cogs.casino import xeno_engine as engine
from cogs.casino.common import signed
from cogs.casino.xeno_engine import XenoMatch
from cogs.shared import ui
from domain.games import xeno as rules

TITLE = "🎴 XENO（1on1）"


def _title(match: XenoMatch, suffix: str = "") -> str:
    prefix = match.skin.title_prefix if match.skin else ""
    return f"{prefix}{TITLE}{suffix}"


def _format_discards(cards: list[int]) -> str:
    if not cards:
        return "（なし）"
    return " → ".join(rules.card_short(c) for c in cards)


def _remaining_counts_text(game: rules.XenoGame) -> str:
    """公開されている捨て札から逆算した、未公開領域（山札＋手札＋転生札）の枚数一覧。"""
    used: dict[int, int] = dict.fromkeys(rules.ALL_RANKS, 0)
    for ds in game.discards.values():
        for c in ds:
            used[c] += 1
    parts: list[str] = []
    for rank in rules.ALL_RANKS:
        rem = rules.CARD_DEFS[rank].count - used[rank]
        if rem > 0:
            parts.append(f"`{rules.CARD_DEFS[rank].rank}{rules.CARD_DEFS[rank].name}×{rem}`")
    return " ".join(parts) if parts else "（なし）"


def _phase_prompt(match: XenoMatch, game: rules.XenoGame) -> str:
    active = f"**{match.name_of(game.active_uid)}**"
    deadline = f"（締切 <t:{int(match.turn_deadline)}:R>）" if match.turn_deadline is not None else ""
    if game.phase == rules.PHASE_SOLDIER_GUESS:
        return f"⚔️ {active} が兵士で宣言する番号を選択中 {deadline}"
    if game.phase == rules.PHASE_REAPER_PICK:
        return f"💀 {active} が死神で捨てさせる札を非公開で選択中 {deadline}"
    if game.phase == rules.PHASE_EXECUTION_PICK:
        cause = "皇帝" if game.execution_cause == rules.CAUSE_EMPEROR else "革命（少年2枚目）"
        shown = " / ".join(rules.card_label(c) for c in game.pending_target_cards)
        return f"🦅 {active} が **{cause}の公開処刑** で捨てる札を選択中 {deadline}\n公開手札: **{shown}**"
    if game.phase == rules.PHASE_SAGE_PICK:
        return f"🦉 {active} が賢者の選択で手札に加える札を選択中 {deadline}"
    return f"⏳ {active} の手番 {deadline}"


def _player_status_line(match: XenoMatch, game: rules.XenoGame, uid: int) -> str:
    badges: list[str] = []
    if game.protected[uid]:
        badges.append("🛡️守護中")
    if game.sage_pending[uid]:
        badges.append("🦉次T賢者")
    if game.active_uid == uid and not game.is_finished():
        badges.append("◀手番")
    badge_text = " ".join(badges)
    header = f"**{match.name_of(uid)}**（手札 {len(game.hands[uid])}枚）"
    if badge_text:
        header = f"{header} {badge_text}"
    return f"{header}\n捨て札: {_format_discards(game.discards[uid])}"


def lobby_embed(match: XenoMatch) -> discord.Embed:
    payout = rules.pvp_payout(match.bet)
    desc = (
        f"募集主: **{match.name_of(match.host_id)}** ｜ 賭け金: 各 **{ui.pelica(match.bet)}**\n"
        f"勝者受取: **{ui.pelica(payout)}**（場代 {int(rules.RAKE * 100)}%・引き分け全額返金）\n"
        f"締切: <t:{int(match.closes_at)}:R>（相手が来なければ全額返金）\n\n"
        "全10種・18枚（各手札1枚＋転生札1枚＋山札15枚）の 1on1 心理戦です。\n"
        "手札や透視・対決の秘密は下の **「🖐️ 手札 / 操作」** から自分だけ確認できます。"
    )
    emb = ui.embed(_title(match, " — 対戦相手を募集中"), desc, ui.GOLD)
    emb.set_footer(text=f"手番制限 {int(match.turn_seconds)}秒（時間切れは敗北）")
    return emb


def board_embed(match: XenoMatch) -> discord.Embed:
    game = match.game
    if match.stage == engine.STAGE_LOBBY:
        return lobby_embed(match)
    if match.stage in (engine.STAGE_FOLDED, engine.STAGE_FAILED):
        return ui.embed(_title(match, "（中止）"), match.status_line or "対戦を中止しました。", ui.DARK)
    if game is None:
        return ui.embed(_title(match), match.status_line, ui.INFO)
    if match.stage == engine.STAGE_DONE:
        return result_embed(match)

    boys = game.total_boy_discards()
    boy_state = "革命待機（次で公開処刑）" if boys == 1 else ("革命発動済み" if boys >= 2 else "未出")
    reinc_state = "裏向き残あり" if game.reincarnation is not None else "使用済み"
    p0, p1 = game.players
    desc_parts = [
        f"賭け金: 各 **{ui.pelica(match.bet)}** ｜ ターン **{game.turn}** ｜ 山札: **{len(game.deck)}枚**",
        f"転生札: **{reinc_state}** ｜ 少年: **{boys}/2**（{boy_state}）",
        "",
        _phase_prompt(match, game),
    ]
    if match.status_line:
        desc_parts.append(f"> {match.status_line}")

    emb = ui.embed(_title(match), "\n".join(desc_parts), ui.INFO)
    emb.add_field(
        name="プレイヤー",
        value=f"{_player_status_line(match, game, p0)}\n\n{_player_status_line(match, game, p1)}",
        inline=False,
    )
    emb.add_field(name="未公開の残り（山札＋手札＋転生札）", value=_remaining_counts_text(game), inline=False)
    recent = game.logs[-6:] if game.logs else ["（まだ行動はありません）"]
    emb.add_field(name="直近のログ", value="\n".join(recent), inline=False)
    emb.set_footer(text="「🖐️ 手札 / 操作」から自分の手札確認・カードプレイができます")
    return emb


def hand_embed(match: XenoMatch, uid: int, notice: str = "") -> discord.Embed:
    """本人にだけ見せる Ephemeral パネル。"""
    game = match.game
    if game is None:
        return ui.embed("🖐️ あなたの手札", "まだ対戦は始まっていません。", ui.INFO)
    hand = game.hands.get(uid, [])
    lines: list[str] = []
    if notice:
        lines.append(f"> {notice}\n")
    if game.phase == rules.PHASE_SAGE_PICK and uid == game.active_uid:
        lines.append(
            "🦉 **賢者の効果**：下のボタンから手札に加える **1枚** を選んでください（残りは山札へ戻しシャッフル）。\n"
        )
        for c in game.sage_choices:
            lines.append(f"・**{rules.card_label(c)}** — {rules.card_effect(c)}")
    else:
        lines.append("**あなたの手札**")
        for c in hand:
            lock = " *(自分から出せません)*" if c == rules.RANK_HERO else ""
            lines.append(f"・**{rules.card_label(c)}**{lock}\n　{rules.card_effect(c)}")

    if game.phase == rules.PHASE_SOLDIER_GUESS and uid == game.active_uid:
        lines.append("\n⚔️ 下のメニューから、相手の手札と思う番号（1〜10）を宣言してください。")
    elif game.phase == rules.PHASE_REAPER_PICK and uid == game.active_uid:
        lines.append("\n💀 相手は1枚引きました。**非公開のまま** 捨てさせる1枚（A または B）を選んでください。")
    elif game.phase == rules.PHASE_EXECUTION_PICK and uid == game.active_uid:
        shown = " / ".join(rules.card_label(c) for c in game.pending_target_cards)
        lines.append(f"\n🦅 **公開処刑**：相手の手札は **{shown}** です。捨てさせる1枚を選んでください。")
    elif game.phase == rules.PHASE_TURN and uid == game.active_uid:
        lines.append("\n⏳ **あなたの手番です**。下のボタンから出すカードを1枚選んでください。")
    elif not game.is_finished():
        lines.append(f"\n🕒 相手（**{match.name_of(game.active_uid)}**）の操作待ちです。")

    emb = ui.embed(
        "🖐️ XENO — あなたの手札・操作",
        "\n".join(lines),
        ui.GOLD if uid == game.active_uid and not game.is_finished() else ui.INFO,
    )
    notes = game.private_notes.get(uid, [])
    if notes:
        emb.add_field(name="🔒 あなただけの秘密メモ", value="\n".join(notes[-5:]), inline=False)
    return emb


def guide_embed() -> discord.Embed:
    """試合中いつでも開けるカード効果一覧（Ephemeral）。"""
    rows = [
        f"**{rules.card_label(r)}** (×{rules.CARD_DEFS[r].count}) — {rules.card_effect(r)}" for r in rules.ALL_RANKS
    ]
    emb = ui.embed(
        "❓ XENO — ルールとカード一覧（全18枚）",
        "相手を脱落させるか、山札切れ時の手札の数字が大きい方の勝ちです（同数は引き分け・全額返金）。\n"
        "開始時に1枚を裏向きの**転生札**として脇に置きます。\n\n" + "\n".join(rows),
        ui.INFO,
    )
    emb.set_footer(text="山札0枚で死神・皇帝・少年(2枚目)を使うと不発になり即手札比べになります")
    return emb


def result_embed(match: XenoMatch) -> discord.Embed:
    game = match.game
    assert game is not None
    p0, p1 = game.players
    if game.winner_uid is None:
        reason = "貴族の対決が同数のため両者脱落" if game.end_reason == rules.END_NOBLE_TIE else "山札切れ・同数"
        headline = f"🤝 **引き分け！**（{reason} — 両者に賭け金を全額返金しました）"
        color = ui.GOLD
    else:
        win_name = match.name_of(game.winner_uid)
        payout = rules.pvp_payout(match.bet)
        net = payout - match.bet
        headline = (
            f"🏆 **{win_name} の勝利！**\n"
            f"受取: **{ui.pelica(payout)}**（純損益 **{signed(net)}ペリカ** / 場代 {int(rules.RAKE * 100)}%）"
        )
        color = ui.OK

    h0 = " / ".join(rules.card_label(c) for c in game.hands[p0]) or "（なし）"
    h1 = " / ".join(rules.card_label(c) for c in game.hands[p1]) or "（なし）"
    reinc = rules.card_label(game.reincarnation) if game.reincarnation is not None else "（使用済み）"
    reveal = f"**{match.name_of(p0)}**: {h0}\n**{match.name_of(p1)}**: {h1}\n**転生札**: {reinc}"
    emb = ui.embed(_title(match, "（決着）"), f"{headline}\n\n{match.status_line}", color)
    emb.add_field(name="最終手札・転生札の公開", value=reveal, inline=False)
    if game.logs:
        emb.add_field(name="終盤のログ", value="\n".join(game.logs[-8:]), inline=False)
    notices = [f"・{match.name_of(r.user_id)}: {n}" for r in match.results for n in r.notices]
    if notices:
        emb.add_field(name="お知らせ", value="\n".join(notices[:6]), inline=False)
    return emb
