"""PRAGMA user_version ベースの連番スキーママイグレーションランナー。"""

import os
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass

from infra.db.schema.ddl import create_all_tables, create_v1_missing_tables
from infra.db.schema.invariants import capture_invariants, verify_invariants
from infra.db.schema.migrations import (
    add_missing_columns,
    ensure_stage3_schema,
    migrate_to_guild_scope,
    retire_autoplay,
    stage3_schema_needs_sync,
)
from infra.db.schema.migrations_v1 import migrate_v0_to_v1
from infra.db.schema.migrations_v2 import migrate_v1_to_v2
from infra.db.schema.migrations_v3 import migrate_v2_to_v3
from infra.db.schema.migrations_v4 import migrate_v3_to_v4
from infra.db.schema.migrations_v5 import migrate_v4_to_v5
from infra.db.schema.migrations_v6 import migrate_v5_to_v6
from infra.db.schema.migrations_v7 import migrate_v6_to_v7
from infra.db.schema.migrations_v8 import migrate_v7_to_v8
from infra.db.schema.migrations_v9 import migrate_v8_to_v9
from infra.db.schema.migrations_v10 import migrate_v9_to_v10
from infra.db.schema.migrations_v11 import migrate_v10_to_v11
from infra.db.schema.migrations_v12 import migrate_v11_to_v12
from infra.db.schema.migrations_v13 import migrate_v12_to_v13
from infra.db.schema.migrations_v14 import migrate_v13_to_v14
from infra.db.schema.migrations_v15 import migrate_v14_to_v15
from infra.db.schema.migrations_v16 import migrate_v15_to_v16
from infra.db.schema.migrations_v17 import migrate_v16_to_v17
from infra.db.schema.migrations_v18 import migrate_v17_to_v18
from infra.db.schema.migrations_v19 import migrate_v18_to_v19
from infra.db.schema.migrations_v20 import migrate_v19_to_v20
from infra.db.schema.migrations_v21 import migrate_v20_to_v21
from infra.db.schema.migrations_v22 import migrate_v21_to_v22
from infra.db.schema.migrations_v23 import migrate_v22_to_v23
from infra.db.schema.migrations_v24 import migrate_v23_to_v24
from infra.db.schema.migrations_v25 import migrate_v24_to_v25
from infra.db.schema.migrations_v26 import migrate_v25_to_v26
from infra.db.schema.migrations_v27 import migrate_v26_to_v27
from infra.db.schema.migrations_v28 import migrate_v27_to_v28
from infra.db.schema.migrations_v29 import migrate_v28_to_v29
from infra.db.schema.migrations_v30 import migrate_v29_to_v30
from infra.db.schema.migrations_v31 import migrate_v30_to_v31
from infra.db.schema.migrations_v32 import migrate_v31_to_v32
from infra.db.schema.migrations_v33 import migrate_v32_to_v33
from infra.db.schema.migrations_v34 import migrate_v33_to_v34
from infra.db.schema.migrations_v35 import migrate_v34_to_v35

CURRENT_SCHEMA_VERSION = 35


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


def _prepare_v0(conn: sqlite3.Connection) -> None:
    """v0 DB の欠落表・欠落列・廃止テーブル（autoplay）を統合前に整合させる。"""
    create_v1_missing_tables(conn)
    add_missing_columns(conn)
    retire_autoplay(conn)


