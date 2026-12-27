"""カジノ各ゲーム・大勝ち祝福・演出台本の静的定義（プレゼンテーション静的テキスト層）。"""

from cogs.shared import ui

# ------------------------------------------------------------------ #
# スロット・ルーレット共通
# ------------------------------------------------------------------ #
SIMPLE_STEP_SECONDS = 0.9

ROULETTE_COLOR_EMOJI: dict[str, str] = {
    "緑": "🟢",
    "赤": "🔴",
    "黒": "⚫",
}


def roulette_color_emoji(color: str) -> str:
    return ROULETTE_COLOR_EMOJI[color]


# ------------------------------------------------------------------ #
# ブラックジャック
# ------------------------------------------------------------------ #
BLACKJACK_TITLE = "🃏 ブラックジャック"
BLACKJACK_STEP_SECONDS = 0.9
BLACKJACK_RULES = (
    "21に近いほうの勝ち（超えたら負け）。絵札は10、Aは1か11。\n"
    "ディーラーは17以上になるまで引く。最初の2枚で21なら 3:2 の払い戻し"
)

BLACKJACK_RESULT_TEXT: dict[str, tuple[str, int]] = {
    "blackjack": ("ブラックジャック！ 3:2 で払い戻し🎉", ui.GOLD),
    "win": ("勝ち🎉", ui.OK),
    "push": ("引き分け（賭け金が戻る）", ui.INFO),
    "lose": ("負け…", ui.ERROR),
    "bust": ("バースト…（21を超えた）", ui.ERROR),
}

BLACKJACK_FLAIR_BLACKJACK = "🃏✨ **ナチュラルブラックジャック！** 最初の2枚で21！"
BLACKJACK_FLAIR_DOUBLED = "💥 **ダブルダウン成功！** 倍賭けが当たった！"
BLACKJACK_FLAIR_TWENTY_ONE = "🎯 **21ぴったり！**"


# ------------------------------------------------------------------ #
# チンチロ
# ------------------------------------------------------------------ #
CHINCHIRO_TITLE = "🎲 地下チンチロ"
CHINCHIRO_STEP_SECONDS = 0.9

DICE_FACES: dict[int, str] = {
    1: "⚀",
    2: "⚁",
    3: "⚂",
    4: "⚃",
    5: "⚄",
    6: "⚅",
}


def dice_text(dice, mark: str = "", once: bool = False) -> str:
    """出目の表示。mark はサイコロごとの飾り。once なら、最左のサイコロだけに付ける。"""
    return " ".join((mark if i == 0 or not once else "") + DICE_FACES[d] for i, d in enumerate(dice))


def skin_dice_text(dice, skin=None) -> str:
    """変更品の飾りを付けた出目（装備なしなら、飾りなし）。"""
    return dice_text(dice, skin.dice_mark, skin.dice_mark_once) if skin else dice_text(dice)


CHINCHIRO_RULES = (
    "ピンゾロ（1のゾロ目）5倍 ＞ 嵐（ゾロ目）3倍 ＞ シゴロ（4・5・6）2倍 ＞ 目 1倍 ＞ 目なし ＞ ヒフミ（1・2・3）\n"
    "勝てば自分の役の倍率を受け取り、負ければ親の役の倍率を払う。ヒフミが負けると、さらに2倍（最大10倍）"
)

# 振るたびに話す変更品（黒服）の、役ごとの一言。役名は出目の横に出ているので、繰り返さない
CHINCHIRO_ROLL_LINES: dict[str, str] = {
    "pinzoro": "「…失礼。わたくしも、初めて見ました」",
    "arashi": "「袖をまくっていただけますか。念のためです」",
    "shigoro": "「拍手はご遠慮ください。ほかのお客様がおります」",
    "me": "「確かに。記録しました」",
    "menashi": "「数えるものが、ございませんな」",
    "hifumi": "「お水を、お持ちしましょうか」",
}

CHINCHIRO_WIN_LINE: dict[str, str] = {
    "pinzoro": "ピンゾロ…ッ！ 5倍…！ 場の空気が凍りつく…",
    "arashi": "嵐…ッ！ 3倍…！ ざわ…ざわ…",
    "shigoro": "シゴロ…！ 2倍…。流れが来ている…",
    "me": "目で押し切った…！ 静かな勝利…",
    "menashi": "相手のヒフミに救われた…！",
}

