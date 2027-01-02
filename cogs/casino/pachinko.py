"""パチンコ（地下パチンコ風・打ち出し型）。100発を打ち出し、スタートに入った数だけ回転し、当たれば連チャンする。

賭けた時点で結果をすべて決めて先に精算し、演出はあとから見せる（途中でメッセージが消されても結果は変わらない）。
`回数` を指定すると、同じ賭け金で何セットも連続で打つ（合計が残高以内）。演出は短くまとめ、結果は1つの要約で返す。
"""

import asyncio
import logging
import math
import random
from dataclasses import dataclass, replace

import discord

from cogs.casino.common import (
    CasinoDeps,
    ReplayView,
    game_title,
    log_display_failure,
    result_lines,
    start_game,
    title_net,
)
from cogs.casino.texts import (
    PACHINKO_BANNER as BANNER,
)
from cogs.casino.texts import (
    PACHINKO_CHAIN_WAIT as CHAIN_WAIT,
)
from cogs.casino.texts import (
    PACHINKO_CUTIN as CUTIN,
)
from cogs.casino.texts import (
    PACHINKO_EXTRA_SETS as EXTRA_SETS,
)
from cogs.casino.texts import (
    PACHINKO_FLAVOR as FLAVOR,
)
from cogs.casino.texts import (
    PACHINKO_FRAME_BUDGET as FRAME_BUDGET,
)
from cogs.casino.texts import (
    PACHINKO_GRADES as GRADES,
)
from cogs.casino.texts import (
    PACHINKO_LATE_CHUNKS as LATE_CHUNKS,
)
from cogs.casino.texts import (
    PACHINKO_MULTI_SHOWN_MISSES as MULTI_SHOWN_MISSES,
)
from cogs.casino.texts import (
    PACHINKO_NORMAL_WHISPERS as NORMAL_WHISPERS,
)
from cogs.casino.texts import (
    PACHINKO_OMEN_TEXT as OMEN_TEXT,
)
from cogs.casino.texts import (
    PACHINKO_RANKS as RANKS,
)
from cogs.casino.texts import (
    PACHINKO_REVIVE_TEXT as REVIVE_TEXT,
)
from cogs.casino.texts import (
    PACHINKO_SHOWN_MISSES as SHOWN_MISSES,
)
from cogs.casino.texts import (
    PACHINKO_SHOWN_ROUNDS as SHOWN_ROUNDS,
)
from cogs.casino.texts import (
    PACHINKO_SPINNING as SPINNING,
)
from cogs.casino.texts import (
    PACHINKO_STEP_ICON as STEP_ICON,
)
from cogs.casino.texts import (
    PACHINKO_STEP_SECONDS as STEP,
)
from cogs.casino.texts import (
    PACHINKO_STEP_TEXT as STEP_TEXT,
)
from cogs.casino.texts import (
    PACHINKO_STEPS_OF as STEPS_OF,
)
from cogs.casino.texts import (
    PACHINKO_STORIES as STORIES,
)
from cogs.casino.texts import (
    PACHINKO_TITLE as TITLE,
)
from cogs.casino.visuals import render_pachinko_cabinet
from cogs.shared import ui
from domain.games import pachinko, rtplevel

_log = logging.getLogger(__name__)

RNG = random.SystemRandom()
MOOD_COLOR = {
    "normal": ui.DARK,
    "blue": ui.INFO,
    "red": ui.ERROR,
    "gold": ui.GOLD,
    "black": 0x050505,  # ブラックアウト（0 は Discord で「色なし」になるので避ける）
}  # 演出の色合い → 色


@dataclass(frozen=True)
class Frame:
    text: str
    mood: str = "normal"  # 表示の色合い（normal / blue / red / gold / black）
    push: bool = False  # このコマで PUSH ボタンを出して、押されるか時間切れまで待つ


def frame_color(frame: Frame, index: int, skin=None) -> int:
    """コマの色。変更品が色合いごとの色（mood_colors）を持っていれば、コマの番号で順に回して点滅させる。"""
    palette = (skin.mood_colors or {}).get(frame.mood) if skin is not None else None
    if palette:
        return int(palette[index % len(palette)][1:], 16)
    return MOOD_COLOR[frame.mood]


_VARIANT_RNG = random.SystemRandom()  # 別案の選び用。演出の乱数（RNG）とは別なので、当たりと乱数の並びは変わらない


def extra_frames(skin, hook: str) -> list[Frame]:
    """変更品が、その場面（hook）に足すコマ（なければ空）。hook に別案（hook_alt1 …）があれば、本体と別案から1つを選ぶ。"""
    if not skin or not skin.extra_frames:
        return []
    keys = (hook, *(f"{hook}_alt{n}" for n in range(1, 10)))
    options = [skin.extra_frames[k] for k in keys if k in skin.extra_frames]
    return [Frame(text, mood) for text, mood in (_VARIANT_RNG.choice(options) if options else ())]


