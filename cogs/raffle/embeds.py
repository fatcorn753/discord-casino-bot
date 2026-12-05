"""抽選（くじ・ビンゴ）の募集・カード・実況・結果・中止の画面。"""

from collections.abc import Sequence

import discord

from cogs.shared import ui
from domain import bingo
from domain.bingo import BingoStep
from domain.ports import get_catalogs
from domain.ports.contracts import RaffleResult, RaffleView
from domain.raffle import BINGO

SHOWN_ENTRANTS = get_catalogs().economy().raffle.shown_entrants  # 掲示に並べる参加者の数（それ以上は人数だけ）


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
            "締切のあと、この下で球を引いて実況します。**最初に縦・横・斜めのどれか1列を揃えた人**が賞金を総取りします"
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


def bingo_frame_embed(steps: Sequence[BingoStep], shown: int, total: int) -> discord.Embed:
    """実況の1コマ。steps[:shown] まで引いた時点の様子だけを出す（この先の結果は出さない）。"""
    now = steps[:shown]
    latest = now[-1] if now else None
    lines = []
    if latest is not None:
        lines.append(f"## {bingo.ball_label(latest.ball)}")
        lines.append(f"引いた球（{len(now)}個）: {_drawn_text([s.ball for s in now])}")
        if latest.reach and not latest.bingo:
            lines.append(f"🔥 リーチ: {_mentions(list(latest.reach))}")
    else:
        lines.append(f"参加 {total}人。球を混ぜています…")
    if latest is not None and latest.bingo:
        return ui.embed("🎱 ビンゴ！", "\n".join(lines), ui.GOLD)
    return ui.embed("🎱 ビンゴ 抽選中…", "\n".join(lines), ui.INFO)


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
            first = raffle["winners"][0]
            card = raffle["cards"].get(first)
            if card:
                lines += ["", f"<@{first}> のカード", card_text(card, drawn)]
            return ui.embed(title, "\n".join(lines), ui.GOLD)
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
