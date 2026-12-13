"""帝愛銀行・帝愛物産・預金・CDS・債券・帝愛共済・差押競売・闇市の DDL。"""

TEIAI_BANK_V1_DDL = """
    CREATE TABLE IF NOT EXISTS teiai_bank (        -- 帝愛銀行の手元（v1 互換: v3 で 4 表へ分離）
        guild_id        INTEGER PRIMARY KEY,
        cash            REAL NOT NULL DEFAULT 0,   -- すぐ払い出せる現金
        loaned          REAL NOT NULL DEFAULT 0,   -- 地下融資に回している額（時間がたつと現金に戻る）
        ts              REAL NOT NULL DEFAULT 0,   -- 融資の回収を、ここまで反映した時刻
        thermo_load     REAL NOT NULL DEFAULT 0,   -- サーモスタットの短期熱量 L
        thermo_capacity REAL NOT NULL DEFAULT 0,   -- サーモスタットの長期キャパシティ E（0 は未初期化。下限から始める）
        thermo_ts       REAL NOT NULL DEFAULT 0,   -- L・E を、ここまで冷ました時刻
        thermo_burned   REAL NOT NULL DEFAULT 0,   -- 熱浴へ消えた（観測中は、消えるはずだった）額の累計
        thermo_bailed   REAL NOT NULL DEFAULT 0,   -- 熱浴が肩代わりした（観測中は、するはずだった）額の累計
        trust_ts        REAL NOT NULL DEFAULT 0,   -- 帝愛信託の利息を、ここまで払った時刻（0 は未開始）
        trust_accrued   REAL NOT NULL DEFAULT 0,   -- まだ払っていない利息の端数
        trust_paid      REAL NOT NULL DEFAULT 0,   -- これまでに払った信託の利息の累計
        excess_unpaid   REAL NOT NULL DEFAULT 0,   -- 信託でも熱浴・共済でも払えなかった超過損失の累計
        rf              REAL NOT NULL DEFAULT 0,   -- 無リスク金利 r_f（1日あたり。0 は未開始で、基準の金利。#18）
        rf_ts           REAL NOT NULL DEFAULT 0,   -- r_f を、ここまで進めた時刻
        kyosai_div_ts   REAL NOT NULL DEFAULT 0,   -- 帝愛共済の配当を、最後に配った時刻（0 は未開始。#34）
        kyosai_paid     REAL NOT NULL DEFAULT 0,   -- これまでに配った共済の配当の累計
        kyosai_charged  REAL NOT NULL DEFAULT 0,   -- これまでに共済へ請求した超過損失の累計
        trust_premium   REAL                       -- 動議で決まった信託の上乗せ金利（NULL は設定の既定値）
    )"""

TEIAI_BANK_DDL = """
    CREATE TABLE IF NOT EXISTS teiai_bank (        -- 帝愛銀行の手元（サーバーごとに1行）
        guild_id INTEGER PRIMARY KEY,
        cash     REAL NOT NULL DEFAULT 0,          -- すぐ払い出せる現金
        loaned   REAL NOT NULL DEFAULT 0,          -- 地下融資に回している額（時間がたつと現金に戻る）
        ts       REAL NOT NULL DEFAULT 0           -- 融資の回収を、ここまで反映した時刻
    )"""

TEIAI_THERMOSTAT_DDL = """
    CREATE TABLE IF NOT EXISTS teiai_thermostat (  -- サーモスタット（熱浴）の状態（サーバーごとに1行）
        guild_id INTEGER PRIMARY KEY,
        load     REAL NOT NULL DEFAULT 0,
        capacity REAL NOT NULL DEFAULT 0,
        ts       REAL NOT NULL DEFAULT 0,
        burned   REAL NOT NULL DEFAULT 0,
        bailed   REAL NOT NULL DEFAULT 0,
        FOREIGN KEY (guild_id) REFERENCES teiai_bank (guild_id) ON DELETE CASCADE
    )"""

TEIAI_TRUST_DDL = """
    CREATE TABLE IF NOT EXISTS teiai_trust (       -- 帝愛信託の金利・利息・超過損失（サーバーごとに1行）
        guild_id      INTEGER PRIMARY KEY,
        rf            REAL NOT NULL DEFAULT 0,
        rf_ts         REAL NOT NULL DEFAULT 0,
        trust_ts      REAL NOT NULL DEFAULT 0,
        accrued       REAL NOT NULL DEFAULT 0,
        paid          REAL NOT NULL DEFAULT 0,
        excess_unpaid REAL NOT NULL DEFAULT 0,
        premium       REAL,
        FOREIGN KEY (guild_id) REFERENCES teiai_bank (guild_id) ON DELETE CASCADE
    )"""

KYOSAI_STATE_V3_DDL = """
    CREATE TABLE IF NOT EXISTS kyosai_state (      -- 帝愛共済の状態（v3 互換: v6 で house_units を追加）
        guild_id INTEGER PRIMARY KEY,
        div_ts   REAL NOT NULL DEFAULT 0,
        paid     REAL NOT NULL DEFAULT 0,
        charged  REAL NOT NULL DEFAULT 0
    )"""

KYOSAI_STATE_DDL = """
    CREATE TABLE IF NOT EXISTS kyosai_state (      -- 帝愛共済の配当・超過損失請求・帝愛持ち口の状態（サーバーごとに1行）
        guild_id    INTEGER PRIMARY KEY,
        div_ts      REAL    NOT NULL DEFAULT 0,
        paid        REAL    NOT NULL DEFAULT 0,
        charged     REAL    NOT NULL DEFAULT 0,
        house_units INTEGER NOT NULL DEFAULT 0 CHECK (house_units >= 0)
    )"""

