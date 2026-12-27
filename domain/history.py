"""ペリカの増減の履歴を、構造化エントリにまとめる。Discord と DB に依存しない純粋なロジック。

1回のゲームは、台帳では「賭け」「払い戻し」などの複数の行になる。画面では1ゲームを1行にまとめる。
"""

import datetime
import re
from dataclasses import dataclass
from typing import Any

_GAME_ROWS = ("追加の賭け:", "払い戻し:", "保険券で半額返金:", "追加の支払い:", "返金:")
_JST = datetime.timezone(datetime.timedelta(hours=9))
_INTEREST_MEMO = re.compile(r"^帝愛の信用金利（.*担保から-([\d,]+)$")  # 担保から引いた記録（手元の残高は動かない）
_TRANSFER = re.compile(r"^送金（(送|受)）[→←](\d+)$")


@dataclass(frozen=True)
class HistoryEntry:
    ts: float
    kind: str  # "game" | "transfer" | "interest"（delta は担保から引かれた額）| "other"
    delta: int
    balance_after: int
    game: str | None = None
    bet: int = 0
    direction: str = ""  # "送" | "受"
    target_user_id: int | None = None
    reason: str = ""


def _transfer_of(r: dict[str, Any]) -> tuple[str, int | None] | None:
    """送金の行なら (direction, target_user_id) を返す。構造化列 kind を優先し、未設定なら reason の正規表現へフォールバック。"""
    kind = r.get("kind") or ""
    if kind == "transfer_out":
        direction = "送"
    elif kind == "transfer_in":
        direction = "受"
    else:
        m = _TRANSFER.match(r["reason"])
        if m is None:
            return None
        return m.group(1), int(m.group(2))
    target: int | None = r.get("counterparty_id")
    if target is None:
        m = _TRANSFER.match(r["reason"])
        target = int(m.group(2)) if m else None
    return direction, target


def _is_transfer_fee_row(r: dict[str, Any]) -> bool:
    """送金手数料の行か（構造化列 kind 優先、旧 reason 形式へフォールバック）。"""
    return r.get("kind") == "transfer_fee" or r["reason"] == "送金手数料"


def _interest_charge(r: dict[str, Any]) -> int | None:
    """担保から引いた信用金利の記録なら、その額を返す。"""
    m = _INTEREST_MEMO.match(r["reason"]) if r["delta"] == 0 else None
    return int(m.group(1).replace(",", "")) if m else None


def _interest_entries(rows_oldest_first: list[dict[str, Any]]) -> list[HistoryEntry]:
    """信用金利の記録を、1日（JST）1件にまとめる。1時間ごとに1行増えるので、そのままでは履歴が埋まる。"""
    days: dict[datetime.date, HistoryEntry] = {}
    for r in rows_oldest_first:
        charge = _interest_charge(r)
        if charge is None:
            continue
        day = datetime.datetime.fromtimestamp(r["ts"], tz=_JST).date()
        so_far = days[day].delta if day in days else 0
        days[day] = HistoryEntry(
            ts=r["ts"], kind="interest", delta=so_far - charge, balance_after=r["balance_after"], reason=r["reason"]
        )
    return list(days.values())


def _entries_oldest_first(rows: list[dict[str, Any]]) -> list[HistoryEntry]:
    """台帳の行（古い順）を HistoryEntry の並びにする。"""
    # sqlite3.Row なども dict にそろえ、.get で構造化列を読めるようにする。
    # 信用金利の記録は除く（ゲームの賭けと払い戻しの間に入ると、1ゲームが2件に割れてしまう）
    rows = [dict(r) for r in rows if _interest_charge(r) is None]
    out: list[HistoryEntry] = []
    i = 0
    while i < len(rows):
        r = rows[i]
        reason = r["reason"]
        if reason.startswith("賭け:"):
            game = reason.split(":", 1)[1]
            bet, net, last, j = -r["delta"], r["delta"], r, i + 1
            while (
                j < len(rows)
                and rows[j]["reason"].endswith(":" + game)
                and any(rows[j]["reason"].startswith(p) for p in _GAME_ROWS)
            ):
                bet += -rows[j]["delta"] if rows[j]["reason"].startswith("追加の賭け:") else 0
                net += rows[j]["delta"]
                last = rows[j]
                j += 1
            out.append(
                HistoryEntry(
                    ts=last["ts"],
                    kind="game",
                    delta=net,
                    balance_after=last["balance_after"],
                    game=game,
                    bet=bet,
                )
            )
            i = j
            continue
        t = _transfer_of(r)
        if t is not None:
            direction, target = t
            delta, bal = r["delta"], r["balance_after"]
            if direction == "送" and i + 1 < len(rows) and _is_transfer_fee_row(rows[i + 1]):
                delta, bal = delta + rows[i + 1]["delta"], rows[i + 1]["balance_after"]
                i += 1
            out.append(
                HistoryEntry(
                    ts=r["ts"],
                    kind="transfer",
                    delta=delta,
                    balance_after=bal,
                    direction=direction,
                    target_user_id=target,
                )
            )
        else:
            out.append(
                HistoryEntry(
                    ts=r["ts"],
                    kind="other",
                    delta=r["delta"],
                    balance_after=r["balance_after"],
                    reason=reason,
                )
            )
        i += 1
    return out


def summarize_history(rows_newest_first: list[dict[str, Any]], limit: int = 12) -> list[HistoryEntry]:
    """新しい順の台帳の行から、1ゲーム1件にまとめたエントリ（新しい順）を返す。"""
    rows = list(reversed(rows_newest_first))
    grouped = _entries_oldest_first(rows)
    if interest := _interest_entries(rows):
        grouped = sorted([*grouped, *interest], key=lambda e: e.ts)
    return list(reversed(grouped))[:limit]


def game_results(rows_oldest_first: list[dict[str, Any]]) -> list[tuple[float, str, int]]:
    """台帳の行（古い順）から、1ゲームごとの結果 [(時刻, ゲーム名, 損益), ...] を取り出す（過去の分の集計用）。"""
    return [(e.ts, e.game, e.delta) for e in _entries_oldest_first(rows_oldest_first) if e.game]
