"""すぐ結果が出るゲーム: スロット、ルーレット（短い演出つき）。

結果は最初に決めて **先に精算** し、そのあとで演出を見せる。演出の途中でメッセージが消されたり
通信が失敗したりしても、結果（ペリカの増減）は変わらない。
"""

import asyncio
import random
from collections.abc import Sequence

import discord

from cogs.casino.common import (
    CasinoDeps,
    ReplayView,
    game_title,
    log_display_failure,
    result_color,
    result_lines,
    start_game,
    title_net,
)
from cogs.casino.texts import SIMPLE_STEP_SECONDS as STEP
from cogs.casino.texts import roulette_color_emoji
from cogs.casino.visuals import render_roulette_wheel, render_slot_machine
from cogs.shared import ui
from domain.games import roulette, slot

RNG = random.SystemRandom()  # OS の乱数。結果を予測・再現できない


async def show(
    interaction: discord.Interaction,
    first: discord.Embed,
    frames: list[discord.Embed],
    final: discord.Embed,
    view: ReplayView | None = None,
    game: str = "",
    *,
    first_file: discord.File | None = None,
    frame_files: Sequence[discord.File | None] = (),
    final_file: discord.File | None = None,
) -> None:
    """演出を見せる。表示の失敗（メッセージ削除・通信エラー）は結果に影響しない（精算は済んでいる）ので続行するが、記録は残す。"""
    step = "最初の表示"
    try:
        await ui.send_response_with_file(interaction, embed=first, file=first_file)
        for i, frame in enumerate(frames, start=1):
            await asyncio.sleep(STEP)
            step = f"途中のコマ {i}/{len(frames)}"
            ff = frame_files[i - 1] if i - 1 < len(frame_files) else None
            keep = ff is None and bool(frame.image.url and frame.image.url.startswith("attachment://"))
            await ui.edit_original_with_file(interaction, embed=frame, file=ff, keep_attachment=keep)
        await asyncio.sleep(STEP)
        step = "結果の表示"
        if view is not None:
            view.origin = interaction
            await ui.edit_original_with_file(interaction, embed=final, view=view, file=final_file)
        else:
            await ui.edit_original_with_file(interaction, embed=final, file=final_file)
    except discord.HTTPException as exc:
        log_display_failure(game or "?", step, exc)


def _start(ctx) -> str:
    """最初の表示に添える、演出の変更品（季節演出を含む）の始まりの地の文。"""
    return f"\n{ctx.skin.start_line}" if ctx.skin else ""


# ---------------------------- スロット ---------------------------- #
def _slot_symbols(ctx) -> dict[str, str]:
    """演出の変更品の絵柄の差し替え表（元の絵柄 → 飾りの絵柄）。装備なし・差し替えなしなら空。"""
    return dict(ctx.skin.reel_symbols or {}) if ctx.skin else {}


def _swap_symbols(text: str, table: dict[str, str]) -> str:
    """文中の絵柄を差し替える（見た目だけ。役の判定と配当は、元の絵柄で済んでいる）。"""
    for old, new in table.items():
        text = text.replace(old, new)
    return text


def slot_legend(table: dict[str, str]) -> str:
    """差し替えた絵柄が、元のどの絵柄か（例: 「絵柄: 🥜=🍒 🍢=🍋 … 👑=7️⃣」）。差し替えなしなら空。"""
    pairs = [f"{table[s]}={s}" for s in slot.SYMBOLS if table.get(s, s) != s]
    return "絵柄: " + " ".join(pairs) if pairs else ""


def slot_hit_lines(grid: Sequence[str], table: dict[str, str]) -> list[str]:
    """揃ったラインを1行ずつ。絵柄を差し替えていれば、元の絵柄を添える（例: 「横・上段 👑👑👑（7️⃣）100倍」）。"""
    out = []
    for h in slot.hits(grid):
        shown = table.get(h.symbol, h.symbol)
        origin = f"（{h.symbol}）" if shown != h.symbol else " "
        out.append(f"{h.name} {shown * 3}{origin}{slot.fmt_mult(h.mult)}倍")
    return out


def _with_legend(embed: discord.Embed, legend: str) -> discord.Embed:
    if legend:
        embed.set_footer(text=legend)
    return embed


def _slot_board(grid: tuple[str, ...], stopped: int, table: dict[str, str] | None = None) -> str:
    """3×3 の盤面。左から stopped 列までが止まっていて、残りは回転中（🌀）。table があれば絵柄を差し替える。"""
    table = table or {}
    return "\n".join(
        "┃ " + " ┃ ".join(table.get(cell, cell) if col < stopped else "🌀" for col, cell in enumerate(row)) + " ┃"
        for row in slot.rows(grid)
    )


