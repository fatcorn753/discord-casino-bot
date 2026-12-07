"""会社を選ぶ入力（autocomplete の候補と、その値の読み取り）。値は社長の user id の文字列。"""

import discord
from discord import app_commands

from domain.ports.contracts import CompanyListRow

CHOICE_LIMIT = 25  # Discord の候補の上限


def parse_owner_id(raw: str) -> int | None:
    """autocomplete の値（社長の user id の文字列）を読む。数字だけの文字列でなければ None。"""
    text = raw.strip()
    # Snowflake は 64 bit 整数。桁あふれの値で SQLite が OverflowError を出さないよう、20 桁までにする
    if not (text.isascii() and text.isdigit()) or len(text) > 20:
        return None
    value = int(text)
    return value if 0 < value < 2**63 else None


def owner_name(guild: discord.Guild | None, owner_id: int) -> str:
    """社長の表示名。サーバーを抜けた人などで引けなければ id を出す。"""
    member = guild.get_member(owner_id) if guild is not None else None
    return member.display_name if member is not None else str(owner_id)


def company_choices(
    rows: list[CompanyListRow], guild: discord.Guild | None, current: str
) -> list[app_commands.Choice[str]]:
    """「会社名（社長の表示名）」の候補。会社債を募集中の会社を先に出す。

    入力中の文字は、会社名か社長の表示名に含まれるものだけを残す。
    """
    needle = current.strip().casefold()
    out: list[app_commands.Choice[str]] = []
    for row in sorted(rows, key=lambda r: r["bond_remaining"] <= 0):  # 安定ソート: 元の並びは保つ
        owner = owner_name(guild, row["owner_id"])
        label = f"{row['name']}（{owner}）"
        if needle and needle not in label.casefold():
            continue
        out.append(app_commands.Choice(name=label[:100], value=str(row["owner_id"])))
        if len(out) >= CHOICE_LIMIT:
            break
    return out
