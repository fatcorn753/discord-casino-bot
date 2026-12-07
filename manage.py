"""持ち主向けの管理ツール（Discord のコマンドではなく、サーバーの端末で実行する）。

使い方（サーバーで、Bot のフォルダの中で）:
  .venv/bin/python manage.py grant <サーバーID> <ユーザーID> <金額> [理由]   ペリカを付与する
  .venv/bin/python manage.py servers                                    サーバーの許可状況を見る
  .venv/bin/python manage.py migrate [--db PATH] [--check] [--legacy-guild-id ID]  スキーマ移行・検証
  .venv/bin/python manage.py announce 本文.txt [--title 見出し] [--guild ID] [--send]
      お知らせを許可済みの全サーバー（--guild なら1つ）の告知チャンネルへ出す。--send なしは送り先の確認だけ
  .venv/bin/python manage.py recall [--db PATH] [--apply] [--tag TAG] [--users] [--json PATH]
      資産の回収（一回きり。docs/denomination-plan.md）。--apply なしは DB の写しで流して結果を見るだけ。
      --apply は Bot を止めてから。バックアップ（<DB>.bak-pre-recall-<TAG>）を取り、1 トランザクションで流す

Bot の起動中に実行しても安全（SQLite の同じ DB に、トランザクションで書き込む）。ただし recall --apply は Bot を止めてから。
"""

import argparse
import json
import os
import sqlite3
import sys
import tempfile
import time

from infra.catalogs import bind_catalogs

bind_catalogs()

from domain import approval  # noqa: E402
from domain.ports.repos import IGuildRepo, IWalletRepo  # noqa: E402
from infra.db.repositories import RepositoryBundle, open_repositories  # noqa: E402
from infra.db.schema import CURRENT_SCHEMA_VERSION, MigrationReport, initialize_db  # noqa: E402
from infra.db.schema.recall import RecallError, RecallReport, RecallRunner  # noqa: E402
from infra.paths import CONFIG_PATH as _CONFIG_PATH  # noqa: E402
from infra.paths import DB_PATH as _DB_PATH  # noqa: E402
from services.admin import AdminService  # noqa: E402

CONFIG_PATH = str(_CONFIG_PATH)
DB_PATH = str(_DB_PATH)
LABEL = {approval.APPROVED: "許可", approval.PENDING: "承認待ち", approval.DENIED: "断った"}


def cmd_grant(wallet: IWalletRepo, args) -> int:
    balance = wallet.for_guild(args.guild_id).credit(args.user_id, args.amount, f"付与（管理）{args.reason}".strip())
    print(
        f"付与しました: サーバー {args.guild_id} / ユーザー {args.user_id} に {args.amount:,}ペリカ（残高 {balance:,}）"
    )
    return 0


def cmd_servers(guild: IGuildRepo, _args) -> int:
    rows = guild.list_guild_status()
    if not rows:
        print("記録されているサーバーはありません。")
    for r in rows:
        print(f"{LABEL.get(r['status'], r['status']):6s} {r['guild_id']}  {r['name'] or '?'}")
    return 0


