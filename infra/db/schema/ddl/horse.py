"""競走馬・所有権・帝愛競売・レース・出走登録・出走馬・馬券・組合せオッズの DDL。"""

HORSES_DDL = """
    CREATE TABLE IF NOT EXISTS horses (          -- 競走馬の個体マスタ・成績（所有状態は子表へ分離）
        id       INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id INTEGER NOT NULL,
        status   TEXT    NOT NULL DEFAULT 'owned' CHECK (status IN ('owned', 'auction', 'retired', 'escrow')),
        name     TEXT    NOT NULL,
        coat     TEXT    NOT NULL,
        silks    TEXT    NOT NULL,
        speed    INTEGER NOT NULL,
        stamina  INTEGER NOT NULL,
        power    INTEGER NOT NULL,
        guts     INTEGER NOT NULL,
        races    INTEGER NOT NULL DEFAULT 0 CHECK (races >= 0),
        wins     INTEGER NOT NULL DEFAULT 0 CHECK (wins >= 0),
        places   INTEGER NOT NULL DEFAULT 0 CHECK (places >= 0),
        earnings INTEGER NOT NULL DEFAULT 0 CHECK (earnings >= 0),
        bonus    INTEGER NOT NULL DEFAULT 0 CHECK (bonus >= 0),
        created  REAL    NOT NULL,
        style    TEXT
    )"""

HORSE_OWNERSHIP_DDL = """
    CREATE TABLE IF NOT EXISTS horse_ownership ( -- 馬主と競走馬の所有関係（owner_id > 0 のみ保持）
        horse_id INTEGER PRIMARY KEY,
        guild_id INTEGER NOT NULL,
        owner_id INTEGER NOT NULL CHECK (owner_id > 0),
        FOREIGN KEY (horse_id) REFERENCES horses (id) ON DELETE CASCADE
    )"""

HORSE_OWNERSHIP_INDEX_DDL = """
    CREATE INDEX IF NOT EXISTS idx_horse_ownership_owner ON horse_ownership (guild_id, owner_id)"""

HORSE_AUCTION_LISTINGS_DDL = """
    CREATE TABLE IF NOT EXISTS horse_auction_listings ( -- 帝愛の差押競売に出ている馬
        horse_id  INTEGER PRIMARY KEY,
        guild_id  INTEGER NOT NULL,
        listed_at REAL    NOT NULL,
        FOREIGN KEY (horse_id) REFERENCES horses (id) ON DELETE CASCADE
    )"""

HORSE_AUCTION_LISTINGS_INDEX_DDL = """
    CREATE INDEX IF NOT EXISTS idx_horse_auction_listings_guild ON horse_auction_listings (guild_id, listed_at, horse_id)"""


HORSE_RACES_DDL = """
    CREATE TABLE IF NOT EXISTS horse_races (     -- レース（定時と臨時）
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id    INTEGER NOT NULL,
        kind        TEXT    NOT NULL CHECK (kind IN ('regular', 'special')),
        start_at    REAL    NOT NULL,
        entry_close REAL    NOT NULL,
        bet_close   REAL    NOT NULL,
        status      TEXT    NOT NULL CHECK (status IN ('entry', 'betting', 'done')),
        distance    INTEGER NOT NULL DEFAULT 0,
        going       TEXT    NOT NULL DEFAULT '',
        created     REAL    NOT NULL
    )"""

HORSE_RACES_INDEX_DDL = """
    CREATE INDEX IF NOT EXISTS horse_races_status ON horse_races (guild_id, status, start_at)"""


HORSE_RACE_REGISTRATIONS_DDL = """
    CREATE TABLE IF NOT EXISTS horse_race_registrations ( -- 出走申し込み（締切前のみ保持）
        race_id  INTEGER NOT NULL,
        horse_id INTEGER NOT NULL,
        owner_id INTEGER NOT NULL CHECK (owner_id > 0),
        name     TEXT    NOT NULL,
        coat     TEXT    NOT NULL,
        silks    TEXT    NOT NULL,
        PRIMARY KEY (race_id, horse_id),
        UNIQUE (race_id, owner_id),
        FOREIGN KEY (race_id) REFERENCES horse_races (id) ON DELETE CASCADE,
        FOREIGN KEY (horse_id) REFERENCES horses (id) ON DELETE CASCADE
    )"""