TEIAI_HOUSE_V1_DDL = """
    CREATE TABLE IF NOT EXISTS teiai_house (       -- 帝愛物産の買取プール（v1 互換: v3 で 2 表へ分離）
        guild_id   INTEGER PRIMARY KEY,
        balance    INTEGER NOT NULL DEFAULT 0,     -- いまの残高
        skimmed    INTEGER NOT NULL DEFAULT 0,     -- 後方互換用の累計列（現在は未使用）
        grant_day  TEXT NOT NULL DEFAULT '',       -- 会社の買取枠（新しく出す分）を使った日
        grant_used INTEGER NOT NULL DEFAULT 0      -- その日に、買取枠から出した額
    )"""

TEIAI_HOUSE_DDL = """
    CREATE TABLE IF NOT EXISTS teiai_house (       -- 帝愛物産の買取プール（サーバーごとに1行）。/会社 の資金が出入りする
        guild_id INTEGER PRIMARY KEY,
        balance  INTEGER NOT NULL DEFAULT 0 CHECK (balance >= 0),
        skimmed  INTEGER NOT NULL DEFAULT 0 CHECK (skimmed >= 0)
    )"""

TEIAI_HOUSE_GRANTS_DDL = """
    CREATE TABLE IF NOT EXISTS teiai_house_grants ( -- 帝愛物産の日次買取枠の使用状況
        guild_id INTEGER NOT NULL,
        day      TEXT NOT NULL,
        used     INTEGER NOT NULL DEFAULT 0 CHECK (used >= 0),
        PRIMARY KEY (guild_id, day),
        FOREIGN KEY (guild_id) REFERENCES teiai_house (guild_id) ON DELETE CASCADE
    )"""

TEIAI_DEPOSITS_V1_DDL = """
    CREATE TABLE IF NOT EXISTS teiai_deposits (    -- 帝愛への預金（v1 互換: v7 で accounts FK と CHECK を追加）
        guild_id INTEGER NOT NULL,
        user_id  INTEGER NOT NULL,
        amount   INTEGER NOT NULL,
        PRIMARY KEY (guild_id, user_id)
    )"""

TEIAI_DEPOSITS_DDL = """
    CREATE TABLE IF NOT EXISTS teiai_deposits (    -- 帝愛への預金（人ごと）
        guild_id          INTEGER NOT NULL,
        user_id           INTEGER NOT NULL,
        amount            INTEGER NOT NULL CHECK (amount >= 0),
        unseasoned_amount REAL    NOT NULL DEFAULT 0 CHECK (unseasoned_amount >= 0),
        seasoned_ts       REAL    NOT NULL DEFAULT 0,
        PRIMARY KEY (guild_id, user_id),
        FOREIGN KEY (guild_id, user_id) REFERENCES accounts (guild_id, user_id) ON DELETE CASCADE
    )"""

TEIAI_LOAN_TRANCHES_DDL = """
    CREATE TABLE IF NOT EXISTS teiai_loan_tranches ( -- 地下融資の利付債トランシェ（#127）
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id       INTEGER NOT NULL,
        principal      REAL    NOT NULL CHECK (principal > 0),
        rate_per_day   REAL    NOT NULL CHECK (rate_per_day >= 0),
        issued_at      REAL    NOT NULL,
        due_at         REAL    NOT NULL,
        last_coupon_at REAL    NOT NULL,
        status         TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'matured')),
        FOREIGN KEY (guild_id) REFERENCES teiai_bank (guild_id) ON DELETE CASCADE
    )"""

TEIAI_LOAN_TRANCHES_ACTIVE_INDEX_DDL = """
    CREATE INDEX IF NOT EXISTS idx_teiai_loan_tranches_active
    ON teiai_loan_tranches (guild_id, due_at) WHERE status = 'active'"""

CDS_V1_DDL = """
    CREATE TABLE IF NOT EXISTS cds (               -- CDS（v1 互換: v7 で accounts FK と CHECK を追加）
        id        INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id  INTEGER NOT NULL,
        buyer_id  INTEGER NOT NULL,
        target_id INTEGER NOT NULL,
        stake     INTEGER NOT NULL,
        odds      REAL    NOT NULL,
        ts        REAL    NOT NULL,
        expires   REAL    NOT NULL,
        status    TEXT    NOT NULL DEFAULT 'active',
        paid      INTEGER NOT NULL DEFAULT 0
    )"""

CDS_DDL = """
    CREATE TABLE IF NOT EXISTS cds (               -- CDS（破綻保証）。買い手が掛け金を払い、対象が強制破産すると配当（自分への CDS は借金を肩代わり）
        id        INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id  INTEGER NOT NULL,
        buyer_id  INTEGER NOT NULL,
        target_id INTEGER NOT NULL,
        stake     INTEGER NOT NULL CHECK (stake > 0),               -- 掛け金
        odds      REAL    NOT NULL,               -- 買ったときのオッズ（配当の見込み = 掛け金 × オッズ）
        ts        REAL    NOT NULL,
        expires   REAL    NOT NULL,
        status    TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'paid', 'expired', 'void')),   -- active / paid / expired / void
        paid      INTEGER NOT NULL DEFAULT 0 CHECK (paid >= 0),
        FOREIGN KEY (guild_id, buyer_id) REFERENCES accounts (guild_id, user_id) ON DELETE CASCADE,
        FOREIGN KEY (guild_id, target_id) REFERENCES accounts (guild_id, user_id) ON DELETE CASCADE
    )"""

CDS_ACTIVE_INDEX_DDL = """
    CREATE INDEX IF NOT EXISTS idx_cds_active ON cds (guild_id, target_id, expires) WHERE status = 'active'"""

