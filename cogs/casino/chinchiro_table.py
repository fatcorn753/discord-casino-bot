"""チンチロの卓（`/カジノ チンチロ卓`）の Discord の投稿。卓の進め方は cogs/casino/chinchiro_engine.py。

投稿は、卓の状態が変わるたびに書き換える（卓の listeners に登録する）。ボタンは、押した人の操作を卓に渡すだけ。
"""

import logging

import discord

from cogs.casino import chinchiro_engine as engine
from cogs.casino.chinchiro import roll_comment
from cogs.casino.chinchiro_engine import ChinchiroTable
from cogs.casino.common import BeginFailure, CasinoDeps, jackpot_line, signed, start_game
from cogs.casino.texts import CHINCHIRO_TITLE, skin_dice_text
from cogs.casino.visuals import render_chinchiro_table
from cogs.shared import ui
from domain.games import chinchiro as rules

_log = logging.getLogger(__name__)

LEADER_MARK = "👑"


def _call(table: ChinchiroTable) -> str:
    """直前の出目への実況。出目だけでなく、何回目か・いま誰が最強か・残りの人数に合わせて変える。

    変更品に話者つきの実況があるときは、それがサイコロの行に出るので、ここは空。飾り（🔔 など）だけの変更品や、季節演出なら、これも出る。
    """
    skin = table.skin
    if table.last_thrown is None or (skin is not None and skin.roll_speaker):
        return ""
    uid, hand = table.last_thrown
    who = table.name_of(uid)
    n = len(table.rolls.get(uid, []))  # この人の、いまが何回目か
    if hand.kind == rules.MENASHI:
        if not table.is_done(uid):
            line = "まだだ…！ まだ2回ある…！" if n == 1 else "あと1回…！ 頼む…！"
        else:
            line = "目なし…確定…！ ククク…終わった…"
        return f"{who}「{line}」"
    if hand.kind == rules.HIFUMI:
        return f"{who}「ヒフミ…！！ 最悪だ…地獄…！」"
    leaders = table.leaders
    rivals = [u for u in table.seats if u != uid and table.is_done(u)]  # もう役が決まっている、ほかの人
    waiting = sum(1 for u in table.seats if not table.is_done(u))  # まだ決まっていない人
    if not rivals:
        line = "ざわ…ざわ…これが基準になる…！" if hand.kind != rules.PINZORO else "ピンゾロ…！！ 最初から場が凍る…！"
    elif leaders == [uid]:
        if hand.kind == rules.PINZORO:
            line = "ピンゾロ…！！ もう誰にも負けない…！"
        elif waiting:
            line = f"トップに立った…！ だがまだ{waiting}人いる…ざわ…ざわ…"
        else:
            line = "逃げ切った…！ ククク…"
    elif uid in leaders:
        line = "並んだ…！ 山分けか…？"
    else:
        top = table.name_of(leaders[0])
        line = f"{top}には届かない…！ 厳しい…" if waiting else f"{top}に負けた…！ ざわ……"
    if n >= 2 and hand.kind != rules.PINZORO:
        line = f"{n}回目でやっと…！ " + line
    return f"{who}「{line}」"


TITLE = f"{CHINCHIRO_TITLE}の卓"


def _title(table: ChinchiroTable, suffix: str = "") -> str:
    """卓の見出し。卓を立てた人の演出の変更品があれば、飾りが先頭に付く。"""
    return (table.skin.title_prefix if table.skin else "") + TITLE + suffix


def _hand_line(rolls: engine.Rolls, skin=None) -> str:
    """振った目を1行で（目なしの振り直しも並べる）。変更品があれば、サイコロの飾りと実況が付く。"""
    return " → ".join(f"{skin_dice_text(dice, skin)} **{hand.name}**{roll_comment(skin, hand)}" for dice, hand in rolls)


def _skin_line(table: ChinchiroTable, r: engine.SeatResult, best_kind: str) -> str:
    """精算した席への、変更品の一言（役の文があればそれ、なければ勝ち負けの一言）。引き分け（損益なし）は、なし。"""
    skin = table.skin
    if skin is None or r.net == 0:
        return ""
    kind = r.rolls[-1][1].kind
    if r.net > 0:
        return (skin.role_win or {}).get(kind) or skin.win_line
    key = rules.HIFUMI if kind == rules.HIFUMI else best_kind  # 負けは、自分のヒフミか、勝った人の役
    return (skin.role_lose or {}).get(key) or skin.lose_line


