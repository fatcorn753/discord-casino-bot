"""廃止済みの地下闘技場の DDL（凍結）。

闘技場機能は v25 で表ごと削除した。ここは v1〜v7 の古い移行を、闘技場の表を持つ古い DB に対して
そのまま通すためだけに残す。新規 DB は作らない（ALL_STATEMENTS には含めない）。
"""

ARENA_TOURNAMENTS_DDL = """
    CREATE TABLE IF NOT EXISTS arena_tournaments (  -- 地下闘技場の、1日1回の大会（形式ごとに別の大会として、毎日両方開く）
        id      INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id INTEGER NOT NULL,
        day     TEXT    NOT NULL,
        format  TEXT    NOT NULL,              -- duel（1on1）/ royale（バトロワ）
        status  TEXT    NOT NULL DEFAULT 'semi_betting',  -- semi_betting -> semi_done -> final_betting -> done
        created REAL    NOT NULL
    )"""

ARENA_TOURNAMENTS_INDEX_DDL = """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_arena_tournaments_day ON arena_tournaments (guild_id, day, format)"""

ARENA_FIGHTERS_DDL = """
    CREATE TABLE IF NOT EXISTS arena_fighters (     -- 戦士（NPC。大会ごとに生成）
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        tournament_id INTEGER NOT NULL,
        name          TEXT    NOT NULL,
        base_power    INTEGER NOT NULL,
        group_no      INTEGER NOT NULL,          -- 準決勝の組（1on1は1〜2・バトロワは1〜4）
        stage         TEXT    NOT NULL DEFAULT 'semi' CHECK (stage IN ('semi', 'final', 'out')),  -- semi / final / out（脱落）
        bet_total     INTEGER NOT NULL DEFAULT 0 CHECK (bet_total >= 0), -- 大会を通じた、この戦士への賭け総額（武器の強さに使う）
        result        TEXT CHECK (result IS NULL OR result IN ('won', 'lost')),                       -- いまの段の結果（NULL 未決着 / won / lost）
        FOREIGN KEY (tournament_id) REFERENCES arena_tournaments (id) ON DELETE CASCADE
    )"""

ARENA_FIGHTERS_INDEX_DDL = """
    CREATE INDEX IF NOT EXISTS idx_arena_fighters ON arena_fighters (tournament_id)"""

ARENA_BETS_V1_DDL = """
    CREATE TABLE IF NOT EXISTS arena_bets (         -- 戦士への賭け（v1 互換: v6 で NPC 観客賭けを arena_npc_bets へ分離）
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        tournament_id INTEGER NOT NULL,
        stage         TEXT    NOT NULL,           -- semi / final（どの段への賭けか）
        fighter_id    INTEGER NOT NULL,
        user_id       INTEGER NOT NULL,
        amount        INTEGER NOT NULL,
        payout        INTEGER NOT NULL DEFAULT 0,
        settled       INTEGER NOT NULL DEFAULT 0,
        created       REAL    NOT NULL
    )"""

ARENA_BETS_DDL = """
    CREATE TABLE IF NOT EXISTS arena_bets (         -- プレイヤーの戦士への賭け（user_id > 0 のみ）
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        tournament_id INTEGER NOT NULL,
        stage         TEXT    NOT NULL CHECK (stage IN ('semi', 'final')),
        fighter_id    INTEGER NOT NULL,
        user_id       INTEGER NOT NULL CHECK (user_id > 0),
        amount        INTEGER NOT NULL CHECK (amount > 0),
        payout        INTEGER NOT NULL DEFAULT 0 CHECK (payout >= 0),
        settled       INTEGER NOT NULL DEFAULT 0 CHECK (settled IN (0, 1)),
        created       REAL    NOT NULL,
        FOREIGN KEY (tournament_id) REFERENCES arena_tournaments (id) ON DELETE CASCADE,
        FOREIGN KEY (fighter_id) REFERENCES arena_fighters (id) ON DELETE CASCADE
    )"""

ARENA_BETS_INDEX_DDL = """
    CREATE INDEX IF NOT EXISTS idx_arena_bets ON arena_bets (tournament_id, stage, fighter_id)"""

ARENA_BETS_USER_INDEX_DDL = """
    CREATE INDEX IF NOT EXISTS idx_arena_bets_user ON arena_bets (tournament_id, user_id)"""

ARENA_NPC_BETS_DDL = """
    CREATE TABLE IF NOT EXISTS arena_npc_bets (     -- NPC 観客による初期賭け
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        tournament_id INTEGER NOT NULL,
        stage         TEXT    NOT NULL CHECK (stage IN ('semi', 'final')),
        fighter_id    INTEGER NOT NULL,
        amount        INTEGER NOT NULL CHECK (amount > 0),
        settled       INTEGER NOT NULL DEFAULT 0 CHECK (settled IN (0, 1)),
        created       REAL    NOT NULL,
        FOREIGN KEY (tournament_id) REFERENCES arena_tournaments (id) ON DELETE CASCADE,
        FOREIGN KEY (fighter_id) REFERENCES arena_fighters (id) ON DELETE CASCADE
    )"""

ARENA_NPC_BETS_INDEX_DDL = """
    CREATE INDEX IF NOT EXISTS idx_arena_npc_bets ON arena_npc_bets (tournament_id, stage, fighter_id)"""

# v0 DB の欠落表を補うときに作るもの（旧 ALL_STATEMENTS のうち、v1 互換 DDL や v6 の分離で別に作られる分を除く）
LEGACY_ARENA_V1_STATEMENTS: tuple[str, ...] = (
    ARENA_TOURNAMENTS_DDL,
    ARENA_TOURNAMENTS_INDEX_DDL,
    ARENA_FIGHTERS_DDL,
    ARENA_FIGHTERS_INDEX_DDL,
    ARENA_BETS_INDEX_DDL,
    ARENA_BETS_USER_INDEX_DDL,
)