BONDS_V1_DDL = """
    CREATE TABLE IF NOT EXISTS bonds (              -- 債券（v1 互換: v6 で bond_default_checks へ checked を分離）
        id        INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id  INTEGER NOT NULL,
        user_id   INTEGER NOT NULL,
        kind      TEXT    NOT NULL,           -- catalogs/bonds.yaml の key（normal_1d / normal / normal_7d / junk）
        principal INTEGER NOT NULL,
        due       REAL    NOT NULL,           -- 満期（epoch秒）
        status    TEXT    NOT NULL DEFAULT 'active',   -- active / paid / defaulted / cancelled
        paid      INTEGER NOT NULL DEFAULT 0, -- 満期・売却で戻した額
        ts        REAL    NOT NULL,           -- 買った時刻
        checked   REAL,                       -- ジャンク債の倒産抽選を、ここまで済ませた時刻（NULL なら買った時刻）
        rate      REAL                        -- 買ったときに決まった利率（満期までの ％。#18。NULL は種類の基準の利率）
    )"""

BONDS_V6_DDL = """
    CREATE TABLE IF NOT EXISTS bonds (              -- 債券（v6 互換: v7 で accounts FK を追加）
        id        INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id  INTEGER NOT NULL,
        user_id   INTEGER NOT NULL,
        kind      TEXT    NOT NULL,
        principal INTEGER NOT NULL CHECK (principal > 0),
        due       REAL    NOT NULL,
        status    TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'paid', 'defaulted', 'cancelled')),
        paid      INTEGER NOT NULL DEFAULT 0 CHECK (paid >= 0),
        ts        REAL    NOT NULL,
        rate      REAL
    )"""

BONDS_DDL = """
    CREATE TABLE IF NOT EXISTS bonds (              -- 債券（買った分ごとに1行）。元本は買った時点で残高から預かる
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id   INTEGER NOT NULL,
        user_id    INTEGER NOT NULL,
        kind       TEXT    NOT NULL,
        principal  INTEGER NOT NULL CHECK (principal > 0),
        due        REAL    NOT NULL,
        status     TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'paid', 'defaulted', 'cancelled')),
        paid       INTEGER NOT NULL DEFAULT 0 CHECK (paid >= 0),
        ts         REAL    NOT NULL,
        rate       REAL,
        face_value INTEGER CHECK (face_value IS NULL OR face_value > 0),
        FOREIGN KEY (guild_id, user_id) REFERENCES accounts (guild_id, user_id) ON DELETE CASCADE
    )"""

BONDS_ACTIVE_INDEX_DDL = """
    CREATE INDEX IF NOT EXISTS idx_bonds_active ON bonds (guild_id, user_id, due) WHERE status = 'active'"""

BOND_DEFAULT_CHECKS_DDL = """
    CREATE TABLE IF NOT EXISTS bond_default_checks ( -- ジャンク債の最終倒産抽選時刻
        bond_id    INTEGER PRIMARY KEY,
        checked_at REAL    NOT NULL,
        FOREIGN KEY (bond_id) REFERENCES bonds (id) ON DELETE CASCADE
    )"""

KYOSAI_UNITS_V1_DDL = """
    CREATE TABLE IF NOT EXISTS kyosai_units (      -- 帝愛共済の口（v1 互換: v6 で user_id=0 を kyosai_state.house_units へ分離）
        guild_id INTEGER NOT NULL,
        user_id  INTEGER NOT NULL,
        units    INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (guild_id, user_id)
    )"""

KYOSAI_UNITS_DDL = """
    CREATE TABLE IF NOT EXISTS kyosai_units (      -- 帝愛共済のプレイヤー保有口（帝愛持ち口は kyosai_state.house_units）
        guild_id INTEGER NOT NULL,
        user_id  INTEGER NOT NULL CHECK (user_id > 0),
        units    INTEGER NOT NULL DEFAULT 0 CHECK (units >= 0),
        PRIMARY KEY (guild_id, user_id)
    )"""

KYOSAI_AUCTIONS_DDL = """
    CREATE TABLE IF NOT EXISTS kyosai_auctions (   -- 帝愛の持ち口の競り（入札で値段が決まる。#93）
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id   INTEGER NOT NULL,
        units      INTEGER NOT NULL CHECK (units > 0),                -- 出した口数（帝愛の持ち口から、落札のときに移す）
        top_bid    INTEGER NOT NULL DEFAULT 0 CHECK (top_bid >= 0),      -- いまの最高値（入札した人の手元から預かっている）
        top_bidder INTEGER,
        ends       REAL    NOT NULL,
        status     TEXT    NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'sold', 'unsold'))  -- open / sold / unsold
    )"""

KYOSAI_OFFERS_V1_DDL = """
    CREATE TABLE IF NOT EXISTS kyosai_offers (     -- 旧: 口の譲渡の申し出（v10 で kyosai_offer_frames / kyosai_offer_trades へ移行して廃止）
        id       INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id INTEGER NOT NULL,
        seller   INTEGER NOT NULL,
        buyer    INTEGER NOT NULL,
        units    INTEGER NOT NULL CHECK (units > 0),
        price    INTEGER NOT NULL CHECK (price >= 0),
        expires  REAL    NOT NULL,
        status   TEXT    NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'done', 'cancelled')),
        done_at  REAL    NOT NULL DEFAULT 0
    )"""

