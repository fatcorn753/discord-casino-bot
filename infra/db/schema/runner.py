"""PRAGMA user_version ベースの連番スキーママイグレーションランナー。"""

import os
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass

from infra.db.schema.ddl import create_all_tables
from infra.db.schema.invariants import capture_invariants, verify_invariants
from infra.db.schema.migrations_v36 import migrate_v35_to_v36
from infra.db.schema.migrations_v37 import migrate_v36_to_v37
from infra.db.schema.migrations_v38 import migrate_v37_to_v38
from infra.db.schema.migrations_v39 import migrate_v38_to_v39
from infra.db.schema.migrations_v40 import migrate_v39_to_v40
from infra.db.schema.migrations_v41 import migrate_v40_to_v41
from infra.db.schema.migrations_v42 import migrate_v41_to_v42

CURRENT_SCHEMA_VERSION = 42
MIN_SUPPORTED_SCHEMA_VERSION = 35


@dataclass(frozen=True)
class MigrationStep:
    """単一バージョンのスキーマ移行ステップ。"""

    version: int
    name: str
    fn: Callable[[sqlite3.Connection], None]
    prepare: Callable[[sqlite3.Connection], None] | None = None
    ignore_invariant_keys: tuple[str, ...] = ()


@dataclass(frozen=True)
class MigrationReport:
    """DB 初期化・マイグレーションの実行結果レポート。"""

    start_version: int
    end_version: int
    fresh: bool
    backup_paths: tuple[str, ...]
    applied: tuple[str, ...]
    invariants_checked: bool


# v0〜v35 の歴史的マイグレーションは v35 ベースライン統合時に削除済み（#339）。
# 今後のスキーマ変更（v36 以降）はここに MigrationStep を追記する。
MIGRATIONS: tuple[MigrationStep, ...] = (
    MigrationStep(
        version=36,
        name="v35_to_v36_realized_pnl_entries",
        fn=migrate_v35_to_v36,
    ),
    MigrationStep(
        version=37,
        name="v36_to_v37_market_event_book",
        fn=migrate_v36_to_v37,
    ),
    MigrationStep(
        version=38,
        name="v37_to_v38_company_guarantee_and_orders",
        fn=migrate_v37_to_v38,
    ),
    MigrationStep(
        version=39,
        name="v38_to_v39_anniversary_title",
        fn=migrate_v38_to_v39,
        # 称号を配るので、持ち物の総数は増える
        ignore_invariant_keys=("inventory_qty_sum",),
    ),
    MigrationStep(
        version=40,
        name="v39_to_v40_karakuri",
        fn=migrate_v39_to_v40,
    ),
    MigrationStep(
        version=41,
        name="v40_to_v41_karakuri_governor",
        fn=migrate_v40_to_v41,
    ),
    MigrationStep(
        version=42,
        name="v41_to_v42_karakuri_promos",
        fn=migrate_v41_to_v42,
    ),
)


def backup_database(conn: sqlite3.Connection, db_path: str, tag: str) -> str | None:
    """移行前の DB を SQLite Backup API で一時ファイル経由のアトミック保存する。"""
    if not db_path or db_path == ":memory:":
        return None
    backup = f"{db_path}.{tag}"
    if not os.path.exists(backup):
        tmp = f"{backup}.tmp"
        dst = sqlite3.connect(tmp)
        try:
            conn.backup(dst)
        finally:
            dst.close()
        os.replace(tmp, backup)
    return backup


def _has_user_tables(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' LIMIT 1").fetchone()
    return row is not None


def _current_user_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("PRAGMA user_version").fetchone()
    return int(row[0]) if row is not None else 0


def _init_fresh_db(conn: sqlite3.Connection, target_version: int) -> MigrationReport:
    conn.execute("BEGIN IMMEDIATE")
    try:
        create_all_tables(conn)
        conn.execute(f"PRAGMA user_version = {int(target_version)}")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return MigrationReport(
        start_version=0,
        end_version=target_version,
        fresh=True,
        backup_paths=(),
        applied=(),
        invariants_checked=False,
    )


def _run_step(conn: sqlite3.Connection, db_path: str, step: MigrationStep) -> str | None:
    backup = backup_database(conn, db_path, f"before-v{step.version}")
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("BEGIN IMMEDIATE")
    try:
        if step.prepare is not None:
            step.prepare(conn)
        before = capture_invariants(conn)
        step.fn(conn)
        after = capture_invariants(conn)
        if step.ignore_invariant_keys:
            ignored = set(step.ignore_invariant_keys)
            before = {k: v for k, v in before.items() if k not in ignored}
            after = {k: v for k, v in after.items() if k not in ignored}
        verify_invariants(before, after)
        fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_errors:
            raise RuntimeError(f"外部キー整合性チェックに失敗しました ({step.name}): {len(fk_errors)}件")
        conn.execute(f"PRAGMA user_version = {int(step.version)}")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")
    return backup


def initialize_db(
    conn: sqlite3.Connection,
    db_path: str,
    legacy_guild_id: int | None = None,
    *,
    steps: tuple[MigrationStep, ...] = MIGRATIONS,
    target_version: int = CURRENT_SCHEMA_VERSION,
) -> MigrationReport:
    """スキーマ版を確認し、新規作成または vN までの無損失マイグレーションを適用する。"""
    del legacy_guild_id  # v0 ギルドスコープ移行の廃止後も呼び出し互換性を維持する
    start_ver = _current_user_version(conn)
    if start_ver > target_version:
        raise RuntimeError(f"DB のスキーマ版 ({start_ver}) がこのコードの対応版 ({target_version}) より新しいです。")
    if start_ver == 0 and not _has_user_tables(conn):
        return _init_fresh_db(conn, target_version)
    if start_ver < MIN_SUPPORTED_SCHEMA_VERSION:
        raise RuntimeError(
            f"DB のスキーマ版 ({start_ver}) が最小対応版 ({MIN_SUPPORTED_SCHEMA_VERSION}) 未満です。"
            f"v{MIN_SUPPORTED_SCHEMA_VERSION} 対応版で先にマイグレーションしてください。"
        )
    backups: list[str] = []
    applied: list[str] = []
    current = start_ver
    for step in steps:
        if current < step.version <= target_version:
            backup = _run_step(conn, db_path, step)
            if backup is not None:
                backups.append(backup)
            applied.append(step.name)
            current = step.version
    return MigrationReport(
        start_version=start_ver,
        end_version=current,
        fresh=False,
        backup_paths=tuple(backups),
        applied=tuple(applied),
        invariants_checked=bool(applied),
    )
