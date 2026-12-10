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

  .venv/bin/python manage.py flows [--db PATH] [--days 7] [--guild サーバーID]
      経済の蛇口（増えたお金）と吐き口（消えたお金）をサーバーごとに集計する（読み取り専用。インフレの早期発見用）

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
from domain import flows as flows_mod  # noqa: E402
from domain.ports.repos import IGuildRepo, IWalletRepo  # noqa: E402
from infra.clock import offset_hours  # noqa: E402
from infra.db import flows_reader  # noqa: E402
from infra.db.repositories import RepositoryBundle, open_repositories  # noqa: E402
from infra.db.schema import (  # noqa: E402
    CURRENT_SCHEMA_VERSION,
    MigrationReport,
    initialize_db,
    recall_relief,
)
from infra.db.schema.recall import RecallError, RecallReport, RecallRunner  # noqa: E402
from infra.paths import CONFIG_PATH as _CONFIG_PATH  # noqa: E402
from infra.paths import DB_PATH as _DB_PATH  # noqa: E402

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
    return RecallRunner(repos)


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
        print(f"  回収額の分布（人数）: {a['recalled_buckets']}")
        moved = {t: f"{b['rows'][t]}→{a['rows'][t]}" for t in b["rows"] if b["rows"][t] != a["rows"][t]}
        print(f"  行数の変化: {moved or 'なし'}")
    s = report.summary()
    print(f"合計: {s['users']} 人、回収額 {s['recalled_total']:,}、決済できなかった小口の証券 {s['unsold']} 件")
    if show_users:
        for u in sorted(report.users, key=lambda u: (u.guild_id, -u.recalled)):
            print(
                f"  {u.guild_id} {u.user_id}: ×{u.ratio:.4f} 純資産 {u.net_before:,} → {u.net_after:,}"
                f"（回収 {u.recalled:,}）"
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


def _print_relief(amounts: dict[tuple[int, int], int], show_users: bool) -> None:
    values = sorted(amounts.values())
    print(f"補填の対象: {len(values)} 人、合計 {sum(values):,}")
    if values:
        print(f"  1 人あたり: 最小 {values[0]:,} / 中央値 {values[len(values) // 2]:,} / 最大 {values[-1]:,}")
        for gid in sorted({g for g, _ in amounts}):
            mine = [v for (g, _), v in amounts.items() if g == gid]
            print(f"  サーバー {gid}: {len(mine)} 人、{sum(mine):,}")
    if show_users:
        for (gid, uid), v in sorted(amounts.items(), key=lambda kv: (kv[0][0], -kv[1])):
            print(f"  {gid} {uid}: {v:,}")


def cmd_recall_relief(args: argparse.Namespace, target_db: str) -> int:
    """回収の補填（#377）。--apply なしは額を計算して見せるだけ（元の DB は変えない）。"""
    try:
        src = sqlite3.connect(f"file:{os.path.abspath(target_db)}?mode=ro", uri=True)
        try:
            row = src.execute("SELECT applied_at, backup FROM recall_runs ORDER BY id LIMIT 1").fetchone()
            applied = row is not None and recall_relief.already_applied(src)
        finally:
            src.close()
        if row is None:
            print("エラー: この DB では、資産の回収をまだ流していません。", file=sys.stderr)
            return 2
        if applied:
            print("エラー: 補填はもう払っています（台帳に記録があります）。", file=sys.stderr)
            return 2
        applied_at, recorded_backup = row
        backup = args.backup or recorded_backup
        if not backup or not os.path.exists(backup):
            print(
                f"エラー: 回収前のバックアップ {backup!r} が見つかりません。--backup で指定してください。",
                file=sys.stderr,
            )
            return 2
        with tempfile.TemporaryDirectory() as tmpdir:
            amounts = recall_relief.relief_amounts(backup, applied_at, tmpdir)
        if not args.apply:
            print("プレビュー（回収前のバックアップの写しで計算した額。DB は変えていません）")
            _print_relief(amounts, args.users)
            return 0
        tag = time.strftime("%Y%m%d-%H%M%S")
        safety = f"{target_db}.bak-pre-relief-{tag}"
        _copy_db(target_db, safety)
        repos = open_repositories(target_db, strict=True)
        try:
            with repos.db.tx():
                total = recall_relief.apply_relief(repos, amounts)
            _assert_integrity(repos.db.conn)
        finally:
            repos.close()
        print(f"補填しました（合計 {total:,}、バックアップ {safety}）")
        _print_relief(amounts, args.users)
        return 0
    except (recall_relief.ReliefError, RecallError, RuntimeError, sqlite3.Error) as exc:
        print(f"エラー: 補填に失敗しました（変更は取り消しました）: {exc}", file=sys.stderr)
        return 1


ANNOUNCE_BODY_MAX = 4000  # 埋め込みの本文の上限 4096 字に収める


def _day_text(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def _kind_label(kind: str, labels: dict[str, str]) -> str:
    return labels.get(kind, kind)


def _kind_line(t: flows_mod.KindTotal, labels: dict[str, str], *, drain: bool) -> str:
    amount = -t.net if drain else t.net
    mixed = f"（＋{t.pos:,} / −{-t.neg:,}）" if t.pos and t.neg else ""
    return f"  {_kind_label(t.kind, labels):<24s}{amount:>14,}{f'  {t.count:,}件' if t.count else ''}{mixed}"


def format_flows(
    guild_id: int, name: str, data: flows_reader.GuildFlowData, days: int, since: float, until: float
) -> str:
    """1 サーバー分の集計を人間向けの文字列にする（人名・ユーザーID は出さない）。"""
    from cogs.economy.financials import KIND_LABELS  # discord を読み込むので、使うときだけ

    labels = {**KIND_LABELS, flows_mod.HOUSE_GRANT_KIND: "会社の買取（帝愛が新しく出した分）"}
    s = flows_mod.summarize(data.rows, data.house_grants)
    out = [
        f"== サーバー {guild_id}  {name or '?'} ==",
        f"期間: {_day_text(since)} 〜 {_day_text(until)}（{days}日）  アクティブ: {data.active_users:,}人",
        "",
        "【蛇口】増えたお金（機関 → プレイヤー）",
        *[_kind_line(t, labels, drain=False) for t in s.faucets],
        f"  {'合計':<24s}{s.faucet_total:>14,}",
        "",
        "【吐き口】消えたお金（プレイヤー → 機関）",
        *[_kind_line(t, labels, drain=True) for t in s.drains],
        f"  {'合計':<24s}{s.drain_total:>14,}",
        "",
        f"差し引き（蛇口 − 吐き口）: {s.net:+,}  / 1日あたり {s.net / days:+,.0f}",
    ]
    if s.group_nets or s.game_nets:
        out += ["", "【純額】賭け金と払い戻しなど、対になるものの合計（＋は M が増えた、−は減った）"]
        out += [f"  {label:<24s}{net:>+14,}" for label, net in s.group_nets]
        out += [f"  ゲーム:{game:<18s}{net:>+14,}" for game, net in s.game_nets]
    out += [
        "",
        f"内側の移動（参考）: 総額 {s.internal_gross:,} / 純額 {s.internal_net:+,}"
        "（純額が 0 でないのは、P2P の手数料など機関へ出た分や、預金・会社資金への移し替え）",
    ]
    if s.unclassified:
        out += ["", "【未分類】分類表に無い kind（domain/flows.py に足す）"]
        out += [f"  {t.kind or '(kind なし)':<24s}{t.net:>+14,}  {t.count:,}件" for t in s.unclassified]
    else:
        out += ["未分類: なし"]
    sup = data.supply
    per = f"{sup.total // data.active_users:,}" if data.active_users else "-"
    start = flows_mod.start_supply_estimate(sup, s.net)
    rate = flows_mod.growth_rate(start, s.net)
    out += [
        "",
        f"今のお金の総量 M: {sup.total:,}  （現金 {sup.cash:,} / 預金 {sup.deposits:,} / 会社資金 {sup.company_funds:,}）",
        f"  1人あたり（アクティブ人数で割る）: {per}",
        f"期間の初めの M（推定 = M − 差し引き）: {start:,}  増加率: " + (f"{rate:+.1%}" if rate is not None else "-"),
        "※ 買取プールから出た分と、維持費・変動費は台帳に出ないので含まない",
    ]
    return "\n".join(out)


def _utc_offset_hours() -> float:
    """会社の日付の切り替えと同じ時差。config.json が無ければ既定値。"""
    try:
        return offset_hours(_read_config())
    except (OSError, ValueError):
        return offset_hours({})


def cmd_flows(args: argparse.Namespace, target_db: str) -> int:
    until = time.time()
    since = until - args.days * 86400
    try:
        conn = flows_reader.open_readonly(target_db)
        try:
            names = flows_reader.guild_names(conn)
            reports = flows_reader.read_all(conn, since, until, args.guild, _utc_offset_hours())
        finally:
            conn.close()
    except sqlite3.Error as e:
        print(f"エラー: DB を読めませんでした（{e}）。migrate 済みの DB を指定してください。", file=sys.stderr)
        return 2
    if not reports:
        print("期間内に台帳の記録があるサーバーはありません。")
    for data in reports:
        print(format_flows(data.guild_id, names.get(data.guild_id, ""), data, args.days, since, until))
        print()
    return 0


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
    rr = sub.add_parser("recall-relief", help="資産の回収の補填（一回きり、#377）。--apply なしはプレビュー")
    rr.add_argument("--db", default=None, help="対象の SQLite DB ファイルパス")
    rr.add_argument("--apply", action="store_true", help="本当に払う（Bot を止めてから）。なしは額を見せるだけ")
    rr.add_argument("--backup", default="", help="回収前のバックアップ（既定は recall_runs に記録した場所）")
    rr.add_argument("--users", action="store_true", help="人ごとの補填額も出す（ユーザーID）")
    f = sub.add_parser("flows", help="経済の蛇口と吐き口の集計（読み取り専用）")
    f.add_argument("--db", default=None, help="対象の SQLite DB ファイルパス")
    f.add_argument("--days", type=int, default=7, help="集計する日数（既定 7）")
    f.add_argument("--guild", type=int, default=None, help="1つのサーバーだけ集計する（サーバーID）")
    args = p.parse_args(argv)
    if args.command == "flows" and args.days <= 0:
        print("エラー: --days は 1 以上にしてください。", file=sys.stderr)
        return 2
    if args.command in ("migrate", "recall", "flows", "recall-relief"):
        target_db = args.db or DB_PATH
        if not os.path.exists(target_db):
            print(f"エラー: {target_db} が見つかりません。", file=sys.stderr)
            return 2
        if args.command == "flows":
            return cmd_flows(args, target_db)
        if args.command == "recall-relief":
            return cmd_recall_relief(args, target_db)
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