KYOSAI_OFFER_FRAMES_V10_DDL = """
    CREATE TABLE IF NOT EXISTS kyosai_offer_frames ( -- 共済口のネスト可能なオファー枠（v10 互換: v11 で auction 列を追加）
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id       INTEGER NOT NULL,
        seller         INTEGER NOT NULL CHECK (seller > 0),
        parent_id      INTEGER,
        units          INTEGER NOT NULL CHECK (units >= 0),
        unit_price     INTEGER NOT NULL CHECK (unit_price >= 0),
        target_kind    TEXT    NOT NULL CHECK (target_kind IN ('public', 'private', 'user')),
        target_user_id INTEGER,
        expiration     REAL    NOT NULL,
        status         TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'deleted', 'expired')),
        created_at     REAL    NOT NULL DEFAULT 0,
        CHECK (
            (target_kind = 'user' AND target_user_id IS NOT NULL AND target_user_id > 0)
            OR (target_kind IN ('public', 'private') AND target_user_id IS NULL)
        ),
        FOREIGN KEY (parent_id) REFERENCES kyosai_offer_frames (id) ON DELETE CASCADE
    )"""

KYOSAI_OFFER_FRAMES_V14_DDL = """
    CREATE TABLE IF NOT EXISTS kyosai_offer_frames ( -- 共済口のネスト可能なオファー枠（v14 互換: v15 で符号付き相対バンドへ再構築。#255）
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id       INTEGER NOT NULL,
        seller         INTEGER NOT NULL CHECK (seller > 0),
        parent_id      INTEGER,
        units          INTEGER NOT NULL CHECK (units >= 0),
        unit_price     INTEGER NOT NULL CHECK (unit_price >= 0),
        target_kind    TEXT    NOT NULL CHECK (target_kind IN ('public', 'private', 'user')),
        target_user_id INTEGER,
        expiration     REAL    NOT NULL,
        status         TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'deleted', 'expired')),
        created_at     REAL    NOT NULL DEFAULT 0,
        auction        INTEGER NOT NULL DEFAULT 0 CHECK (auction IN (0, 1)),
        side           TEXT    NOT NULL DEFAULT 'sell'
                               CHECK (side IN ('sell', 'buy') AND (side = 'sell' OR auction = 0)), -- v14（#234）。買いは定価だけ
        CHECK (
            (target_kind = 'user' AND target_user_id IS NOT NULL AND target_user_id > 0)
            OR (target_kind IN ('public', 'private') AND target_user_id IS NULL)
        ),
        FOREIGN KEY (parent_id) REFERENCES kyosai_offer_frames (id) ON DELETE CASCADE
    )"""

KYOSAI_OFFER_FRAMES_V16_DDL = """
    CREATE TABLE IF NOT EXISTS kyosai_offer_frames ( -- 共済口のネスト可能なオファー枠（v16 互換: v17 で auction の side 制限 CHECK を撤廃。#239）
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id       INTEGER NOT NULL,
        seller         INTEGER NOT NULL CHECK (seller > 0),
        parent_id      INTEGER,
        min_delta      INTEGER,                        -- 区間の下限 L（符号付き。None は親委譲）
        max_delta      INTEGER,                        -- 区間の上限 U（符号付き。None は親委譲）
        net_delta      INTEGER NOT NULL DEFAULT 0,     -- 累積純変化量 Δ（買い = +、売り = -）
        unit_price     INTEGER CHECK (unit_price IS NULL OR unit_price >= 0),  -- band は NULL 固定
        target_kind    TEXT    NOT NULL CHECK (target_kind IN ('public', 'user')),  -- v15 で private 廃止
        target_user_id INTEGER,
        expiration     REAL    NOT NULL,
        status         TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'deleted', 'expired')),
        created_at     REAL    NOT NULL DEFAULT 0,
        auction        INTEGER NOT NULL DEFAULT 0 CHECK (auction IN (0, 1)),
        side           TEXT    NOT NULL DEFAULT 'sell' CHECK (side IN ('sell', 'buy', 'band')),  -- v15（#255）
        CHECK ((side = 'band' AND unit_price IS NULL) OR (side IN ('sell', 'buy') AND unit_price IS NOT NULL)),
        CHECK (min_delta IS NULL OR max_delta IS NULL OR min_delta <= max_delta),
        CHECK (auction = 0 OR side = 'sell' OR (side = 'band' AND max_delta IS NOT NULL AND max_delta <= 0)),
        CHECK (
            (target_kind = 'user' AND target_user_id IS NOT NULL AND target_user_id > 0)
            OR (target_kind = 'public' AND target_user_id IS NULL)
        ),
        FOREIGN KEY (parent_id) REFERENCES kyosai_offer_frames (id) ON DELETE CASCADE
    )"""

KYOSAI_OFFER_FRAMES_V17_DDL = """
    CREATE TABLE IF NOT EXISTS kyosai_offer_frames ( -- 共済口のネスト可能なオファー枠（v17 互換: v18 で絶対バンド band_abs を追加。#238）
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id       INTEGER NOT NULL,
        seller         INTEGER NOT NULL CHECK (seller > 0),
        parent_id      INTEGER,
        min_delta      INTEGER,                        -- 区間の下限 L（符号付き。None は親委譲）
        max_delta      INTEGER,                        -- 区間の上限 U（符号付き。None は親委譲）
        net_delta      INTEGER NOT NULL DEFAULT 0,     -- 累積純変化量 Δ（買い = +、売り = -）
        unit_price     INTEGER CHECK (unit_price IS NULL OR unit_price >= 0),  -- band は NULL 固定
        target_kind    TEXT    NOT NULL CHECK (target_kind IN ('public', 'user')),  -- v15 で private 廃止
        target_user_id INTEGER,
        expiration     REAL    NOT NULL,
        status         TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'deleted', 'expired')),
        created_at     REAL    NOT NULL DEFAULT 0,
        auction        INTEGER NOT NULL DEFAULT 0 CHECK (auction IN (0, 1)),  -- v17（#239）
        side           TEXT    NOT NULL DEFAULT 'sell' CHECK (side IN ('sell', 'buy', 'band')),  -- v15（#255）
        CHECK ((side = 'band' AND unit_price IS NULL) OR (side IN ('sell', 'buy') AND unit_price IS NOT NULL)),
        CHECK (min_delta IS NULL OR max_delta IS NULL OR min_delta <= max_delta),
        CHECK (
            (target_kind = 'user' AND target_user_id IS NOT NULL AND target_user_id > 0)
            OR (target_kind = 'public' AND target_user_id IS NULL)
        ),
        FOREIGN KEY (parent_id) REFERENCES kyosai_offer_frames (id) ON DELETE CASCADE
    )"""