def push_frames(skin) -> list[Frame]:
    """リーチの出目の直前に足すコマ。最後のコマで PUSH ボタンを出す（押しても押さなくても、出目は決まっている）。"""
    frames = extra_frames(skin, "push")
    if frames:
        frames[-1] = replace(frames[-1], push=True)
    return frames


def banner_for(top: int, skin=None) -> str:
    """当たりの見出し。演出の変更品が見出しを持っていれば、大当たり以上（10倍〜）で、そちらを使う。
    激アツ確変（30倍〜）は、変更品の激アツ用の見出し（banner_big）を使う。なければ、10倍と同じ見出しに、いつもの激アツ見出しを添えて、格差を残す。"""
    if skin is not None and skin.banner and top >= 10:
        if top >= 30:
            return skin.banner_big or f"{skin.banner}\n{BANNER[30]}"
        return skin.banner
    return BANNER.get(top, "")


NUMBER = "①②③④⑤⑥⑦⑧⑨⑩"


def round_text(rounds: tuple) -> str:
    return "・".join(f"{pachinko.ROUND_NAME[r]}{r}倍" for r in rounds)


def rank_of(mult: int) -> str:
    return next(name for floor, name in RANKS if mult >= floor)


def ball_frames(rng: random.Random, rows: int = 3, width: int = 9, balls: int = 100) -> list:
    """玉がクギの間を落ちていく様子（等幅フォントのコードブロック）。"""
    col = width // 2
    out = []
    for r in range(rows):
        lines = []
        for rr in range(rows):
            cells = [("." if (rr + c) % 2 == 0 else " ") for c in range(width)]
            if rr == r:
                cells[col] = "O"
            lines.append(" ".join(cells))
        out.append("```\n" + "\n".join(lines) + f"\n         ▼ START  （{balls}発 打ち出し）\n```")
        col = max(1, min(width - 2, col + rng.choice([-1, 0, 1])))
    return out


def reel_line(a: str, b: str, c: str) -> str:
    return f"┃ {a} ┃ {b} ┃ {c} ┃"


HOLD_SLOTS = 4  # 保留の玉の数。先頭は、いま回っている回転


def hold_row(step: int) -> str:
    """保留（次に回る回転の予約）の表示。予告の段が上がるごとに、2番目から順に色の玉が積み上がる
    （1段目 ⚪🔵⚪⚪ → 2段目 ⚪🔵🔴⚪ → 3段目 ⚪🔵🔴🟡）。前の段の色を残し、どこまで上がったかを見せる。"""
    lit = list(STEP_ICON[: step + 1])
    return "保留: ⚪" + "".join(lit) + "⚪" * (HOLD_SLOTS - 1 - len(lit))


def _text_frame(head: str, reels: tuple, text: str = "", mood: str = "normal") -> Frame:
    return Frame(head + reel_line(*reels) + (f"\n{text}" if text else ""), mood)


@dataclass(frozen=True)
class Staging:
    """見せる演出の格。抽選の omen / tier（当たる確率と統計用）とは別に、表示のためだけに決める。"""

    omen: str  # 予告の色（なしなら ""）
    tier: str  # リーチの格（なしなら ""）


# 外れるリーチ（ガセ）では、プレミアムリーチを出さない（実機の全回転と同じ確定演出）
_CAP_TIER = {pachinko.PREMIUM: pachinko.SUPER}
REVIVE_MIN = 10  # 復活演出を見せる、今回の当たり（1ラウンド目）の出玉の下限


def grade_of(mult: int) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """今回の当たりの出玉に合う、予告の色とリーチの格の候補。"""
    return next((omens, tiers) for floor, omens, tiers in GRADES if mult >= floor)


def staging_for(rng: random.Random, spin: pachinko.SpinInfo) -> Staging:
    """当たりは今回の当たり（1ラウンド目）の出玉に比例した格で、外れるリーチは抽選どおりの格（プレミアムは使わない）で見せる。
    連チャンの継続はこのあとの抽選として見せるので、リーチの時点の演出には混ぜない（まだ起きていないことを先に匂わせない）。"""
    if not spin.hit:
        return Staging(spin.omen, _CAP_TIER.get(spin.tier, spin.tier))
    omens, tiers = grade_of(spin.rounds[0])
    return Staging(rng.choice(omens), rng.choice(tiers))


def _pick(skin, attr: str, default):
    """変更品が文言（attr）を持っていればそれ、なければ既定。持っていても、選ぶ数（長さ）は既定と同じ前提。"""
    return getattr(skin, attr, None) or default


PSEUDO_LINE = "…止まった…？ いや、揺れている…！ **{name} {n}**"


