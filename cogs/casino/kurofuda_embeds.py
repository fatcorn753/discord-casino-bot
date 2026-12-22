"""黒札（`/カジノ 黒札`）の Discord Embed 整形。"""

import discord

from cogs.casino import kurofuda_engine as engine
from cogs.casino.common import signed
from cogs.casino.kurofuda_engine import KurofudaMatch
from cogs.shared import ui
from domain.games import kurofuda as rules

TITLE = "🎴 黒札（1on1）"


def _title(match: KurofudaMatch, suffix: str = "") -> str:
    prefix = match.skin.title_prefix if match.skin else ""
    return f"{prefix}{TITLE}{suffix}"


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
    if game.phase == rules.PHASE_INTERROGATION:
        return f"🕶️ {active} が黒服で尋問する番号を選択中 {deadline}"
    if game.phase == rules.PHASE_COLLECT_PICK:
        return f"💀 {active} が取り立て屋で捨てさせる札を非公開で選択中 {deadline}"
    if game.phase == rules.PHASE_PURGE_PICK:
        cause = "会長" if game.purge_cause == rules.CAUSE_CHAIRMAN else "下剋上（債務者2枚目）"
        shown = " / ".join(rules.card_label(c) for c in game.pending_target_cards)
        return f"👑 {active} が **{cause}の公開粛清** で破棄する札を選択中 {deadline}\n公開手札: **{shown}**"
    if game.phase == rules.PHASE_STRATEGIST_PICK:
        return f"🦉 {active} が策士の先読みで手札に加える札を選択中 {deadline}"
    return f"⏳ {active} の手番 {deadline}"


def _player_status_line(match: KurofudaMatch, game: rules.KurofudaGame, uid: int) -> str:
    badges: list[str] = []
    if game.protected[uid]:
        badges.append("🛡️鉄壁中")
    if game.strategist_pending[uid]:
        badges.append("🦉次T策士")
    if game.active_uid == uid and not game.is_finished():
        badges.append("◀手番")
    badge_text = " ".join(badges)
    header = f"**{match.name_of(uid)}**（手札 {len(game.hands[uid])}枚）"
    if badge_text:
        header = f"{header} {badge_text}"
    return f"{header}\n捨て札: {_format_discards(game.discards[uid])}"


def lobby_embed(match: KurofudaMatch) -> discord.Embed:
    payout = rules.pvp_payout(match.bet)
    desc = (
        f"募集主: **{match.name_of(match.host_id)}** ｜ 賭け金: 各 **{ui.pelica(match.bet)}**\n"
        f"勝者受取: **{ui.pelica(payout)}**（場代 {int(rules.RAKE * 100)}%・引き分け全額返金）\n"
        f"締切: <t:{int(match.closes_at)}:R>（相手が来なければ全額返金）\n\n"
        "地下カジノ序列心理戦。全10種・18枚（各手札1枚＋再起札1枚＋山札15枚）の 1on1 勝負です。\n"
        "参加者には**盤面と手札が1枚にまとまった自分専用パネル（非公開）**が届き、そのまま自動更新されます。"
    )
    emb = ui.embed(_title(match, " — 対戦相手を募集中"), desc, ui.GOLD)
    emb.set_footer(text=f"この投稿は募集専用 ｜ 手番制限 {int(match.turn_seconds)}秒（時間切れは敗北）")
    return emb


def lobby_matched_embed(match: KurofudaMatch, *, finished: bool = False) -> discord.Embed:
    """元チャンネルの募集投稿を、対局中サマリ（閉じた時の再表示・観戦用）へ差し替える Embed。"""
    p0, p1 = match.game.players if match.game is not None else (match.host_id, match.host_id)
    versus = f"**{match.name_of(p0)}** vs **{match.name_of(p1)}**"
    if not finished:
        desc = (
            f"{versus} ｜ 賭け金: 各 **{ui.pelica(match.bet)}**\n"
            "各自の非公開パネル（盤面＋手札）で進行中です。\n"
            "閉じた場合や観戦したい場合は下のボタンから開けます。"
        )
        return ui.embed(_title(match, " — 対局中"), desc, ui.INFO)
    return result_embed(match)


