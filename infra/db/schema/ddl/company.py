"""会社・出資の DDL。"""

COMPANIES_V1_DDL = """
    CREATE TABLE IF NOT EXISTS companies (         -- 会社（v1 互換: v7 で accounts FK と CHECK を追加）
        guild_id      INTEGER NOT NULL,
        user_id       INTEGER NOT NULL,
        name          TEXT NOT NULL,
        kind          TEXT NOT NULL,
        level         INTEGER NOT NULL DEFAULT 1,
        funds         INTEGER NOT NULL DEFAULT 0,
        stock         REAL NOT NULL DEFAULT 0,
        stock_ts      REAL NOT NULL,
        upkeep_day    TEXT NOT NULL,
        unpaid_days   INTEGER NOT NULL DEFAULT 0,
        sold_total    INTEGER NOT NULL DEFAULT 0,
        created       REAL NOT NULL,
        dividend_rate REAL NOT NULL DEFAULT 0,
        PRIMARY KEY (guild_id, user_id)
    )"""

COMPANIES_DDL = """
    CREATE TABLE IF NOT EXISTS companies (         -- 会社（1人1社。事業所は1社に1つ）
        guild_id      INTEGER NOT NULL,
        user_id       INTEGER NOT NULL,
        name          TEXT NOT NULL,
        kind          TEXT NOT NULL,                 -- 事業所の種類（catalogs/company.yaml の kinds）
        level         INTEGER NOT NULL DEFAULT 1 CHECK (level >= 1),    -- 事業所のレベル
        funds         INTEGER NOT NULL DEFAULT 0 CHECK (funds >= 0),    -- 会社資金（個人の残高とは別）
        stock         REAL NOT NULL DEFAULT 0 CHECK (stock >= 0),       -- 倉庫の在庫（買取価格 1.0 倍のときの額）
        stock_ts      REAL NOT NULL,                 -- 在庫を、ここまで積んだ時刻
        upkeep_day    TEXT NOT NULL,                 -- 維持費を、この日（現地の日付）まで精算した
        unpaid_days   INTEGER NOT NULL DEFAULT 0 CHECK (unpaid_days >= 0),    -- 維持費を払えなかった日が、続いている日数
        sold_total    INTEGER NOT NULL DEFAULT 0 CHECK (sold_total >= 0),    -- これまでの出荷で、会社に入った額の合計
        created       REAL NOT NULL,
        dividend_rate REAL NOT NULL DEFAULT 0 CHECK (dividend_rate >= 0),      -- 出荷の買取代金のうち、出資者へ配る割合（#71）
        paused        INTEGER NOT NULL DEFAULT 0 CHECK (paused IN (0, 1)),     -- 1 なら生産を一時停止（変動費ゼロ・維持費のみ。#257）
        capital_grant_notified INTEGER NOT NULL DEFAULT 1 CHECK (capital_grant_notified IN (0, 1)), -- 0 なら v20 資本金付与の未通知
        day_sales     INTEGER NOT NULL DEFAULT 0 CHECK (day_sales >= 0),       -- upkeep_day の日の売上（出荷で会社に入った額。v24）
        day_costs     INTEGER NOT NULL DEFAULT 0 CHECK (day_costs >= 0),       -- upkeep_day の日の費用（維持費・変動費・広報費。v24）
        close_day     TEXT NOT NULL DEFAULT '',                                -- 直近に締めた日（'' はまだ締めていない。v24）
        close_sales   INTEGER NOT NULL DEFAULT 0 CHECK (close_sales >= 0),     -- 直近に締めた日の売上（v24）
        close_profit  INTEGER NOT NULL DEFAULT 0,                              -- 直近に締めた日の純益（売上 − 費用。赤字なら負。v24）
        ir_day        TEXT NOT NULL DEFAULT '',                                -- お知らせ（IR）を最後に出した日（1日1回。v24）
        flash_on      INTEGER NOT NULL DEFAULT 0 CHECK (flash_on IN (0, 1)),   -- 1 なら決算速報を告知チャンネルへ出す（v24）
        flash_posted_day TEXT NOT NULL DEFAULT '',                             -- 決算速報を投稿済みの締め日（二重投稿防止。v24）
        PRIMARY KEY (guild_id, user_id),
        FOREIGN KEY (guild_id, user_id) REFERENCES accounts (guild_id, user_id) ON DELETE CASCADE
    )"""