def _pseudo_cycles(
    rng: random.Random, count: int, top_mood: str = "red", name: str = "擬似連", line: str = PSEUDO_LINE
) -> list:
    """擬似連: 止まったように見えて、揺れて、再び回り出す。count 回ぶん。止まったように見えるコマは、3つとも違う絵柄にする。
    合計の回数は先に出さず、「擬似連 2 → 擬似連 3 …」と1段ずつ上げる。2段目からの色は、リーチの格の色（top_mood）にする。"""
    frames = []
    for k in range(1, count + 1):
        mood = "red" if k == 1 else top_mood
        frames.append(
            _text_frame(
                "",
                tuple(rng.sample(pachinko.REEL_SYMBOLS, 3)),
                line.format(name=name, n=k + 1),
                mood,
            )
        )
        frames.append(_text_frame("", (SPINNING,) * 3, "再回転！", mood))
    return frames


def _miss_frame(head: str, reels: tuple, skin) -> Frame:
    """外れの出目。本当の外れと復活の前とで、同じコマにする（文字や色が違うと、復活が先に分かってしまう）。"""
    return _text_frame(head, reels, "…**ハズレ**…" + (f"\n{skin.lose_line}" if skin else ""))


def _revive_frames(
    rng: random.Random, sym: str, full: bool = False, texts=REVIVE_TEXT, head: str = "", skin=None
) -> list:
    """復活演出のコマ: 左右が揃ったまま、3つ目がずれて止まる（外れ）→ セリフ → 再回転（full なら全回転と名乗る）→ （呼び出し側が）出目。"""
    other = rng.choice([x for x in pachinko.REEL_SYMBOLS if x != sym])
    line, sub = rng.choice(texts)
    return [
        *push_frames(skin),  # 外れるリーチと同じく、出目の直前に PUSH を出す
        _miss_frame(head, (sym, sym, other), skin),
        _text_frame("", (sym, sym, other), f"**{line}**", "red"),
        _text_frame(
            "🔥🔥 **復活！全回転！！** 🔥🔥\n" if full else "💥 **復活！！** 💥\n", (SPINNING,) * 3, sub, "gold"
        ),
    ]


def _swap(text: str, table: dict | None) -> str:
    for old, new in (table or {}).items():
        text = text.replace(old, new)
    return text


def pachinko_legend(skin) -> str:
    """差し替えた絵柄が、元のどの絵柄か（例: 「絵柄: 💜=1️⃣ … 🔮=7️⃣ 🌹=🔥」）。差し替えなしなら空。"""
    table = (skin.reel_symbols if skin else None) or {}
    pairs = [f"{table[s]}={s}" for s in dict.fromkeys(pachinko.REEL_SYMBOLS) if table.get(s, s) != s]
    return "絵柄: " + " ".join(pairs) if pairs else ""


def _with_legend(embed: discord.Embed, legend: str) -> discord.Embed:
    if legend:
        embed.set_footer(text=legend)
    return embed


def skin_frames(frames: list, skin) -> list:
    """変更品の絵柄・飾りに差し替えたコマ（見た目だけ。コマの数・順番・乱数は変えない）。
    リールの行（┃ で始まる行）は reel_symbols、それ以外の行は frame_deco で差し替える。装備なしなら、そのまま返す。"""
    if skin is None or not (skin.reel_symbols or skin.frame_deco):
        return frames
    return [
        replace(
            f,
            text="\n".join(
                _swap(line, skin.reel_symbols if line.startswith("┃") else skin.frame_deco)
                for line in f.text.split("\n")
            ),
        )
        for f in frames
    ]


def spin_frames(
    rng: random.Random, spin: pachinko.SpinInfo, label: str = "", staging: Staging | None = None, skin=None
) -> list:
    """回転の演出のコマ（変更品の絵柄・飾りに差し替え済み）。コマの組み立ては _spin_frames。"""
    return skin_frames(_spin_frames(rng, spin, label, staging, skin), skin)


