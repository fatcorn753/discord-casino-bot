"""抽選（くじ・ビンゴ）の募集・カード・実況・結果・中止の画面。"""

from collections.abc import Mapping, Sequence

import discord

from cogs.shared import ui
from domain import bingo
from domain.bingo import BingoStep
from domain.ports import get_catalogs
from domain.ports.contracts import RaffleResult, RaffleView
from domain.raffle import BINGO

SHOWN_ENTRANTS = get_catalogs().economy().raffle.shown_entrants  # 掲示に並べる参加者の数（それ以上は人数だけ）
# 開始の知らせで1通に入れるメンションの数。Discord は allowed_mentions の users が100まで、本文が2,000字まで
# （メンション1つは最大22字ほど）なので、どちらにも余裕のある数にする
MENTIONS_PER_MESSAGE = 50
RESULT_TEXT_LIMIT = 4000  # 結果の embed の説明（上限 4,096 字）に当選カードを並べるときの上限


def _icon(raffle: RaffleView) -> str:
    return "🎱 ビンゴ" if raffle.get("kind") == BINGO else "🎟️ 抽選"


def _mentions(users: Sequence[int]) -> str:
    return " ".join(f"<@{u}>" for u in users[:SHOWN_ENTRANTS]) + (
        f" ほか{len(users) - SHOWN_ENTRANTS}人" if len(users) > SHOWN_ENTRANTS else ""
    )


def raffle_embed(raffle: RaffleView, now: float | None = None) -> discord.Embed:
    entries = raffle["entries"]
    prize = raffle["fee"] * len(entries)
    is_bingo = raffle.get("kind") == BINGO
    lines = [
        f"参加費: **{ui.pelica(raffle['fee'])}**（全員同じ額。押した時点で先に引かれます）",
        f"締切: <t:{int(raffle['closes'])}:R>（<t:{int(raffle['closes'])}:t>）",
        f"参加者: **{len(entries)}人**" + (f"\n{_mentions(entries)}" if entries else ""),
    ]
    if is_bingo:
        lines += [
            f"いまの賞金: **{ui.pelica(prize)}**（集めた参加費の全額）",
            "",
            "参加すると、5×5 のカード（中央は FREE）が1人1枚配られます。「自分のカード」で、いつでも見られます。",
            "締切になると参加者全員に通知し、この下に全員のカードを出して、球を1つずつ引いて実況します。"
            "**最初に縦・横・斜めのどれか1列を揃えた人**が賞金を総取りします"
            "（同じ球で揃った人が複数なら山分け）。",
            "参加者が2人に満たないときは、全員に全額を返します。",
        ]
    else:
        lines += [
            f"いまの賞金: **{ui.pelica(prize)}**（集めた参加費の全額。当選者は1人）",
            "",
            "参加者が2人に満たないときは、全員に全額を返します。",
        ]
    return ui.embed(f"{_icon(raffle)} 参加者募集中！", "\n".join(lines), ui.GOLD)


CELL = 4  # 1マスの幅（枠の内側）。「FREE」と「[17]」がちょうど収まる


def _border(fill: str) -> str:
    return "+" + "+".join(fill * CELL for _ in range(bingo.SIZE)) + "+"


def _row(cells: Sequence[str]) -> str:
    return "|" + "|".join(cells) + "|"


def card_text(card: list[int], drawn: set[int] | None = None) -> str:
    """カードの表（等幅）。ヘッダ・FREE を含む全マスを罫線で囲み、引いた球のマスは [17] のように括弧で目立たせる。

    罫線も印も ASCII に限る。全角の記号や絵文字は、端末やフォントによって幅が変わり、表が崩れるため。
    """
    drawn = drawn or set()
    rows = [_border("-"), _row([f" {c:>2} " for c in bingo.LETTERS]), _border("=")]
    for r in range(bingo.SIZE):
        cells = []
        for c in range(bingo.SIZE):
            n = card[r * bingo.SIZE + c]
            if n == bingo.FREE:
                cells.append("FREE")
            elif n in drawn:
                cells.append(f"[{n}]".rjust(CELL))
            else:
                cells.append(f" {n:>2} ")
        rows += [_row(cells), _border("-")]
    return "```\n" + "\n".join(rows) + "\n```"


def card_embed(card: list[int]) -> discord.Embed:
    return ui.embed(
        "🎫 あなたのビンゴカード",
        card_text(card) + "\n締切のあと、募集の投稿の下で球を引きます。揃ったかは自動で判定します。",
        ui.INFO,
    )


