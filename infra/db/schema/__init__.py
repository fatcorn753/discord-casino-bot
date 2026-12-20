"""DB スキーマ定義とマイグレーション。"""

from infra.db.schema.invariants import capture_invariants, diff_invariants, verify_invariants
from infra.db.schema.runner import (
    CURRENT_SCHEMA_VERSION,
    MIGRATIONS,
    MIN_SUPPORTED_SCHEMA_VERSION,
    MigrationReport,
    MigrationStep,
    backup_database,
    initialize_db,
)
from infra.db.schema.tables import (
    INVENTORY_DDL,
    SHOP_STOCK_DDL,
    create_tables,
    new_quiz_order,
)

__all__ = [
    "CURRENT_SCHEMA_VERSION",
    "INVENTORY_DDL",
    "MIGRATIONS",
    "MIN_SUPPORTED_SCHEMA_VERSION",
    "MigrationReport",
    "MigrationStep",
    "SHOP_STOCK_DDL",
    "backup_database",
    "capture_invariants",
    "create_tables",
    "diff_invariants",
    "initialize_db",
    "new_quiz_order",
    "verify_invariants",
]