async def play_slot(interaction: discord.Interaction, deps: CasinoDeps, bet: int):
    ctx = await start_game(interaction, deps, bet, "スロット")
    if ctx is None:
        return
    try:
        grid = slot.spin(RNG)
        payout = int(bet * slot.multiplier(grid))  # 端数は切り捨て
        net = ctx.settle(payout, keep_session=True, tags={"slot_bell"} if slot.has_high_line(grid) else set())
        title = game_title("🎰 スロット", ctx)
        table = _slot_symbols(ctx)
        lines = slot_hit_lines(grid, table)
        legend = slot_legend(table)  # 絵柄を差し替えたら、元の絵柄との対応を、下に小さく出す
        jackpot = ctx.skin.banner if ctx.skin and ctx.skin.banner and slot.is_jackpot(grid) else ""
        body = (
            (jackpot + "\n" if jackpot else "")
            + _slot_board(grid, slot.SIZE, table)
            + f"\n**{_swap_symbols(slot.label(grid), table)}**"
            + ("\n" + "\n".join(lines) if lines else "")
        )
        final = ui.embed(
            f"{title} — {title_net(ctx, net)}",
            result_lines(ctx, payout, net, body),
            result_color(ctx, net, ui.OK if net > 0 else (ui.INFO if net == 0 else ui.ERROR)),
        )
        first_emb = _with_legend(ui.embed(title, _slot_board(grid, 0, table) + _start(ctx), ui.GOLD), legend)
        first_file = ui.attach_embed_image(
            first_emb,
            render_slot_machine(grid, stopped_cols=0, skin=ctx.skin, bet=bet),
            "slot.webp",
        )
        mid_embeds: list[discord.Embed] = []
        mid_files: list[discord.File | None] = []
        for stopped in range(1, slot.SIZE):
            m_emb = _with_legend(ui.embed(title, _slot_board(grid, stopped, table), ui.GOLD), legend)
            mid_embeds.append(m_emb)
            mid_files.append(
                ui.attach_embed_image(
                    m_emb,
                    render_slot_machine(grid, stopped_cols=stopped, skin=ctx.skin, bet=bet),
                    "slot.webp",
                )
            )
        hit_names = {h.name for h in slot.hits(grid)}
        win_idxs = [idxs for line_name, idxs in slot.LINES if line_name in hit_names]
        final_emb = _with_legend(final, legend)
        final_file = ui.attach_embed_image(
            final_emb,
            render_slot_machine(
                grid,
                stopped_cols=slot.SIZE,
                skin=ctx.skin,
                bet=bet,
                net=net + ctx.jackpot_won,
                label=_swap_symbols(slot.label(grid), table),
                winning_lines=win_idxs,
                jackpot=slot.is_jackpot(grid),
            ),
            "slot.webp",
        )
        await show(
            interaction,
            first_emb,
            mid_embeds,
            final_emb,
            ReplayView(
                deps,
                ctx.user_id,
                bet,
                lambda it, b: play_slot(it, deps, b),
                guild_id=ctx.guild_id,
                activity_game="slot",
            ),
            game="スロット",
            first_file=first_file,
            frame_files=mid_files,
            final_file=final_file,
        )
    except Exception:
        ctx.abort()
        raise
    finally:
        ctx.release()


# --------------------------- ルーレット --------------------------- #
async def play_roulette(
    interaction: discord.Interaction, deps: CasinoDeps, bet: int, kind: str, number: int | None = None
) -> None:
    # 賭け方の指定ミスは、賭け金を預かる前に弾く
    if kind == "number" and number is None:
        await ui.reply_error(
            interaction,
            "「ストレート（数字）」を選んだときは、0〜36 の数字も指定してください。",
            title="数字が必要です",
        )
        return
    if kind != "number" and number is not None:
        await ui.reply_error(
            interaction, "数字を指定するのは「ストレート（数字）」のときだけです。", title="数字は不要です"
        )
        return
    ctx = await start_game(interaction, deps, bet, "ルーレット")
    if ctx is None:
        return
    try:
        name = roulette.BETS[kind][0] + (f" {number}" if kind == "number" else "")
        result = roulette.spin(RNG)
        payout = roulette.payout(kind, bet, result, number)
        hit_number = {"roulette_number"} if kind == "number" and payout > 0 else set()
        net = ctx.settle(payout, keep_session=True, rtp_kind=kind, tags=hit_number)
        title, head = game_title("🎡 ルーレット", ctx), f"あなたの賭け: **{name}**\n"
        verdict = "当たり🎉" if payout else "ハズレ"
        color = roulette.color_of(result)
        final = ui.embed(
            f"{title} — {roulette_color_emoji(color)} **{result}**（{color}） {verdict}　{title_net(ctx, net)}",
            result_lines(ctx, payout, net, head.rstrip()),
            result_color(ctx, net, ui.OK if payout else ui.ERROR),
        )
        r_first = ui.embed(title, head + "ボールが回り出した…" + _start(ctx), ui.GOLD)
        spinning = render_roulette_wheel(name, bet, skin=ctx.skin, animated=True)
        r_first_file = ui.attach_embed_image(r_first, spinning, "roulette.webp")
        r_frames = [
            ui.keep_embed_image(
                ui.embed(title, head + f"ボールが跳ねている… `{RNG.randint(0, 36)}`", ui.GOLD), "roulette.webp"
            ),
            ui.keep_embed_image(
                ui.embed(title, head + f"もうすぐ止まる… `{RNG.randint(0, 36)}`", ui.GOLD), "roulette.webp"
            ),
        ]
        r_final_file = ui.attach_embed_image(
            final,
            render_roulette_wheel(name, bet, result=result, won=bool(payout), net=net + ctx.jackpot_won, skin=ctx.skin),
            "roulette.webp",
        )
        await show(
            interaction,
            r_first,
            r_frames,
            final,
            ReplayView(
                deps,
                ctx.user_id,
                bet,
                lambda it, b: play_roulette(it, deps, b, kind, number),
                guild_id=ctx.guild_id,
                activity_game="roulette",
            ),
            game="ルーレット",
            first_file=r_first_file,
            final_file=r_final_file,
        )
    except Exception:
        ctx.abort()
        raise
    finally:
        ctx.release()