def _open_migrate_conn(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _assert_integrity(conn: sqlite3.Connection) -> None:
    row = conn.execute("PRAGMA integrity_check").fetchone()
    status = str(row[0]) if row is not None else "unknown"
    if status != "ok":
        raise RuntimeError(f"PRAGMA integrity_check に失敗しました: {status}")


def _verify_copy(target_db: str, legacy_guild_id: int | None) -> tuple[MigrationReport, MigrationReport]:
    with tempfile.TemporaryDirectory() as tmpdir:
        copy_path = os.path.join(tmpdir, os.path.basename(target_db) or "copy.db")
        src = sqlite3.connect(f"file:{os.path.abspath(target_db)}?mode=ro", uri=True)
        dst = sqlite3.connect(copy_path)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        conn = _open_migrate_conn(copy_path)
        try:
            first = initialize_db(conn, copy_path, legacy_guild_id)
            _assert_integrity(conn)
            second = initialize_db(conn, copy_path, legacy_guild_id)
            _assert_integrity(conn)
        finally:
            conn.close()
        if second.applied:
            raise RuntimeError(f"2回目の初期化が冪等ではありません: {second.applied}")
        return first, second


def _migrate_direct(target_db: str, legacy_guild_id: int | None) -> MigrationReport:
    conn = _open_migrate_conn(target_db)
    try:
        report = initialize_db(conn, target_db, legacy_guild_id)
        _assert_integrity(conn)
        return report
    finally:
        conn.close()


def cmd_migrate(args: argparse.Namespace, target_db: str) -> int:
    """DB スキーマの移行（または一時コピーでの事前検証）を実行する。"""
    try:
        if args.check:
            report, second = _verify_copy(target_db, args.legacy_guild_id)
            print(
                f"検証OK (check): version={report.start_version}->{second.end_version}/{CURRENT_SCHEMA_VERSION} "
                f"applied={list(report.applied)} invariants={'ok' if report.invariants_checked else 'skipped'} "
                "integrity=ok idempotent=ok"
            )
            return 0
        report = _migrate_direct(target_db, args.legacy_guild_id)
        print(
            f"移行完了: version={report.start_version}->{report.end_version}/{CURRENT_SCHEMA_VERSION} "
            f"applied={list(report.applied)} backups={list(report.backup_paths)} integrity=ok"
        )
        return 0
    except (RuntimeError, ValueError, sqlite3.Error) as exc:
        print(f"エラー: マイグレーションに失敗しました: {exc}", file=sys.stderr)
        return 1


def _copy_db(src_path: str, dst_path: str) -> None:
    """読み取り専用で開いて、SQLite の Backup API で写す（書き込み中の DB でも一貫した写しになる）。"""
    src = sqlite3.connect(f"file:{os.path.abspath(src_path)}?mode=ro", uri=True)
    dst = sqlite3.connect(dst_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def _recall_runner(repos: RepositoryBundle) -> RecallRunner:
    admin = AdminService(repos.wallet, repos.rtp, repos.pachinko, repos.shop)
    return RecallRunner(repos, admin.grant_named_title)


def _ratio_text(v: float | None) -> str:
    return "—" if v is None else f"{v:.2f}"


def _print_recall(report: RecallReport, show_users: bool) -> None:
    for gid, snap in report.guilds.items():
        b, a = snap["before"], snap["after"]
        print(f"■ サーバー {gid}（{b['users']} 人）")
        for key, label in (
            ("cash_total", "現金の合計"),
            ("cash_median", "現金の中央値"),
            ("liquid_total", "流動資産の合計"),
            ("liquid_median", "流動資産の中央値"),
            ("deposits", "預金"),
            ("company_funds", "会社の資金"),
            ("bank_cash", "帝愛銀行の手元"),
            ("bank_loaned", "帝愛銀行の地下融資"),
            ("jackpot", "ジャックポット"),
            ("house_pool", "帝愛物産の買取プール"),
        ):
            print(f"  {label}: {round(b[key]):,} → {round(a[key]):,}")
        print(
            f"  準備率: {_ratio_text(b['reserve_ratio'])} → {_ratio_text(a['reserve_ratio'])}"
            f"（コア {_ratio_text(b['core_reserve_ratio'])} → {_ratio_text(a['core_reserve_ratio'])}）"
        )
        print(f"  プレイヤーのお金の縮小率（機関の残高に使う）: {a['money_factor']:.4f}")
        print(f"  圧縮率: 最小 {a['ratio_min']:.3f} / 中央値 {a['ratio_median']:.3f} / 最大 {a['ratio_max']:.3f}")
        print(f"  回収額の分布（人数）: {a['recalled_buckets']}  記念称号: {a['titled']} 人")
        moved = {t: f"{b['rows'][t]}→{a['rows'][t]}" for t in b["rows"] if b["rows"][t] != a["rows"][t]}
        print(f"  行数の変化: {moved or 'なし'}")
    s = report.summary()
    print(
        f"合計: {s['users']} 人、回収額 {s['recalled_total']:,}、記念称号 {s['titled']} 人、"
        f"売れなかった証券 {s['unsold']} 件"
    )
    if show_users:
        for u in sorted(report.users, key=lambda u: (u.guild_id, -u.recalled)):
            print(
                f"  {u.guild_id} {u.user_id}: ×{u.ratio:.4f} 純資産 {u.net_before:,} → {u.net_after:,}"
                f"（回収 {u.recalled:,}）{' 🎈' if u.titled else ''}"
            )


def _run_recall(repos: RepositoryBundle, tag: str, backup: str, *, apply: bool) -> RecallReport:
    runner = _recall_runner(repos)
    if runner.already_applied():
        raise RecallError("この DB では、資産の回収をもう流しています（recall_runs に記録があります）。")
    for found, message in (
        (runner.unsupported(), "換算の規則をまだ入れていないものがあります"),
        (runner.blockers(), "決着していない進行中のお金があります"),
    ):
        if not found:
            continue
        text = f"{message}: " + "、".join(found)
        if apply:
            raise RecallError(text + "。--apply を中止しました。")
        print(f"警告: {text}（--apply は止まります）", file=sys.stderr)
    now = repos.db.now_ts()
    with repos.db.tx():
        report = runner.run(now)
        runner.record(report, tag, now, backup)
    _assert_integrity(repos.db.conn)
    return report


def cmd_recall(args: argparse.Namespace, target_db: str) -> int:
    """資産の回収。--apply なしは一時コピーで流して結果を見せるだけ（元の DB は変えない）。"""
    tag = args.tag or time.strftime("%Y%m%d-%H%M%S")
    try:
        if not args.apply:
            with tempfile.TemporaryDirectory() as tmpdir:
                copy_path = os.path.join(tmpdir, "recall-preview.db")
                _copy_db(target_db, copy_path)
                repos = open_repositories(copy_path, strict=True)
                try:
                    report = _run_recall(repos, tag, "", apply=False)
                finally:
                    repos.close()
            print("プレビュー（DB の写しで流した結果。元の DB は変えていません）")
        else:
            backup = f"{target_db}.bak-pre-recall-{tag}"
            if os.path.exists(backup):
                print(f"エラー: バックアップ {backup} がすでにあります。--tag を変えてください。", file=sys.stderr)
                return 2
            _copy_db(target_db, backup)
            repos = open_repositories(target_db, strict=True)
            try:
                report = _run_recall(repos, tag, backup, apply=True)
            finally:
                repos.close()
            print(f"適用しました（タグ {tag}、バックアップ {backup}）")
        _print_recall(report, args.users)
        if args.json:
            with open(args.json, "w", encoding="utf-8") as f:
                json.dump(report.summary(), f, ensure_ascii=False, indent=2)
        return 0
    except (RecallError, RuntimeError, sqlite3.Error) as exc:
        print(f"エラー: 資産の回収に失敗しました（変更は取り消しました）: {exc}", file=sys.stderr)
        return 1


ANNOUNCE_BODY_MAX = 4000  # 埋め込みの本文の上限 4096 字に収める


def _read_config() -> dict:
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return json.load(f)


async def _announce_on_ready(client, guild_repo: IGuildRepo, config: dict, args, body: str) -> int:
    """接続後に送り先を決めて、--send なら送る。/運営 お知らせ と同じ送り先・見た目にする。"""
    import discord

    from cogs.admin.broadcast import broadcast, destination
    from cogs.shared.tasks import allowed_guilds

    guilds = allowed_guilds(client, guild_repo, config)
    if args.guild is not None:
        guilds = [g for g in guilds if g.id == args.guild]
    if not guilds:
        print(
            "エラー: 送り先のサーバーがありません（許可済みで、Bot が参加しているサーバーだけ送れます）。",
            file=sys.stderr,
        )
        return 1
    for g in guilds:
        ch = destination(g, guild_repo)
        print(
            f"送り先: {g.name}（{g.id}） → {'#' + ch.name if isinstance(ch, discord.abc.GuildChannel) else 'チャンネルなし'}"
        )
    if not args.send:
        print("確認だけです。送るときは --send を付けてください。")
        return 0
    done, failed = await broadcast(guilds, guild_repo, args.title.strip()[:200], body)
    print(f"送りました: {len(done)}サーバー {', '.join(done)}")
    for f in failed:
        print(f"送れませんでした: {f}", file=sys.stderr)
    return 1 if failed else 0


def cmd_announce(guild_repo: IGuildRepo, args) -> int:
    """Bot と同じトークンで一時的に接続して、お知らせを出す（起動中の Bot は止めなくてよい）。"""
    import asyncio

    import discord

    with open(args.body_file, encoding="utf-8") as f:
        body = f.read().strip()
    if not body or len(body) > ANNOUNCE_BODY_MAX:
        print(f"エラー: 本文は 1〜{ANNOUNCE_BODY_MAX:,} 字にしてください（いま {len(body):,} 字）。", file=sys.stderr)
        return 2
    config = _read_config()
    client = discord.Client(intents=discord.Intents(guilds=True))
    result = {"rc": 1}

    @client.event
    async def on_ready():
        try:
            result["rc"] = await _announce_on_ready(client, guild_repo, config, args, body)
        finally:
            await client.close()

    asyncio.run(client.start((config.get("token") or "").strip()))
    return result["rc"]


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="カジノBot の管理ツール")
    sub = p.add_subparsers(dest="command", required=True)
    g = sub.add_parser("grant", help="ペリカを付与する")
    g.add_argument("guild_id", type=int)
    g.add_argument("user_id", type=int)
    g.add_argument("amount", type=int)
    g.add_argument("reason", nargs="?", default="")
    sub.add_parser("servers", help="サーバーの許可状況")
    m = sub.add_parser("migrate", help="DB スキーマを移行・検証する")
    m.add_argument("--db", default=None, help="対象の SQLite DB ファイルパス")
    m.add_argument("--check", action="store_true", help="元 DB を変更せず一時コピーで移行・整合性を検証する")
    m.add_argument("--legacy-guild-id", type=int, default=None, help="旧DBの引き継ぎ先サーバーID")
    a = sub.add_parser("announce", help="お知らせを告知チャンネルへ出す")
    a.add_argument("body_file", help="本文のテキストファイル（UTF-8）")
    a.add_argument("--title", default="", help="見出し（空なら「📢 お知らせ」）")
    a.add_argument("--guild", type=int, default=None, help="1つのサーバーだけに送る（サーバーID）")
    a.add_argument("--send", action="store_true", help="実際に送る（なしなら送り先の確認だけ）")
    r = sub.add_parser("recall", help="資産の回収（一回きり）。--apply なしはプレビュー")
    r.add_argument("--db", default=None, help="対象の SQLite DB ファイルパス")
    r.add_argument("--apply", action="store_true", help="本当に流す（Bot を止めてから）。なしは DB の写しで流すだけ")
    r.add_argument("--tag", default="", help="実行の名前（バックアップのファイル名にも使う。既定は日時）")
    r.add_argument("--users", action="store_true", help="人ごとの圧縮率と回収額も出す（ユーザーID）")
    r.add_argument("--json", default="", help="要約を JSON で書き出す先")
    args = p.parse_args(argv)
    if args.command in ("migrate", "recall"):
        target_db = args.db or DB_PATH
        if not os.path.exists(target_db):
            print(f"エラー: {target_db} が見つかりません。", file=sys.stderr)
            return 2
        return cmd_migrate(args, target_db) if args.command == "migrate" else cmd_recall(args, target_db)
    if args.command == "grant" and not (0 < args.amount <= 10_000_000 and args.guild_id > 0 and args.user_id > 0):
        print("エラー: サーバーID・ユーザーIDは正の数、金額は 1〜10,000,000 にしてください。", file=sys.stderr)
        return 2
    if not os.path.exists(DB_PATH):
        print(f"エラー: {DB_PATH} が見つかりません。Bot のフォルダの中で実行してください。", file=sys.stderr)
        return 2
    repos = open_repositories(DB_PATH, strict=True)
    try:
        if args.command == "grant":
            return cmd_grant(repos.wallet, args)
        if args.command == "announce":
            return cmd_announce(repos.guild, args)
        return cmd_servers(repos.guild, args)
    finally:
        repos.close()


if __name__ == "__main__":
    sys.exit(main())
