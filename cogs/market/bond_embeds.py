"""債券の表示文・選択肢（`BondCog` と `MarketCog` の双方から参照する）。"""

from collections.abc import Mapping
from typing import Any

from discord import app_commands

from cogs.shared import ui
from domain import bonds


def _choice_label(k: bonds.Kind) -> str:
    if k.is_protection:
        return f"{k.emoji} {k.name}（{k.hours // 24}日・倒産イベント発火で配当・途中売却可（時価））"
    if k.default_pct:
        return f"{k.emoji} {k.name}（{k.hours // 24}日・高利回り CLN・満期までに{k.default_pct}%〜倒産・途中売却可）"
    return f"{k.emoji} {k.name}（{k.hours // 24}日・利息 約{k.rate}%（金利で変わる）・元本保証・途中売却可）"


KIND_CHOICES = [app_commands.Choice(name=_choice_label(k), value=k.key) for k in bonds.KINDS.values()]


def due_text(due: float) -> str:
    return f"<t:{int(due)}:R>"


def describe_done(row: Mapping[str, Any]) -> str:
    kind = bonds.KINDS[row["kind"]]
    p = row["principal"]
    if row["status"] == "paid":
        if kind.is_protection:
            return f"{kind.emoji} {kind.name} {ui.pelica(p)} → 🛡️ **保護発火** **{ui.pelica(row['paid'])}**（+{row['paid'] - p:,}）"
        return f"{kind.emoji} {kind.name} {ui.pelica(p)} → 満期 **{ui.pelica(row['paid'])}**（+{row['paid'] - p:,}）"
    if row["status"] == "defaulted":
        if kind.is_protection:
            return f"{kind.emoji} {kind.name} {ui.pelica(p)} → 満了失効（クレジットイベント未発生）"
        return f"{kind.emoji} {kind.name} {ui.pelica(p)} → 💥 **倒産**（元本は戻りません）"
    return f"{kind.emoji} {kind.name} {ui.pelica(p)} → 売却 {ui.pelica(row['paid'])}（元本との差 {row['paid'] - p:+,}）"
