"""黒札（`/カジノ 黒札`）の Discord Embed 整形。"""

import discord

from cogs.casino import kurofuda_engine as engine
from cogs.casino.common import signed
from cogs.casino.kurofuda_engine import KurofudaMatch
from cogs.shared import ui
from domain.games import kurofuda as rules

TITLE = "🎴 黒札"


def _title(match: KurofudaMatch, suffix: str = "") -> str:
    prefix = match.skin.title_prefix if match.skin else ""
    count = len(match.game.players) if match.game is not None else match.target_players
    mode = "1on1" if count == 2 else f"{count}人戦"
    return f"{prefix}{TITLE}（{mode}）{suffix}"


def _format_discards(cards: list[int]) -> str:
    if not cards:
        return "（なし）"
    return " → ".join(rules.card_short(c) for c in cards)


def _remaining_counts_text(game: rules.KurofudaGame) -> str:
    """公開されている捨て札から逆算した、未公開領域（山札＋手札＋再起札）の枚数一覧。"""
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


def _phase_prompt(match: KurofudaMatch, game: rules.KurofudaGame) -> str:
    active = f"**{match.name_of(game.active_uid)}**"
    deadline = f"（締切 <t:{int(match.turn_deadline)}:R>）" if match.turn_deadline is not None else ""
    target = f" → **{match.name_of(game.target_uid)}**" if game.target_uid is not None else ""
    if game.phase == rules.PHASE_TARGET_PICK:
        return f"🎯 {active} が対象プレイヤーを選択中 {deadline}"
    if game.phase == rules.PHASE_INTERROGATION:
        return f"🕶️ {active} が黒服で尋問する番号を選択中{target} {deadline}"
    if game.phase == rules.PHASE_COLLECT_PICK:
        return f"💀 {active} が取り立て屋で捨てさせる札を非公開で選択中{target} {deadline}"
    if game.phase == rules.PHASE_PURGE_PICK:
        cause = "会長" if game.purge_cause == rules.CAUSE_CHAIRMAN else "下剋上（債務者2枚目）"
        shown = " / ".join(rules.card_label(c) for c in game.pending_target_cards)
        return f"👑 {active} が **{cause}の公開粛清** で破棄する札を選択中{target} {deadline}\n公開手札: **{shown}**"
    if game.phase == rules.PHASE_STRATEGIST_PICK:
        return f"🦉 {active} が策士の先読みで手札に加える札を選択中 {deadline}"
    return f"⏳ {active} の手番 {deadline}"


def _player_status_line(match: KurofudaMatch, game: rules.KurofudaGame, uid: int) -> str:
    badges: list[str] = []
    if not game.alive.get(uid, False):
        badges.append("💀脱落")
    else:
        if game.protected.get(uid, False):
            badges.append("🛡️鉄壁中")
        if game.strategist_pending.get(uid, False):
            badges.append("🦉次T策士")
        if game.active_uid == uid and not game.is_finished():
            badges.append("◀手番")
    badge_text = " ".join(badges)
    hand_info = f"手札 {len(game.hands[uid])}枚" if game.alive.get(uid, False) else "脱落"
    header = f"**{match.name_of(uid)}**（{hand_info}）"
    if badge_text:
        header = f"{header} {badge_text}"
    return f"{header}\n捨て札: {_format_discards(game.discards[uid])}"


def _board_header_lines(
    match: KurofudaMatch,
    game: rules.KurofudaGame,
    *,
    spectator_count: int = 0,
    spectator_names: tuple[str, ...] = (),
) -> list[str]:
    debtors = game.total_debtor_discards()
    debtor_state = "下剋上待機（次で公開粛清）" if debtors == 1 else ("下剋上発動済み" if debtors >= 2 else "未出")
    comeback_state = "裏向き残あり" if game.comeback is not None else "使用済み"
    alive_count = len(game.alive_players())
    count = spectator_count or len(spectator_names)
    spectate_part = f" ｜ 観戦: **{count}人**" if count > 0 else ""
    return [
        f"賭け金: 各 **{ui.pelica(match.bet)}** ｜ 生存: **{alive_count}/{len(game.players)}人** ｜ "
        f"ターン **{game.turn}** ｜ 山札: **{len(game.deck)}枚**{spectate_part}",
        f"再起札: **{comeback_state}** ｜ 債務者: **{debtors}/2**（{debtor_state}）",
        "",
        _phase_prompt(match, game),
    ]