def _pot_text(table: ChinchiroTable) -> str:
    return f"賭け金: **{ui.pelica(table.bet)}**（全員同じ）　場代: 合計の{int(rules.TABLE_RAKE * 100)}%"


# --------------------------- 表示 --------------------------- #
def lobby_embed(table: ChinchiroTable) -> discord.Embed:
    names = "\n".join(f"🪑 {table.name_of(uid)}" for uid in table.seats) or "（まだ誰もいません）"
    start = f"{table.skin.start_line}\n\n" if table.skin else ""
    return ui.embed(
        _title(table),
        f"{start}{_pot_text(table)}　席: **{len(table.seats)}/{engine.MAX_SEATS}**\n"
        f"締切: <t:{int(table.closes_at)}:R>（卓を立てた人は「▶️ 始める」で早く始められます）\n\n"
        f"{names}\n\n全員が振って、**いちばん強い役の人が総取り**します（並んだら山分け）。"
        f"{engine.MIN_SEATS}人から遊べます。",
        ui.DARK,
    )


def rolling_embed(table: ChinchiroTable) -> discord.Embed:
    """振る順に1人ずつ、1回ずつ。いま振っている人は「カラカラ…」、番が来ていない人は「順番待ち」。"""
    lines = []
    current = table.current_uid
    leaders = table.leaders
    for n, uid in enumerate(table.order, 1):
        rolls = table.rolls.get(uid) or []
        parts = [_hand_line(rolls, table.skin)] if rolls else []
        if uid == table.rolling_uid:
            parts.append(f"{skin_dice_text([engine.RNG.randint(1, 6) for _ in range(3)], table.skin)}　カラカラカラ…")
        elif uid == current:
            parts.append(f"🎲 {len(rolls) + 1}回目を振る番" + ("（目が出るまで、最大3回）" if not rolls else ""))
        elif not rolls:
            parts.append("…順番待ち")
        mark = LEADER_MARK if uid in leaders else ("▶" if uid == current else "　")
        lines.append(f"{mark} {n}. **{table.name_of(uid)}**　{' → '.join(parts)}")
    if leaders:
        names = "・".join(f"**{table.name_of(u)}**" for u in leaders)
        top = f"{LEADER_MARK} いまの最強: {names}（{table.rolls[leaders[0]][-1][1].name}）\n"
    else:
        top = ""
    turn = ""
    if current is not None:
        turn = (
            f"**{table.name_of(current)}** の番です。「🎲 振る」を1回ずつ押してください"
            f"（{engine.ROLL_SECONDS}秒放置すると自動で振ります）。"
        )
    tail = "\n".join(x for x in (top.rstrip("\n"), _call(table), turn) if x)
    return ui.embed(
        _title(table),
        f"{_pot_text(table)}　{len(table.seats)}人　振る順はランダムです\n\n" + "\n".join(lines) + f"\n\n{tail}",
        ui.DARK,
    )


def result_embed(table: ChinchiroTable) -> discord.Embed:
    lines = []
    best_kind = next((r.rolls[-1][1].kind for r in table.results if r.best), rules.MENASHI)
    for r in table.results:
        mark = "👑" if r.best else "　"
        said = _skin_line(table, r, best_kind)
        extra = (f"\n　{said}" if said else "") + "".join(f"\n　{n}" for n in r.notices)
        lines.append(f"{mark} **{r.name}**　**{signed(r.net)}ペリカ**\n　{_hand_line(r.rolls, table.skin)}{extra}")
    winners = [r.name for r in table.results if r.best]
    if len(winners) == len(table.results):
        head = "全員が同じ強さで、引き分け（ノーカン！）。賭け金は全額戻りました。"
    elif len(winners) == 1:
        head = f"👑 **{winners[0]}** の総取り！"
    else:
        head = f"👑 {'・'.join(f'**{w}**' for w in winners)} の山分け！"
    tail = "\n".join(_jackpot_lines(table.seats.values()))
    call = _call(table)  # 最後の1振りへの実況（最後の人の出目は、そのまま決着に進むので、ここで見せる）
    top = "\n".join(x for x in (head, call) if x)
    body = f"{_pot_text(table)}　{len(table.results)}人\n\n{top}\n\n" + "\n\n".join(lines)
    return ui.embed(_title(table, " — 決着"), (body + "\n\n" + tail).rstrip(), ui.GOLD)