KYOSAI_OFFER_FRAMES_DDL = """
    CREATE TABLE IF NOT EXISTS kyosai_offer_frames ( -- 共済口のネスト可能なオファー枠（Composite パターン。#193・#194・#234・#255 v15・#239 v17・#238 v18・#302 v23: band_abs 競り解禁）
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id       INTEGER NOT NULL,
        seller         INTEGER NOT NULL CHECK (seller > 0),
        parent_id      INTEGER,
        min_delta      INTEGER,                        -- 区間の下限（符号付き相対 L。band_abs は絶対下限 H_min で 0 以上）
        max_delta      INTEGER,                        -- 区間の上限（符号付き相対 U。band_abs は絶対上限 H_max）
        net_delta      INTEGER NOT NULL DEFAULT 0,     -- 累積純変化量 Δ（買い = +、売り = -。band_abs は 0 のまま維持）
        unit_price     INTEGER CHECK (unit_price IS NULL OR unit_price >= 0),  -- band / band_abs は NULL 固定
        target_kind    TEXT    NOT NULL CHECK (target_kind IN ('public', 'user')),  -- v15 で private 廃止
        target_user_id INTEGER,
        expiration     REAL    NOT NULL,
        status         TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'deleted', 'expired')),
        created_at     REAL    NOT NULL DEFAULT 0,
        auction        INTEGER NOT NULL DEFAULT 0 CHECK (auction IN (0, 1)),  -- v17（#239）で side 制限撤廃、v23（#302）で band_abs も解禁
        side           TEXT    NOT NULL DEFAULT 'sell' CHECK (side IN ('sell', 'buy', 'band', 'band_abs')),  -- v18（#238）で band_abs 追加
        CHECK (
            (side IN ('band', 'band_abs') AND unit_price IS NULL)
            OR (side IN ('sell', 'buy') AND unit_price IS NOT NULL)
        ),
        CHECK (min_delta IS NULL OR max_delta IS NULL OR min_delta <= max_delta),
        CHECK (side != 'band_abs' OR (min_delta IS NOT NULL AND max_delta IS NOT NULL AND min_delta >= 0)),  -- v18（#238）: H_min >= 0、H_max は総口数以下をドメインで検証
        CHECK (
            (target_kind = 'user' AND target_user_id IS NOT NULL AND target_user_id > 0)
            OR (target_kind = 'public' AND target_user_id IS NULL)
        ),
        FOREIGN KEY (parent_id) REFERENCES kyosai_offer_frames (id) ON DELETE CASCADE
    )"""

KYOSAI_OFFER_FRAMES_SIDE_COLUMN_DDL = (
    "ALTER TABLE kyosai_offer_frames ADD COLUMN side TEXT NOT NULL DEFAULT 'sell' "
    "CHECK (side IN ('sell', 'buy') AND (side = 'sell' OR auction = 0))"
)

KYOSAI_OFFER_FRAMES_ACTIVE_INDEX_DDL = """
    CREATE INDEX IF NOT EXISTS idx_kyosai_offer_frames_active
    ON kyosai_offer_frames (guild_id, seller, expiration) WHERE status = 'active'"""

KYOSAI_OFFER_FRAMES_PARENT_INDEX_DDL = """
    CREATE INDEX IF NOT EXISTS idx_kyosai_offer_frames_parent
    ON kyosai_offer_frames (parent_id) WHERE parent_id IS NOT NULL"""

KYOSAI_OFFER_TRADES_DDL = """
    CREATE TABLE IF NOT EXISTS kyosai_offer_trades ( -- オファー枠の成立取引（24時間ペア上限・手数料履歴用。#193）
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id   INTEGER NOT NULL,
        frame_id   INTEGER,
        seller     INTEGER NOT NULL CHECK (seller > 0),
        buyer      INTEGER NOT NULL CHECK (buyer > 0),
        units      INTEGER NOT NULL CHECK (units > 0),
        unit_price INTEGER NOT NULL CHECK (unit_price >= 0),
        total      INTEGER NOT NULL CHECK (total >= 0),
        fee        INTEGER NOT NULL CHECK (fee >= 0),
        traded_at  REAL    NOT NULL,
        FOREIGN KEY (frame_id) REFERENCES kyosai_offer_frames (id) ON DELETE SET NULL
    )"""

KYOSAI_OFFER_TRADES_PAIR_INDEX_DDL = """
    CREATE INDEX IF NOT EXISTS idx_kyosai_offer_trades_pair
    ON kyosai_offer_trades (guild_id, traded_at, seller, buyer)"""

KYOSAI_OFFER_BIDS_V15_DDL = """
    CREATE TABLE IF NOT EXISTS kyosai_offer_bids ( -- 共済オファー枠の競り入札（v11〜v15 互換: v16 で standby、v17 で side/locked_units を追加。#255・#239）
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id       INTEGER NOT NULL,
        board_frame_id INTEGER NOT NULL,
        entry_frame_id INTEGER NOT NULL,
        bidder         INTEGER NOT NULL CHECK (bidder > 0),
        unit_price     INTEGER NOT NULL CHECK (unit_price >= 0),
        units          INTEGER NOT NULL CHECK (units > 0),
        escrow         INTEGER NOT NULL CHECK (escrow >= 0),
        won_units      INTEGER NOT NULL DEFAULT 0 CHECK (won_units >= 0),
        status         TEXT    NOT NULL DEFAULT 'active'
                               CHECK (status IN ('active', 'won', 'partial', 'lost', 'outbid', 'cancelled')),
        created_at     REAL    NOT NULL DEFAULT 0,
        settled_at     REAL,
        FOREIGN KEY (board_frame_id) REFERENCES kyosai_offer_frames (id) ON DELETE CASCADE,
        FOREIGN KEY (entry_frame_id) REFERENCES kyosai_offer_frames (id) ON DELETE CASCADE
    )"""