def _drawn_text(balls: Sequence[int]) -> str:
    return " ".join(bingo.ball_label(b) for b in balls)


# 実況の一言。場面ごとに数通り持ち、何球目かで順に選ぶ（乱数を使わないので、テストで決まった文が出る）。
# {ball} は球（B-12 など）、{who} はその場面の人（メンション。実況の投稿は通知しない）、{n} はリーチの人数
SCENE_NORMAL = "normal"  # 誰もリーチしていない
SCENE_REACH = "reach"  # この球で1人がリーチ
SCENE_MULTI_REACH = "multi_reach"  # この球で2人以上が同時にリーチ
SCENE_NEAR = "near"  # 新しいリーチは無いが、リーチの人がいる（ビンゴ直前）
SCENE_BINGO = "bingo"
COMMENTARY: dict[str, tuple[str, ...]] = {
    SCENE_NORMAL: (
        "{ball}！ カードを確かめて。",
        "続いて {ball}。まだ静かな立ち上がり。",
        "{ball} が出ました。どのカードが先に動くか。",
        "{ball}。じわじわ埋まっていきます。",
    ),
    SCENE_REACH: (
        "{ball}！ {who} がリーチ！",
        "{ball} で {who} にリーチがかかった！",
        "来た、{ball}！ {who} リーチ！",
    ),
    SCENE_MULTI_REACH: (
        "{ball}！ {who} が同時にリーチ！ 一気に熱くなってきた！",
        "{ball} で {who} がそろってリーチ！ 誰が抜け出す！？",
    ),
    SCENE_NEAR: (
        "{ball}…… リーチ{n}人、まだ揃わない！",
        "{ball}。リーチの{n}人、息をのむ一球！",
        "{ball}！ 惜しい、まだビンゴは出ない！",
    ),
    SCENE_BINGO: (
        "{ball}！！ {who} ビンゴ！！",
        "決まった、{ball}！ {who} がビンゴ！",
    ),
}


def bingo_scene(steps: Sequence[BingoStep], shown: int) -> str:
    """steps[:shown] まで引いた時点の場面。ビンゴ > 同時リーチ > リーチ > ビンゴ直前 > 通常 の順に見る。"""
    latest = steps[shown - 1]
    if latest.bingo:
        return SCENE_BINGO
    before = set(steps[shown - 2].reach) if shown >= 2 else set()
    new = [u for u in latest.reach if u not in before]
    if len(new) >= 2:
        return SCENE_MULTI_REACH
    if new:
        return SCENE_REACH
    return SCENE_NEAR if latest.reach else SCENE_NORMAL


def commentary(steps: Sequence[BingoStep], shown: int) -> str:
    """steps[:shown] まで引いた時点の実況の一言（shown は 1 以上）。"""
    scene = bingo_scene(steps, shown)
    latest = steps[shown - 1]
    before = set(steps[shown - 2].reach) if shown >= 2 else set()
    who = latest.bingo if scene == SCENE_BINGO else tuple(u for u in latest.reach if u not in before)
    variants = COMMENTARY[scene]
    return variants[(shown - 1) % len(variants)].format(
        ball=bingo.ball_label(latest.ball), who=_mentions(list(who)), n=len(latest.reach)
    )


def bingo_frame_embed(steps: Sequence[BingoStep], shown: int, cards: Mapping[int, list[int]]) -> discord.Embed:
    """実況の1コマ。steps[:shown] まで引いた時点の様子だけを出す（この先の結果は出さない）。"""
    now = steps[:shown]
    latest = now[-1] if now else None
    if latest is None:
        return ui.embed("🎱 ビンゴ 抽選中…", f"参加 {len(cards)}人。球を混ぜています…", ui.INFO)
    drawn = {s.ball for s in now}
    lines = [
        f"## {bingo.ball_label(latest.ball)}",
        f"> {commentary(steps, shown)}",
        f"引いた球（{len(now)}個）: {_drawn_text([s.ball for s in now])}",
    ]
    if latest.bingo:
        return ui.embed("🎱 ビンゴ！", "\n".join(lines), ui.GOLD)
    if latest.reach:
        lines.append(f"🔥 リーチ: {_mentions(list(latest.reach))}")
    near = [u for u, card in cards.items() if bingo.remaining(card, drawn) == 2]
    if near:
        lines.append(f"👀 あと2つ: {_mentions(near)}")
    return ui.embed("🎱 ビンゴ 抽選中…", "\n".join(lines), ui.INFO)