MIGRATIONS: tuple[MigrationStep, ...] = (
    MigrationStep(
        version=1,
        name="v0_to_v1_clean_dead_schema",
        fn=migrate_v0_to_v1,
        prepare=_prepare_v0,
    ),
    MigrationStep(
        version=2,
        name="v1_to_v2_split_users",
        fn=migrate_v1_to_v2,
    ),
    MigrationStep(
        version=3,
        name="v2_to_v3_split_teiai_bank_house",
        fn=migrate_v2_to_v3,
    ),
    MigrationStep(
        version=4,
        name="v3_to_v4_split_labor_profile",
        fn=migrate_v3_to_v4,
    ),
    MigrationStep(
        version=5,
        name="v4_to_v5_margin_and_horse_5nf",
        fn=migrate_v4_to_v5,
    ),
    MigrationStep(
        version=6,
        name="v5_to_v6_subtypes_sentinels_and_discord_ui",
        fn=migrate_v5_to_v6,
    ),
    MigrationStep(
        version=7,
        name="v6_to_v7_ledger_structured_and_integrity_fks",
        fn=migrate_v6_to_v7,
    ),
    MigrationStep(
        version=8,
        name="v7_to_v8_natural_composite_keys",
        fn=migrate_v7_to_v8,
    ),
    MigrationStep(
        version=9,
        name="v8_to_v9_rumors_pin_and_memo_common_signal",
        fn=migrate_v8_to_v9,
    ),
    MigrationStep(
        version=10,
        name="v9_to_v10_kyosai_offer_frames",
        fn=migrate_v9_to_v10,
    ),
    MigrationStep(
        version=11,
        name="v10_to_v11_kyosai_offer_auctions",
        fn=migrate_v10_to_v11,
    ),
    MigrationStep(
        version=12,
        name="v11_to_v12_raffle_bingo",
        fn=migrate_v11_to_v12,
    ),
    MigrationStep(
        version=13,
        name="v12_to_v13_skin_slot_per_game",
        fn=migrate_v12_to_v13,
    ),
    MigrationStep(
        version=14,
        name="v13_to_v14_kyosai_offer_side",
        fn=migrate_v13_to_v14,
    ),
    MigrationStep(
        version=15,
        name="v14_to_v15_kyosai_offer_relative_band",
        fn=migrate_v14_to_v15,
    ),
    MigrationStep(
        version=16,
        name="v15_to_v16_kyosai_offer_bids_standby",
        fn=migrate_v15_to_v16,
    ),
    MigrationStep(
        version=17,
        name="v16_to_v17_kyosai_reverse_auction_sell_bids_and_locks",
        fn=migrate_v16_to_v17,
    ),
    MigrationStep(
        version=18,
        name="v17_to_v18_kyosai_offer_absolute_band",
        fn=migrate_v17_to_v18,
    ),
    MigrationStep(
        version=19,
        name="v18_to_v19_periodic_gains_tax",
        fn=migrate_v18_to_v19,
    ),
    MigrationStep(
        version=20,
        name="v19_to_v20_company_capital_and_pause",
        fn=migrate_v19_to_v20,
        ignore_invariant_keys=("teiai_house_balance_sum", "companies_funds_sum"),
    ),
    MigrationStep(
        version=21,
        name="v20_to_v21_company_bonds",
        fn=migrate_v20_to_v21,
    ),
    MigrationStep(
        version=22,
        name="v21_to_v22_cdx_tranche",
        fn=migrate_v21_to_v22,
    ),
    MigrationStep(
        version=23,
        name="v22_to_v23_kyosai_band_abs_auction",
        fn=migrate_v22_to_v23,
    ),
    MigrationStep(
        version=24,
        name="v23_to_v24_company_ir_and_flash",
        fn=migrate_v23_to_v24,
    ),
    MigrationStep(
        version=25,
        name="v24_to_v25_retire_arena",
        fn=migrate_v24_to_v25,
        # 未精算の賭けの払い戻しで、残高の合計と台帳が変わる
        ignore_invariant_keys=("accounts_balance_sum", "ledger_count", "ledger_delta_sum"),
    ),
    MigrationStep(
        version=26,
        name="v25_to_v26_event_bonus_used",
        fn=migrate_v25_to_v26,
    ),
    MigrationStep(
        version=27,
        name="v26_to_v27_title_names",
        fn=migrate_v26_to_v27,
    ),
    MigrationStep(
        version=28,
        name="v27_to_v28_recall_runs",
        fn=migrate_v27_to_v28,
    ),
    MigrationStep(
        version=29,
        name="v28_to_v29_consult_tickets",
        fn=migrate_v28_to_v29,
    ),
    MigrationStep(
        version=30,
        name="v29_to_v30_redeem_legacy_stakes",
        fn=migrate_v29_to_v30,
        # 旧 #71 出資の現金強制償還により残高・台帳・会社資金・出資残高が移動する
        ignore_invariant_keys=(
            "accounts_balance_sum",
            "ledger_count",
            "ledger_delta_sum",
            "companies_funds_sum",
            "company_stakes_sum",
        ),
    ),
    MigrationStep(
        version=31,
        name="v30_to_v31_escape_recovery_columns",
        fn=migrate_v30_to_v31,
    ),
    MigrationStep(
        version=32,
        name="v31_to_v32_rework_labor_workers",
        fn=migrate_v31_to_v32,
        # 契約中の旧作業員の契約料返金により、残高合計と台帳が増える
        ignore_invariant_keys=("accounts_balance_sum", "ledger_count", "ledger_delta_sum"),
    ),
    MigrationStep(
        version=33,
        name="v32_to_v33_investment_funds",
        fn=migrate_v32_to_v33,
    ),
    MigrationStep(
        version=34,
        name="v33_to_v34_fund_sip_plans",
        fn=migrate_v33_to_v34,
    ),
    MigrationStep(
        version=35,
        name="v34_to_v35_scheduled_orders",
        fn=migrate_v34_to_v35,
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


def _cleanup_stray_autoplay(conn: sqlite3.Connection) -> None:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='autoplay'").fetchone():
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        retire_autoplay(conn)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def initialize_db(
    conn: sqlite3.Connection,
    db_path: str,
    legacy_guild_id: int | None = None,
    *,
    steps: tuple[MigrationStep, ...] = MIGRATIONS,
    target_version: int = CURRENT_SCHEMA_VERSION,
) -> MigrationReport:
    """スキーマ版を確認し、新規作成または vN までの無損失マイグレーションを適用する。"""
    start_ver = _current_user_version(conn)
    if start_ver > target_version:
        raise RuntimeError(f"DB のスキーマ版 ({start_ver}) がこのコードの対応版 ({target_version}) より新しいです。")
    if start_ver == 0 and not _has_user_tables(conn):
        return _init_fresh_db(conn, target_version)
    if start_ver == 0:
        migrate_to_guild_scope(conn, db_path, legacy_guild_id)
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
    if not applied:
        _cleanup_stray_autoplay(conn)
    if target_version >= CURRENT_SCHEMA_VERSION and stage3_schema_needs_sync(conn):
        conn.execute("BEGIN IMMEDIATE")
        try:
            ensure_stage3_schema(conn)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    return MigrationReport(
        start_version=start_ver,
        end_version=current,
        fresh=False,
        backup_paths=tuple(backups),
        applied=tuple(applied),
        invariants_checked=bool(applied),
    )