def lobby_embed(match: KurofudaMatch) -> discord.Embed:
    pot = int(match.bet * match.target_players * (1.0 - rules.RAKE))
    members = "\n".join(f"🪑 {match.name_of(uid)}" for uid in match.seats) or "（まだ誰もいません）"
    start_hint = (
        "規定人数に達すると自動で開始します。"
        if match.target_players == 2
        else f"{match.target_players}人揃うと自動開始（2人以上なら募集主が **「始める」** で開始可）。"
    )
    desc = (
        f"募集主: **{match.name_of(match.host_id)}** ｜ 賭け金: 各 **{ui.pelica(match.bet)}**\n"
        f"参加: **{len(match.seats)}/{match.target_players}人** ｜ 満席時総受取目安: **{ui.pelica(pot)}**"
        f"（場代 {int(rules.RAKE * 100)}%）\n"
        f"締切: <t:{int(match.closes_at)}:R>（締切時に2人以上なら開始・1人なら返金）\n\n"
        f"{members}\n\n"
        f"{start_hint}\n"
        "参加者には**盤面と手札が1枚にまとまった自分専用パネル（非公開）**が届き、そのまま自動更新されます。"
    )
    if match.status_line:
        desc = f"> {match.status_line}\n\n{desc}"
    emb = ui.embed(_title(match, " — 参加者を募集中"), desc, ui.GOLD)
    emb.set_footer(text=f"この投稿は募集専用 ｜ 手番制限 {int(match.turn_seconds)}秒（時間切れは脱落）")
    return emb


def board_embed(
    match: KurofudaMatch,
    *,
    spectator_count: int = 0,
    spectator_names: tuple[str, ...] = (),
) -> discord.Embed:
    """公開盤面 Embed（対局開始後は募集投稿をこれへ書き換える）。"""
    game = match.game
    if match.stage == engine.STAGE_LOBBY:
        return lobby_embed(match)
    if match.stage in (engine.STAGE_FOLDED, engine.STAGE_FAILED):
        return ui.embed(_title(match, "（中止）"), match.status_line or "対戦を中止しました。", ui.DARK)
    if game is None:
        return ui.embed(_title(match), match.status_line, ui.INFO)
    if match.stage == engine.STAGE_DONE:
        return result_embed(match)

    desc_parts = _board_header_lines(
        match,
        game,
        spectator_count=spectator_count,
        spectator_names=spectator_names,
    )
    if match.status_line:
        desc_parts.append(f"> {match.status_line}")

    emb = ui.embed(_title(match), "\n".join(desc_parts), ui.INFO)
    emb.add_field(
        name="プレイヤー",
        value="\n\n".join(_player_status_line(match, game, uid) for uid in game.players),
        inline=False,
    )
    emb.add_field(name="未公開の残り（山札＋手札＋再起札）", value=_remaining_counts_text(game), inline=False)
    recent = game.logs[-6:] if game.logs else ["（まだ行動はありません）"]
    emb.add_field(name="直近のログ", value="\n".join(recent), inline=False)
    if spectator_names:
        emb.add_field(name="👁️ 神視点観戦", value=" / ".join(spectator_names), inline=False)
    emb.set_footer(text="参加者は「盤面・手札を表示」、非参加者は「👁️ 観戦する」で神視点パネルを開けます")
    return emb