KYOSAI_OFFER_BIDS_V16_DDL = """
    CREATE TABLE IF NOT EXISTS kyosai_offer_bids ( -- 共済オファー枠の競り入札（v16 互換: v17 で side/locked_units を追加。#239）
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id       INTEGER NOT NULL,
        board_frame_id INTEGER NOT NULL,
        entry_frame_id INTEGER NOT NULL,
        bidder         INTEGER NOT NULL CHECK (bidder > 0),
        unit_price     INTEGER NOT NULL CHECK (unit_price >= 0),
        units          INTEGER NOT NULL CHECK (units > 0),
        escrow         INTEGER NOT NULL CHECK (escrow >= 0),
        won_units      INTEGER NOT NULL DEFAULT 0 CHECK (won_units >= 0),
        status         TEXT    NOT NULL DEFAULT 'active'
                               CHECK (status IN ('active', 'standby', 'won', 'partial', 'lost', 'outbid', 'cancelled')),
        created_at     REAL    NOT NULL DEFAULT 0,
        settled_at     REAL,
        CHECK (status <> 'standby' OR escrow = 0), -- standby は押し出し時に全額返金済み（預かり金ゼロ）#255
        FOREIGN KEY (board_frame_id) REFERENCES kyosai_offer_frames (id) ON DELETE CASCADE,
        FOREIGN KEY (entry_frame_id) REFERENCES kyosai_offer_frames (id) ON DELETE CASCADE
    )"""

KYOSAI_OFFER_BIDS_DDL = """
    CREATE TABLE IF NOT EXISTS kyosai_offer_bids ( -- 共済オファー枠の競り入札（単価×希望口数のマルチユニット方式。#194・#255 v16・#239 v17: side/locked_units 追加）
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id       INTEGER NOT NULL,
        board_frame_id INTEGER NOT NULL,
        entry_frame_id INTEGER NOT NULL,
        bidder         INTEGER NOT NULL CHECK (bidder > 0),
        unit_price     INTEGER NOT NULL CHECK (unit_price >= 0),
        units          INTEGER NOT NULL CHECK (units > 0),
        escrow         INTEGER NOT NULL CHECK (escrow >= 0),
        won_units      INTEGER NOT NULL DEFAULT 0 CHECK (won_units >= 0),
        status         TEXT    NOT NULL DEFAULT 'active'
                               CHECK (status IN ('active', 'standby', 'won', 'partial', 'lost', 'outbid', 'cancelled')),
        created_at     REAL    NOT NULL DEFAULT 0,
        settled_at     REAL,
        side           TEXT    NOT NULL DEFAULT 'buy' CHECK (side IN ('buy', 'sell')),  -- v17（#239）: buy = 売り競りへの買い入札（既存行の既定）／ sell = 逆競りへの売り入札
        locked_units   INTEGER NOT NULL DEFAULT 0 CHECK (locked_units >= 0),          -- v17（#239）: 売り入札が譲渡ロック中の口数（既存行は 0）
        CHECK (status <> 'standby' OR (escrow = 0 AND locked_units = 0)), -- standby は押し出し時に全額返金・ロック解除済み（#255・#239）
        CHECK (side <> 'sell' OR escrow = 0),   -- 売り入札は現金を預からない（譲渡ロックのみ）#239
        CHECK (side <> 'buy' OR locked_units = 0), -- 買い入札は口をロックしない #239
        FOREIGN KEY (board_frame_id) REFERENCES kyosai_offer_frames (id) ON DELETE CASCADE,
        FOREIGN KEY (entry_frame_id) REFERENCES kyosai_offer_frames (id) ON DELETE CASCADE
    )"""

KYOSAI_OFFER_BIDS_BOARD_INDEX_DDL = """
    CREATE INDEX IF NOT EXISTS idx_kyosai_offer_bids_board
    ON kyosai_offer_bids (guild_id, board_frame_id, unit_price DESC, id ASC) WHERE status = 'active'"""

KYOSAI_OFFER_BIDS_BIDDER_INDEX_DDL = """
    CREATE INDEX IF NOT EXISTS idx_kyosai_offer_bids_bidder
    ON kyosai_offer_bids (guild_id, bidder) WHERE status = 'active'"""

KYOSAI_OFFER_BIDS_SELL_LOCK_INDEX_DDL = """
    CREATE INDEX IF NOT EXISTS idx_kyosai_offer_bids_sell_lock
    ON kyosai_offer_bids (guild_id, bidder) WHERE side = 'sell' AND status = 'active'"""

KYOSAI_MOTIONS_V1_DDL = """
    CREATE TABLE IF NOT EXISTS kyosai_motions (    -- 動議（v1 互換: v6 で UI 列を discord_posts へ分離）
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id   INTEGER NOT NULL,
        proposer   INTEGER NOT NULL,
        premium    REAL    NOT NULL,
        created    REAL    NOT NULL DEFAULT 0,      -- 出した時刻（同じ人のクールダウンに使う）
        closes     REAL    NOT NULL,
        status     TEXT    NOT NULL DEFAULT 'open', -- open / passed / rejected
        yes        INTEGER NOT NULL DEFAULT 0,      -- 締めたときの賛成の口数
        no         INTEGER NOT NULL DEFAULT 0,
        channel_id INTEGER NOT NULL DEFAULT 0,      -- 告知の投稿（締めたときに結果へ書き換え、ボタンを外す）
        message_id INTEGER NOT NULL DEFAULT 0
    )"""