def table_embed(table: ChinchiroTable) -> discord.Embed:
    """いまの段階の投稿。"""
    if table.phase == engine.LOBBY:
        return lobby_embed(table)
    if table.phase == engine.ROLLING:
        return rolling_embed(table)
    if table.phase == engine.DONE:
        return result_embed(table)
    if table.phase == engine.FOLDED:
        text = f"{engine.MIN_SEATS}人そろわなかったので、卓をたたみました（賭け金は全額返しました）。"
        return ui.embed(_title(table), text, ui.INFO)
    return ui.error_embed("卓の精算に失敗しました", "精算前の賭け金は、全額返しました。")


def _jackpot_lines(seats) -> list[str]:
    lines = [
        f"# 💰 共有ジャックポット！！ 💰\n**{c.name}** が **+{ui.pelica(c.jackpot_won)}** を総取り！"
        for c in seats
        if c.jackpot_won
    ]
    pools = [c.jackpot_pool for c in seats if c.jackpot_pool]
    if pools and not lines:
        lines.append(jackpot_line(pools[-1]))
    return lines


async def _say(interaction: discord.Interaction, text: str) -> None:
    """本人だけに一言（応答済みなら followup で）。"""
    await ui.reply_text(interaction, text, ephemeral=True)


def _table_bytes(table: ChinchiroTable) -> bytes | None:
    if table.phase == engine.ROLLING:
        leaders = set(table.leaders)
        seats_payload = [
            {
                "name": table.name_of(uid),
                "dice": table.rolls[uid][-1][0] if table.rolls.get(uid) else None,
                "hand_name": table.rolls[uid][-1][1].name if table.rolls.get(uid) else "順番待ち",
                "best": uid in leaders,
                "net": None,
            }
            for uid in table.order
        ]
        last_dice = None
        if table.last_thrown is not None:
            l_uid = table.last_thrown[0]
            if table.rolls.get(l_uid):
                last_dice = table.rolls[l_uid][-1][0]
        return render_chinchiro_table(
            table.bet,
            seats_payload,
            last_dice=last_dice,
            headline="サイコロ勝負中",
            skin=table.skin,
            rolling=(last_dice is None),
            animated=(last_dice is None),
        )
    if table.phase == engine.DONE and table.results:
        seats_payload = [
            {
                "name": r.name,
                "dice": r.rolls[-1][0] if r.rolls else None,
                "hand_name": r.rolls[-1][1].name if r.rolls else "目なし",
                "best": r.best,
                "net": r.net,
            }
            for r in table.results
        ]
        winners = [r.name for r in table.results if r.best]
        head = "引き分け" if len(winners) == len(table.results) else f"{'・'.join(winners)} 勝利"
        jp_winner = next((c for c in table.seats.values() if c.jackpot_won), None)
        jp_line = f"JACKPOT! {jp_winner.name} +{jp_winner.jackpot_won:,} ペリカ" if jp_winner else ""
        last_dice = table.results[0].rolls[-1][0] if table.results[0].rolls else None
        return render_chinchiro_table(
            table.bet,
            seats_payload,
            last_dice=last_dice,
            headline=head,
            jackpot_line=jp_line,
            skin=table.skin,
        )
    return None