def board_embed(match: KurofudaMatch) -> discord.Embed:
    game = match.game
    if match.stage == engine.STAGE_LOBBY:
        return lobby_embed(match)
    if match.stage in (engine.STAGE_FOLDED, engine.STAGE_FAILED):
        return ui.embed(_title(match, "（中止）"), match.status_line or "対戦を中止しました。", ui.DARK)
    if game is None:
        return ui.embed(_title(match), match.status_line, ui.INFO)
    if match.stage == engine.STAGE_DONE:
        return result_embed(match)

    debtors = game.total_debtor_discards()
    debtor_state = "下剋上待機（次で公開粛清）" if debtors == 1 else ("下剋上発動済み" if debtors >= 2 else "未出")
    comeback_state = "裏向き残あり" if game.comeback is not None else "使用済み"
    p0, p1 = game.players
    desc_parts = [
        f"賭け金: 各 **{ui.pelica(match.bet)}** ｜ ターン **{game.turn}** ｜ 山札: **{len(game.deck)}枚**",
        f"再起札: **{comeback_state}** ｜ 債務者: **{debtors}/2**（{debtor_state}）",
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
    emb.add_field(name="未公開の残り（山札＋手札＋再起札）", value=_remaining_counts_text(game), inline=False)
    recent = game.logs[-6:] if game.logs else ["（まだ行動はありません）"]
    emb.add_field(name="直近のログ", value="\n".join(recent), inline=False)
    emb.set_footer(text="観戦用の公開盤面です（手番にあわせて自動で更新されます）")
    return emb


def _hand_section(match: KurofudaMatch, game: rules.KurofudaGame, uid: int) -> tuple[str, str]:
    """統合パネル内の「手札・操作」欄の見出しと本文を組み立てる。"""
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

    if game.phase == rules.PHASE_INTERROGATION and uid == game.active_uid:
        lines.append("\n🕶️ 下のメニューから、相手の手札と思う番号（1〜10）を指名してください。")
    elif game.phase == rules.PHASE_COLLECT_PICK and uid == game.active_uid:
        lines.append("\n💀 相手は1枚引きました。**非公開のまま** 捨てさせる1枚（A または B）を選んでください。")
    elif game.phase == rules.PHASE_PURGE_PICK and uid == game.active_uid:
        shown = " / ".join(rules.card_label(c) for c in game.pending_target_cards)
        lines.append(f"\n👑 **公開粛清**：相手の手札は **{shown}** です。破棄する1枚を選んでください。")
    elif game.phase == rules.PHASE_TURN and uid == game.active_uid:
        lines.append("\n⏳ **あなたの手番です**。下のボタンから出すカードを1枚選んでください。")
    elif not game.is_finished():
        lines.append(f"\n🕒 相手（**{match.name_of(game.active_uid)}**）の操作待ちです。")
    return heading, "\n".join(lines)


def hand_embed(match: KurofudaMatch, uid: int, notice: str = "") -> discord.Embed:
    """本人にだけ見せる統合 Ephemeral パネル（盤面＋手札＋操作を 1 枚で自動更新）。"""
    if match.stage == engine.STAGE_LOBBY:
        emb = ui.embed(
            _title(match, " — 盤面・手札パネル（自分だけに見えます）"),
            "⏳ 対戦相手の参加を待っています…\n"
            "相手が参加すると、この画面が自動で **盤面とあなたの手札・操作パネル** に切り替わります！",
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
        emb = result_embed(match)
        notes = game.private_notes.get(uid, [])
        if notes:
            emb.add_field(name="🔒 あなただけの秘密メモ", value="\n".join(notes[-5:]), inline=False)
        return emb

    debtors = game.total_debtor_discards()
    debtor_state = "下剋上待機（次で公開粛清）" if debtors == 1 else ("下剋上発動済み" if debtors >= 2 else "未出")
    comeback_state = "裏向き残あり" if game.comeback is not None else "使用済み"
    p0, p1 = game.players
    desc_parts = [
        f"賭け金: 各 **{ui.pelica(match.bet)}** ｜ ターン **{game.turn}** ｜ 山札: **{len(game.deck)}枚**",
        f"再起札: **{comeback_state}** ｜ 債務者: **{debtors}/2**（{debtor_state}）",
        "",
        _phase_prompt(match, game),
    ]
    banner = notice or match.status_line
    if banner:
        desc_parts.append(f"> {banner}")

    emb = ui.embed(
        _title(match, " — 盤面・手札"),
        "\n".join(desc_parts),
        ui.GOLD if uid == game.active_uid and not game.is_finished() else ui.INFO,
    )
    emb.add_field(
        name="プレイヤー",
        value=f"{_player_status_line(match, game, p0)}\n\n{_player_status_line(match, game, p1)}",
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
        "❓ 黒札 — ルールとカード一覧（全18枚）",
        "相手を脱落させるか、山札切れ時の手札の数字が大きい方の勝ちです（同数は引き分け・全額返金）。\n"
        "開始時に1枚を裏向きの**再起札**として脇に置きます。\n\n" + "\n".join(rows),
        ui.INFO,
    )
    emb.set_footer(text="山札0枚で取り立て屋・会長・債務者(2枚目)を使うと不発になり即手札比べになります")
    return emb


def result_embed(match: KurofudaMatch) -> discord.Embed:
    game = match.game
    assert game is not None
    p0, p1 = game.players
    if game.winner_uid is None:
        reason = "班長のサシ勝負が同数のため両者脱落" if game.end_reason == rules.END_FOREMAN_TIE else "山札切れ・同数"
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
    comeback = rules.card_label(game.comeback) if game.comeback is not None else "（使用済み）"
    reveal = f"**{match.name_of(p0)}**: {h0}\n**{match.name_of(p1)}**: {h1}\n**再起札**: {comeback}"
    emb = ui.embed(_title(match, "（決着）"), f"{headline}\n\n{match.status_line}", color)
    emb.add_field(name="最終手札・再起札の公開", value=reveal, inline=False)
    if game.logs:
        emb.add_field(name="終盤のログ", value="\n".join(game.logs[-8:]), inline=False)
    notices = [f"・{match.name_of(r.user_id)}: {n}" for r in match.results for n in r.notices]
    if notices:
        emb.add_field(name="お知らせ", value="\n".join(notices[:6]), inline=False)
    return emb