KYOSAI_MOTIONS_DDL = """
    CREATE TABLE IF NOT EXISTS kyosai_motions (    -- 動議（信託の上乗せ金利を premium にする）。いくつも並行できる（#94）
        id       INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id INTEGER NOT NULL,
        proposer INTEGER NOT NULL,
        premium  REAL    NOT NULL,
        created  REAL    NOT NULL DEFAULT 0,
        closes   REAL    NOT NULL,
        status   TEXT    NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'passed', 'rejected')),
        yes      INTEGER NOT NULL DEFAULT 0,
        no       INTEGER NOT NULL DEFAULT 0
    )"""

KYOSAI_VOTES_DDL = """
    CREATE TABLE IF NOT EXISTS kyosai_votes (       -- 動議への投票（締めるときに、そのときの口数で数える）
        motion_id INTEGER NOT NULL,
        user_id   INTEGER NOT NULL,
        yes       INTEGER NOT NULL CHECK (yes IN (0, 1)),
        PRIMARY KEY (motion_id, user_id),
        FOREIGN KEY (motion_id) REFERENCES kyosai_motions (id) ON DELETE CASCADE
    )"""

SEIZED_ITEMS_DDL = """
    CREATE TABLE IF NOT EXISTS seized_items (
        id        INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id  INTEGER NOT NULL,
        item_id   TEXT NOT NULL,
        qty       INTEGER NOT NULL CHECK (qty >= 0),
        listed_at REAL NOT NULL
    )"""

SEIZED_ITEMS_INDEX_DDL = """
    CREATE INDEX IF NOT EXISTS seized_items_item ON seized_items (guild_id, item_id, listed_at)"""

TEIAI_MARKET_DDL = """
    CREATE TABLE IF NOT EXISTS teiai_market (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id    INTEGER NOT NULL,
        day         REAL NOT NULL,
        item_id     TEXT NOT NULL,
        mode        TEXT NOT NULL,
        qty         INTEGER NOT NULL CHECK (qty >= 0),
        start_price INTEGER NOT NULL CHECK (start_price > 0),
        end_price   INTEGER NOT NULL CHECK (end_price > 0),
        black       INTEGER NOT NULL CHECK (black IN (0, 1)),
        listed_at   REAL NOT NULL,
        expires_at  REAL NOT NULL,
        FOREIGN KEY (guild_id, day) REFERENCES teiai_market_days (guild_id, day) ON DELETE CASCADE
    )"""

TEIAI_MARKET_INDEX_DDL = """
    CREATE INDEX IF NOT EXISTS teiai_market_day ON teiai_market (guild_id, day)"""

TEIAI_DEBTS_DDL = """
    CREATE TABLE IF NOT EXISTS teiai_debts (       -- 帝愛からの借金（シニア債権）
        guild_id    INTEGER NOT NULL,
        user_id     INTEGER NOT NULL,
        debt        INTEGER NOT NULL DEFAULT 0 CHECK (debt >= 0),
        principal   INTEGER NOT NULL DEFAULT 0 CHECK (principal >= 0),
        interest_at REAL    NOT NULL DEFAULT 0,
        bank_claim  INTEGER NOT NULL DEFAULT 0 CHECK (bank_claim >= 0),
        PRIMARY KEY (guild_id, user_id),
        FOREIGN KEY (guild_id, user_id) REFERENCES accounts (guild_id, user_id) ON DELETE CASCADE
    )"""

TEIAI_GRACE_DDL = """
    CREATE TABLE IF NOT EXISTS teiai_grace (       -- 破産猶予とペナルティ状態
        guild_id    INTEGER NOT NULL,
        user_id     INTEGER NOT NULL,
        grace_until REAL,
        penalty     REAL NOT NULL DEFAULT 0 CHECK (penalty >= 0),
        penalty_at  REAL NOT NULL DEFAULT 0,
        PRIMARY KEY (guild_id, user_id),
        FOREIGN KEY (guild_id, user_id) REFERENCES accounts (guild_id, user_id) ON DELETE CASCADE
    )"""

TEIAI_GRACE_ACTIVE_INDEX_DDL = """
    CREATE INDEX IF NOT EXISTS idx_teiai_grace_active ON teiai_grace (guild_id, grace_until) WHERE grace_until IS NOT NULL"""

TEIAI_BANKRUPTCIES_DDL = """
    CREATE TABLE IF NOT EXISTS teiai_bankruptcies (  -- 自己破産・ブラックリスト状態
        guild_id        INTEGER NOT NULL,
        user_id         INTEGER NOT NULL,
        bankrupt_at     REAL NOT NULL,
        blacklist_until REAL,
        PRIMARY KEY (guild_id, user_id),
        FOREIGN KEY (guild_id, user_id) REFERENCES accounts (guild_id, user_id) ON DELETE CASCADE
    )"""

TEIAI_ESCAPES_DDL = """
    CREATE TABLE IF NOT EXISTS teiai_escapes (     -- 海外逃亡の試行記録（#422: カタギ時間回復タイマー付き）
        guild_id        INTEGER NOT NULL,
        user_id         INTEGER NOT NULL,
        last_attempt_at REAL,
        tries           INTEGER NOT NULL DEFAULT 0 CHECK (tries >= 0),
        recovery_left   REAL    NOT NULL DEFAULT 0.0 CHECK (recovery_left >= 0),
        unlock_at       REAL    NOT NULL DEFAULT 0.0 CHECK (unlock_at >= 0),
        katagi_since    REAL,
        PRIMARY KEY (guild_id, user_id),
        FOREIGN KEY (guild_id, user_id) REFERENCES accounts (guild_id, user_id) ON DELETE CASCADE
    )"""

