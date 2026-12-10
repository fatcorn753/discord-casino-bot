"""資産の回収の補填（#377）。一回きりの処理で、manage.py recall-relief から使う。

回収では、圧縮率を総資産（持ち物込み）で決めたのに、縮めたのは現金側だけだった。
そのため、稼ぎにつながらない装飾品（domain.recall.VANITY_KINDS）にお金を使った人ほど、現金が強く縮んだ。
回収直前のバックアップの写しで、回収と同じく未精算の分を締めてから、人ごとに 2 つの圧縮率を出す。
- 実際の圧縮率（総資産・純資産に装飾品を含める）
- 装飾品を外した圧縮率
補填額 = 回収直前の流動資産を、装飾品を外した圧縮率で縮めた額 − 実際の圧縮率で縮めた額。
証券の口数の切り捨てなどの端数は数えない（数ペリカの差）。マイナスの人はいない（外すと圧縮率は上がるだけ）。
"""

import os
import sqlite3

from domain import recall
from infra.db.repositories import RepositoryBundle, open_repositories
from infra.db.schema.recall import KIND, RecallRunner
from infra.db.schema.runner import initialize_db

REASON = "資産の回収の補填（装飾品を総資産から外して計算し直した差額）"

Key = tuple[int, int]  # (サーバーID, ユーザーID)


class ReliefError(RuntimeError):
    pass


def _copy(src: str, dst: str) -> None:
    """読み取り専用で開いて写す。元のバックアップには、何も書かない。"""
    s = sqlite3.connect(f"file:{os.path.abspath(src)}?mode=ro", uri=True)
    d = sqlite3.connect(dst)
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()


def relief_amounts(backup: str, applied_at: float, workdir: str) -> dict[Key, int]:
    """{(サーバー, ユーザー): 補填額}。補填額が 1 以上の人だけ。workdir に一時の写しを作る（呼び出し側が消す）。"""
    path = os.path.join(workdir, "relief.db")
    _copy(backup, path)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        initialize_db(conn, path)  # バックアップが古い版なら、いまの版まで上げる
        conn.commit()
    finally:
        conn.close()
    repos = open_repositories(path, strict=True)
    try:
        runner = RecallRunner(repos)
        guild_ids = [int(r[0]) for r in repos.db.conn.execute("SELECT DISTINCT guild_id FROM accounts")]
        out: dict[Key, int] = {}
        with repos.db.tx():
            for gid in guild_ids:
                for uid, (liquid, real, fixed) in runner.relief_inputs(gid, applied_at).items():
                    amount = recall.scale(liquid, fixed) - recall.scale(liquid, real)
                    if amount > 0:
                        out[(gid, uid)] = amount
        return out
    finally:
        repos.close()


def already_applied(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM ledger WHERE kind=? AND reason=? LIMIT 1", (KIND, REASON)).fetchone() is not None


def apply_relief(repos: RepositoryBundle, amounts: dict[Key, int]) -> int:
    """補填額を現金に足す。二重に払わないよう、台帳に同じ理由の記録があれば止める。払った合計を返す。

    トランザクションは呼び出し側が repos.db.tx() で 1 つにまとめる。
    """
    if already_applied(repos.db.conn):
        raise ReliefError("補填はもう払っています（台帳に記録があります）。")
    total = 0
    for (gid, uid), amount in sorted(amounts.items()):
        repos.account.ensure(gid, uid)
        paid = repos.account.apply(gid, uid, amount, REASON, kind=KIND)
        if paid != amount:
            raise ReliefError(f"補填額を足せませんでした（{amount} のうち {paid}）。")
        total += paid
    return total
