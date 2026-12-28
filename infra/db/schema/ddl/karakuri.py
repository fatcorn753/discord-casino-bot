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

STATEMENTS: tuple[str, ...] = (KARAKURI_WEEKS_DDL, KARAKURI_ALERTS_DDL)
