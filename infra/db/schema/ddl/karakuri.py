"""からくり（自動運営）の週ごとの記録と、持ち主へ知らせた内容の DDL。"""

KARAKURI_WEEKS_DDL = """
    CREATE TABLE IF NOT EXISTS karakuri_weeks (    -- 週ごとのはかりの結果（domain/karakuri.py）。行があれば、その週の日誌は出した
        guild_id     INTEGER NOT NULL,
        week         TEXT    NOT NULL,             -- その週の月曜日（2026-10-26 の形）
        supply_start INTEGER NOT NULL,             -- 週の初めのお金の総量（週の終わりから逆算）
        supply_end   INTEGER NOT NULL,
        net          INTEGER NOT NULL,             -- 実際の増減（= structural + luck + other）
        structural   INTEGER NOT NULL,             -- 地力（運を除いた増減）
        luck         INTEGER NOT NULL,
        other        INTEGER NOT NULL,             -- 投資・貸し借り・運営の操作
        players      INTEGER NOT NULL CHECK (players >= 0),
        plays        INTEGER NOT NULL CHECK (plays >= 0),
        PRIMARY KEY (guild_id, week)
    )"""

KARAKURI_ALERTS_DDL = """
    CREATE TABLE IF NOT EXISTS karakuri_alerts (   -- 見張りが持ち主へ知らせた内容。同じ週に同じことを2度知らせない
        guild_id INTEGER NOT NULL,
        week     TEXT    NOT NULL,
        key      TEXT    NOT NULL,
        PRIMARY KEY (guild_id, week, key)
    )"""

KARAKURI_STEPS_DDL = """
    CREATE TABLE IF NOT EXISTS karakuri_steps (    -- 調速機の判断（domain/governor.py）。starts_at から step が効く。未来の行は予告した分
        guild_id  INTEGER NOT NULL,
        starts_at REAL    NOT NULL,
        step      INTEGER NOT NULL,                -- 実際に効く段（0 がふだん）
        proposed  INTEGER NOT NULL,                -- 計算が出した段。お試し中は step に入れない
        live      INTEGER NOT NULL CHECK (live IN (0, 1)),
        reason    TEXT    NOT NULL,
        growth    REAL,                            -- 判断に使った、地力の増加率の中央値
        PRIMARY KEY (guild_id, starts_at)
    )"""

KARAKURI_LIVE_DDL = """
    CREATE TABLE IF NOT EXISTS karakuri_live (     -- 調速機を本番にしたサーバー。行が無ければ、案を持ち主に見せるだけ
        guild_id INTEGER PRIMARY KEY
    )"""

KARAKURI_PROMOS_DDL = """
    CREATE TABLE IF NOT EXISTS karakuri_promos (   -- 呼び込み・お題・店番の、週ごとの計画（domain/promo.py）。[starts, ends) のあいだ効く
        guild_id INTEGER NOT NULL,
        week     TEXT    NOT NULL,                 -- 決めた週の月曜日
        kind     TEXT    NOT NULL,                 -- week（決めた印）/ event / mission / sale
        target   TEXT    NOT NULL,                 -- ゲームの名前か、品の ID
        value    INTEGER NOT NULL,                 -- event: 定例の何%か、mission: 出やすさ（100 がふつう）、sale: 値引き（%）
        starts   REAL    NOT NULL,
        ends     REAL    NOT NULL,
        opened   INTEGER NOT NULL DEFAULT 0 CHECK (opened IN (0, 1)),  -- event を開いたか
        PRIMARY KEY (guild_id, week, kind, target)
    )"""

WEEK_STATEMENTS: tuple[str, ...] = (KARAKURI_WEEKS_DDL, KARAKURI_ALERTS_DDL)
GOVERNOR_STATEMENTS: tuple[str, ...] = (KARAKURI_STEPS_DDL, KARAKURI_LIVE_DDL)
PROMO_STATEMENTS: tuple[str, ...] = (KARAKURI_PROMOS_DDL,)
STATEMENTS: tuple[str, ...] = (*WEEK_STATEMENTS, *GOVERNOR_STATEMENTS, *PROMO_STATEMENTS)
