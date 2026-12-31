"""/カジノ — 遊べるゲームの入口。"""

from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands

from cogs.casino import chinchiro_engine, manhunt_engine
from cogs.casino.blackjack import play_blackjack
from cogs.casino.chinchiro import play_chinchiro
from cogs.casino.chinchiro_table import open_table
from cogs.casino.common import MIN_BET, CasinoDeps
from cogs.casino.ecard_ui import open_ecard
from cogs.casino.kurofuda_ui import open_kurofuda
from cogs.casino.manhunt_ui import open_match
from cogs.casino.pachinko import play_pachinko
from cogs.casino.poker_ui import open_poker_table
from cogs.casino.simple import play_roulette, play_slot
from cogs.shared.amount import bet_choices
from cogs.shared.bridges import IActivityBridge, NoOpActivityBridge, resolve_bridge
from domain.games import ecard as ecard_game
from domain.games import kurofuda as kurofuda_game
from domain.games import manhunt as manhunt_game
from domain.games import pachinko as pachinko_game
from domain.games import poker as poker_game
from domain.ports.repos import IGuildRepo
from services.casino import CasinoService
from services.economy import EconomyService
from services.teiai import TeiaiService

if TYPE_CHECKING:
    from cogs.shared.bot import CasinoBot

BET_HELP = f"賭けるペリカ（{MIN_BET:,}以上。上限なし）"