CHINCHIRO_LOSE_LINE: dict[str, str] = {
    "pinzoro": "親のピンゾロ…！ 5倍払い…。血の気が引いていく…",
    "arashi": "親の嵐…！ 3倍払い…。地下に悲鳴が響く…",
    "shigoro": "親のシゴロ…2倍払い…。",
    "me": "親の目が上だった…。",
    "menashi": "目なし同士は親の勝ち…。それが地下のルール…",
    "hifumi": "ヒフミ…ッ！ 倍払い…！ 地獄だ…",
}


# ------------------------------------------------------------------ #
# 連勝・大勝ち祝福（全ゲーム共通）
# ------------------------------------------------------------------ #
WIN_TIERS: tuple[tuple[float, str], ...] = (
    (50, "🎰💥 **超特大ジャックポット級！！** 💥🎰"),
    (10, "💎✨ **特大勝ち！！** ✨💎"),
    (3, "🎉 **大勝ち！** 🎉"),
)

JACKPOT_ART = """```
 *  .  *  .  *  .  *  .  *
 +=======================+
 |   J A C K P O T !!!   |
 |      7   7   7        |
 +=======================+
 *  .  *  .  *  .  *  .  *
```"""


def streak_line(streak: int, new_best: bool) -> str:
    """連勝の表示。2連勝から出す。"""
    if streak < 2:
        return ""
    fire = "🔥" * min(streak // 2 + 1, 4)
    line = f"{fire} **{streak}連勝中！**"
    if new_best and streak >= 3:
        line += "　🏅 自己ベスト更新！"
    return line


def big_win_line(bet: int, net: int) -> str:
    """賭け金に対する利益の大きさに応じた、勝ちの派手な一言。"""
    if net <= 0 or bet <= 0:
        return ""
    ratio = net / bet
    for min_ratio, message in WIN_TIERS:
        if ratio >= min_ratio:
            return message
    return ""


# ------------------------------------------------------------------ #
# パチンコ演出・表示定義
# ------------------------------------------------------------------ #
PACHINKO_TITLE = "🎰 地下パチンコ"
PACHINKO_STEP_SECONDS = 1.1
PACHINKO_FRAME_BUDGET = 60
PACHINKO_SHOWN_ROUNDS = 6  # 1連ずつ見せる数
PACHINKO_LATE_CHUNKS = 4  # それより先を、何回に分けて見せるか
PACHINKO_EXTRA_SETS = (5, 10)
PACHINKO_SPINNING = "🌀"

PACHINKO_BANNER: dict[int, str] = {
    2: "",
    10: "# 🎊 大当たり！！ 🎊",
    30: "# 🔥🔥 激アツ確変！！！ 🔥🔥",
}

PACHINKO_RANKS: tuple[tuple[int, str], ...] = (
    (100, "👑 伝説級"),
    (30, "🏆 大勝利"),
    (10, "🎊 好調"),
    (0, "✨ 小当たり"),
)

PACHINKO_OMEN_TEXT: dict[str, str] = {
    "blue": "（青）ざわ…",
    "red": "（赤）ゾワッ…！ 予告だ…！",
    "gold": "（金）⚡ 激アツ予告 ⚡ これは来る…！",
}

PACHINKO_STEP_TEXT = ["ざわ…", "ゾワッ…！", "⚡ 激アツ ⚡"]
PACHINKO_STEP_ICON = ["🔵", "🔴", "🟡"]
PACHINKO_STEPS_OF: dict[str, int] = {
    "blue": 1,
    "red": 2,
    "gold": 3,
}

PACHINKO_CUTIN: dict[str, list[str]] = {
    "super": [
        "「この台のクセは、もう読めている」",
        "「店が、こっちを見ているぞ」",
        "「退くなら、いまだ。退かないがな」",
        "「あと1つでいい。あと1つだけ…！」",
    ],
    "premium": [
        "「借用書を出せ。今日で終わりにする」",
        "「店長を呼べ。話が長くなる」",
        "「箱が足りないぞ。もっと持ってこい」",
        "「数えておけ。あとで運ばせる」",
    ],
}

PACHINKO_STORIES: dict[str, list[tuple[str, str]]] = {
    "normal": [
        ("🌊 **波の予告**", "画面が揺れている…"),
        ("🐟 **魚群が横切った**", "なにか起きる…？"),
        ("🎞️ **ロングリーチ**", "ゆっくり回っている…"),
    ],
    "super": [
        ("⛏️ **つるはしリーチ**", "掘る音が、そろっていく…！"),
        ("🚃 **トロッコリーチ**", "レールの先に、灯りが見える…！"),
        ("🕶️ **黒服リーチ**", "黒服が、無線に手を当てた…！"),
    ],
    "premium": [
        ("🌉 **鉄骨リーチ**", "足もとが見えない…！ それでも、渡る…！！"),
        ("🛗 **地上行きエレベーター**", "扉が、開いていく…！！"),
        ("💴 **金庫リーチ**", "扉が、内側から押されている…！！"),
    ],
}

PACHINKO_NORMAL_WHISPERS = ["ざわ… ざわ…", "じわ… じわ…", "…どっちだ…"]

# 当たりの演出の格（今回の当たり＝1ラウンド目の出玉の下限, 予告の色の候補, リーチの格の候補）。上から順に見て、最初に合うものを使う。
# 演出の強さを出玉に比例させるため、当たりの見せ方は抽選の omen / tier ではなく、今回の当たりの出玉から決める（当落と還元率は変えない）。
# 連チャンの継続は、まだ起きていない抽選なので、ここには混ぜない。
PACHINKO_GRADES: tuple[tuple[int, tuple[str, ...], tuple[str, ...]], ...] = (
    (30, ("red", "gold", "gold"), ("super", "premium", "premium")),
    (10, ("blue", "red"), ("normal", "super", "super")),
    (0, ("", "", "blue"), ("", "normal", "normal")),
)
# 外れるリーチ（ガセ）を、1セットで何回まで見せるか。連続投入では、全体で何回までか
PACHINKO_SHOWN_MISSES = 1
PACHINKO_MULTI_SHOWN_MISSES = 2
PACHINKO_CHAIN_WAIT = ["継続抽選… 🎲", "…続くか…！？", "ざわ… 次は…！？"]  # 連チャンの継続を待つ間のひと言

PACHINKO_REVIVE_TEXT: list[tuple[str, str]] = [
    ("それでも!!!", "…諦めない…！！"),
    ("と、思っていたのか", "…画面が震えている…！！"),
    ("まだ終わっていない…！", "…リールが動き出す…！"),
    ("ここからだ…！！", "…運命が書き換わる…！"),
]

PACHINKO_FLAVOR: dict[str, str] = {
    "ハズレ": "…沈黙。ペリカが静かに溶けていく…",
    "小当たり": "ッ…！ 拾った…少しだけ…",
    "大当たり": "ざわ…ざわ…ざわ…！ 大当たり…！ 見ろ、この出玉…！",
    "激アツ確変": "どよめき…！ 確変突入…！ 地下が揺れる…！！",
}

# ------------------------------------------------------------------ #
# 黒服狙撃（1on1 逆チューリングテスト心理戦）
# ------------------------------------------------------------------ #
MANHUNT_TITLE = "🎯 黒服狙撃"

MANHUNT_END_REASON: dict[str, str] = {
    "sniped": "🎯 黒服が潜伏者を正確に撃ち抜いた！",
    "out_of_ammo": "🔫 黒服が潜伏者を仕留められず残弾を撃ち尽くした！ 潜伏者の勝利！",
    "quota_failed": "🛡️ 潜伏者が裏ノルマ（バースト2回）を達成できず、黒服の勝利！",
    "survived_quota": "🕶️ 潜伏者が裏ノルマを達成し、最終ターンまで生き延びた！",
    "clock_expired": "⏱️ 黒服の持ち時間（180秒）が尽き、潜伏者の勝利！",
    "folded": "🏳️ 倍プッシュに対して相手がフォールドした！",
}

MANHUNT_ROLE_LABEL: dict[str, str] = {
    "guard": "🕶️ 黒服",
    "hider": "🎭 潜伏者",
}