def _spin_frames(
    rng: random.Random, spin: pachinko.SpinInfo, label: str = "", staging: Staging | None = None, skin=None
) -> list:
    """1回転の演出のコマ。予告 → 回転 →（擬似連）→ 左右が止まってリーチ → 発展 → 出目 の順。
    当たりなら3つ揃い、外れるリーチなら最後に3つ目がずれて止まる。どちらも、出目のコマまでは同じ流れで見せる。"""
    staging = staging or staging_for(rng, spin)
    first = spin.rounds[0] if spin.rounds else 0
    omen, tier = staging.omen, staging.tier
    reels = pachinko.pick_reels(first, tier, rng)
    sym = reels[0]
    head = f"**{skin.title_prefix if skin else ''}{label}**\n" if label else ""
    omen_text, step_text = _pick(skin, "omen_text", OMEN_TEXT), _pick(skin, "step_text", STEP_TEXT)
    stories, cutin = _pick(skin, "stories", STORIES), _pick(skin, "cutin", CUTIN)
    whispers, revive_texts = _pick(skin, "whispers", NORMAL_WHISPERS), _pick(skin, "revive_text", REVIVE_TEXT)
    frames = []
    for k in range(STEPS_OF.get(omen, 0)):  # ① 予告のステップアップ: 色が高いほど、段が多い
        mood = ("blue", "red", "gold")[k]
        text = f"**【予告】** {omen_text[omen]}" if k + 1 == STEPS_OF[omen] else f"**【予告】** {step_text[k]}"
        frames.append(Frame((head if k == 0 else "") + hold_row(k) + "\n" + text, mood))
    if omen == "gold" and spin.hit:
        frames += extra_frames(skin, "omen_upgrade")  # 昇格演出は、当たる回転だけ（外れに確定の見た目を出さない）
    frames.append(_text_frame(head if not omen else "", (SPINNING,) * 3, "回転中…"))  # ② 回転
    # リーチなしで、突然3つ揃う「サプライズ当たり」（出玉の小さい当たりだけ）。揃う直前まで、3つとも回っている
    if not tier:
        frames.append(_text_frame("", (SPINNING,) * 3, "…！？ **まさか…**", omen or "normal"))
        frames.append(_text_frame(head, reels, skin.win_line if skin else ""))
        return frames
    mood = {pachinko.NORMAL: "blue", pachinko.SUPER: "red", pachinko.PREMIUM: "gold"}[tier]
    pseudo = rng.choice(pachinko.PSEUDO_COUNTS.get(tier, [0]))
    frames += _pseudo_cycles(
        rng, pseudo, mood, _pick(skin, "pseudo_text", "擬似連"), _pick(skin, "pseudo_line", PSEUDO_LINE)
    )  # ③ 擬似連（あれば）。そのあと、あらためて左右が止まる
    frames.append(_text_frame("", (sym, SPINNING, SPINNING)))
    frames.append(
        _text_frame("", (sym, sym, SPINNING), f"**{_pick(skin, 'reach_text', 'リーチ！')}**", "blue")
    )  # ④ リーチ。ここから出目が決まるまで、左右は変えない
    # 復活は派手なので、今回の当たりが大当たり（10倍）以上のときだけ
    revive = spin.hit and spin.rounds[0] >= REVIVE_MIN and rng.random() < pachinko.REVIVE_CHANCE[tier]
    title, sub = rng.choice(stories[tier])
    if tier == pachinko.NORMAL:
        frames.append(_text_frame(f"{title}\n", (sym, sym, SPINNING), sub, mood))
        if rng.random() < 0.5:
            frames.append(_text_frame("", (sym, sym, SPINNING), rng.choice(whispers), mood))
        if revive:
            frames += _revive_frames(rng, sym, texts=revive_texts, head=head, skin=skin)
    else:
        frames.append(_text_frame(f"{title}\n", (sym, sym, SPINNING), sub, "red"))  # 発展
        if tier == pachinko.PREMIUM:
            frames += extra_frames(skin, "premium_rush")  # 群予告
        if rng.random() < 0.7:  # カットインは、ある回とない回がある
            frames.append(
                _text_frame("🗯️ **カットイン！** 🗯️\n" + rng.choice(cutin[tier]) + "\n", (sym, sym, SPINNING), "", mood)
            )
        if revive:  # スローのあと、いったん外れて、復活する
            frames.append(_text_frame("⚡ スローになった… ⚡\n", (sym, sym, SPINNING), "…ここで決まる…！", mood))
            frames += _revive_frames(rng, sym, tier == pachinko.PREMIUM, revive_texts, head, skin)
        elif tier == pachinko.PREMIUM:
            frames.append(
                _text_frame("🔥🔥 **全回転！！** 🔥🔥\n", (SPINNING,) * 3, "すべての絵柄が光る…！！", "gold")
            )  # 全回転のあとは、すぐ出目
        else:
            frames.append(_text_frame("⚡ スローになった… ⚡\n", (sym, sym, SPINNING), "…ここで決まる…！", mood))
    if not revive:  # 復活は、外れのコマの前で、もう出している
        frames += push_frames(skin)  # PUSH ボタン（当たりでも外れでも出す。ボタンで出目が変わらないようにする）
    if not spin.hit:  # ⑤ 外れ: 3つ目がずれて止まる
        frames.append(_miss_frame(head, reels, skin))
        return frames
    frames.append(
        _text_frame(head, reels, skin.win_line if skin else "")
    )  # ⑤ 出目（3つ揃い）。揃ったら、演出はここで終わる
    return frames


def _size_mood(mult: int) -> str:
    """出玉の大きさに合わせた色合い（小さい当たりを、大きい当たりと同じ金色で飾らない）。"""
    return "gold" if mult >= 30 else ("red" if mult >= 10 else "blue")


def reveal_frames(
    spin: pachinko.SpinInfo, limit: int = SHOWN_ROUNDS, skin=None, rng: random.Random | None = None
) -> list:
    """当たりの宣言 → 連チャン → 終了のまとめ（変更品の飾りに差し替え済み）。組み立ては _reveal_frames。"""
    return skin_frames(_reveal_frames(spin, limit, skin, rng), skin)