class Casino(commands.Cog):
    def __init__(
        self,
        config: dict[str, Any],
        casino_svc: CasinoService,
        economy_svc: EconomyService,
        teiai_svc: TeiaiService,
        guild_repo: IGuildRepo,
    ) -> None:
        self._economy_svc = economy_svc
        self._deps = CasinoDeps(
            casino=casino_svc,
            teiai=teiai_svc,
            guild_repo=guild_repo,
            config=config,
        )
        if not (config.get("activity") or {}).get("enabled"):
            self.casino.remove_command("開く")  # 使えないコマンドを一覧に出さない

    async def cog_unload(self) -> None:
        """アンロード時に、稼働中のチンチロ卓・黒服狙撃マッチのタイマーをすべて止める。

        預かっている賭け金は動かさない（Bot の起動時に全額返る仕組みに任せる）。
        ポーカー卓は poker_engine に台帳・停止ヘルパがなく、poker_ui の閉じた参照だけで
        保持されているため、ここでは止められない（#465 の PR で対応予定）。
        """
        chinchiro_engine.cancel_all_tables()
        manhunt_engine.cancel_all_matches()

    casino = app_commands.Group(name="カジノ", description="🎰 ペリカを賭けて遊ぶ（遊びのゲーム用の仮想通貨です）")

    @casino.command(name="開く", description="🎰 帝愛カジノをポップアップ（Activity）で開く")
    @app_commands.rename(game="画面")
    @app_commands.describe(game="開く画面（省略時はグランドロビー）")
    @app_commands.choices(
        game=[
            app_commands.Choice(name="🏛️ ロビー", value="lobby"),
            app_commands.Choice(name="🃏 ブラックジャック", value="blackjack"),
            app_commands.Choice(name="🎡 ルーレット", value="roulette"),
            app_commands.Choice(name="🎰 スロット", value="slot"),
            app_commands.Choice(name="🎲 チンチロ", value="chinchiro"),
            app_commands.Choice(name="🔫 パチンコ", value="pachinko"),
            app_commands.Choice(name="♠️ ポーカー", value="poker"),
            app_commands.Choice(name="👑 Eカード", value="ecard"),
            app_commands.Choice(name="🎴 黒札", value="kurofuda"),
            app_commands.Choice(name="🍶 チンチロ卓", value="chinchiro_table"),
            app_commands.Choice(name="🎯 黒服狙撃", value="manhunt"),
            app_commands.Choice(name="💳 残高カード", value="balance"),
        ]
    )
    async def open_activity(
        self,
        interaction: discord.Interaction,
        game: app_commands.Choice[str] | None = None,
    ):
        bridge = resolve_bridge(interaction.client, IActivityBridge) or NoOpActivityBridge()
        await bridge.launch(interaction, game=game.value if game is not None else "lobby")

    async def _bet_autocomplete(self, interaction: discord.Interaction, current: str):
        """賭け金の欄に、残高と、半額・全額を見せる。"""
        return bet_choices(self._economy_svc, interaction, current, MIN_BET)

    async def _pachinko_bet_autocomplete(self, interaction: discord.Interaction, current: str):
        """パチンコの賭け金の欄。回数を先に入れていたら、合計が残高に収まる額を出す。"""
        sets = getattr(interaction.namespace, "回数", None)
        times = sets if isinstance(sets, int) and 1 <= sets <= pachinko_game.MAX_SETS else 1
        return bet_choices(self._economy_svc, interaction, current, MIN_BET, times)

    async def _maybe_launch_activity(
        self,
        interaction: discord.Interaction,
        game: str,
        *,
        bet: int | None = None,
    ) -> bool:
        bridge = resolve_bridge(interaction.client, IActivityBridge)
        if bridge is None or not bridge.takes_over_commands():
            return False
        await bridge.launch(interaction, game=game, bet=bet)
        return True

    @casino.command(name="チンチロ", description="🎲 チンチロ。親と勝負、目が出なければ3回まで振れる")
    @app_commands.rename(bet="賭け金")
    @app_commands.describe(bet=BET_HELP)
    @app_commands.autocomplete(bet=_bet_autocomplete)
    async def chinchiro(self, interaction: discord.Interaction, bet: app_commands.Range[int, MIN_BET]):
        if await self._maybe_launch_activity(interaction, "chinchiro", bet=bet):
            return
        await play_chinchiro(interaction, self._deps, bet)

    @casino.command(
        name="チンチロ卓", description="🎲 チンチロの卓を立てる。みんなで振って、いちばん強い役が総取り（締切は選べる）"
    )
    @app_commands.rename(bet="賭け金", join="募集時間")
    @app_commands.describe(bet="1人あたりの賭け金（座る人は全員この額）", join="座れる時間（省略で1分）")
    @app_commands.choices(
        join=[
            app_commands.Choice(name=f"{s}秒" if s < 60 else f"{s // 60}分", value=s)
            for s in chinchiro_engine.JOIN_CHOICES
        ]
    )
    @app_commands.autocomplete(bet=_bet_autocomplete)
    async def chinchiro_table(
        self,
        interaction: discord.Interaction,
        bet: app_commands.Range[int, MIN_BET],
        join: app_commands.Choice[int] | None = None,
    ):
        if await self._maybe_launch_activity(interaction, "chinchiro_table", bet=bet):
            return
        await open_table(interaction, self._deps, bet, join.value if join else None)

    @casino.command(name="パチンコ", description="🎰 玉を打ち出して、入った数だけ回転。当たれば連チャン")
    @app_commands.rename(bet="賭け金", sets="回数")
    @app_commands.describe(
        bet="1セット（100発）の賭け金",
        sets=f"連続で打つセット数（1〜{pachinko_game.MAX_SETS}。省略で1）。賭け金×回数が残高以内",
    )
    @app_commands.autocomplete(bet=_pachinko_bet_autocomplete)
    async def pachinko(
        self,
        interaction: discord.Interaction,
        bet: app_commands.Range[int, MIN_BET],
        sets: app_commands.Range[int, 1, pachinko_game.MAX_SETS] = 1,
    ):
        if await self._maybe_launch_activity(interaction, "pachinko", bet=bet):
            return
        await play_pachinko(interaction, self._deps, bet, sets)

    @casino.command(name="スロット", description="🍒 3×3 の盤面。縦・横・斜めの8ラインで3つ揃えば当たり")
    @app_commands.rename(bet="賭け金")
    @app_commands.describe(bet=BET_HELP)
    @app_commands.autocomplete(bet=_bet_autocomplete)
    async def slot(self, interaction: discord.Interaction, bet: app_commands.Range[int, MIN_BET]):
        if await self._maybe_launch_activity(interaction, "slot", bet=bet):
            return
        await play_slot(interaction, self._deps, bet)

    @casino.command(name="ブラックジャック", description="🃏 21に近づけてディーラーに勝つ（ヒット・スタンド・ダブル）")
    @app_commands.rename(bet="賭け金")
    @app_commands.describe(bet=BET_HELP)
    @app_commands.autocomplete(bet=_bet_autocomplete)
    async def blackjack(self, interaction: discord.Interaction, bet: app_commands.Range[int, MIN_BET]):
        if await self._maybe_launch_activity(interaction, "blackjack", bet=bet):
            return
        await play_blackjack(interaction, self._deps, bet)

    @casino.command(name="ルーレット", description="🎡 色・偶奇・範囲・数字に賭ける")
    @app_commands.rename(bet="賭け金", kind="賭け方", number="数字")
    @app_commands.describe(
        bet=BET_HELP,
        kind="赤黒・偶奇などは2倍、範囲(12個)は3倍、数字ぴったりは36倍",
        number="「ストレート（数字）」のときだけ 0〜36 を指定",
    )
    @app_commands.choices(
        kind=[
            app_commands.Choice(name="赤（2倍）", value="red"),
            app_commands.Choice(name="黒（2倍）", value="black"),
            app_commands.Choice(name="偶数（2倍）", value="even"),
            app_commands.Choice(name="奇数（2倍）", value="odd"),
            app_commands.Choice(name="1〜18（2倍）", value="low"),
            app_commands.Choice(name="19〜36（2倍）", value="high"),
            app_commands.Choice(name="1〜12（3倍）", value="dozen1"),
            app_commands.Choice(name="13〜24（3倍）", value="dozen2"),
            app_commands.Choice(name="25〜36（3倍）", value="dozen3"),
            app_commands.Choice(name="ストレート（数字・36倍）", value="number"),
        ]
    )
    @app_commands.autocomplete(bet=_bet_autocomplete)
    async def roulette(
        self,
        interaction: discord.Interaction,
        bet: app_commands.Range[int, MIN_BET],
        kind: app_commands.Choice[str],
        number: app_commands.Range[int, 0, 36] | None = None,
    ):
        if await self._maybe_launch_activity(interaction, "roulette", bet=bet):
            return
        await play_roulette(interaction, self._deps, bet, kind.value, number)

    @casino.command(
        name="黒服狙撃",
        description="🎯 1on1心理戦。7体のNPCに紛れた潜伏者を定員操作とログから180秒以内に撃ち抜く",
    )
    @app_commands.rename(bet="賭け金", role="希望役職", join="募集時間")
    @app_commands.describe(
        bet="1人あたりの賭け金（倍プッシュで最大16倍まで上昇）",
        role="希望する役職（おまかせ／黒服／潜伏者）",
        join="対戦相手を待つ時間（省略で1分）",
    )
    @app_commands.choices(
        role=[
            app_commands.Choice(name="おまかせ（ランダム）", value="random"),
            app_commands.Choice(name="🕶️ 黒服（捜査・狙撃）", value=manhunt_game.ROLE_GUARD),
            app_commands.Choice(name="🎭 潜伏者（潜伏・バースト）", value=manhunt_game.ROLE_HIDER),
        ]
    )
    @app_commands.choices(
        join=[
            app_commands.Choice(name=f"{s}秒" if s < 60 else f"{s // 60}分", value=s) for s in manhunt_game.JOIN_CHOICES
        ]
    )
    @app_commands.autocomplete(bet=_bet_autocomplete)
    async def manhunt(
        self,
        interaction: discord.Interaction,
        bet: app_commands.Range[int, MIN_BET],
        role: app_commands.Choice[str] | None = None,
        join: app_commands.Choice[int] | None = None,
    ):
        if await self._maybe_launch_activity(interaction, "manhunt", bet=bet):
            return
        await open_match(
            interaction,
            self._deps,
            bet,
            role.value if role else "random",
            join.value if join else None,
        )

    @casino.command(
        name="ポーカー",
        description="🃏 テキサスホールデム（2〜6人対人戦。1人なら自動で帝愛ディーラーと1on1）",
    )
    @app_commands.rename(bet="バイイン", hands="ゲーム数", join="募集時間")
    @app_commands.describe(
        bet=f"持ち込みペリカ（{MIN_BET:,}以上。1人でのディーラー戦は{poker_game.DEALER_MAX_BUYIN:,}まで）",
        hands=f"連続で戦うゲーム数（持ちペリカを持ち越し。省略で{poker_game.DEFAULT_HANDS}局）",
        join="対戦相手を待つ時間（省略で1分）",
    )
    @app_commands.choices(hands=[app_commands.Choice(name=f"{n}局", value=n) for n in poker_game.HAND_CHOICES])
    @app_commands.choices(
        join=[
            app_commands.Choice(name=f"{s}秒" if s < 60 else f"{s // 60}分", value=s) for s in poker_game.JOIN_CHOICES
        ]
    )
    @app_commands.autocomplete(bet=_bet_autocomplete)
    async def poker(
        self,
        interaction: discord.Interaction,
        bet: app_commands.Range[int, MIN_BET],
        hands: app_commands.Choice[int] | None = None,
        join: app_commands.Choice[int] | None = None,
    ):
        if await self._maybe_launch_activity(interaction, "poker", bet=bet):
            return
        await open_poker_table(
            interaction,
            self._deps,
            bet,
            join.value if join else None,
            hands.value if hands else None,
        )

    @casino.command(
        name="eカード",
        description="🃏 Eカード（皇帝＞市民＞奴隷＞皇帝）。対人2戦交代マッチ／利根川AIと1戦勝負",
    )
    @app_commands.rename(bet="賭け金", side="ai戦陣営")
    @app_commands.describe(
        bet=f"賭け金（{MIN_BET:,}以上。利根川AI戦は{ecard_game.AI_MAX_BET:,}まで）",
        side="利根川AI戦の陣営（省略で奴隷側 ×4.8）",
    )
    @app_commands.choices(
        side=[
            app_commands.Choice(name="⛓️ 奴隷側（勝利で×4.8）", value=ecard_game.SIDE_SLAVE),
            app_commands.Choice(name="👑 皇帝側（勝利で×1.2）", value=ecard_game.SIDE_EMPEROR),
        ]
    )
    @app_commands.autocomplete(bet=_bet_autocomplete)
    async def ecard(
        self,
        interaction: discord.Interaction,
        bet: app_commands.Range[int, MIN_BET],
        side: app_commands.Choice[str] | None = None,
    ):
        if await self._maybe_launch_activity(interaction, "ecard", bet=bet):
            return
        await open_ecard(interaction, self._deps, bet, side.value if side else ecard_game.SIDE_SLAVE)

    @casino.command(
        name="黒札",
        description="🎴 地下カジノ序列心理戦『黒札』（2〜4人・全18枚）。最後の1人か山札切れ最大数で勝利",
    )
    @app_commands.rename(bet="賭け金", players="人数", join="募集時間")
    @app_commands.describe(
        bet="1人あたりの賭け金（勝者が総ポットから場代 2% を引いて受取）",
        players="規定人数（2〜4人・省略で2人。達すると自動開始／3人以上は途中開始可）",
        join="参加者を待つ時間（省略で1分。締切時に2人以上なら開始）",
    )
    @app_commands.choices(
        players=[app_commands.Choice(name=f"{n}人", value=n) for n in kurofuda_game.PLAYER_CHOICES],
        join=[
            app_commands.Choice(name=f"{s}秒" if s < 60 else f"{s // 60}分", value=s)
            for s in kurofuda_game.JOIN_CHOICES
        ],
    )
    @app_commands.autocomplete(bet=_bet_autocomplete)
    async def kurofuda(
        self,
        interaction: discord.Interaction,
        bet: app_commands.Range[int, MIN_BET],
        players: app_commands.Choice[int] | None = None,
        join: app_commands.Choice[int] | None = None,
    ):
        if await self._maybe_launch_activity(interaction, "kurofuda", bet=bet):
            return
        await open_kurofuda(
            interaction,
            self._deps,
            bet,
            join.value if join else None,
            target_players=players.value if players else None,
        )


async def setup(bot: "CasinoBot") -> None:
    await bot.add_cog(
        Casino(
            bot.config,
            bot.services.casino,
            bot.services.economy,
            bot.services.teiai,
            bot.repos.guild,
        )
    )