def spectator_god_embed(
    match: KurofudaMatch,
    *,
    spectator_names: tuple[str, ...] = (),
) -> discord.Embed:
    """参加者以外だけに表示する神視点（全員の手札・再起札）Ephemeral パネル。"""
    game = match.game
    if match.stage in (engine.STAGE_FOLDED, engine.STAGE_FAILED):
        return ui.embed(_title(match, "（中止）"), match.status_line or "対戦を中止しました。", ui.DARK)
    if game is None:
        return ui.embed(_title(match, " — 神視点観戦"), "まだ対戦は始まっていません。", ui.INFO)
    if match.stage == engine.STAGE_DONE:
        return result_embed(match, god_view=True)

    desc_parts = _board_header_lines(match, game, spectator_names=spectator_names)
    if match.status_line:
        desc_parts.append(f"> {match.status_line}")

    emb = ui.embed(_title(match, " — 👁️ 神視点観戦"), "\n".join(desc_parts), ui.GOLD)
    hand_lines: list[str] = []
    for uid in game.players:
        status = "💀脱落" if not game.alive.get(uid, False) else ("◀手番" if uid == game.active_uid else "生存")
        if game.alive.get(uid, False) and game.protected.get(uid, False):
            status = f"{status}・🛡️鉄壁"
        cards_txt = " / ".join(rules.card_label(c) for c in game.hands[uid]) or "（なし）"
        hand_lines.append(f"**{match.name_of(uid)}** [{status}]: {cards_txt}")
    comeback_txt = rules.card_label(game.comeback) if game.comeback is not None else "（使用済み）"
    hand_lines.append(f"**再起札**: {comeback_txt}")
    if game.strategist_choices:
        choices_txt = " / ".join(rules.card_label(c) for c in game.strategist_choices)
        hand_lines.append(f"**策士の3択**: {choices_txt}")
    emb.add_field(name="🔮 全員の手札・再起札（神視点）", value="\n".join(hand_lines), inline=False)
    emb.add_field(
        name="プレイヤー（捨て札）",
        value="\n\n".join(_player_status_line(match, game, uid) for uid in game.players),
        inline=False,
    )
    recent = game.logs[-5:] if game.logs else ["（まだ行動はありません）"]
    emb.add_field(name="直近のログ", value="\n".join(recent), inline=False)
    emb.set_footer(text="※ 神視点パネルです（観戦者名は公開盤面に表示されます）。手番ごとに自動更新")
    return emb


def _hand_section(match: KurofudaMatch, game: rules.KurofudaGame, uid: int) -> tuple[str, str]:
    """統合パネル内の「手札・操作」欄の見出しと本文を組み立てる。"""
    if not game.alive.get(uid, False):
        return "👁️ 観戦モード（脱落しました）", "決着までこのパネルでリアルタイムに観戦できます。"

    hand = game.hands.get(uid, [])
    lines: list[str] = []
    if game.phase == rules.PHASE_STRATEGIST_PICK and uid == game.active_uid:
        heading = "🦉 策士の先読み（1枚選択）"
        lines.append("下のボタンから手札に加える **1枚** を選んでください（残りは山札へ戻しシャッフル）。")
        for c in game.strategist_choices:
            lines.append(f"・**{rules.card_label(c)}** — {rules.card_effect(c)}")
    else:
        heading = "🖐️ あなたの手札・操作"
        for c in hand:
            lock = " *(自分から出せません)*" if c == rules.RANK_REBEL else ""
            lines.append(f"・**{rules.card_label(c)}**{lock}\n　{rules.card_effect(c)}")

    target_name = match.name_of(game.target_uid) if game.target_uid is not None else "対象"
    if game.phase == rules.PHASE_TARGET_PICK and uid == game.active_uid:
        lines.append("\n🎯 下のボタンから、効果の対象にするプレイヤーを選んでください。")
    elif game.phase == rules.PHASE_INTERROGATION and uid == game.active_uid:
        lines.append(f"\n🕶️ **{target_name}** の手札と思う番号（1〜10）を下のメニューから指名してください。")
    elif game.phase == rules.PHASE_COLLECT_PICK and uid == game.active_uid:
        lines.append(
            f"\n💀 **{target_name}** は1枚引きました。**非公開のまま** 捨てさせる1枚（A または B）を選んでください。"
        )
    elif game.phase == rules.PHASE_PURGE_PICK and uid == game.active_uid:
        shown = " / ".join(rules.card_label(c) for c in game.pending_target_cards)
        lines.append(f"\n👑 **公開粛清**：**{target_name}** の手札は **{shown}** です。破棄する1枚を選んでください。")
    elif game.phase == rules.PHASE_TURN and uid == game.active_uid:
        lines.append("\n⏳ **あなたの手番です**。下のボタンから出すカードを1枚選んでください。")
    elif not game.is_finished():
        lines.append(f"\n🕒 **{match.name_of(game.active_uid)}** の操作待ちです。")
    return heading, "\n".join(lines)