def _reveal_frames(
    spin: pachinko.SpinInfo, limit: int = SHOWN_ROUNDS, skin=None, rng: random.Random | None = None
) -> list:
    """演出が終わったあとに出す、当たりの宣言 → 連チャン → 終了のまとめ。
    見ている人はいまのコマしか知らない前提で作る: 続くかどうか・何連になるかは、そのときが来るまで出さない。1ラウンドごとに「継続…？」を挟み、続いたか終わったかを、そのあとで見せる。"""
    rng = rng or RNG
    chain_wait = _pick(skin, "chain_wait", CHAIN_WAIT)
    rounds = spin.rounds
    n, first = len(rounds), rounds[0]
    small = extra_frames(skin, "pre_reveal_small") if first < 10 else []  # 小当たりだけ、短い演出（なければ、いつもの）
    frames = small or extra_frames(skin, "pre_reveal")
    frames += extra_frames(skin, "pre_reveal_big") if first >= 30 else []
    frames.append(Frame(banner_for(first, skin) or "# 🎉 当たり！！ 🎉", _size_mood(first)))
    total = 0
    for k, r in enumerate(rounds[:limit], start=1):
        total += r
        head = "# 🔥 1連目 🔥" if k == 1 else f"# 🔥 継続！ {k}連目 🔥"
        text = f"{head}\n{pachinko.ROUND_NAME[r]}！ 出玉 **+{r}倍**\n累計 **+{total}倍**"
        if k == 5:
            text += "\n🎆 **5連 達成！！** 🎆"
        frames.append(Frame(text, _size_mood(r)))
        frames.append(
            Frame(f"累計 **+{total}倍**\n{rng.choice(chain_wait)}", "red")
        )  # 毎回待つ（待ちの有無で、続くかを先に教えない）
    rest = rounds[limit:]
    size = max(1, math.ceil(len(rest) / LATE_CHUNKS))
    for at in range(0, len(rest), size):  # 上限より先は、何連ぶんかをまとめて見せる（いきなり合計へ飛ばさない）
        chunk = rest[at : at + size]
        total += sum(chunk)
        start, end = limit + at + 1, limit + at + len(chunk)
        span = f"{start}連目" if start == end else f"{start}〜{end}連目"
        gains = "・".join(f"+{r}倍" for r in chunk)
        frames.append(Frame(f"# 🔥 継続！ {span} 🔥\n出玉 **{gains}**\n累計 **+{total}倍**", _size_mood(max(chunk))))
        frames.append(Frame(f"累計 **+{total}倍**\n{rng.choice(chain_wait)}", "red"))
    if n > limit:
        title = "20連 突破！！！" if n >= 20 else ("10連 突破！！" if n >= 10 else f"{n}連チャン！！")
        frames.append(Frame(f"# 🎆🎆 {title} 🎆🎆\n合計 **{n}連**　累計 **+{spin.raw}倍**", "gold"))
    frames.append(
        Frame(
            f"✨ **連チャン終了** ✨\n**{n}連**　出玉 **+{spin.raw}倍**\n{rank_of(spin.raw)}",
            _size_mood(spin.raw),
        )
    )
    return frames


def hit_scene(rng: random.Random, spin: pachinko.SpinInfo, label: str, skin=None) -> list:
    """当たりの1場面: 演出をじっくり → そのあとに当たりを宣言。"""
    return spin_frames(rng, spin, label, skin=skin) + reveal_frames(spin, skin=skin, rng=rng)


def reach_misses(rng: random.Random, spins, limit: int) -> list[tuple[int, pachinko.SpinInfo]]:
    """外れたリーチ（ガセ）のうち、見せるものを limit 回まで選び、(何回転目か, 回転) を回転の順に返す。"""
    misses = [(i, s) for i, s in enumerate(spins, start=1) if s.tier and not s.hit]
    return sorted(rng.sample(misses, min(limit, len(misses))), key=lambda x: x[0])


