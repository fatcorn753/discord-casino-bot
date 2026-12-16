"""ゲーム演出の変更品（スキン）の見た目。装備すると、結果画面のタイトル・飾り・地の文が変わる。

勝率・配当・演出のコマの数は変えない。どのゲームに効くかは games で決める。商品そのものは domain/shop.py。
季節演出（seasons）は、期間中だけ、変更品を装備していない人の見た目になる（装備している人は、装備が優先）。
"""

import datetime
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from domain import shop
from domain.ports import get_catalogs
from domain.ports.catalog_types.shop import SkinContract

CHINCHIRO, PACHINKO, BLACKJACK = "チンチロ", "パチンコ", "ブラックジャック"


@dataclass(frozen=True)
class Skin:
    item_id: str
    games: tuple[str, ...]  # 効くゲーム
    title_prefix: str  # 見出しの先頭に付ける飾り
    start_line: str  # ゲームの始まりの地の文
    win_line: str  # 勝ったときの一言
    lose_line: str  # 負けたときの一言
    dice_mark: str = ""  # チンチロ: サイコロ1つごとに付ける飾り
    dice_mark_once: bool = (
        False  # チンチロ: 飾りを最左のサイコロだけに付ける（色の玉でない飾りは、全部に付けると見づらい）
    )
    role_win: dict | None = (
        None  # チンチロ: 自分の役ごとの、勝ったときの地の文（なければ、いつもの文）。hifumi は親のヒフミで勝ったときの文
    )
    role_lose: dict | None = None  # チンチロ: 負けたときの地の文（親の役、または自分のヒフミで引く）
    roll_speaker: str = ""  # チンチロ: 1回振るごとに役名を囁く話者名（例: 黒服）
    roll_mark: str = ""  # チンチロ: 1回振るごとに末尾へ添える飾り記号
    banner: str = ""  # パチンコ・ブラックジャック・スロット: 大当たり以上（ブラックジャックは勝ち）の見出し（なければ、いつもの見出し）
    banner_big: str = (
        ""  # パチンコ: 激アツ確変（30倍〜）の見出し（なければ、banner のあとにいつもの激アツ見出しを添える）
    )
    reel_symbols: dict | None = (
        None  # パチンコ・スロット: リールの絵柄の差し替え（元の絵柄 → 飾りの絵柄。パチンコは回転中の 🌀 も含む）
    )
    frame_deco: dict | None = None  # パチンコ: リール以外の演出の飾り絵文字の差し替え（元 → 飾り）
    # パチンコの演出の文言の差し替え。どれも、既定と同じ長さ（本数）にする（乱数で選ぶ数が変わらないように）。なければ、いつもの文
    stories: dict | None = None  # リーチの格（normal / super / premium）→ [(演出名, 一言), ...]
    omen_text: dict | None = None  # 予告の色（blue / red / gold）→ 文
    step_text: tuple[str, ...] | None = None  # 予告のステップアップの文（青・赤・金の順）
    cutin: dict | None = None  # カットインの台詞（super / premium）→ [台詞, ...]
    whispers: tuple[str, ...] | None = None  # 弱いリーチのささやき
    revive_text: tuple[tuple[str, str], ...] | None = None  # 復活の（台詞, 一言）
    chain_wait: tuple[str, ...] | None = None  # 連チャンの継続を待つ間のひと言
    reach_text: str = ""  # リーチの見出し（「リーチ！」の代わり。空なら、いつもの文）
    pseudo_text: str = ""  # 擬似連の呼び名（空なら、いつもの「擬似連」）
    pseudo_line: str = ""  # 擬似連の「止まったように見える」コマの一言（{name} {n} を使える。空なら、いつもの文）
    # パチンコ: コマの色合いごとの色（#RRGGBB の並び。コマごとに順に回して点滅させる。なければ、いつもの色）
    mood_colors: dict | None = None
    # パチンコ: 場面（SKIN_EXTRA_HOOKS）ごとに足すコマ [(文, 色合い), ...]。別案（_alt1 …）はプレイごとに選ぶが、演出の乱数は使わないので、当たりと乱数の並びは変わらない
    extra_frames: dict | None = None


@dataclass(frozen=True)
class Season:
    id: str
    name: str
    start: datetime.datetime  # この時刻を含む
    end: datetime.datetime  # この時刻を含まない
    skins: tuple[Skin, ...]
    daily_title: str = ""  # デイリーボーナスの見出し
    daily_line: str = ""  # デイリーボーナスの一言
    house_horse_icon: str = ""  # 競馬: 帝愛の馬（NPC）の絵

    def active(self, now: datetime.datetime) -> bool:
        return self.start <= now < self.end