def hand_embed(match: KurofudaMatch, uid: int, notice: str = "", *, spectator_count: int = 0) -> discord.Embed:
    """本人にだけ見せる統合 Ephemeral パネル（盤面＋手札＋操作を 1 枚で自動更新）。"""
    if match.stage == engine.STAGE_LOBBY:
        members = " / ".join(match.name_of(u) for u in match.seats)
        emb = ui.embed(
            _title(match, " — 盤面・手札パネル（自分だけに見えます）"),
            f"⏳ 対局開始を待っています…（**{len(match.seats)}/{match.target_players}人**）\n"
            f"参加者: {members}\n"
            "開始すると、この画面が自動で **盤面とあなたの手札・操作パネル** に切り替わります！",
            ui.INFO,
        )
        emb.set_footer(text="このメッセージは閉じずにそのままにしておくと便利です")
        return emb
    if match.stage in (engine.STAGE_FOLDED, engine.STAGE_FAILED):
        return ui.embed("🚪 黒札 — 募集終了", match.status_line or "対戦を中止しました。", ui.DARK)
    game = match.game
    if game is None:
        return ui.embed(_title(match, " — 盤面・手札"), "まだ対戦は始まっていません。", ui.INFO)
    if match.stage == engine.STAGE_DONE:
        emb = result_embed(match, viewer_uid=uid)
        notes = game.private_notes.get(uid, [])
        if notes:
            emb.add_field(name="🔒 あなただけの秘密メモ", value="\n".join(notes[-5:]), inline=False)
        return emb

    desc_parts = _board_header_lines(match, game, spectator_count=spectator_count)
    banner = notice or match.status_line
    if banner:
        desc_parts.append(f"> {banner}")

    is_turn = uid == game.active_uid and game.alive.get(uid, False) and not game.is_finished()
    emb = ui.embed(
        _title(match, " — 盤面・手札"),
        "\n".join(desc_parts),
        ui.GOLD if is_turn else ui.INFO,
    )
    emb.add_field(
        name="プレイヤー",
        value="\n\n".join(_player_status_line(match, game, u) for u in game.players),
        inline=False,
    )
    emb.add_field(name="未公開の残り（山札＋手札＋再起札）", value=_remaining_counts_text(game), inline=False)
    recent = game.logs[-5:] if game.logs else ["（まだ行動はありません）"]
    emb.add_field(name="直近のログ", value="\n".join(recent), inline=False)
    hand_heading, hand_body = _hand_section(match, game, uid)
    emb.add_field(name=hand_heading, value=hand_body, inline=False)
    notes = game.private_notes.get(uid, [])
    if notes:
        emb.add_field(name="🔒 あなただけの秘密メモ", value="\n".join(notes[-5:]), inline=False)
    emb.set_footer(text="このパネルは手番・盤面の変化にあわせて自動で更新されます")
    return emb