COMPANY_STAKES_V1_DDL = """
    CREATE TABLE IF NOT EXISTS company_stakes (    -- 会社への出資（v1 互換: v7 で FK と CHECK を追加）
        guild_id    INTEGER NOT NULL,
        owner_id    INTEGER NOT NULL,
        investor_id INTEGER NOT NULL,
        amount      INTEGER NOT NULL,
        dividends   INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (guild_id, owner_id, investor_id)
    )"""

COMPANY_STAKES_DDL = """
    CREATE TABLE IF NOT EXISTS company_stakes (    -- ほかの人の会社への出資（#71）
        guild_id    INTEGER NOT NULL,
        owner_id    INTEGER NOT NULL,              -- 会社の社長
        investor_id INTEGER NOT NULL,
        amount      INTEGER NOT NULL CHECK (amount > 0),              -- 出資額の合計（払い戻しはできない）
        dividends   INTEGER NOT NULL DEFAULT 0 CHECK (dividends >= 0),    -- これまでに受け取った配当の合計
        PRIMARY KEY (guild_id, owner_id, investor_id),
        CHECK (owner_id != investor_id),
        FOREIGN KEY (guild_id, owner_id) REFERENCES companies (guild_id, user_id) ON DELETE CASCADE,
        FOREIGN KEY (guild_id, investor_id) REFERENCES accounts (guild_id, user_id) ON DELETE CASCADE
    )"""

LIVING_COST_RUNS_DDL = """
    CREATE TABLE IF NOT EXISTS living_cost_runs (
        guild_id INTEGER PRIMARY KEY,
        day      TEXT NOT NULL
    )"""

COMPANY_BOND_OFFERS_DDL = """
    CREATE TABLE IF NOT EXISTS company_bond_offers ( -- 会社債の募集枠（#273）
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id   INTEGER NOT NULL DEFAULT 0,
        owner_id   INTEGER NOT NULL,
        target     INTEGER NOT NULL CHECK (target > 0),
        raised     INTEGER NOT NULL DEFAULT 0 CHECK (raised >= 0),
        term_days  INTEGER NOT NULL CHECK (term_days >= 1),
        base_rate  REAL    NOT NULL DEFAULT 0 CHECK (base_rate >= 0),
        bonus_rate REAL    NOT NULL DEFAULT 0 CHECK (bonus_rate >= 0),
        created    REAL    NOT NULL,
        expires_at REAL    NOT NULL,
        status     TEXT    NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed', 'filled', 'cancelled')),
        FOREIGN KEY (guild_id, owner_id) REFERENCES companies (guild_id, user_id) ON DELETE CASCADE
    )"""

COMPANY_BONDS_DDL = """
    CREATE TABLE IF NOT EXISTS company_bonds ( -- 業績連動型の会社債（#273。帝愛銀行から完全隔離）
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id      INTEGER NOT NULL DEFAULT 0,
        owner_id      INTEGER NOT NULL,
        lender_id     INTEGER NOT NULL,
        offer_id      INTEGER,
        principal     INTEGER NOT NULL CHECK (principal > 0),
        base_interest INTEGER NOT NULL DEFAULT 0 CHECK (base_interest >= 0),
        bonus_rate    REAL    NOT NULL DEFAULT 0 CHECK (bonus_rate >= 0),
        accrued_bonus INTEGER NOT NULL DEFAULT 0 CHECK (accrued_bonus >= 0),
        repaid        INTEGER NOT NULL DEFAULT 0 CHECK (repaid >= 0),
        term_days     INTEGER NOT NULL CHECK (term_days >= 1),
        issued_at     REAL    NOT NULL,
        due_at        REAL    NOT NULL,
        status        TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'overdue', 'repaid', 'defaulted', 'seized')),
        CHECK (owner_id != lender_id),
        FOREIGN KEY (guild_id, owner_id) REFERENCES companies (guild_id, user_id) ON DELETE CASCADE,
        FOREIGN KEY (guild_id, lender_id) REFERENCES accounts (guild_id, user_id) ON DELETE CASCADE
    )"""

STATEMENTS: tuple[str, ...] = (
    COMPANIES_DDL,
    COMPANY_STAKES_DDL,
    LIVING_COST_RUNS_DDL,
    COMPANY_BOND_OFFERS_DDL,
    COMPANY_BONDS_DDL,
)