class TablePost:
    """卓の Discord の投稿。卓が変わるたびに、いまの段階の投稿とボタンに書き換える。"""

    def __init__(self, table: ChinchiroTable):
        self.table = table
        self.message: discord.Message | None = None
        self.lobby = TableView(table)
        self.rolling: RollView | None = None
        self._last_img: bytes | None = None

    def view(self) -> discord.ui.View | None:
        if self.table.phase == engine.LOBBY:
            return self.lobby
        self.lobby.stop()
        if self.table.phase == engine.ROLLING:
            if self.rolling is None:
                self.rolling = RollView(self.table)
            self.rolling.sync_label()
            return self.rolling
        if self.rolling is not None:
            self.rolling.stop()
        return None

    async def __call__(self, table: ChinchiroTable) -> None:
        if self.message is None:
            return
        try:
            emb = table_embed(table)
            img_bytes = _table_bytes(table)
            if img_bytes is not None and img_bytes == self._last_img:
                ui.keep_embed_image(emb, "chinchiro_table.webp")
                tfile = None
                keep = True
            else:
                self._last_img = img_bytes
                tfile = ui.attach_embed_image(emb, img_bytes, "chinchiro_table.webp")
                keep = False
            await ui.edit_message_with_file(self.message, embed=emb, view=self.view(), file=tfile, keep_attachment=keep)
        except discord.HTTPException as exc:  # 投稿を消されていても、精算はそのまま進める
            _log.warning("チンチロの卓の表示に失敗: %r", exc)


class TableView(discord.ui.View):
    """座る前の投稿のボタン。座る・立つ・始める（始めるは卓を立てた人だけ）。投稿の書き換えは TablePost。"""

    def __init__(self, table: ChinchiroTable):
        super().__init__(timeout=table.join_seconds + 30)
        self.table = table

    @discord.ui.button(label="🪑 座る", style=discord.ButtonStyle.success)
    async def sit(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        name = getattr(interaction.user, "display_name", "") or ""
        reason = await self.table.sit(interaction.user.id, name)
        if isinstance(reason, BeginFailure):
            await ui.reply_error(interaction, reason.text, title=reason.title)
        elif reason:
            await _say(interaction, reason)

    @discord.ui.button(label="🚪 立つ", style=discord.ButtonStyle.secondary)
    async def leave(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        if not await self.table.stand(interaction.user.id):
            await _say(interaction, "座っていないか、もう始まっています。")

    @discord.ui.button(label="▶️ 始める", style=discord.ButtonStyle.danger)
    async def begin(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.table.host_id:
            return await _say(interaction, "始められるのは、卓を立てた人だけです。")
        await interaction.response.defer()
        await self.table.play()


class RollView(discord.ui.View):
    """勝負中の投稿のボタン。振る順の人が、自分の番に振る。"""

    def __init__(self, table: ChinchiroTable):
        super().__init__(timeout=engine.ROLL_SECONDS * engine.MAX_SEATS + 30)  # 全員が持ち時間を使い切っても足りる
        self.table = table

    def sync_label(self) -> None:
        """ボタンに、いま振る番の人の何回目かを出す。"""
        current = self.table.current_uid
        n = len(self.table.rolls.get(current, [])) + 1 if current is not None else 1
        self.roll.label = f"🎲 {n}回目を振る"

    @discord.ui.button(label="🎲 振る", style=discord.ButtonStyle.success)
    async def roll(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        reason = await self.table.roll(interaction.user.id)
        if reason:
            await _say(interaction, reason)


async def open_table(
    interaction: discord.Interaction, deps: CasinoDeps, bet: int, join_seconds: int | None = None
) -> ChinchiroTable | None:
    """卓を立て、立てた人が最初の席に座る。締切（join_seconds 秒後）で自動的に始める。"""
    if join_seconds not in engine.JOIN_CHOICES:  # 選ばない・選べない値なら、いつもの長さ
        join_seconds = engine.JOIN_SECONDS
    closes_at = deps.casino.clock.now().timestamp() + join_seconds
    ctx = await start_game(interaction, deps, bet, engine.GAME)
    if ctx is None:
        return None
    table = ChinchiroTable(deps, ctx.guild_id, bet, interaction.user.id, closes_at, join_seconds)
    table.seat_host(ctx)
    post = TablePost(table)
    try:
        await ui.send_pre_edited(interaction, embed=lobby_embed(table), view=post.lobby)
        post.message = await interaction.original_response()
    except Exception:
        ctx.abort()
        raise
    table.listeners.append(post)
    engine.register(table, interaction.channel_id or 0)
    table.schedule_start()
    return table