def guide_embed() -> discord.Embed:
    """試合中いつでも開けるカード効果一覧（Ephemeral）。"""
    rows = [
        f"**{rules.card_label(r)}** (×{rules.CARD_DEFS[r].count}) — {rules.card_effect(r)}" for r in rules.ALL_RANKS
    ]
    emb = ui.embed(
        "❓ 黒札 — ルールとカード一覧（全18枚・2〜4人）",
        "最後の1人まで残るか、山札切れ時に最大の数を持っていた人の勝ちです（同数最高は山分け／全員同数は返金）。\n"
        "開始時に1枚を裏向きの**再起札**として脇に置きます。\n\n" + "\n".join(rows),
        ui.INFO,
    )
    emb.set_footer(text="山札0枚で取り立て屋・会長・債務者(2枚目)を使うと不発になり即手札比べになります")
    return emb


def result_embed(
    match: KurofudaMatch,
    *,
    viewer_uid: int | None = None,
    god_view: bool = False,
) -> discord.Embed:
    game = match.game
    assert game is not None
    winners = game.winner_uids
    if not winners:
        reason = "同数のため全員脱落" if game.end_reason == rules.END_FOREMAN_TIE else "全員同数"
        headline = f"🤝 **引き分け！**（{reason} — 全員に賭け金を全額返金しました）"
        color = ui.GOLD
    elif len(winners) == 1:
        win_uid = winners[0]
        payout = rules.split_pot(match.bet, len(game.players), winners)[win_uid]
        net = payout - match.bet
        headline = (
            f"🏆 **{match.name_of(win_uid)} の勝利！**\n"
            f"受取: **{ui.pelica(payout)}**（純損益 **{signed(net)}ペリカ** / 場代 {int(rules.RAKE * 100)}%）"
        )
        color = ui.OK
    else:
        win_names = "・".join(f"**{match.name_of(u)}**" for u in winners)
        payouts = rules.split_pot(match.bet, len(game.players), winners)
        per_payout = payouts[winners[0]]
        headline = (
            f"🏆 **{win_names} の引き分け勝利（山分け）！**\n"
            f"各受取: **{ui.pelica(per_payout)}**（純損益 **{signed(per_payout - match.bet)}ペリカ** / "
            f"場代 {int(rules.RAKE * 100)}%）"
        )
        color = ui.OK

    is_showdown = game.end_reason == rules.END_SHOWDOWN
    reveal_lines: list[str] = []
    for uid in game.players:
        alive = game.alive.get(uid, False)
        status = "👑勝利" if uid in winners else ("💀脱落" if not alive else "生存")
        if not alive:
            cards_txt = "（脱落・捨て札公開済み）"
        elif god_view or not is_showdown or uid == viewer_uid:
            cards_txt = " / ".join(rules.card_label(c) for c in game.hands[uid]) or "（なし）"
        else:
            cards_txt = "🂠（伏せ）"
        reveal_lines.append(f"**{match.name_of(uid)}** [{status}]: {cards_txt}")
    if game.comeback is None:
        comeback = "（使用済み）"
    elif god_view:
        comeback = rules.card_label(game.comeback)
    else:
        comeback = "🂠（伏せ）"
    reveal_lines.append(f"**再起札**: {comeback}")

    field_title = "最終結果（手札非公開）" if is_showdown and not god_view else "最終結果・手札"
    emb = ui.embed(_title(match, "（決着）"), f"{headline}\n\n{match.status_line}", color)
    emb.add_field(name=field_title, value="\n".join(reveal_lines), inline=False)
    if game.logs:
        emb.add_field(name="終盤のログ", value="\n".join(game.logs[-8:]), inline=False)
    notices = [f"・{match.name_of(r.user_id)}: {n}" for r in match.results for n in r.notices]
    if notices:
        emb.add_field(name="お知らせ", value="\n".join(notices[:6]), inline=False)
    return emb