def single_frames(rng: random.Random, result: pachinko.SetResult, skin=None) -> list:
    """1セットの演出のコマ。当たった回転と、外れたリーチの一部（ガセ）を、予告・リーチ・リールまで同じ流れで見せる。
    リーチが出ても、当たりとは限らない。当たりの宣言は演出のあと。ほかのハズレの回転は数字でまとめる。"""
    frames = [Frame(f, "normal") for f in ball_frames(rng, rows=2, balls=pachinko.BALLS_PER_SET)]
    frames.append(
        Frame(
            f"**{pachinko.BALLS_PER_SET}発** のうち **{result.starts}発** がスタートに入った！\n"
            + ("リールが回り出す…" if result.starts else "…今回は1回も入らなかった…")
        )
    )
    if not result.starts:
        return frames
    hits = pachinko.hit_spins(result.spins)
    scenes: dict[int, list] = {}
    used = len(frames) + 1  # 最後のまとめの分
    for index, spin in hits:  # 当たりを先に、回転の順でコマの上限まで確保する
        scene = hit_scene(rng, spin, f"{index}回転目", skin)
        if scenes and used + len(scene) > FRAME_BUDGET:
            break
        scenes[index] = scene
        used += len(scene)
    shown_hits = len(scenes)
    # 最後の当たりより後ろのガセは見せない（いちばん盛り上がったあとに、外れて終わらせない。省いた当たりとの順番も崩さない）
    last_hit = max(scenes) if scenes else result.starts
    for index, spin in reach_misses(rng, result.spins, SHOWN_MISSES):  # 残りのコマで、ガセを混ぜる
        scene = spin_frames(rng, spin, f"{index}回転目", skin=skin)
        if index > last_hit or used + len(scene) > FRAME_BUDGET:
            continue
        scenes[index] = scene
        used += len(scene)
    previous = 0
    for index in sorted(scenes):
        gap = index - 1 - previous
        if gap > 0:
            frames.append(Frame(f"…{gap}回転 経過…"))
        frames += scenes[index]
        previous = index
    if not hits:
        reach = sum(1 for s in result.spins if s.tier)
        frames.append(
            Frame(
                f"**{result.starts}回転**、すべてハズレ…"
                + (f"\n（リーチが **{reach}回** あったが、外れた）" if reach else "")
            )
        )
        return frames
    more = len(hits) - shown_hits
    if more > 0:
        frames.append(Frame(f"さらに、大当たりが **{more}回**！ 合計 **+{result.mult}倍**", "gold"))
    else:
        frames.append(Frame(f"合計 **+{result.mult}倍**！", _size_mood(result.mult)))
    return frames


def set_line(index: int, result: pachinko.SetResult) -> str:
    mark = NUMBER[index] if index < len(NUMBER) else str(index + 1)
    if not result.mult:
        return f"{mark} 入賞 {result.starts:>2} … ハズレ"
    return f"{mark} 入賞 {result.starts:>2} … 🎉 **{result.chains}連** **+{result.mult}倍**"


def _set_label(i: int, index: int) -> str:
    return f"{NUMBER[i] if i < len(NUMBER) else i + 1} セットの {index}回転目"


def multi_frames(rng: random.Random, results: list, skin=None) -> list:
    """連続投入の演出のコマ。1セットずつ表を伸ばす。**当たったセット**は、表に載せる前に、その当たりの演出をじっくり見せる
    （出玉の大きい順に、コマの上限まで。残りの当たりは表にそのまま載せる）。
    残ったコマで、ハズレのセットの外れたリーチ（ガセ）も、いくつか同じ流れで見せる。"""
    frames = [Frame(f, "normal") for f in ball_frames(rng, rows=2, balls=pachinko.BALLS_PER_SET * len(results))]
    scenes = {}
    used = len(frames) + len(results)  # 表のコマ分を先に確保
    for i in sorted((i for i, r in enumerate(results) if r.mult), key=lambda i: -results[i].mult):
        hit_index, spin = pachinko.hit_spins(results[i].spins)[0]
        scene = hit_scene(rng, spin, _set_label(i, hit_index), skin)
        if scenes and used + len(scene) > FRAME_BUDGET:
            continue
        scenes[i] = scene
        used += len(scene)
    candidates = [(i, m) for i, r in enumerate(results) if not r.mult for m in reach_misses(rng, r.spins, 1)]
    for i, (index, spin) in sorted(rng.sample(candidates, min(MULTI_SHOWN_MISSES, len(candidates)))):
        scene = spin_frames(rng, spin, _set_label(i, index), skin=skin)
        if used + len(scene) > FRAME_BUDGET:
            continue
        scenes[i] = scene
        used += len(scene)
    lines = []
    for i, r in enumerate(results):
        if i in scenes:
            frames += scenes[i]
        lines.append(set_line(i, r))
        table = "\n".join(lines) + (f"\n… あと {len(results) - i - 1} セット" if i + 1 < len(results) else "")
        frames.append(Frame(table, "gold" if r.mult >= 10 else "normal"))
    return frames


def top_round(results: list) -> int:
    """当たったラウンドのうち、いちばん大きい出玉の倍数（当たりがなければ 0）。"""
    return max((x for r in results for s in r.spins for x in s.rounds), default=0)


def result_reels(frames: list, top: int, skin=None) -> tuple[str, str, str]:
    """結果の絵に見せる出目（スキンの絵柄に差し替え済み）。

    10倍・30倍は絵柄が決まっている。小当たりとハズレは、演出で最後に止まった出目に合わせる（文と絵を食い違わせない）。
    """
    table = (skin.reel_symbols if skin else None) or {}
    if top >= 10:
        symbol = pachinko.pick_reels(top, "", random.Random(0))[0]
        return (table.get(symbol, symbol),) * 3
    for frame in reversed(frames):
        for line in reversed(frame.text.split("\n")):
            cells = [c.strip() for c in line.strip("┃ ").split("┃")]
            if not line.startswith("┃") or len(cells) != 3 or SPINNING in cells:
                continue
            if (len(set(cells)) == 1) == (top > 0):
                return cells[0], cells[1], cells[2]
    plain = (pachinko.SMALL[0],) * 3 if top else ("4️⃣", "2️⃣", "7️⃣")  # 演出で出目を見せなかったとき
    return table.get(plain[0], plain[0]), table.get(plain[1], plain[1]), table.get(plain[2], plain[2])