HORSE_ENTRIES_DDL = """
    CREATE TABLE IF NOT EXISTS horse_entries (   -- 出走確定馬（NPC は horse_id・owner_id が NULL）
        race_id    INTEGER NOT NULL,
        lane       INTEGER NOT NULL CHECK (lane >= 1),
        horse_id   INTEGER,
        owner_id   INTEGER CHECK (owner_id IS NULL OR owner_id > 0),
        name       TEXT    NOT NULL,
        coat       TEXT    NOT NULL DEFAULT '',
        silks      TEXT    NOT NULL DEFAULT '',
        speed      INTEGER NOT NULL DEFAULT 50,
        stamina    INTEGER NOT NULL DEFAULT 50,
        power      INTEGER NOT NULL DEFAULT 50,
        guts       INTEGER NOT NULL DEFAULT 50,
        style      TEXT,
        form       INTEGER NOT NULL DEFAULT 0,
        races      INTEGER NOT NULL DEFAULT 0,
        wins       INTEGER NOT NULL DEFAULT 0,
        places     INTEGER NOT NULL DEFAULT 0,
        odds_win   REAL    NOT NULL DEFAULT 0,
        odds_place REAL    NOT NULL DEFAULT 0,
        finish     INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (race_id, lane),
        FOREIGN KEY (race_id) REFERENCES horse_races (id) ON DELETE CASCADE,
        FOREIGN KEY (horse_id) REFERENCES horses (id) ON DELETE SET NULL
    )"""


HORSE_BETS_DDL = """
    CREATE TABLE IF NOT EXISTS horse_bets (      -- 馬券（買い目は horse_bet_picks で 1NF 管理）
        id       INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id INTEGER NOT NULL,
        race_id  INTEGER NOT NULL,
        user_id  INTEGER NOT NULL,
        kind     TEXT    NOT NULL CHECK (kind IN ('win', 'place', 'quinella', 'wide', 'exacta', 'trio')),
        stake    INTEGER NOT NULL CHECK (stake > 0),
        odds     REAL    NOT NULL,
        payout   INTEGER NOT NULL DEFAULT 0 CHECK (payout >= 0),
        settled  INTEGER NOT NULL DEFAULT 0 CHECK (settled IN (0, 1)),
        created  REAL    NOT NULL,
        FOREIGN KEY (race_id) REFERENCES horse_races (id) ON DELETE CASCADE
    )"""

HORSE_BETS_INDEX_DDL = """
    CREATE INDEX IF NOT EXISTS horse_bets_race ON horse_bets (race_id, user_id)"""

HORSE_BET_PICKS_DDL = """
    CREATE TABLE IF NOT EXISTS horse_bet_picks ( -- 馬券ごとの選択枠番（position=1..3）
        bet_id   INTEGER NOT NULL,
        position INTEGER NOT NULL CHECK (position >= 1),
        lane     INTEGER NOT NULL CHECK (lane >= 1),
        PRIMARY KEY (bet_id, position),
        UNIQUE (bet_id, lane),
        FOREIGN KEY (bet_id) REFERENCES horse_bets (id) ON DELETE CASCADE
    )"""


HORSE_COMBO2_ODDS_DDL = """
    CREATE TABLE IF NOT EXISTS horse_combo2_odds ( -- 2頭組合せ（馬連・ワイド・馬単）のオッズ
        race_id INTEGER NOT NULL,
        kind    TEXT    NOT NULL CHECK (kind IN ('quinella', 'wide', 'exacta')),
        lane1   INTEGER NOT NULL CHECK (lane1 >= 1),
        lane2   INTEGER NOT NULL CHECK (lane2 >= 1 AND lane2 != lane1),
        odds    REAL    NOT NULL,
        PRIMARY KEY (race_id, kind, lane1, lane2),
        FOREIGN KEY (race_id) REFERENCES horse_races (id) ON DELETE CASCADE
    )"""

HORSE_TRIO_ODDS_DDL = """
    CREATE TABLE IF NOT EXISTS horse_trio_odds ( -- 3連複のオッズ
        race_id INTEGER NOT NULL,
        lane1   INTEGER NOT NULL CHECK (lane1 >= 1),
        lane2   INTEGER NOT NULL CHECK (lane2 > lane1),
        lane3   INTEGER NOT NULL CHECK (lane3 > lane2),
        odds    REAL    NOT NULL,
        PRIMARY KEY (race_id, lane1, lane2, lane3),
        FOREIGN KEY (race_id) REFERENCES horse_races (id) ON DELETE CASCADE
    )"""

STATEMENTS: tuple[str, ...] = (
    HORSES_DDL,
    HORSE_OWNERSHIP_DDL,
    HORSE_OWNERSHIP_INDEX_DDL,
    HORSE_AUCTION_LISTINGS_DDL,
    HORSE_AUCTION_LISTINGS_INDEX_DDL,
    HORSE_RACES_DDL,
    HORSE_RACES_INDEX_DDL,
    HORSE_RACE_REGISTRATIONS_DDL,
    HORSE_ENTRIES_DDL,
    HORSE_BETS_DDL,
    HORSE_BETS_INDEX_DDL,
    HORSE_BET_PICKS_DDL,
    HORSE_COMBO2_ODDS_DDL,
    HORSE_TRIO_ODDS_DDL,
)
