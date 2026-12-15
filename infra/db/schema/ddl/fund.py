"""投資信託（ファンド運用会社）の DDL。"""

FUNDS_DDL = """
    CREATE TABLE IF NOT EXISTS funds (
        guild_id           INTEGER NOT NULL,
        owner_id           INTEGER NOT NULL,
        cash               REAL    NOT NULL DEFAULT 0 CHECK (cash >= 0),
        total_units        REAL    NOT NULL DEFAULT 0 CHECK (total_units >= 0),
        hwm                REAL    NOT NULL DEFAULT 1000.0 CHECK (hwm > 0),
        mgmt_fee           REAL    NOT NULL DEFAULT 0.001 CHECK (mgmt_fee >= 0),
        perf_fee           REAL    NOT NULL DEFAULT 0.10 CHECK (perf_fee >= 0),
        owner_locked_units REAL    NOT NULL DEFAULT 0 CHECK (owner_locked_units >= 0),
        target_weights     TEXT    NOT NULL DEFAULT '{}',
        comment            TEXT    NOT NULL DEFAULT '',
        last_rebalance     REAL    NOT NULL DEFAULT 0,
        fee_ts             REAL    NOT NULL DEFAULT 0,
        created            REAL    NOT NULL,
        PRIMARY KEY (guild_id, owner_id),
        FOREIGN KEY (guild_id, owner_id) REFERENCES companies (guild_id, user_id) ON DELETE CASCADE
    )"""

FUND_HOLDINGS_DDL = """
    CREATE TABLE IF NOT EXISTS fund_holdings (
        guild_id INTEGER NOT NULL,
        owner_id INTEGER NOT NULL,
        symbol   TEXT    NOT NULL,
        units    REAL    NOT NULL DEFAULT 0 CHECK (units >= 0),
        PRIMARY KEY (guild_id, owner_id, symbol),
        FOREIGN KEY (guild_id, owner_id) REFERENCES funds (guild_id, owner_id) ON DELETE CASCADE
    )"""

FUND_POSITIONS_DDL = """
    CREATE TABLE IF NOT EXISTS fund_positions (
        guild_id    INTEGER NOT NULL,
        owner_id    INTEGER NOT NULL,
        investor_id INTEGER NOT NULL,
        units       REAL    NOT NULL DEFAULT 0 CHECK (units >= 0),
        cost_basis  REAL    NOT NULL DEFAULT 0 CHECK (cost_basis >= 0),
        PRIMARY KEY (guild_id, owner_id, investor_id),
        FOREIGN KEY (guild_id, owner_id) REFERENCES funds (guild_id, owner_id) ON DELETE CASCADE,
        FOREIGN KEY (guild_id, investor_id) REFERENCES accounts (guild_id, user_id) ON DELETE CASCADE
    )"""

FUND_NAV_HISTORY_DDL = """
    CREATE TABLE IF NOT EXISTS fund_nav_history (
        id       INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id INTEGER NOT NULL,
        owner_id INTEGER NOT NULL,
        ts       REAL    NOT NULL,
        nav      REAL    NOT NULL,
        aum      REAL    NOT NULL,
        FOREIGN KEY (guild_id, owner_id) REFERENCES funds (guild_id, owner_id) ON DELETE CASCADE
    )"""

FUND_NAV_HISTORY_INDEX_DDL = """
    CREATE INDEX IF NOT EXISTS idx_fund_nav_history_lookup
    ON fund_nav_history (guild_id, owner_id, ts)"""

FUND_SIP_PLANS_DDL = """
    CREATE TABLE IF NOT EXISTS fund_sip_plans (
        guild_id    INTEGER NOT NULL,
        owner_id    INTEGER NOT NULL,
        investor_id INTEGER NOT NULL,
        amount      INTEGER NOT NULL CHECK (amount > 0),
        last_day    TEXT    NOT NULL DEFAULT '',
        created     REAL    NOT NULL,
        PRIMARY KEY (guild_id, owner_id, investor_id),
        FOREIGN KEY (guild_id, owner_id) REFERENCES funds (guild_id, owner_id) ON DELETE CASCADE,
        FOREIGN KEY (guild_id, investor_id) REFERENCES accounts (guild_id, user_id) ON DELETE CASCADE
    )"""

STATEMENTS: tuple[str, ...] = (
    FUNDS_DDL,
    FUND_HOLDINGS_DDL,
    FUND_POSITIONS_DDL,
    FUND_NAV_HISTORY_DDL,
    FUND_NAV_HISTORY_INDEX_DDL,
    FUND_SIP_PLANS_DDL,
)