def flavor_text(top: int) -> str:
    """結果の一言。いちばん大きいラウンドで決まる。"""
    key = "激アツ確変" if top >= 30 else ("大当たり" if top >= 10 else ("小当たり" if top else "ハズレ"))
    return FLAVOR[key]


def result_body(ctx, results: list, payout: int, net: int) -> str:
    best = max(results, key=lambda r: r.mult)
    top = top_round(results)
    lines = []
    if len(results) == 1:
        r = results[0]
        rounds = tuple(x for s in r.spins for x in s.rounds)
        hit_line = (
            f"大当たり **{r.chains}連**（{round_text(rounds)}）　出玉 **+{r.mult}倍**" if r.mult else "**ハズレ**"
        )
        lines += [
            banner_for(top, ctx.skin),
            f"スタート入賞 **{r.starts} / {pachinko.BALLS_PER_SET}発**",
            hit_line,
        ]
        if (
            ctx.skin is None
        ):  # 変更品の装備中は、いつもの一言を出さない（変更品の勝ち負けの一言が、結果の数字の前に出る）
            lines.append(flavor_text(top))
    else:
        lines += [banner_for(top, ctx.skin)]
        lines += [set_line(i, r) for i, r in enumerate(results)]
        wins = sum(1 for r in results if r.mult)
        lines += [
            "",
            f"{len(results)}セット（{pachinko.BALLS_PER_SET * len(results)}発）で 当たり **{wins}回**　最大 **+{best.mult}倍**",
        ]
    lines += ["", result_lines(ctx, payout, net)]
    return "\n".join(x for x in lines if x is not None)


PUSH_SECONDS = 5  # PUSH ボタンを待つ長さ。押さなくても、時間が来たら先へ進む
PUSH_MAX = 3  # 1回の遊びで PUSH を待つ回数の上限（それより後の PUSH のコマは、ボタンなしで流す）


def _pushed_embed(ctx, head: str, index: int) -> discord.Embed | None:
    """PUSH を押したときに出すコマ（変更品の pushed の先頭。なければ、押してもコマは変えない）。"""
    frames = skin_frames(extra_frames(ctx.skin, "pushed")[:1], ctx.skin)
    if not frames:
        return None
    embed = ui.embed(game_title(TITLE, ctx), head + frames[0].text, frame_color(frames[0], index, ctx.skin))
    return _with_legend(embed, pachinko_legend(ctx.skin))