def bingo_start_embed(raffle: RaffleResult, seconds: float) -> discord.Embed:
    """締切の直後に出す、開始の知らせ（本文のメンションで参加者全員に通知する）。"""
    lines = [
        f"参加 **{len(raffle['entries'])}人**・賞金 **{ui.pelica(raffle['prize'])}**",
        "この下に、参加者全員のカードを1人1枚ずつ出します。",
        f"球は **{seconds:g}秒ごとに1つずつ** 引きます。出た数字は各カードで [17] のように開き、"
        "リーチは 🔥、ビンゴは 🎉 が付きます。",
    ]
    return ui.embed("🎱 ビンゴ 開始！", "\n".join(lines), ui.GOLD)


def bingo_card_post_embed(user_id: int, card: list[int], drawn: set[int], step: BingoStep | None) -> discord.Embed:
    """実況中に出す、1人分のカード。step はいま引いた球のあとの様子（引く前は None）。"""
    if step is not None and user_id in step.bingo:
        title, color = "🎫 ビンゴカード 🎉 ビンゴ！", ui.GOLD
    elif step is not None and user_id in step.reach:
        title, color = "🎫 ビンゴカード 🔥 リーチ！", ui.WARN
    else:
        title, color = "🎫 ビンゴカード", ui.INFO
    return ui.embed(title, f"<@{user_id}> のカード\n{card_text(card, drawn)}", color)


def mention_chunks(users: Sequence[int], size: int = MENTIONS_PER_MESSAGE) -> list[list[int]]:
    """メンションを1通に入る数ずつに分ける（参加順のまま）。"""
    return [list(users[i : i + size]) for i in range(0, len(users), size)]


def _with_winner_cards(text: str, raffle: RaffleResult, drawn: set[int]) -> str:
    """結果の文に、当選者全員のカードを参加順に足す。embed の説明に入りきらない分は人数だけ書く。"""
    winners = raffle["winners"]
    for i, uid in enumerate(winners):
        card = raffle["cards"].get(uid)
        if not card:
            continue
        block = f"\n\n<@{uid}> のカード\n{card_text(card, drawn)}"
        if len(text) + len(block) > RESULT_TEXT_LIMIT:
            return text + f"\n\nほか{len(winners) - i}人のカードは省略しました。"
        text += block
    return text


def result_embed(raffle: RaffleResult) -> discord.Embed:
    n = len(raffle["entries"])
    title = f"{_icon(raffle)} 結果発表！"
    if raffle["winners"]:
        if raffle.get("kind") == BINGO:
            steps = raffle["steps"]
            drawn = {s.ball for s in steps}
            lines = [
                f"🎉 ビンゴ: {' '.join(f'<@{u}>' for u in raffle['winners'])}（{len(steps)}球目）",
                f"賞金: **{ui.pelica(raffle['prize'])}**（参加 {n}人 × {ui.pelica(raffle['fee'])}）",
            ]
            if len(raffle["winners"]) > 1:
                lines.append("山分け: " + " / ".join(f"<@{u}> {ui.pelica(a)}" for u, a in raffle["payouts"].items()))
            return ui.embed(title, _with_winner_cards("\n".join(lines), raffle, drawn), ui.GOLD)
        lines = [
            f"🎉 当選: <@{raffle['winners'][0]}>",
            f"賞金: **{ui.pelica(raffle['prize'])}**（参加 {n}人 × {ui.pelica(raffle['fee'])}）",
        ]
        return ui.embed(title, "\n".join(lines), ui.GOLD)
    if n == 0:
        return ui.embed(f"{_icon(raffle)} 終了", "参加者がいなかったので、抽選は行いませんでした。", ui.INFO)
    return ui.embed(
        f"{_icon(raffle)} 終了",
        f"参加者が{n}人だったので、抽選は行わず、全員に{ui.pelica(raffle['fee'])}を返しました。",
        ui.INFO,
    )


def cancelled_embed(raffle: RaffleResult) -> discord.Embed:
    return ui.embed(
        f"{_icon(raffle)} 中止",
        f"抽選は中止されました。参加した{len(raffle['entries'])}人に参加費を返しました。",
        ui.WARN,
    )