TEIAI_MARKET_DAYS_DDL = """
    CREATE TABLE IF NOT EXISTS teiai_market_days (
        guild_id INTEGER NOT NULL,
        day      REAL NOT NULL,
        PRIMARY KEY (guild_id, day)
    )"""

TAX_REALIZED_PNL_DDL = """
    CREATE TABLE IF NOT EXISTS tax_realized_pnl (  -- 週次期間課税用の実現損益の集計（#280）
        guild_id INTEGER NOT NULL,
        user_id  INTEGER NOT NULL,
        week     TEXT    NOT NULL,
        pnl      INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (guild_id, user_id, week)
    )"""

TAX_LOSS_CARRY_DDL = """
    CREATE TABLE IF NOT EXISTS tax_loss_carry (    -- 週次期間課税の繰越損失（#280: 最大4期・FIFO）
        guild_id  INTEGER NOT NULL,
        user_id   INTEGER NOT NULL,
        week      TEXT    NOT NULL,
        remaining INTEGER NOT NULL CHECK (remaining > 0),
        PRIMARY KEY (guild_id, user_id, week)
    )"""

TAX_SETTLEMENTS_DDL = """
    CREATE TABLE IF NOT EXISTS tax_settlements (   -- 週次期間課税の確定履歴（べき等実行用・#280）
        guild_id   INTEGER NOT NULL,
        week       TEXT    NOT NULL,
        settled_at REAL    NOT NULL,
        total_tax  INTEGER NOT NULL DEFAULT 0,
        taxpayers  INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (guild_id, week)
    )"""

CDX_EPOCHS_DDL = """
    CREATE TABLE IF NOT EXISTS cdx_epochs (        -- サーバー全体 CDX トランチのエポック（#287）
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id      INTEGER NOT NULL DEFAULT 0,
        started_at    REAL    NOT NULL,
        ends_at       REAL    NOT NULL,
        attach_point  INTEGER NOT NULL CHECK (attach_point >= 0),
        detach_point  INTEGER NOT NULL CHECK (detach_point > attach_point),
        realized_loss INTEGER NOT NULL DEFAULT 0 CHECK (realized_loss >= 0),
        settled_rate  REAL    NOT NULL DEFAULT 0 CHECK (settled_rate >= 0 AND settled_rate <= 1),
        status        TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'settled'))
    )"""

CDX_POSITIONS_DDL = """
    CREATE TABLE IF NOT EXISTS cdx_positions (     -- サーバー全体 CDX トランチの保有ポジション（#287）
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id   INTEGER NOT NULL DEFAULT 0,
        epoch_id   INTEGER NOT NULL,
        buyer_id   INTEGER NOT NULL,
        cost       INTEGER NOT NULL CHECK (cost > 0),
        notional   INTEGER NOT NULL CHECK (notional > 0),
        paid       INTEGER NOT NULL DEFAULT 0 CHECK (paid >= 0),
        ts         REAL    NOT NULL,
        status     TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'settled', 'sold')),
        FOREIGN KEY (epoch_id) REFERENCES cdx_epochs (id) ON DELETE CASCADE,
        FOREIGN KEY (guild_id, buyer_id) REFERENCES accounts (guild_id, user_id) ON DELETE CASCADE
    )"""

STATEMENTS: tuple[str, ...] = (
    TEIAI_DEBTS_DDL,
    TEIAI_GRACE_DDL,
    TEIAI_GRACE_ACTIVE_INDEX_DDL,
    TEIAI_BANKRUPTCIES_DDL,
    TEIAI_ESCAPES_DDL,
    TEIAI_BANK_DDL,
    TEIAI_THERMOSTAT_DDL,
    TEIAI_TRUST_DDL,
    KYOSAI_STATE_DDL,
    TEIAI_HOUSE_DDL,
    TEIAI_HOUSE_GRANTS_DDL,
    TEIAI_DEPOSITS_DDL,
    TEIAI_LOAN_TRANCHES_DDL,
    TEIAI_LOAN_TRANCHES_ACTIVE_INDEX_DDL,
    CDS_DDL,
    CDS_ACTIVE_INDEX_DDL,
    BONDS_DDL,
    BONDS_ACTIVE_INDEX_DDL,
    BOND_DEFAULT_CHECKS_DDL,
    KYOSAI_UNITS_DDL,
    KYOSAI_AUCTIONS_DDL,
    KYOSAI_OFFER_FRAMES_DDL,
    KYOSAI_OFFER_FRAMES_ACTIVE_INDEX_DDL,
    KYOSAI_OFFER_FRAMES_PARENT_INDEX_DDL,
    KYOSAI_OFFER_TRADES_DDL,
    KYOSAI_OFFER_TRADES_PAIR_INDEX_DDL,
    KYOSAI_OFFER_BIDS_DDL,
    KYOSAI_OFFER_BIDS_BOARD_INDEX_DDL,
    KYOSAI_OFFER_BIDS_BIDDER_INDEX_DDL,
    KYOSAI_OFFER_BIDS_SELL_LOCK_INDEX_DDL,
    KYOSAI_MOTIONS_DDL,
    KYOSAI_VOTES_DDL,
    SEIZED_ITEMS_DDL,
    SEIZED_ITEMS_INDEX_DDL,
    TEIAI_MARKET_DAYS_DDL,
    TEIAI_MARKET_DDL,
    TEIAI_MARKET_INDEX_DDL,
    TAX_REALIZED_PNL_DDL,
    TAX_LOSS_CARRY_DDL,
    TAX_SETTLEMENTS_DDL,
    CDX_EPOCHS_DDL,
    CDX_POSITIONS_DDL,
)