class PushView(ui.OwnerView):
    """リーチの PUSH ボタン。押した本人の画面がすぐ変わるだけで、出目はもう決まっている。"""

    def __init__(self, user_id: int, pushed: discord.Embed | None):
        super().__init__(user_id, timeout=PUSH_SECONDS + 30, owner_message="PUSH できるのは、回している本人だけです。")
        self.pushed = pushed
        self.pressed = False

    @discord.ui.button(label="👇 PUSH！！", style=discord.ButtonStyle.danger)
    async def push(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.pressed = True
        if self.pushed is not None:
            await ui.safe_edit_message(interaction, embed=ui.keep_embed_image(self.pushed, "pachinko.webp"), view=None)
        else:
            await ui.safe_edit_message(interaction, view=None)
        self.stop()

    async def wait_press(self, tick: float = 0.25) -> bool:
        """押されるか、PUSH_SECONDS 経つまで待つ。押されたら True。"""
        for _ in range(int(PUSH_SECONDS / tick)):
            if self.pressed:
                break
            await asyncio.sleep(tick)
        self.stop()
        return self.pressed


class PachinkoView(ReplayView):
    """結果の下のボタン: もう一度・倍にして・×5連続（または×10連続）。"""

    def __init__(
        self,
        deps: CasinoDeps,
        user_id: int,
        per_bet: int,
        sets: int,
        replay,
        timeout: float = 90,
        *,
        guild_id: int | None = None,
    ):
        super().__init__(deps, user_id, per_bet * sets, replay, timeout, guild_id=guild_id, activity_game="pachinko")
        self.per_bet, self.sets = per_bet, sets
        if sets > 1:
            self.double_bet = max(per_bet, self.double_bet // sets) * sets
            self._refresh_labels()
        extra = next((n for n in EXTRA_SETS if n > sets), None)
        if extra is not None:
            button = discord.ui.Button(
                label=f"🎰 ×{extra}連続（{per_bet * extra:,}）",
                style=discord.ButtonStyle.success,
                disabled=not self._can_afford(per_bet * extra),
            )
            button.callback = self._make_extra(extra)
            self.add_item(button)

    def _make_extra(self, n: int):
        async def callback(interaction: discord.Interaction):
            await play_pachinko(interaction, self.deps, self.per_bet, n)

        return callback


async def play_pachinko(interaction: discord.Interaction, deps: CasinoDeps, bet: int, sets: int = 1):
    """bet は1セットあたりの賭け金。合計（bet × sets）が、そのまま賭け金になる（残高が足りなければ始まらない）。"""
    sets = max(1, min(int(sets), pachinko.MAX_SETS))
    total = bet * sets
    ctx = await start_game(interaction, deps, total, "パチンコ")
    if ctx is None:
        return
    try:
        results = [pachinko.roll_set(RNG) for _ in range(sets)]
        level = ctx.casino.rtp_level(ctx.guild_id, "パチンコ")  # 還元率レベルは、セットごとに勝ち分へかける
        raw = [bet * r.mult for r in results]
        adjusted = [rtplevel.adjust("パチンコ", level, bet, p) for p in raw]
        ctx.rtp_shift = sum(adjusted) - sum(raw)
        net = ctx.settle(
            sum(adjusted),
            keep_session=True,
            rtp_done=True,
            tags={"pachinko_chain3"} if any(r.chains >= 3 for r in results) else set(),
            event_payouts=tuple((bet, p) for p in adjusted),
        )
        for r in results:
            try:  # 統計用の記録。失敗しても、結果には影響させない
                ctx.casino.record_pachinko_set(ctx.guild_id, ctx.user_id, bet, pachinko.BALLS_PER_SET, r)
            except Exception as exc:
                _log.warning(f"パチンコの記録に失敗: {exc!r}")
        top = top_round(results)
        body = result_body(ctx, results, sum(raw), net)
        color = ui.GOLD if top >= 10 or ctx.jackpot_won else (ui.OK if net > 0 else ui.ERROR)
        head = f"賭け金: **{ui.pelica(bet)}**" + (f" × {sets}セット" if sets > 1 else "") + "\n"
        frames = single_frames(RNG, results[0], ctx.skin) if sets == 1 else multi_frames(RNG, results, ctx.skin)
        legend = pachinko_legend(ctx.skin)  # 変更品の絵柄が、元のどれか（全コマの下に出す）
        step = "最初の表示"
        try:
            launch_emb = _with_legend(
                ui.embed(
                    game_title(TITLE, ctx),
                    head + "玉を弾く…ざわ… ざわ…" + (f"\n{ctx.skin.start_line}" if ctx.skin else ""),
                    ui.DARK,
                ),
                legend,
            )
            launch_file = ui.attach_embed_image(
                launch_emb,
                await ui.render_off_loop(
                    render_pachinko_cabinet, stage="launch", bet=bet, sets=sets, skin=ctx.skin, animated=True
                ),
                "pachinko.webp",
            )
            await ui.send_response_with_file(interaction, embed=launch_emb, file=launch_file)
            pushes = 0  # PUSH で待った回数（連続のセットで待ちすぎないように、PUSH_MAX まで）
            for i, frame in enumerate(frames, start=1):
                await asyncio.sleep(STEP)
                step = f"途中のコマ {i}/{len(frames)}"
                waits = pushes < PUSH_MAX and frame.push
                push = PushView(ctx.user_id, _pushed_embed(ctx, head, i)) if waits else None
                pushes += waits
                f_emb = _with_legend(
                    ui.embed(game_title(TITLE, ctx), head + frame.text, frame_color(frame, i, ctx.skin)), legend
                )
                if waits:
                    pf = ui.attach_embed_image(
                        f_emb,
                        await ui.render_off_loop(
                            render_pachinko_cabinet, stage="push", bet=bet, sets=sets, skin=ctx.skin, animated=True
                        ),
                        "pachinko.webp",
                    )
                else:
                    ui.keep_embed_image(f_emb, "pachinko.webp")
                    pf = None
                await ui.edit_original_with_file(
                    interaction, embed=f_emb, view=push, file=pf, keep_attachment=pf is None
                )
                if push is not None:
                    await push.wait_press()
            await asyncio.sleep(STEP)
            step = "結果の表示"
            view = PachinkoView(
                deps,
                ctx.user_id,
                bet,
                sets,
                lambda it, b: play_pachinko(it, deps, b // sets, sets),
                guild_id=ctx.guild_id,
            )
            view.origin = interaction
            max_chains = max((r.chains for r in results), default=0)
            res_emb = _with_legend(ui.embed(f"{game_title(TITLE, ctx)} — {title_net(ctx, net)}", body, color), legend)
            res_file = ui.attach_embed_image(
                res_emb,
                render_pachinko_cabinet(
                    stage="result",
                    bet=bet,
                    sets=sets,
                    top_mult=top,
                    chains=max_chains,
                    net=net + ctx.jackpot_won,
                    reels=result_reels(frames, top, ctx.skin),
                    skin=ctx.skin,
                ),
                "pachinko.webp",
            )
            await ui.edit_original_with_file(interaction, embed=res_emb, view=view, file=res_file)
        except discord.HTTPException as exc:
            log_display_failure("パチンコ", step, exc)  # 表示に失敗しても、精算は済んでいる
    except Exception:
        ctx.abort()
        raise
    finally:
        ctx.release()