def _skin(s: SkinContract) -> Skin:
    return Skin(
        s.item_id,
        s.games,
        s.title_prefix,
        s.start_line,
        s.win_line,
        s.lose_line,
        dice_mark=s.dice_mark,
        dice_mark_once=s.dice_mark_once,
        role_win=dict(s.role_win) if s.role_win is not None else None,
        role_lose=dict(s.role_lose) if s.role_lose is not None else None,
        roll_speaker=s.roll_speaker,
        roll_mark=s.roll_mark,
        banner=s.banner,
        banner_big=s.banner_big,
        reel_symbols=dict(s.reel_symbols) if s.reel_symbols is not None else None,
        frame_deco=dict(s.frame_deco) if s.frame_deco is not None else None,
        stories=({k: [(t, u) for t, u in v] for k, v in s.stories.items()} if s.stories is not None else None),
        omen_text=dict(s.omen_text) if s.omen_text is not None else None,
        step_text=tuple(s.step_text) if s.step_text is not None else None,
        cutin=({k: list(v) for k, v in s.cutin.items()} if s.cutin is not None else None),
        whispers=tuple(s.whispers) if s.whispers is not None else None,
        revive_text=(tuple((t, u) for t, u in s.revive_text) if s.revive_text is not None else None),
        chain_wait=tuple(s.chain_wait) if s.chain_wait is not None else None,
        reach_text=s.reach_text,
        pseudo_text=s.pseudo_text,
        pseudo_line=s.pseudo_line,
        mood_colors=({k: tuple(v) for k, v in s.mood_colors.items()} if s.mood_colors is not None else None),
        extra_frames=(
            {k: tuple((t, m) for t, m in v) for k, v in s.extra_frames.items()} if s.extra_frames is not None else None
        ),
    )


_CFG = get_catalogs().skins()
SKINS = {s.item_id: _skin(s) for s in _CFG.skins}
SLOT_OF_GAME = dict(_CFG.slot_of_game)  # ゲームごとに見る装備の枠
SEASONS = tuple(
    Season(
        c.id,
        c.name,
        datetime.datetime.fromisoformat(c.start),
        datetime.datetime.fromisoformat(c.end),
        tuple(_skin(s) for s in c.skins),
        c.daily_title,
        c.daily_line,
        c.house_horse_icon,
    )
    for c in _CFG.seasons
)


def active_skin(profile: Mapping[str, Any], game: str) -> Skin | None:
    """そのゲームで、いま装備している変更品（なければ None）。別のゲーム用のものを装備していても、効かない。"""
    slot = SLOT_OF_GAME.get(game)
    skin_id = profile.get(slot) if slot else None
    skin = SKINS.get(skin_id) if isinstance(skin_id, str) else None
    return skin if skin is not None and game in skin.games else None


def season_skin(game: str, now: datetime.datetime) -> Skin | None:
    """いま期間中の季節演出の、そのゲームの見た目（なければ None）。"""
    season = active_season(now)
    return next((s for s in season.skins if game in s.games), None) if season else None


def active_season(now: datetime.datetime) -> Season | None:
    """いま期間中の季節演出（なければ None。期間が重なれば、先に書いたほう）。"""
    return next((s for s in SEASONS if s.active(now)), None)


def house_horse_icon(now: datetime.datetime) -> str:
    """競馬の帝愛の馬（NPC）の、いまの絵（季節演出の期間中は、その季節の絵。見た目だけで、強さは変わらない）。"""
    season = active_season(now)
    return season.house_horse_icon if season and season.house_horse_icon else ""


def skin_for(profile: Mapping[str, Any], game: str, now: datetime.datetime) -> Skin | None:
    """そのゲームで使う見た目。装備している変更品が優先で、なければ期間中の季節演出。"""
    return active_skin(profile, game) or season_skin(game, now)


def check_catalog() -> list[str]:
    """カタログと見た目が食い違っていないか（商品があるのに見た目がない・その逆）の問題の一覧。"""
    problems = [f"見た目がありません: {i.id}" for i in shop.CATALOG if i.kind in shop.SKIN_KINDS and i.id not in SKINS]
    problems += [f"商品がありません: {k}" for k in SKINS if k not in shop.BY_ID]
    return problems
