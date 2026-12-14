"""v0 旧スキーマからの無損失マイグレーション・冪等性・ロールバック・CLI 事前検証のテスト。"""

import hashlib
import os
import sqlite3

import pytest

import manage
from domain import kyosai, p2p, shop
from domain.errors import Failure
from domain.types import INITIAL_BALANCE, PART_KEYS, asset_groups
from infra.db import schema
from infra.db.repositories import open_repositories
from infra.db.schema.ddl import (
    CDS_V1_DDL,
    COMPANIES_V1_DDL,
    COMPANY_STAKES_V1_DDL,
    EARNINGS_MEMOS_V7_DDL,
    EARNINGS_SHOP_V7_DDL,
    EARNINGS_V7_DDL,
    HORSE_ENTRIES_INDEX_DDL,
    HORSE_ENTRIES_V5_DDL,
    KYOSAI_OFFER_FRAMES_V10_DDL,
    KYOSAI_OFFERS_V1_DDL,
    LEDGER_V1_DDL,
    MARKET_EVENTS_V7_DDL,
    STREAM_BETS_V7_DDL,
    STREAM_ROUNDS_V7_DDL,
    TEIAI_DEPOSITS_V1_DDL,
)
from infra.db.schema.ddl.market import OPTIONS_V6_DDL
from infra.db.schema.ddl.teiai import BONDS_V6_DDL
from tests.support import give_test_kyosai_units

pytestmark = pytest.mark.real_scope

G = 10
U1 = 1
U2 = 2
U3 = 3
G2 = 20
NOW = 1_700_000_000.0
EXPIRY_FUTURE = NOW + 7 * 86400.0
DAY = "2026-11-10"
MDAY = 1_800_000_000.0
MDAY2 = MDAY + 86400.0

# v1 以前（PR 直前）の主要テーブル＋死に列・死にテーブル・autoplay を含む v0 スナップショット DDL
V0_SNAPSHOT_SQL = """
CREATE TABLE users (
    guild_id         INTEGER NOT NULL,
    user_id          INTEGER NOT NULL,
    balance          INTEGER NOT NULL,
    daily_streak     INTEGER NOT NULL DEFAULT 0,
    last_daily       TEXT,
    games_played     INTEGER NOT NULL DEFAULT 0,
    total_wagered    INTEGER NOT NULL DEFAULT 0,
    total_won        INTEGER NOT NULL DEFAULT 0,
    biggest_win      INTEGER NOT NULL DEFAULT 0,
    created_at       REAL NOT NULL,
    last_slot        INTEGER,
    debt             INTEGER NOT NULL DEFAULT 0,
    debt_principal   INTEGER NOT NULL DEFAULT 0,
    grace_penalty    REAL NOT NULL DEFAULT 0,
    grace_penalty_at REAL NOT NULL DEFAULT 0,
    bankrupt_at      REAL,
    blacklist_until  REAL,
    PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE inventory (
    guild_id INTEGER NOT NULL,
    user_id  INTEGER NOT NULL,
    item_id  TEXT NOT NULL,
    qty      INTEGER NOT NULL,
    PRIMARY KEY (guild_id, user_id, item_id)
);
CREATE TABLE profile (
    guild_id    INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,
    title       TEXT,
    card_color  TEXT,
    card_icon   TEXT,
    skin_dice   TEXT,
    skin_table  TEXT,
    daily_boost INTEGER NOT NULL DEFAULT 0,
    insurance   INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE ledger (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id      INTEGER NOT NULL DEFAULT 0,
    user_id       INTEGER NOT NULL,
    delta         INTEGER NOT NULL,
    balance_after INTEGER NOT NULL,
    reason        TEXT NOT NULL,
    ts            REAL NOT NULL
);
CREATE TABLE escrow (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id   INTEGER NOT NULL DEFAULT 0,
    user_id    INTEGER NOT NULL,
    amount     INTEGER NOT NULL,
    game       TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE jackpot (
    guild_id    INTEGER PRIMARY KEY,
    pool        INTEGER NOT NULL DEFAULT 0,
    last_user   INTEGER,
    last_amount INTEGER NOT NULL DEFAULT 0,
    last_at     REAL NOT NULL DEFAULT 0
);
CREATE TABLE horses (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id   INTEGER NOT NULL,
    owner_id   INTEGER NOT NULL,
    name       TEXT NOT NULL,
    coat       TEXT NOT NULL,
    silks      TEXT NOT NULL,
    speed      INTEGER NOT NULL,
    stamina    INTEGER NOT NULL,
    power      INTEGER NOT NULL,
    guts       INTEGER NOT NULL,
    races      INTEGER NOT NULL DEFAULT 0,
    wins       INTEGER NOT NULL DEFAULT 0,
    places     INTEGER NOT NULL DEFAULT 0,
    earnings   INTEGER NOT NULL DEFAULT 0,
    bonus      INTEGER NOT NULL DEFAULT 0,
    created    REAL NOT NULL,
    listed_at  REAL,
    rented_day TEXT,
    style      TEXT
);
CREATE TABLE horse_races (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id    INTEGER NOT NULL,
    kind        TEXT NOT NULL,
    grade       TEXT NOT NULL DEFAULT '',
    start_at    REAL NOT NULL,
    entry_close REAL NOT NULL,
    bet_close   REAL NOT NULL,
    status      TEXT NOT NULL,
    distance    INTEGER NOT NULL DEFAULT 0,
    going       TEXT NOT NULL DEFAULT '',
    channel_id  INTEGER NOT NULL DEFAULT 0,
    message_id  INTEGER NOT NULL DEFAULT 0,
    created     REAL NOT NULL
);
CREATE TABLE horse_entries (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    race_id    INTEGER NOT NULL,
    lane       INTEGER NOT NULL DEFAULT -1,
    horse_id   INTEGER NOT NULL DEFAULT 0,
    owner_id   INTEGER NOT NULL DEFAULT 0,
    name       TEXT NOT NULL,
    coat       TEXT NOT NULL DEFAULT '',
    silks      TEXT NOT NULL DEFAULT '',
    speed      INTEGER NOT NULL DEFAULT 50,
    stamina    INTEGER NOT NULL DEFAULT 50,
    power      INTEGER NOT NULL DEFAULT 50,
    guts       INTEGER NOT NULL DEFAULT 50,
    tactic     TEXT NOT NULL DEFAULT 'pace',
    style      TEXT,
    form       INTEGER NOT NULL DEFAULT 0,
    races      INTEGER NOT NULL DEFAULT 0,
    wins       INTEGER NOT NULL DEFAULT 0,
    places     INTEGER NOT NULL DEFAULT 0,
    odds_win   REAL NOT NULL DEFAULT 0,
    odds_place REAL NOT NULL DEFAULT 0,
    finish     INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE horse_bets (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    race_id  INTEGER NOT NULL,
    user_id  INTEGER NOT NULL,
    kind     TEXT NOT NULL,
    lane     INTEGER NOT NULL,
    picks    TEXT NOT NULL DEFAULT '',
    stake    INTEGER NOT NULL,
    odds     REAL NOT NULL,
    payout   INTEGER NOT NULL DEFAULT 0,
    settled  INTEGER NOT NULL DEFAULT 0,
    created  REAL NOT NULL
);
CREATE TABLE horse_odds (
    race_id INTEGER NOT NULL,
    kind    TEXT NOT NULL,
    key     TEXT NOT NULL,
    odds    REAL NOT NULL,
    PRIMARY KEY (race_id, kind, key)
);
CREATE TABLE labor (
    guild_id     INTEGER NOT NULL,
    user_id      INTEGER NOT NULL,
    pick         INTEGER NOT NULL DEFAULT 0,
    glove        INTEGER NOT NULL DEFAULT 0,
    helmet       INTEGER NOT NULL DEFAULT 0,
    fatigue      REAL NOT NULL DEFAULT 0,
    fatigue_at   REAL NOT NULL DEFAULT 0,
    pot          INTEGER NOT NULL DEFAULT 0,
    pot_workers  INTEGER NOT NULL DEFAULT 0,
    donated      INTEGER NOT NULL DEFAULT 0,
    relics       TEXT NOT NULL DEFAULT '',
    day          TEXT NOT NULL DEFAULT '',
    day_earned   INTEGER NOT NULL DEFAULT 0,
    day_click    INTEGER NOT NULL DEFAULT 0,
    last_click   REAL NOT NULL DEFAULT 0,
    rest_until   REAL NOT NULL DEFAULT 0,
    clicks       INTEGER NOT NULL DEFAULT 0,
    earned_total INTEGER NOT NULL DEFAULT 0,
    apprentice   INTEGER NOT NULL DEFAULT 0,
    miner        INTEGER NOT NULL DEFAULT 0,
    craftsman    INTEGER NOT NULL DEFAULT 0,
    foreman      INTEGER NOT NULL DEFAULT 0,
    dorm         INTEGER NOT NULL DEFAULT 0,
    idle_at      REAL NOT NULL DEFAULT 0,
    renew        INTEGER NOT NULL DEFAULT 1,
    ores         TEXT NOT NULL DEFAULT '',
    wage         TEXT NOT NULL DEFAULT 'normal',
    PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE labor_workers (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id   INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    kind       TEXT NOT NULL,
    expires_at REAL NOT NULL,
    legacy     INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE seized_items (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id  INTEGER NOT NULL,
    item_id   TEXT NOT NULL,
    qty       INTEGER NOT NULL,
    listed_at REAL NOT NULL
);
CREATE TABLE guild_users (
    guild_id INTEGER NOT NULL,
    user_id  INTEGER NOT NULL,
    PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE autoplay (
    guild_id INTEGER NOT NULL,
    user_id  INTEGER NOT NULL,
    pot      INTEGER NOT NULL
);
CREATE TABLE teiai_bank (
    guild_id        INTEGER PRIMARY KEY,
    cash            REAL NOT NULL DEFAULT 0,
    loaned          REAL NOT NULL DEFAULT 0,
    ts              REAL NOT NULL DEFAULT 0,
    thermo_load     REAL NOT NULL DEFAULT 0,
    thermo_capacity REAL NOT NULL DEFAULT 0,
    thermo_ts       REAL NOT NULL DEFAULT 0,
    bailout_debt    REAL NOT NULL DEFAULT 0,
    thermo_burned   REAL NOT NULL DEFAULT 0,
    thermo_bailed   REAL NOT NULL DEFAULT 0,
    trust_ts        REAL NOT NULL DEFAULT 0,
    trust_accrued   REAL NOT NULL DEFAULT 0,
    trust_paid      REAL NOT NULL DEFAULT 0,
    excess_unpaid   REAL NOT NULL DEFAULT 0,
    rf              REAL NOT NULL DEFAULT 0,
    rf_ts           REAL NOT NULL DEFAULT 0,
    kyosai_div_ts   REAL NOT NULL DEFAULT 0,
    kyosai_paid     REAL NOT NULL DEFAULT 0,
    kyosai_charged  REAL NOT NULL DEFAULT 0,
    kyosai_house_ts REAL NOT NULL DEFAULT 0,
    trust_premium   REAL
);
CREATE TABLE teiai_house (
    guild_id   INTEGER PRIMARY KEY,
    balance    INTEGER NOT NULL DEFAULT 0,
    skimmed    INTEGER NOT NULL DEFAULT 0,
    grant_day  TEXT NOT NULL DEFAULT '',
    grant_used INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE teiai_deposits (
    guild_id INTEGER NOT NULL,
    user_id  INTEGER NOT NULL,
    amount   INTEGER NOT NULL,
    PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE kyosai_units (
    guild_id INTEGER NOT NULL,
    user_id  INTEGER NOT NULL,
    units    INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE companies (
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
);
CREATE TABLE company_stakes (
    guild_id    INTEGER NOT NULL,
    owner_id    INTEGER NOT NULL,
    investor_id INTEGER NOT NULL,
    amount      INTEGER NOT NULL,
    dividends   INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, owner_id, investor_id)
);
CREATE TABLE market_prices (
    symbol TEXT NOT NULL DEFAULT 'cs',
    ts     REAL NOT NULL,
    price  INTEGER NOT NULL,
    event  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (symbol, ts)
);
CREATE TABLE crypto (
    guild_id INTEGER NOT NULL,
    user_id  INTEGER NOT NULL,
    symbol   TEXT NOT NULL DEFAULT 'cs',
    units    INTEGER NOT NULL,
    cost     INTEGER NOT NULL,
    PRIMARY KEY (guild_id, user_id, symbol)
);
CREATE TABLE crypto_short (
    guild_id    INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,
    symbol      TEXT NOT NULL DEFAULT 'cs',
    units       INTEGER NOT NULL,
    entry_value REAL NOT NULL,
    margin      INTEGER NOT NULL,
    interest_at REAL NOT NULL DEFAULT 0,
    accrued     REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id, symbol)
);
CREATE TABLE crypto_long (
    guild_id    INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,
    symbol      TEXT NOT NULL,
    units       INTEGER NOT NULL,
    entry_value REAL NOT NULL,
    margin      INTEGER NOT NULL,
    interest_at REAL NOT NULL DEFAULT 0,
    accrued     REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id, symbol)
);
CREATE TABLE bonds (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id  INTEGER NOT NULL,
    user_id   INTEGER NOT NULL,
    kind      TEXT NOT NULL,
    principal INTEGER NOT NULL,
    due       REAL NOT NULL,
    status    TEXT NOT NULL DEFAULT 'active',
    paid      INTEGER NOT NULL DEFAULT 0,
    ts        REAL NOT NULL,
    checked   REAL,
    rate      REAL
);
CREATE TABLE options (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    user_id  INTEGER NOT NULL,
    kind     TEXT NOT NULL,
    symbol   TEXT NOT NULL,
    strike   REAL NOT NULL,
    units    INTEGER NOT NULL,
    premium  INTEGER NOT NULL,
    expiry   REAL NOT NULL,
    spot     REAL NOT NULL,
    ts       REAL NOT NULL,
    status   TEXT NOT NULL DEFAULT 'active',
    paid     INTEGER NOT NULL DEFAULT 0,
    final    REAL,
    symbol2  TEXT,
    spot2    REAL,
    side     TEXT NOT NULL DEFAULT 'long',
    margin   INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE loans (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id      INTEGER NOT NULL,
    lender_id     INTEGER NOT NULL,
    borrower_id   INTEGER NOT NULL,
    principal     INTEGER NOT NULL,
    rate_tenths   INTEGER NOT NULL,
    term_days     INTEGER NOT NULL,
    status        TEXT NOT NULL,
    created       REAL NOT NULL,
    offer_expires REAL NOT NULL,
    accepted_at   REAL,
    due           REAL,
    paid          INTEGER NOT NULL DEFAULT 0,
    reminded      INTEGER NOT NULL DEFAULT 0,
    channel_id    INTEGER NOT NULL DEFAULT 0,
    message_id    INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE market_listings (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id   INTEGER NOT NULL,
    seller_id  INTEGER NOT NULL,
    kind       TEXT NOT NULL,
    ref        TEXT NOT NULL,
    qty        INTEGER NOT NULL DEFAULT 1,
    mode       TEXT NOT NULL,
    price      INTEGER NOT NULL,
    bid        INTEGER NOT NULL DEFAULT 0,
    bidder_id  INTEGER NOT NULL DEFAULT 0,
    created    REAL NOT NULL,
    end_at     REAL NOT NULL,
    status     TEXT NOT NULL DEFAULT 'active',
    buyer_id   INTEGER NOT NULL DEFAULT 0,
    sold_price INTEGER NOT NULL DEFAULT 0,
    closed_at  REAL,
    channel_id INTEGER NOT NULL DEFAULT 0,
    message_id INTEGER NOT NULL DEFAULT 0,
    post_done  INTEGER NOT NULL DEFAULT 0
);
"""


def build_legacy_v0_db(path: str) -> None:
    """全ドメインに実データ・死に列・死にテーブル・掃除対象行が入った v0 DB を構築する。"""
    c = sqlite3.connect(path)
    c.executescript(V0_SNAPSHOT_SQL)
    c.execute(
        "INSERT INTO users (guild_id, user_id, balance, debt, debt_principal, created_at) "
        "VALUES (?, ?, 50000, 2000, 1500, ?)",
        (G, U1, NOW),
    )
    c.execute(
        "INSERT INTO users (guild_id, user_id, balance, bankrupt_at, blacklist_until, created_at) "
        "VALUES (?, ?, 12000, ?, ?, ?)",
        (G, U2, NOW - 100, EXPIRY_FUTURE, NOW),
    )
    c.execute(
        "INSERT INTO ledger (guild_id, user_id, delta, balance_after, reason, ts) VALUES (?, ?, 50000, 50000, '初期', ?)",
        (G, U1, NOW),
    )
    c.execute(
        "INSERT INTO escrow (guild_id, user_id, amount, game, created_at) VALUES (?, ?, 300, 'slot', ?)", (G, U1, NOW)
    )
    c.execute("INSERT INTO inventory (guild_id, user_id, item_id, qty) VALUES (?, ?, ?, 3)", (G, U1, shop.INSURANCE))
    c.execute(
        "INSERT INTO profile (guild_id, user_id, title, skin_dice, daily_boost, insurance) "
        "VALUES (?, ?, 'title_rookie', 'skin_kuro', 2, 1)",
        (G, U1),
    )
    c.execute("INSERT INTO jackpot (guild_id, pool) VALUES (?, 8000)", (G,))
    c.execute(
        "INSERT INTO teiai_bank (guild_id, cash, loaned, ts, thermo_load, thermo_capacity, thermo_ts, "
        "thermo_burned, thermo_bailed, trust_ts, trust_accrued, trust_paid, excess_unpaid, rf, rf_ts, "
        "kyosai_div_ts, kyosai_paid, kyosai_charged, bailout_debt, kyosai_house_ts, trust_premium) "
        "VALUES (?, 150000.0, 5000.0, ?, 12.5, 50000.0, ?, 321.0, 45.0, ?, 1.5, 678.0, 89.0, 0.02, ?, ?, "
        "1234.0, 567.0, 99.0, 123.0, 0.015)",
        (G, NOW, NOW, NOW, NOW, NOW),
    )
    c.execute(
        "INSERT INTO teiai_house (guild_id, balance, skimmed, grant_day, grant_used) VALUES (?, 25000, 777, ?, 4000)",
        (G, DAY),
    )
    c.execute("INSERT INTO teiai_deposits (guild_id, user_id, amount) VALUES (?, ?, 10000)", (G, U1))
    c.execute("INSERT INTO kyosai_units (guild_id, user_id, units) VALUES (?, 0, 9000), (?, ?, 1000)", (G, G, U1))
    c.execute(
        "INSERT INTO horses (id, guild_id, owner_id, name, coat, silks, speed, stamina, power, guts, created, listed_at, rented_day) "
        "VALUES (1, ?, ?, 'ハヤブサ', '鹿毛', '赤', 60, 60, 60, 60, ?, NULL, NULL), "
        "(2, ?, -1, 'アラシ', '栗毛', '青', 55, 55, 55, 55, ?, ?, NULL), "
        "(3, ?, -2, 'インタイ', '黒鹿毛', '白', 50, 50, 50, 50, ?, NULL, NULL)",
        (G, U1, NOW, G, NOW, NOW, G, NOW),
    )
    c.execute(
        "INSERT INTO horse_races (id, guild_id, kind, grade, start_at, entry_close, bet_close, status, created) "
        "VALUES (1, ?, 'regular', 'G1', ?, ?, ?, 'done', ?), "
        "(2, ?, 'regular', '', ?, ?, ?, 'betting', ?), "
        "(3, ?, 'special', '', ?, ?, ?, 'entry', ?)",
        (
            G,
            NOW - 10,
            NOW - 20,
            NOW - 15,
            NOW - 30,
            G,
            EXPIRY_FUTURE,
            NOW + 3600,
            NOW + 7200,
            NOW,
            G,
            EXPIRY_FUTURE,
            NOW + 1800,
            NOW + 3600,
            NOW,
        ),
    )
    c.execute(
        "INSERT INTO horse_entries (race_id, lane, horse_id, owner_id, name, tactic) "
        "VALUES (1, 1, 1, ?, 'ハヤブサ', 'pace'), "
        "(2, 1, 1, ?, 'ハヤブサ', 'pace'), "
        "(2, 2, 0, 0, '帝愛2号', 'pace'), "
        "(3, -1, 1, ?, 'ハヤブサ', 'pace')",
        (U1, U1, U1),
    )
    c.execute(
        "INSERT INTO horse_bets (guild_id, race_id, user_id, kind, lane, picks, stake, odds, settled, created) "
        "VALUES (?, 2, ?, 'win', 1, '', 400, 2.5, 0, ?), "
        "(?, 2, ?, 'exacta', 1, '1>2', 200, 12.0, 0, ?), "
        "(?, 2, ?, 'trio', 1, '1-2-3', 100, 18.0, 0, ?)",
        (G, U1, NOW, G, U1, NOW, G, U1, NOW),
    )
    c.execute(
        "INSERT INTO horse_odds (race_id, kind, key, odds) VALUES "
        "(1, 'quinella', '1-2', 5.0), (2, 'quinella', '1-2', 4.5), "
        "(1, 'trio', '1-2-3', 20.0), (2, 'trio', '1-2-3', 18.0)"
    )
    c.execute(
        "INSERT INTO labor (guild_id, user_id, pick, glove, helmet, pot, pot_workers, donated, relics, day, "
        "day_earned, day_click, last_click, rest_until, clicks, earned_total, apprentice, miner, dorm, idle_at, ores, wage) "
        "VALUES (?, ?, 1, 1, 2, 650, 100, 300, '{\"relic_fossil\": 1}', ?, 450, 5, ?, 99.0, 20, 1200, 2, 1, 1, ?, "
        "'{\"copper\": 2}', 'high')",
        (G, U1, DAY, NOW, NOW),
    )
    c.execute(
        "INSERT INTO labor_workers (guild_id, user_id, kind, expires_at, legacy) VALUES (?, ?, 'craftsman', ?, 0)",
        (G, U1, EXPIRY_FUTURE),
    )
    c.execute(
        "INSERT INTO companies (guild_id, user_id, name, kind, funds, stock, stock_ts, upkeep_day, created) "
        "VALUES (?, ?, '帝愛商事', 'stand', 40000, 0.0, ?, ?, ?)",
        (G, U1, NOW, DAY, NOW),
    )
    c.execute(
        "INSERT INTO company_stakes (guild_id, owner_id, investor_id, amount) VALUES (?, ?, ?, 12000)", (G, U1, U2)
    )
    c.execute("INSERT INTO market_prices (symbol, ts, price, event) VALUES ('cs', ?, 10, 0)", (NOW,))
    c.execute("INSERT INTO crypto (guild_id, user_id, symbol, units, cost) VALUES (?, ?, 'cs', 4000, 4000)", (G, U1))
    c.execute(
        "INSERT INTO crypto_short (guild_id, user_id, symbol, units, entry_value, margin) VALUES (?, ?, 'cs', 1000, 10.0, 1500)",
        (G, U1),
    )
    c.execute(
        "INSERT INTO crypto_long (guild_id, user_id, symbol, units, entry_value, margin) VALUES (?, ?, 'cs', 1000, 10.0, 2000)",
        (G, U1),
    )
    c.execute(
        "INSERT INTO bonds (guild_id, user_id, kind, principal, due, ts) VALUES (?, ?, 'normal', 3000, ?, ?)",
        (G, U1, EXPIRY_FUTURE, NOW),
    )
    c.execute(
        "INSERT INTO options (guild_id, user_id, kind, symbol, strike, units, premium, expiry, spot, ts, side, margin) "
        "VALUES (?, ?, 'call', 'cs', 10.0, 1000, 100, ?, 10.0, ?, 'short', 1200)",
        (G, U1, EXPIRY_FUTURE, NOW),
    )
    c.execute(
        "INSERT INTO loans (guild_id, lender_id, borrower_id, principal, rate_tenths, term_days, status, created, offer_expires, accepted_at, due) "
        "VALUES (?, ?, ?, 5000, 10, 7, 'active', ?, ?, ?, ?)",
        (G, U1, U2, NOW, EXPIRY_FUTURE, NOW, EXPIRY_FUTURE),
    )
    c.execute(
        "INSERT INTO seized_items (guild_id, item_id, qty, listed_at) VALUES (?, ?, 0, ?), (?, ?, 4, ?)",
        (G, shop.INSURANCE, NOW, G, shop.INSURANCE, NOW),
    )
    c.execute("INSERT INTO guild_users (guild_id, user_id) VALUES (?, ?), (?, ?)", (G, U1, G, U2))
    c.execute("INSERT INTO autoplay (guild_id, user_id, pot) VALUES (?, ?, 750)", (G, U1))
    c.execute(
        "INSERT INTO market_listings (guild_id, seller_id, kind, ref, qty, mode, price, bid, bidder_id, created, end_at, status) "
        "VALUES (?, ?, 'item', ?, 1, 'auction', 500, 600, ?, ?, ?, 'active')",
        (G, U1, shop.INSURANCE, U2, NOW, EXPIRY_FUTURE),
    )
    c.execute("PRAGMA user_version = 0")
    c.commit()
    c.close()


def test_fresh_db_initializes_directly_to_v1_without_backup(tmp_path):
    path = str(tmp_path / "fresh.db")
    eco = open_repositories(path, strict=True)
    try:
        assert eco.db.conn.execute("PRAGMA user_version").fetchone()[0] == schema.CURRENT_SCHEMA_VERSION == 32
        assert eco.db.conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert eco.db.conn.execute("PRAGMA foreign_key_check").fetchall() == []
        tables = {r[0] for r in eco.db.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "guild_users" not in tables and "users" not in tables and "kyosai_offers" not in tables
        assert "labor" not in tables and "profile" not in tables
        assert {"crypto_short", "crypto_long", "horse_odds"}.isdisjoint(tables)
        assert {
            "accounts",
            "user_daily",
            "user_play_stats",
            "teiai_debts",
            "teiai_grace",
            "teiai_bankruptcies",
            "teiai_escapes",
            "teiai_thermostat",
            "teiai_trust",
            "kyosai_state",
            "kyosai_offer_frames",
            "kyosai_offer_bids",
            "kyosai_offer_trades",
            "teiai_house_grants",
            "labor_upgrades",
            "labor_fatigue",
            "labor_pot",
            "labor_daily",
            "labor_totals",
            "labor_pending_ores",
            "labor_pending_relics",
            "user_equipment",
            "user_buffs",
            "margin_positions",
            "horse_ownership",
            "horse_auction_listings",
            "horse_race_registrations",
            "horse_bet_picks",
            "horse_combo2_odds",
            "horse_trio_odds",
            "schema_flags",
            "discord_posts",
            "stream_voice_channels",
            "bond_default_checks",
            "option_pairs",
            "option_short_margins",
            "loan_terms",
            "market_auction_bids",
            "market_closures",
            "quiz_choices",
            "quiz_user_submissions",
        } <= tables
        assert not {"arena_tournaments", "arena_fighters", "arena_bets", "arena_npc_bets"} & tables
        assert not os.path.exists(f"{path}.before-v1")
        assert not os.path.exists(f"{path}.before-v2")
        assert not os.path.exists(f"{path}.before-v3")
        assert not os.path.exists(f"{path}.before-v4")
        assert not os.path.exists(f"{path}.before-v5")
        assert not os.path.exists(f"{path}.before-v7")
        assert not os.path.exists(f"{path}.before-v8")
        assert not os.path.exists(f"{path}.before-v10")
        assert not os.path.exists(f"{path}.before-v11")
        assert eco.for_guild(G).wallet.balance(U1) == INITIAL_BALANCE
    finally:
        eco.close()


def test_v0_to_v1_lossless_migration_drops_dead_schema_and_preserves_assets(tmp_path):
    path = str(tmp_path / "legacy.db")
    build_legacy_v0_db(path)

    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert os.path.exists(f"{path}.before-v1")
        assert os.path.exists(f"{path}.before-v2")
        assert os.path.exists(f"{path}.before-v3")
        assert os.path.exists(f"{path}.before-v4")
        assert os.path.exists(f"{path}.before-v5")
        assert os.path.exists(f"{path}.before-v7")
        assert os.path.exists(f"{path}.before-v8")
        assert os.path.exists(f"{path}.before-v10")
        assert os.path.exists(f"{path}.before-v11")

        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "guild_users" not in tables and "autoplay" not in tables and "users" not in tables
        assert "labor" not in tables and "profile" not in tables
        assert {"crypto_short", "crypto_long", "horse_odds"}.isdisjoint(tables)

        removed = {
            "teiai_bank": {"bailout_debt", "kyosai_house_ts"},
            "horses": {"rented_day", "owner_id", "listed_at"},
            "horse_races": {"grade", "channel_id", "message_id"},
            "horse_entries": {"tactic", "id"},
            "horse_bets": {"lane", "picks"},
            "market_events": {"id"},
            "earnings": {"id"},
            "earnings_memos": {"event_id"},
            "earnings_shop": {"event_id"},
            "labor_workers": {"legacy"},
            "kyosai_motions": {"channel_id", "message_id"},
            "bonds": {"checked"},
            "options": {"symbol2", "spot2", "margin"},
            "loans": {"accepted_at", "due", "paid", "reminded", "channel_id", "message_id"},
            "market_listings": {
                "bid",
                "bidder_id",
                "buyer_id",
                "sold_price",
                "closed_at",
                "channel_id",
                "message_id",
                "post_done",
            },
            "quiz_questions": {
                "choices",
                "shown_order",
                "author_id",
                "guild_id",
                "channel_id",
                "message_id",
                "settled",
                "earned",
            },
            "raffle": {"channel_id", "message_id"},
            "polls": {"channel_id", "message_id"},
            "streams": {"channel_id", "message_id", "voice_channel_id", "created_vc"},
            "stream_rounds": {"id", "guild_id"},
            "stream_bets": {"round_id"},
            "manual_event": {"channel_id"},
        }
        for table, dead_cols in removed.items():
            cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
            assert not (dead_cols & cols), f"{table} に廃止列が残っている: {dead_cols & cols}"

        # 不要行の掃除: qty<=0 の seized_items と、完了レースの組合せオッズだけが消える
        seized = conn.execute("SELECT qty FROM seized_items ORDER BY id").fetchall()
        assert [r[0] for r in seized] == [4]
        odds2 = conn.execute("SELECT race_id FROM horse_combo2_odds").fetchall()
        odds3 = conn.execute("SELECT race_id FROM horse_trio_odds").fetchall()
        assert [r[0] for r in odds2] == [2] and [r[0] for r in odds3] == [2]

        # autoplay (750) と v32 作業員リニューアル返金 (apprentice*2=300 + miner*1=520 + craftsman*1=1160 = 1980) が残高に返金される
        g = eco.for_guild(G)
        assert g.wallet.balance(U1) == 50_750 + 1_980
        assert g.debt.debt(U1) == 2_000
        assert g.bank.bank_status(NOW)["cash"] == pytest.approx(150_000.0)
        assert g.kyosai.units_of_for(G, U1) == 1_000 and g.kyosai.units_of_for(G, 0) == 9_000

        state = g.labor.labor_state(U1, NOW, DAY)
        assert state["workers"] == 0
        assert state["pick"] == 1 and state["glove"] == 1 and state["dorm"] == 1
        assert state["pot"] == 650 and state["ores"] == {"copper": 2} and state["relics"] == {"relic_fossil": 1}
        assert state["donated"] == 300 and state["day_earned"] == 450 and state["clicks"] == 20
        prof = g.shop.get_profile(U1, raw=True)
        assert prof["title"] == "title_rookie" and prof["skin_dice"] == "skin_kuro"
        assert prof["daily_boost"] == 2 and prof["insurance"] == 1
        assert g.margin.short_position(U1, "cs") == (1000, 10.0, 1500)
        assert g.margin.long_position(U1, "cs") == (1000, 10.0, 2000)
        assert [h["name"] for h in g.horses.auction_horses(NOW)] == ["アラシ"]
        h3 = g.horses.horse_get(3)
        assert h3 is not None and h3["owner_id"] == -2
        assert [e["horse_id"] for e in g.races.race_entries(3, registered_only=True)] == [1]
        assert [(b["kind"], b["lane"], b["picks"]) for b in g.races.race_bets(U1, 2)] == [
            ("win", 1, ""),
            ("exacta", 1, "1>2"),
            ("trio", 1, "1-2-3"),
        ]

        # B/S（asset_parts / asset_groups）および escrow テーブルの整合性確認
        assert conn.execute("SELECT COALESCE(SUM(amount), 0) FROM escrow").fetchone()[0] == 300
        all_parts = g.assets.asset_parts(NOW)
        parts = all_parts[U1]
        assert set(parts) == set(PART_KEYS)
        assert parts["cash"] == 50_750 + 1_980
        assert parts["deposit"] == 10_000
        assert parts["pot"] == 650
        assert parts["crypto"] == 3_540
        assert parts["bonds"] == 3_000
        assert parts["options"] == 1_200
        from domain import shop as shop_mod

        assert parts["items"] == 4 * shop_mod.BY_ID[shop_mod.INSURANCE].price
        assert parts["relics"] == 500
        assert parts["horses"] == shop_mod.BY_ID[shop_mod.HORSE_VOUCHER].price
        assert parts["tools"] == 2_300
        assert parts["company"] > 40_000
        assert parts["loans_lent_long"] == 5_050  # 期間7日・activeなので固定資産（長期貸付金）
        assert parts["debt"] == -2_000
        assert all_parts[U2]["escrow"] == 600
        assert all_parts[U2]["loans_owed_long"] == -5_050  # 期間7日・activeなので固定負債（長期借入金）
        assert asset_groups(parts)["liabilities"] == 2_000
    finally:
        eco.close()


def test_migration_is_idempotent_on_reopen(tmp_path):
    path = str(tmp_path / "legacy.db")
    build_legacy_v0_db(path)

    eco1 = open_repositories(path, strict=True)
    snap1 = schema.capture_invariants(eco1.db.conn)
    eco1.close()

    eco2 = open_repositories(path, strict=True)
    try:
        snap2 = schema.capture_invariants(eco2.db.conn)
        assert schema.diff_invariants(snap1, snap2) == []
        report = schema.initialize_db(eco2.db.conn, path)
        assert report.applied == () and report.end_version == schema.CURRENT_SCHEMA_VERSION
    finally:
        eco2.close()


def test_future_schema_version_is_rejected_without_touching_db(tmp_path):
    path = str(tmp_path / "future.db")
    eco = open_repositories(path, strict=True)
    eco.for_guild(G).wallet.credit(U1, 123, "保存")
    eco.db.conn.execute("PRAGMA user_version = 999")
    eco.db.conn.commit()
    eco.close()

    with pytest.raises(RuntimeError, match="999"):
        open_repositories(path, strict=True)
    assert not os.path.exists(f"{path}.before-v999")
    check = sqlite3.connect(path)
    try:
        assert check.execute("PRAGMA user_version").fetchone()[0] == 999
        assert (
            check.execute("SELECT balance FROM accounts WHERE guild_id=? AND user_id=?", (G, U1)).fetchone()[0]
            == INITIAL_BALANCE + 123
        )
    finally:
        check.close()


def test_failing_migration_step_rolls_back_atomically(tmp_path):
    path = str(tmp_path / "rollback.db")
    eco = open_repositories(path, strict=True)
    eco.for_guild(G).wallet.credit(U1, 500, "事前残高")
    eco.close()

    def broken_step(conn: sqlite3.Connection) -> None:
        conn.execute("UPDATE accounts SET balance = 0")
        raise RuntimeError("boom during migration")

    steps = (*schema.MIGRATIONS, schema.MigrationStep(33, "broken_v33", broken_step))
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        with pytest.raises(RuntimeError, match="boom"):
            schema.initialize_db(conn, path, steps=steps, target_version=33)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32
        assert (
            conn.execute("SELECT balance FROM accounts WHERE guild_id=? AND user_id=?", (G, U1)).fetchone()[0]
            == INITIAL_BALANCE + 500
        )
    finally:
        conn.close()


def test_v1_to_v2_splits_all_user_domains_losslessly(tmp_path):
    import time

    now_ts = time.time()
    path = str(tmp_path / "v1_only.db")
    c = sqlite3.connect(path)
    schema.create_v1_missing_tables(c)
    c.execute(
        "INSERT INTO users (guild_id, user_id, balance, daily_streak, last_daily, last_slot, "
        "games_played, total_wagered, total_won, biggest_win, created_at, debt, debt_principal, "
        "debt_interest_at, grace_until, grace_penalty, grace_penalty_at, bankrupt_at, blacklist_until, "
        "escape_at, escape_tries) "
        "VALUES (?, ?, 42000, 4, '2026-11-09', 200, 12, 9000, 11000, 3500, ?, 18000, 15000, ?, ?, 1.5, ?, ?, ?, ?, 2)",
        (
            G,
            U1,
            now_ts,
            now_ts - 10,
            now_ts + 86400,
            now_ts - 20,
            now_ts - 500,
            now_ts + 86400,
            now_ts - 300,
        ),
    )
    c.execute("PRAGMA user_version = 1")
    c.commit()
    c.close()

    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert not os.path.exists(f"{path}.before-v1")
        assert os.path.exists(f"{path}.before-v2")
        assert os.path.exists(f"{path}.before-v3")
        assert os.path.exists(f"{path}.before-v4")
        assert os.path.exists(f"{path}.before-v5")
        assert os.path.exists(f"{path}.before-v7")
        assert os.path.exists(f"{path}.before-v8")
        assert conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='users'").fetchone() is None

        st = eco.for_guild(G).wallet.stats(U1)
        assert st["balance"] == 42_000
        assert st["daily_streak"] == 4 and st["last_daily"] == "2026-11-09" and st["last_slot"] == 200
        assert (st["games_played"], st["total_wagered"], st["total_won"], st["biggest_win"]) == (12, 9000, 11000, 3500)
        assert st["debt"] == 18_000 and st["debt_principal"] == 15_000
        assert st["grace_penalty"] == pytest.approx(1.5)
        assert st["bankrupt_at"] == pytest.approx(now_ts - 500)
        assert st["blacklist_until"] == pytest.approx(now_ts + 86400)
        assert eco.for_guild(G).debt.escape_left(U1) >= 0
        esc = conn.execute(
            "SELECT tries, last_attempt_at FROM teiai_escapes WHERE guild_id=? AND user_id=?", (G, U1)
        ).fetchone()
        assert esc is not None and esc["tries"] == 2 and esc["last_attempt_at"] == pytest.approx(now_ts - 300)
        grc = conn.execute("SELECT grace_until FROM teiai_grace WHERE guild_id=? AND user_id=?", (G, U1)).fetchone()
        assert grc is not None and grc["grace_until"] == pytest.approx(now_ts + 86400)
    finally:
        eco.close()


def test_runtime_auction_and_race_purge_zero_qty_and_done_odds(tmp_path):
    path = str(tmp_path / "runtime.db")
    eco = open_repositories(path, strict=True)
    try:
        g = eco.for_guild(G)
        g.wallet.credit(U1, 100_000, "資金")
        with eco.db.tx():
            g.auction.auction_list_locked_for(G, shop.INSURANCE, 2, NOW)
        res = g.auction.auction_buy(U1, shop.INSURANCE, qty=2, now=NOW)
        assert res.ok
        assert eco.db.conn.execute("SELECT COUNT(*) FROM seized_items WHERE guild_id=?", (G,)).fetchone()[0] == 0

        rid = g.races.race_create_special(NOW, entry_min=5, bet_min=5)
        closed = g.races.race_close_entries(rid)
        assert closed is not None
        g.races.race_set_odds(
            rid,
            {
                "win": {str(e["lane"]): 2.0 for e in g.races.race_entries(rid)},
                "place": {str(e["lane"]): 1.5 for e in g.races.race_entries(rid)},
                "quinella": {"1-2": 5.0},
                "trio": {"1-2-3": 12.0},
            },
        )
        assert eco.db.conn.execute("SELECT COUNT(*) FROM horse_combo2_odds WHERE race_id=?", (rid,)).fetchone()[0] == 1
        assert eco.db.conn.execute("SELECT COUNT(*) FROM horse_trio_odds WHERE race_id=?", (rid,)).fetchone()[0] == 1
        assert g.races.race_run(rid, tz_hours=9.0) is not None
        assert eco.db.conn.execute("SELECT COUNT(*) FROM horse_combo2_odds WHERE race_id=?", (rid,)).fetchone()[0] == 0
        assert eco.db.conn.execute("SELECT COUNT(*) FROM horse_trio_odds WHERE race_id=?", (rid,)).fetchone()[0] == 0
    finally:
        eco.close()


def test_v2_to_v3_splits_teiai_bank_and_house_losslessly(tmp_path):
    path = str(tmp_path / "v2_only.db")
    c = sqlite3.connect(path)
    schema.create_v1_missing_tables(c)
    from infra.db.schema.migrations_v2 import migrate_v1_to_v2

    migrate_v1_to_v2(c)
    c.execute(
        "INSERT INTO teiai_bank (guild_id, cash, loaned, ts, thermo_load, thermo_capacity, thermo_ts, "
        "thermo_burned, thermo_bailed, trust_ts, trust_accrued, trust_paid, excess_unpaid, rf, rf_ts, "
        "kyosai_div_ts, kyosai_paid, kyosai_charged, trust_premium) "
        "VALUES (?, 80000.0, 20000.0, ?, 15.0, 60000.0, ?, 111.0, 222.0, ?, 3.5, 444.0, 55.0, 0.03, ?, ?, "
        "777.0, 888.0, 0.025)",
        (G, NOW, NOW, NOW, NOW, NOW),
    )
    c.execute(
        "INSERT INTO teiai_house (guild_id, balance, skimmed, grant_day, grant_used) VALUES (?, 19000, 500, ?, 3200)",
        (G, DAY),
    )
    c.execute("PRAGMA user_version = 2")
    c.commit()
    c.close()

    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert not os.path.exists(f"{path}.before-v2")
        assert os.path.exists(f"{path}.before-v3")
        assert os.path.exists(f"{path}.before-v4")
        assert os.path.exists(f"{path}.before-v5")
        assert os.path.exists(f"{path}.before-v7")
        assert os.path.exists(f"{path}.before-v8")

        tb_cols = {r[1] for r in conn.execute("PRAGMA table_info(teiai_bank)")}
        assert tb_cols == {"guild_id", "cash", "loaned", "ts"}
        th_cols = {r[1] for r in conn.execute("PRAGMA table_info(teiai_house)")}
        assert th_cols == {"guild_id", "balance", "skimmed"}

        g = eco.for_guild(G)
        st = g.bank.bank_status(NOW)
        assert st["cash"] == pytest.approx(80_000.0) and st["loaned"] == pytest.approx(20_000.0)
        assert st["thermostat"]["burned"] == pytest.approx(111.0)
        assert st["thermostat"]["bailed"] == pytest.approx(222.0)
        assert st["trust_paid"] == pytest.approx(444.0)
        assert st["excess_unpaid"] == pytest.approx(55.0)
        assert g.bank.trust_premium_for(G) == pytest.approx(0.025)
        ks = g.kyosai.kyosai_status(U1, NOW)
        assert ks["paid"] == pytest.approx(777.0) and ks["charged"] == pytest.approx(888.0)
        assert g.bank.house_account() == {"balance": 19_000, "skimmed": 500}
        assert g.bank.house_grant_left_for(G, DAY, 10_000) == 6_800
    finally:
        eco.close()


def test_v3_to_v4_splits_labor_and_profile_losslessly(tmp_path):
    path = str(tmp_path / "v3_only.db")
    c = sqlite3.connect(path)
    schema.create_v1_missing_tables(c)
    from infra.db.schema.migrations_v2 import migrate_v1_to_v2
    from infra.db.schema.migrations_v3 import migrate_v2_to_v3

    migrate_v1_to_v2(c)
    migrate_v2_to_v3(c)
    c.execute(
        "INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 10000, ?)",
        (G, U1, NOW),
    )
    c.execute(
        "INSERT INTO labor (guild_id, user_id, pick, glove, fatigue, fatigue_at, pot, pot_workers, "
        "donated, relics, day, day_earned, day_click, last_click, clicks, earned_total, dorm, idle_at, renew, ores) "
        "VALUES (?, ?, 2, 1, 15.0, ?, 900, 300, 120, '{\"relic_fossil\": 2}', ?, 500, 8, ?, 40, 2500, 1, ?, 0, '{\"copper\": 3}')",
        (G, U1, NOW, DAY, NOW - 5, NOW),
    )
    c.execute(
        "INSERT INTO profile (guild_id, user_id, title, card_color, card_icon, skin_dice, skin_table, daily_boost, insurance) "
        "VALUES (?, ?, 'title_rookie', 'card_gold', NULL, 'skin_kuro', 'skin_vip', 3, 2)",
        (G, U1),
    )
    c.execute("PRAGMA user_version = 3")
    c.commit()
    c.close()

    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert not os.path.exists(f"{path}.before-v3")
        assert os.path.exists(f"{path}.before-v4")
        assert os.path.exists(f"{path}.before-v5")
        assert os.path.exists(f"{path}.before-v7")
        assert os.path.exists(f"{path}.before-v8")
        assert conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='labor'").fetchone() is None
        assert conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='profile'").fetchone() is None

        g = eco.for_guild(G)
        st = g.labor.labor_state(U1, NOW, DAY)
        assert (st["pick"], st["glove"], st["dorm"], st["renew"]) == (2, 1, 1, 0)
        assert st["pot"] == 900 and st["pot_workers"] == 300 and st["donated"] == 120
        assert st["day_earned"] == 500 and st["day_click"] == 8
        assert st["clicks"] == 40 and st["earned_total"] == 2500
        assert st["ores"] == {"copper": 3} and st["relics"] == {"relic_fossil": 2}
        assert g.labor.labor_top(day=DAY)["rows"] == [(1, U1, 500, 40)]

        prof = g.shop.get_profile(U1, raw=True)
        assert prof["title"] == "title_rookie" and prof["card_color"] == "card_gold"
        assert prof["card_icon"] is None and prof["skin_dice"] == "skin_kuro" and prof["skin_pachinko"] == "skin_vip"
        assert prof["daily_boost"] == 3 and prof["insurance"] == 2
    finally:
        eco.close()


def test_v4_to_v5_merges_margin_and_normalizes_horse_racing_losslessly(tmp_path):
    path = str(tmp_path / "v4_only.db")
    c = sqlite3.connect(path)
    schema.create_v1_missing_tables(c)
    from infra.db.schema.migrations_v2 import migrate_v1_to_v2
    from infra.db.schema.migrations_v3 import migrate_v2_to_v3
    from infra.db.schema.migrations_v4 import migrate_v3_to_v4

    migrate_v1_to_v2(c)
    migrate_v2_to_v3(c)
    migrate_v3_to_v4(c)
    c.execute("INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 50000, ?)", (G, U1, NOW))
    c.execute(
        "INSERT INTO crypto_short (guild_id, user_id, symbol, units, entry_value, margin, interest_at, accrued) "
        "VALUES (?, ?, 'cs', 2000, 20.0, 1200, ?, 1.5)",
        (G, U1, NOW),
    )
    c.execute(
        "INSERT INTO crypto_long (guild_id, user_id, symbol, units, entry_value, margin, interest_at, accrued) "
        "VALUES (?, ?, 'nv', 3000, 60.0, 2400, ?, 2.5)",
        (G, U1, NOW),
    )
    c.execute(
        "INSERT INTO horses (id, guild_id, owner_id, name, coat, silks, speed, stamina, power, guts, created, listed_at) "
        "VALUES (10, ?, ?, 'カチドキ', '鹿毛', '赤', 65, 55, 50, 50, ?, NULL), "
        "(11, ?, -1, 'セリウマ', '白毛', '青', 50, 50, 50, 50, ?, ?)",
        (G, U1, NOW, G, NOW, NOW - 60),
    )
    c.execute(
        "INSERT INTO horse_races (id, guild_id, kind, start_at, entry_close, bet_close, status, created) "
        "VALUES (10, ?, 'regular', ?, ?, ?, 'betting', ?), (11, ?, 'special', ?, ?, ?, 'entry', ?)",
        (G, EXPIRY_FUTURE, NOW + 100, NOW + 200, NOW, G, EXPIRY_FUTURE, NOW + 100, NOW + 200, NOW),
    )
    c.execute(
        "INSERT INTO horse_entries (race_id, lane, horse_id, owner_id, name, coat, silks) "
        "VALUES (10, 1, 10, ?, 'カチドキ', '鹿毛', '赤'), (10, 2, 0, 0, '帝愛2号', '栗毛', '白'), "
        "(11, -1, 10, ?, 'カチドキ', '鹿毛', '赤')",
        (U1, U1),
    )
    c.execute(
        "INSERT INTO horse_bets (id, guild_id, race_id, user_id, kind, lane, picks, stake, odds, settled, created) "
        "VALUES (20, ?, 10, ?, 'exacta', 2, '2>1', 500, 9.5, 0, ?)",
        (G, U1, NOW),
    )
    c.execute(
        "INSERT INTO horse_odds (race_id, kind, key, odds) VALUES (10, 'exacta', '2>1', 9.5), (10, 'trio', '1-2-3', 14.0)"
    )
    c.execute("PRAGMA user_version = 4")
    c.commit()
    c.close()

    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert not os.path.exists(f"{path}.before-v4")
        assert os.path.exists(f"{path}.before-v5")
        assert os.path.exists(f"{path}.before-v7")
        assert os.path.exists(f"{path}.before-v8")
        assert (
            conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='crypto_short'").fetchone() is None
        )
        assert (
            conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='horse_odds'").fetchone() is None
        )

        g = eco.for_guild(G)
        assert g.margin.short_position(U1, "cs") == (2000, 20.0, 1200)
        assert g.margin.long_position(U1, "nv") == (3000, 60.0, 2400)
        assert [h["id"] for h in g.horses.horse_list(U1)] == [10]
        assert [h["id"] for h in g.horses.auction_horses(NOW)] == [11]
        assert g.races.race_odds(10, "exacta", [2, 1]) == pytest.approx(9.5)
        assert g.races.race_odds(10, "trio", [3, 1, 2]) == pytest.approx(14.0)
        assert [e["horse_id"] for e in g.races.race_entries(11, registered_only=True)] == [10]
        bets = g.races.race_bets(U1, 10)
        assert [(b["kind"], b["lane"], b["picks"], b["stake"]) for b in bets] == [("exacta", 2, "2>1", 500)]
    finally:
        eco.close()


def test_v5_to_v6_normalizes_subtypes_sentinels_and_discord_ui_losslessly(tmp_path):
    path = str(tmp_path / "v5_only.db")
    c = sqlite3.connect(path)
    schema.create_v1_missing_tables(c)
    from infra.db.schema.migrations_v2 import migrate_v1_to_v2
    from infra.db.schema.migrations_v3 import migrate_v2_to_v3
    from infra.db.schema.migrations_v4 import migrate_v3_to_v4
    from infra.db.schema.migrations_v5 import migrate_v4_to_v5

    migrate_v1_to_v2(c)
    migrate_v2_to_v3(c)
    migrate_v3_to_v4(c)
    migrate_v4_to_v5(c)

    c.execute("INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 50000, ?)", (G, U1, NOW))
    c.execute("INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 30000, ?)", (G, U2, NOW))
    c.execute("INSERT INTO teiai_bank (guild_id, cash, loaned, ts) VALUES (?, 100000.0, 0.0, ?)", (G, NOW))
    c.execute("INSERT INTO kyosai_state (guild_id, div_ts, paid, charged) VALUES (?, ?, 100.0, 20.0)", (G, NOW))
    c.execute("INSERT INTO kyosai_units (guild_id, user_id, units) VALUES (?, 0, 8500), (?, ?, 1500)", (G, G, U1))
    c.execute(
        "INSERT INTO kyosai_motions (id, guild_id, proposer, premium, created, closes, status, channel_id, message_id) "
        "VALUES (1, ?, ?, 0.01, ?, ?, 'open', 501, 601)",
        (G, U1, NOW, EXPIRY_FUTURE),
    )
    c.execute(
        "INSERT INTO quiz_questions "
        "(id, question, choices, explanation, shown_order, author_id, guild_id, channel_id, message_id, "
        "settled, earned, creator_name, msg_right, msg_wrong, reward, expires, created) "
        "VALUES (1, 'システム問', '[\"A\",\"B\",\"C\",\"D\"]', '解説', '[2,0,3,1]', 0, 0, 502, 602, 0, 0, '公式', '', '', 100, NULL, ?), "
        "(2, '投稿問', '[\"正解\",\"誤1\",\"誤2\",\"誤3\"]', '解説2', '[1,2,0,3]', ?, ?, 503, 603, 0, 50, '作成者', 'OK', 'NG', 200, ?, ?)",
        (NOW, U1, G, EXPIRY_FUTURE, NOW),
    )
    c.execute(
        "INSERT INTO loans (id, guild_id, lender_id, borrower_id, principal, rate_tenths, term_days, status, created, "
        "offer_expires, accepted_at, due, paid, reminded, channel_id, message_id) "
        "VALUES (1, ?, 0, ?, 1000, 10, 5, 'request', ?, ?, NULL, NULL, 0, 0, 504, 604), "
        "(2, ?, ?, ?, 2500, 20, 7, 'active', ?, ?, ?, ?, 300, 1, 505, 605)",
        (G, U2, NOW, EXPIRY_FUTURE, G, U1, U2, NOW, EXPIRY_FUTURE, NOW, EXPIRY_FUTURE),
    )
    c.execute(
        "INSERT INTO market_listings (id, guild_id, seller_id, kind, ref, qty, mode, price, bid, bidder_id, created, end_at, "
        "status, buyer_id, sold_price, closed_at, channel_id, message_id, post_done) "
        "VALUES (1, ?, 0, 'item', ?, 1, 'auction', 500, 750, ?, ?, ?, 'active', 0, 0, NULL, 506, 606, 0), "
        "(2, ?, ?, 'item', ?, 1, 'fixed', 900, 0, 0, ?, ?, 'sold', ?, 900, ?, 507, 607, 1)",
        (G, shop.INSURANCE, U2, NOW, EXPIRY_FUTURE, G, U1, shop.INSURANCE, NOW, EXPIRY_FUTURE, U2, NOW),
    )
    c.execute(
        "INSERT INTO options (id, guild_id, user_id, kind, symbol, strike, units, premium, expiry, spot, ts, status, symbol2, spot2, side, margin) "
        "VALUES (1, ?, ?, 'pair', 'cs', 10.0, 1000, 150, ?, 10.0, ?, 'active', 'nv', 20.0, 'long', 0), "
        "(2, ?, ?, 'call', 'cs', 11.0, 1000, 80, ?, 10.0, ?, 'active', NULL, NULL, 'short', 900)",
        (G, U1, EXPIRY_FUTURE, NOW, G, U1, EXPIRY_FUTURE, NOW),
    )
    c.execute(
        "INSERT INTO bonds (id, guild_id, user_id, kind, principal, due, ts, checked, rate) "
        "VALUES (1, ?, ?, 'junk', 1500, ?, ?, ?, 0.5)",
        (G, U1, EXPIRY_FUTURE, NOW, NOW + 60.0),
    )
    c.execute(
        "INSERT INTO arena_tournaments (id, guild_id, day, format, status, created) VALUES (1, ?, ?, 'duel', 'semi_betting', ?)",
        (G, DAY, NOW),
    )
    c.execute(
        "INSERT INTO arena_fighters (id, tournament_id, name, base_power, group_no, stage, bet_total) "
        "VALUES (1, 1, '剛腕', 60, 1, 'semi', 700), (2, 1, '鉄壁', 55, 1, 'semi', 250)",
    )
    c.execute(
        "INSERT INTO arena_bets (tournament_id, stage, fighter_id, user_id, amount, created) "
        "VALUES (1, 'semi', 1, ?, 500, ?), (1, 'semi', 1, ?, 200, ?), (1, 'semi', 2, ?, 250, ?)",
        (U1, NOW, NPC_SPECTATOR, NOW, NPC_SPECTATOR, NOW),
    )
    c.execute(
        "INSERT INTO horse_races (id, guild_id, kind, start_at, entry_close, bet_close, status, channel_id, message_id, created) "
        "VALUES (1, ?, 'regular', ?, ?, ?, 'betting', 508, 608, ?)",
        (G, EXPIRY_FUTURE, NOW + 100, NOW + 200, NOW),
    )
    c.execute(
        "INSERT INTO horse_bets (id, guild_id, race_id, user_id, kind, stake, odds, created) "
        "VALUES (1, ?, 1, ?, 'win', 300, 2.5, ?)",
        (G, U1, NOW),
    )
    c.execute("INSERT INTO horse_bet_picks (bet_id, position, lane) VALUES (1, 1, 1)")
    c.execute(
        "INSERT INTO raffle (id, guild_id, host_id, fee, closes, channel_id, message_id, status) "
        "VALUES (1, ?, ?, 100, ?, 509, 609, 'open')",
        (G, U1, EXPIRY_FUTURE),
    )
    c.execute(
        "INSERT INTO polls (id, guild_id, creator, title, closes, channel_id, message_id, status) "
        "VALUES (1, ?, ?, '賛否', ?, 510, 610, 'open')",
        (G, U1, EXPIRY_FUTURE),
    )
    c.execute(
        "INSERT INTO streams (id, guild_id, streamer, title, url, channel_id, message_id, started, ends, status, voice_channel_id, created_vc) "
        "VALUES (1, ?, ?, '配信', '', 511, 611, ?, ?, 'live', 711, 1)",
        (G, U1, NOW, EXPIRY_FUTURE),
    )
    c.execute(
        "INSERT INTO manual_event (guild_id, game, boost, starts, ends, ended, channel_id) "
        "VALUES (?, 'slot', 20, ?, ?, 0, 512)",
        (G, NOW, EXPIRY_FUTURE),
    )
    c.execute("INSERT INTO weekly_state (guild_id, last_week) VALUES (0, 'backfilled'), (?, '2026-11-09')", (G,))
    c.execute("PRAGMA user_version = 5")
    c.commit()
    c.close()

    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert not os.path.exists(f"{path}.before-v5")
        assert os.path.exists(f"{path}.before-v7")
        assert os.path.exists(f"{path}.before-v8")

        g = eco.for_guild(G)
        q1 = g.quiz.quiz_get(1)
        q2 = g.quiz.quiz_get(2)
        assert q1 is not None and q1["choices"] == ["A", "B", "C", "D"] and q1["order"] == ["C", "A", "D", "B"]
        assert (q1["author_id"], q1["channel_id"], q1["message_id"]) == (0, 502, 602)
        assert (
            q2 is not None
            and q2["author_id"] == U1
            and q2["earned"] == 50
            and q2["order"] == ["誤1", "誤2", "正解", "誤3"]
        )

        l1 = g.loans.loan_get(1)
        l2 = g.loans.loan_get(2)
        assert l1 is not None and l1["lender_id"] == 0 and l1["paid"] == 0 and l1["channel_id"] == 504
        assert l2 is not None and l2["lender_id"] == U1 and l2["paid"] == 300 and l2["reminded"] == 1
        assert l2["message_id"] == 605

        m1 = g.p2p.p2p_get(1)
        m2 = g.p2p.p2p_get(2)
        assert m1 is not None and m1["seller_id"] == 0 and m1["bid"] == 750 and m1["bidder_id"] == U2
        assert m2 is not None and m2["buyer_id"] == U2 and m2["sold_price"] == 900 and m2["post_done"] == 1

        opts = g.options.option_list(U1)["active"]
        assert [(o["id"], o["symbol2"], o["margin"]) for o in opts] == [(1, "nv", 0), (2, None, 900)]
        bnd = g.bonds.bond_list(U1)["active"][0]
        assert bnd["checked"] == pytest.approx(NOW + 60.0)

        # v6〜v7 の闘技場の移行を通ったあと、v25 で未精算の賭け 500 が払い戻され、表は消える
        assert not {r[0] for r in conn.execute("SELECT name FROM sqlite_master")} & {
            "arena_tournaments",
            "arena_fighters",
            "arena_bets",
            "arena_npc_bets",
        }
        assert g.kyosai.units_of_for(G, 0) == 8500 and g.kyosai.units_of_for(G, U1) == 1500
        ks = g.kyosai.kyosai_status(U1, NOW)
        assert ks["motions"][0]["channel_id"] == 501 and ks["motions"][0]["message_id"] == 601

        race = g.races.race_get(1)
        assert race is not None and race["channel_id"] == 508 and race["message_id"] == 608
        raf = g.raffle.raffle_get()
        assert raf is not None and (raf["channel_id"], raf["message_id"]) == (509, 609)
        pl = g.polls.poll_get(1)
        assert pl is not None and (pl["channel_id"], pl["message_id"]) == (510, 610)
        st = g.streams.stream_get(1)
        assert st is not None and (st["channel_id"], st["message_id"], st["voice_channel_id"], st["created_vc"]) == (
            511,
            611,
            711,
            1,
        )
        ev = g.events.manual_event_get(NOW + 1)
        assert ev is not None and ev["channel_id"] == 512
        assert g.records.backfill_weekly(9) == 0
        assert g.records.weekly_last_announced() == "2026-11-09"
    finally:
        eco.close()


# v6 時点の子テーブル定義（v7 で FK・CHECK が付与される前の形。v7 移行が旧形を検出して作り直すことを検証する）
V6_LEGACY_CHILD_DDL: dict[str, str] = {
    "ledger": LEDGER_V1_DDL,
    "companies": COMPANIES_V1_DDL,
    "company_stakes": COMPANY_STAKES_V1_DDL,
    "teiai_house_grants": """
        CREATE TABLE IF NOT EXISTS teiai_house_grants (
            guild_id INTEGER NOT NULL,
            day      TEXT NOT NULL,
            used     INTEGER NOT NULL DEFAULT 0 CHECK (used >= 0),
            PRIMARY KEY (guild_id, day)
        )""",
    "teiai_deposits": TEIAI_DEPOSITS_V1_DDL,
    "cds": CDS_V1_DDL,
    "bonds": BONDS_V6_DDL,
    "options": OPTIONS_V6_DDL,
    "kyosai_votes": """
        CREATE TABLE IF NOT EXISTS kyosai_votes (
            motion_id INTEGER NOT NULL,
            user_id   INTEGER NOT NULL,
            yes       INTEGER NOT NULL,
            PRIMARY KEY (motion_id, user_id)
        )""",
    "teiai_market": """
        CREATE TABLE IF NOT EXISTS teiai_market (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id    INTEGER NOT NULL,
            day         REAL NOT NULL,
            item_id     TEXT NOT NULL,
            mode        TEXT NOT NULL,
            qty         INTEGER NOT NULL,
            start_price INTEGER NOT NULL,
            end_price   INTEGER NOT NULL,
            black       INTEGER NOT NULL,
            listed_at   REAL NOT NULL,
            expires_at  REAL NOT NULL
        )""",
    "quiz_answers": """
        CREATE TABLE IF NOT EXISTS quiz_answers (
            question_id INTEGER NOT NULL,
            guild_id    INTEGER NOT NULL,
            user_id     INTEGER NOT NULL,
            correct     INTEGER NOT NULL,
            ts          REAL    NOT NULL,
            counted     INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY (question_id, guild_id, user_id)
        )""",
    "raffle_entries": """
        CREATE TABLE IF NOT EXISTS raffle_entries (
            raffle_id INTEGER NOT NULL,
            user_id   INTEGER NOT NULL,
            PRIMARY KEY (raffle_id, user_id)
        )""",
    "poll_votes": """
        CREATE TABLE IF NOT EXISTS poll_votes (
            poll_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            yes     INTEGER NOT NULL,
            PRIMARY KEY (poll_id, user_id)
        )""",
    "stream_rounds": """
        CREATE TABLE IF NOT EXISTS stream_rounds (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            stream_id INTEGER NOT NULL,
            guild_id  INTEGER NOT NULL,
            label     TEXT    NOT NULL,
            status    TEXT    NOT NULL DEFAULT 'open',
            created   REAL    NOT NULL,
            settled   REAL    NOT NULL DEFAULT 0
        )""",
    "stream_bets": """
        CREATE TABLE IF NOT EXISTS stream_bets (
            round_id INTEGER NOT NULL,
            user_id  INTEGER NOT NULL,
            side     TEXT    NOT NULL,
            amount   INTEGER NOT NULL,
            PRIMARY KEY (round_id, user_id)
        )""",
    "arena_fighters": """
        CREATE TABLE IF NOT EXISTS arena_fighters (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            tournament_id INTEGER NOT NULL,
            name          TEXT    NOT NULL,
            base_power    INTEGER NOT NULL,
            group_no      INTEGER NOT NULL,
            stage         TEXT    NOT NULL DEFAULT 'semi',
            bet_total     INTEGER NOT NULL DEFAULT 0,
            result        TEXT
        )""",
    "earnings_memos": """
        CREATE TABLE IF NOT EXISTS earnings_memos (
            event_id INTEGER NOT NULL,
            guild_id INTEGER NOT NULL,
            user_id  INTEGER NOT NULL,
            hint     INTEGER NOT NULL,
            PRIMARY KEY (event_id, guild_id, user_id)
        )""",
    "earnings_shop": """
        CREATE TABLE IF NOT EXISTS earnings_shop (
            event_id INTEGER NOT NULL,
            guild_id INTEGER NOT NULL,
            user_id  INTEGER NOT NULL,
            hint     INTEGER NOT NULL,
            price    INTEGER NOT NULL,
            ts       REAL NOT NULL,
            PRIMARY KEY (event_id, guild_id, user_id)
        )""",
    "earnings": EARNINGS_V7_DDL,
    "market_events": MARKET_EVENTS_V7_DDL,
    "horse_entries": HORSE_ENTRIES_V5_DDL,
}


NPC_SPECTATOR = -5  # 廃止した闘技場の、観客 NPC 賭けを表した user_id


def create_legacy_arena_tables(c: sqlite3.Connection) -> None:
    """廃止前（v6〜v24）の闘技場の表と索引を作る（v25 の払い戻し・削除の検証用）。"""
    from infra.db.schema.ddl import legacy_arena as la

    for stmt in (
        la.ARENA_TOURNAMENTS_DDL,
        la.ARENA_TOURNAMENTS_INDEX_DDL,
        la.ARENA_FIGHTERS_DDL,
        la.ARENA_FIGHTERS_INDEX_DDL,
        la.ARENA_BETS_DDL,
        la.ARENA_BETS_INDEX_DDL,
        la.ARENA_BETS_USER_INDEX_DDL,
        la.ARENA_NPC_BETS_DDL,
        la.ARENA_NPC_BETS_INDEX_DDL,
    ):
        c.execute(stmt)


def build_v6_db(path: str) -> None:
    """v6 状態の DB を構築する（v7 で FK・CHECK が付く 18 表だけ旧 FK なしの形のまま残す）。"""
    old = NOW - (kyosai.DORMANT_DAYS + 1) * 86400.0  # 休眠判定より前の活動時刻
    c = sqlite3.connect(path)
    c.execute("PRAGMA foreign_keys = OFF")  # 旧形テーブルへの投入なので、親の有無は移行側で補完・検査する
    schema.create_tables(c)
    create_legacy_arena_tables(c)  # 闘技場は現行の DDL に無いので、v6 時点の表を足す
    for table, ddl in V6_LEGACY_CHILD_DDL.items():
        c.execute(f"DROP TABLE {table}")
        c.execute(ddl)
    c.execute("INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 100000, ?)", (G, U1, old))
    c.execute("INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 50000, ?)", (G, U2, old))
    c.execute("INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 30000, ?)", (G, U3, old))
    c.executemany(
        "INSERT INTO ledger (guild_id, user_id, delta, balance_after, reason, ts) VALUES (?, ?, ?, ?, ?, ?)",
        [
            (G, U1, 100000, 100000, "初期支給", old),
            (G, U1, -900, 99100, "送金（送）→2", NOW),
            (G, U1, -10, 99090, "送金手数料", NOW),
            (G, U2, 900, 50900, "送金（受）←1", NOW),
            (G, U1, 100, 99190, "共済:配当", NOW),
            (G, U1, -10, 99180, "共済:超過損失の負担（借金 10ペリカ）", old),
            (G, U1, 5, 99185, "帝愛信託:利息", old),
            (G, U1, -5000, 94185, "貸付→2（#1）", old),
            (G, U2, 5000, 55900, "借入←1（#1）", old),
            (G, U2, -1000, 54900, "貸付の返済→1（#1）", old),
            (G, U1, 1000, 95185, "貸付の回収←2（#1）", old),
            (G, U1, -100, 95085, "賭け:slot", old),
            (G, U1, -50, 95035, "追加の賭け:blackjack", old),
            (G, U1, 300, 95335, "払い戻し:slot", old),
            (G, U1, 150, 95485, "保険券で半額返金:slot", old),
            (G, U1, -20, 95465, "追加の支払い:chinchiro", old),
            (G, U1, 100, 95565, "返金:slot", old),
            (G, U3, 30000, 30000, "初期支給", old),
            (G, U3, 100, 30100, "共済:配当", NOW),
        ],
    )
    c.execute(
        "INSERT INTO companies (guild_id, user_id, name, kind, level, funds, stock, stock_ts, upkeep_day, "
        "unpaid_days, sold_total, created, dividend_rate) VALUES (?, ?, '帝愛商事', 'stand', 1, 40000, 0.0, ?, ?, 0, 0, ?, 0.0)",
        (G, U1, NOW, DAY, NOW),
    )
    c.execute(
        "INSERT INTO company_stakes (guild_id, owner_id, investor_id, amount, dividends) VALUES (?, ?, ?, 5000, 100)",
        (G, U1, U2),
    )
    c.execute(
        "INSERT INTO kyosai_motions (id, guild_id, proposer, premium, created, closes, status, yes, no) "
        "VALUES (1, ?, ?, 0.01, ?, ?, 'open', 0, 0)",
        (G, U1, NOW, EXPIRY_FUTURE),
    )
    c.execute("INSERT INTO kyosai_votes (motion_id, user_id, yes) VALUES (1, ?, 1), (1, ?, 0)", (U1, U2))
    c.execute(
        "INSERT INTO quiz_questions (id, question, explanation, creator_name, msg_right, msg_wrong, reward, expires, created) "
        "VALUES (1, 'Q', 'ex', '', '', '', 100, NULL, ?)",
        (NOW,),
    )
    c.execute(
        "INSERT INTO quiz_choices (question_id, choice_idx, label, display_pos) VALUES (1, 0, 'A', 0), (1, 1, 'B', 1)"
    )
    c.execute(
        "INSERT INTO quiz_answers (question_id, guild_id, user_id, correct, ts, counted) VALUES (1, ?, ?, 1, ?, 1)",
        (G, U1, NOW),
    )
    c.execute(
        "INSERT INTO raffle (id, guild_id, host_id, fee, closes, status) VALUES (1, ?, ?, 100, ?, 'open')",
        (G, U1, EXPIRY_FUTURE),
    )
    c.execute("INSERT INTO raffle_entries (raffle_id, user_id) VALUES (1, ?), (1, ?)", (U1, U2))
    c.execute(
        "INSERT INTO polls (id, guild_id, creator, title, closes, adj_yes, adj_no, rigs, status) "
        "VALUES (1, ?, ?, '賛否', ?, 0, 0, 0, 'open')",
        (G, U1, EXPIRY_FUTURE),
    )
    c.execute("INSERT INTO poll_votes (poll_id, user_id, yes) VALUES (1, ?, 1), (1, ?, 0)", (U1, U2))
    c.execute(
        "INSERT INTO streams (id, guild_id, streamer, title, url, started, ends, tips, tip_count, status) "
        "VALUES (1, ?, ?, '配信', '', ?, ?, 0, 0, 'live')",
        (G, U1, NOW, EXPIRY_FUTURE),
    )
    c.execute(
        "INSERT INTO stream_rounds (id, stream_id, guild_id, label, status, created, settled) VALUES (1, 1, ?, 'round1', 'open', ?, 0)",
        (G, NOW),
    )
    c.execute("INSERT INTO stream_bets (round_id, user_id, side, amount) VALUES (1, ?, 'win', 500)", (U1,))
    c.execute(
        "INSERT INTO arena_tournaments (id, guild_id, day, format, status, created) VALUES (1, ?, ?, 'duel', 'semi_betting', ?)",
        (G, DAY, NOW),
    )
    c.execute(
        "INSERT INTO arena_fighters (id, tournament_id, name, base_power, group_no, stage, bet_total, result) "
        "VALUES (1, 1, '剛腕', 60, 1, 'semi', 700, NULL), (2, 1, '鉄壁', 55, 1, 'semi', 250, NULL)"
    )
    c.execute(
        "INSERT INTO arena_bets (id, tournament_id, stage, fighter_id, user_id, amount, payout, settled, created) "
        "VALUES (1, 1, 'semi', 1, ?, 500, 0, 0, ?)",
        (U1, NOW),
    )
    c.execute(
        "INSERT INTO earnings (id, symbol, announce_at, release_at, direction, size, announced, released) "
        "VALUES (1, 'cs', ?, ?, 1, 0.05, 0, 0)",
        (NOW, NOW + 3600),
    )
    c.execute("INSERT INTO earnings_memos (event_id, guild_id, user_id, hint) VALUES (1, ?, ?, 1)", (G, U1))
    c.execute(
        "INSERT INTO earnings_shop (event_id, guild_id, user_id, hint, price, ts) VALUES (1, ?, ?, -1, 500, ?)",
        (G, U2, NOW),
    )
    c.execute("INSERT INTO teiai_house (guild_id, balance, skimmed) VALUES (?, 25000, 777)", (G,))
    # G2 は親の teiai_house 行が無いまま grants を持つ（v7 移行で自動補完されること）
    c.execute(
        "INSERT INTO teiai_house_grants (guild_id, day, used) VALUES (?, ?, 4000), (?, ?, 1000)", (G, DAY, G2, DAY)
    )
    c.execute("INSERT INTO teiai_market_days (guild_id, day) VALUES (?, ?)", (G, MDAY))
    # G2 の teiai_market は親の teiai_market_days 行が無い（v7 移行で自動補完されること）
    c.execute(
        "INSERT INTO teiai_market (id, guild_id, day, item_id, mode, qty, start_price, end_price, black, listed_at, expires_at) "
        "VALUES (1, ?, ?, ?, 'fixed', 3, 100, 100, 0, ?, ?), (2, ?, ?, ?, 'auction', 1, 500, 300, 1, ?, ?)",
        (G, MDAY, shop.INSURANCE, NOW, NOW + 3600, G2, MDAY2, shop.INSURANCE, NOW, NOW + 7200),
    )
    c.execute("INSERT INTO teiai_deposits (guild_id, user_id, amount) VALUES (?, ?, 10000)", (G, U1))
    c.execute(
        "INSERT INTO cds (id, guild_id, buyer_id, target_id, stake, odds, ts, expires, status, paid) "
        "VALUES (1, ?, ?, ?, 1000, 2.5, ?, ?, 'active', 0)",
        (G, U1, U2, NOW, EXPIRY_FUTURE),
    )
    c.execute(
        "INSERT INTO bonds (id, guild_id, user_id, kind, principal, due, status, paid, ts, rate) "
        "VALUES (1, ?, ?, 'junk', 1500, ?, 'active', 0, ?, 0.5)",
        (G, U1, EXPIRY_FUTURE, NOW),
    )
    c.execute("INSERT INTO bond_default_checks (bond_id, checked_at) VALUES (1, ?)", (NOW + 60,))
    c.execute(
        "INSERT INTO options (id, guild_id, user_id, kind, symbol, strike, units, premium, expiry, spot, ts, status, paid, final, side) "
        "VALUES (1, ?, ?, 'pair', 'cs', 10.0, 1000, 150, ?, 10.0, ?, 'active', 0, NULL, 'long'), "
        "(2, ?, ?, 'call', 'cs', 11.0, 1000, 80, ?, 10.0, ?, 'active', 0, NULL, 'short')",
        (G, U1, EXPIRY_FUTURE, NOW, G, U1, EXPIRY_FUTURE, NOW),
    )
    c.execute("INSERT INTO option_pairs (option_id, symbol2, spot2) VALUES (1, 'nv', 20.0)")
    c.execute("INSERT INTO option_short_margins (option_id, margin) VALUES (2, 900)")
    c.execute("PRAGMA user_version = 6")
    c.commit()
    c.close()


def test_v6_to_v7_structures_ledger_and_enforces_integrity_fks(tmp_path):
    path = str(tmp_path / "v6_only.db")
    build_v6_db(path)

    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert os.path.exists(f"{path}.before-v7")
        assert os.path.exists(f"{path}.before-v8")
        assert os.path.exists(f"{path}.before-v9")
        assert os.path.exists(f"{path}.before-v10")
        assert os.path.exists(f"{path}.before-v11")

        # 全 ledger 行の kind / counterparty_id / ref_id が reason から正しくバックフィルされている
        expected_kinds: dict[str, tuple[str, int | None, int | None]] = {
            "初期支給": ("initial_grant", None, None),
            "送金（送）→2": ("transfer_out", 2, None),
            "送金手数料": ("transfer_fee", None, None),
            "送金（受）←1": ("transfer_in", 1, None),
            "共済:配当": ("kyosai_dividend", None, None),
            "共済:超過損失の負担（借金 10ペリカ）": ("kyosai_excess_charge", None, None),
            "帝愛信託:利息": ("trust_interest", None, None),
            "貸付→2（#1）": ("loan_lend", 2, 1),
            "借入←1（#1）": ("loan_borrow", 1, 1),
            "貸付の返済→1（#1）": ("loan_repay", 1, 1),
            "貸付の回収←2（#1）": ("loan_collect", 2, 1),
            "賭け:slot": ("game_bet", None, None),
            "追加の賭け:blackjack": ("game_bet_add", None, None),
            "払い戻し:slot": ("game_payout", None, None),
            "保険券で半額返金:slot": ("game_insurance", None, None),
            "追加の支払い:chinchiro": ("game_penalty", None, None),
            "返金:slot": ("game_refund", None, None),
        }
        for reason, expected in expected_kinds.items():
            row = conn.execute(
                "SELECT kind, counterparty_id, ref_id FROM ledger WHERE guild_id=? AND reason=?", (G, reason)
            ).fetchone()
            assert row is not None and tuple(row) == expected, reason
        assert conn.execute("SELECT COUNT(*) FROM ledger WHERE guild_id=? AND kind=''", (G,)).fetchone()[0] == 0

        # 新規 FK を付与した 18 表と、既存子テーブルの FK が壊れていないこと
        expected_fk_parents = {
            "ledger": {"accounts"},
            "companies": {"accounts"},
            "company_stakes": {"companies", "accounts"},
            "teiai_house_grants": {"teiai_house"},
            "teiai_deposits": {"accounts"},
            "cds": {"accounts"},
            "bonds": {"accounts"},
            "options": {"accounts"},
            "kyosai_votes": {"kyosai_motions"},
            "teiai_market": {"teiai_market_days"},
            "quiz_answers": {"quiz_questions"},
            "raffle_entries": {"raffle"},
            "poll_votes": {"polls"},
            "stream_rounds": {"streams"},
            "stream_bets": {"stream_rounds"},
            "earnings_memos": {"earnings"},
            "earnings_shop": {"earnings"},
            "bond_default_checks": {"bonds"},
            "option_pairs": {"options"},
            "option_short_margins": {"options"},
        }
        for table, parents in expected_fk_parents.items():
            fks = {str(r[2]) for r in conn.execute(f"PRAGMA foreign_key_list({table})")}
            assert parents <= fks, f"{table}: 期待する親 {parents - fks} が FK に無い"

        # 親行が無かった teiai_house / teiai_market_days が自動補完され、子の行も残っている
        assert conn.execute("SELECT 1 FROM teiai_house WHERE guild_id=?", (G2,)).fetchone() is not None
        assert (
            conn.execute("SELECT used FROM teiai_house_grants WHERE guild_id=? AND day=?", (G2, DAY)).fetchone()[0]
            == 1000
        )
        assert (
            conn.execute("SELECT 1 FROM teiai_market_days WHERE guild_id=? AND day=?", (G2, MDAY2)).fetchone()
            is not None
        )
        assert conn.execute("SELECT COUNT(*) FROM teiai_market WHERE guild_id=?", (G2,)).fetchone()[0] == 1
        # 移行で消えていないことの代表的な確認
        assert (
            conn.execute("SELECT amount FROM teiai_deposits WHERE guild_id=? AND user_id=?", (G, U1)).fetchone()[0]
            == 10000
        )
        # 旧 company_stakes は v30 移行で現在価値の現金に強制償還され空になる
        assert conn.execute("SELECT COUNT(*) FROM company_stakes WHERE guild_id=?", (G,)).fetchone()[0] == 0
        assert conn.execute("SELECT stake FROM cds WHERE id=1").fetchone()[0] == 1000
        assert conn.execute("SELECT principal FROM bonds WHERE id=1").fetchone()[0] == 1500
        assert conn.execute("SELECT COUNT(*) FROM option_pairs").fetchone()[0] == 1
        assert conn.execute("SELECT margin FROM option_short_margins WHERE option_id=2").fetchone()[0] == 900
        assert conn.execute("SELECT checked_at FROM bond_default_checks WHERE bond_id=1").fetchone()[0] == NOW + 60

        g = eco.for_guild(G)
        # 送金の日次上限が構造化 kind ベースで機能する（バックフィルされた「送金（送）」が当日分に数えられる）
        blocked = g.wallet.transfer(U1, U2, 200, 0.0, 1000, NOW)
        assert not blocked.ok and isinstance(blocked.reason, Failure)
        assert blocked.reason.code == "transfer_daily_limit"
        assert g.wallet.transfer(U1, U2, 200, 0.0, 1000, NOW + 1).ok  # 日付が変われば上限は戻る

        # 共済の休眠回収が構造化 kind ベースで機能する（「共済:配当」は本人の活動に数えない）
        with eco.db.tx():
            give_test_kyosai_units(eco, U3, 100, guild_id=G, now=NOW)
        assert g.kyosai.kyosai_daily(NOW) is None
        res = g.kyosai.kyosai_daily(NOW + 86400.0)
        assert res is not None and res["recovered"] == 100
        assert g.kyosai.units_of_for(G, U3) == 0

        snap1 = schema.capture_invariants(conn)
        kinds1 = conn.execute("SELECT kind, COUNT(*) FROM ledger GROUP BY kind ORDER BY kind").fetchall()
    finally:
        eco.close()

    # 2回目の open_repositories は冪等（何も変わらない）
    eco2 = open_repositories(path, strict=True)
    try:
        conn2 = eco2.db.conn
        assert conn2.execute("PRAGMA user_version").fetchone()[0] == 32
        assert conn2.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn2.execute("PRAGMA foreign_key_check").fetchall() == []
        assert schema.diff_invariants(snap1, schema.capture_invariants(conn2)) == []
        assert conn2.execute("SELECT kind, COUNT(*) FROM ledger GROUP BY kind ORDER BY kind").fetchall() == kinds1
        report = schema.initialize_db(conn2, path)
        assert report.applied == () and report.end_version == 32
    finally:
        eco2.close()


def _pk_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    rows = [r for r in conn.execute(f"PRAGMA table_info({table})").fetchall() if r[5] > 0]
    rows.sort(key=lambda r: int(r[5]))
    return [str(r[1]) for r in rows]


def build_v7_db(path: str) -> None:
    """v7 状態の DB を構築する（v8 で複合自然キー化する 7 表のみ v7 形のまま配置する）。"""
    c = sqlite3.connect(path)
    c.execute("PRAGMA foreign_keys = OFF")
    schema.create_tables(c)
    for table, ddl in (
        ("horse_entries", HORSE_ENTRIES_V5_DDL),
        ("market_events", MARKET_EVENTS_V7_DDL),
        ("earnings_memos", EARNINGS_MEMOS_V7_DDL),
        ("earnings_shop", EARNINGS_SHOP_V7_DDL),
        ("earnings", EARNINGS_V7_DDL),
        ("stream_bets", STREAM_BETS_V7_DDL),
        ("stream_rounds", STREAM_ROUNDS_V7_DDL),
    ):
        c.execute(f"DROP TABLE {table}")
        c.execute(ddl)
    c.execute(HORSE_ENTRIES_INDEX_DDL)
    c.execute("INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 100000, ?)", (G, U1, NOW))
    c.execute("INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 50000, ?)", (G, U2, NOW))
    c.execute("INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 30000, ?)", (G, U3, NOW))
    c.execute(
        "INSERT INTO horses (id, guild_id, status, name, coat, silks, speed, stamina, power, guts, created) "
        "VALUES (1, ?, 'owned', 'カチドキ', '鹿毛', '赤', 65, 55, 50, 50, ?)",
        (G, NOW),
    )
    c.execute("INSERT INTO horse_ownership (horse_id, guild_id, owner_id) VALUES (1, ?, ?)", (G, U1))
    c.execute(
        "INSERT INTO horse_races (id, guild_id, kind, start_at, entry_close, bet_close, status, distance, going, created) "
        "VALUES (1, ?, 'regular', ?, ?, ?, 'done', 1600, '良', ?), "
        "(2, ?, 'special', ?, ?, ?, 'betting', 2000, '稍重', ?)",
        (G, NOW - 10, NOW - 30, NOW - 20, NOW - 60, G, EXPIRY_FUTURE, NOW + 100, NOW + 200, NOW),
    )
    c.execute(
        "INSERT INTO horse_entries (id, race_id, lane, horse_id, owner_id, name, coat, silks, odds_win, odds_place, finish) "
        "VALUES (101, 1, 2, 1, ?, 'カチドキ', '鹿毛', '赤', 2.4, 1.3, 1), "
        "(102, 1, 1, NULL, NULL, '帝愛1号', '栗毛', '白', 5.0, 2.0, 2), "
        "(103, 2, 1, 1, ?, 'カチドキ', '鹿毛', '赤', 1.8, 1.1, 0)",
        (U1, U1),
    )
    c.execute(
        "INSERT INTO market_events (id, symbol, announce_ts, start_ts, end_ts, factor) "
        "VALUES (10, 'cs', ?, ?, ?, 2.5), (11, 'numa', ?, ?, ?, 3.0)",
        (NOW - 300, NOW - 100, NOW + 500, NOW, NOW + 900, NOW + 1500),
    )
    c.execute(
        "INSERT INTO earnings (id, symbol, announce_at, release_at, direction, size, announced, released) "
        "VALUES (10, 'teio', ?, ?, 1, 0.25, 1, 1), (11, 'numa', ?, ?, -1, 0.15, 1, 0)",
        (NOW - 86400, NOW - 3600, NOW - 60, EXPIRY_FUTURE),
    )
    c.execute(
        "INSERT INTO earnings_memos (event_id, guild_id, user_id, hint) VALUES (10, ?, ?, 1), (11, ?, ?, -1)",
        (G, U1, G, U1),
    )
    c.execute(
        "INSERT INTO earnings_shop (event_id, guild_id, user_id, hint, price, ts) "
        "VALUES (10, ?, ?, 1, 500, ?), (11, ?, ?, -1, 500, ?)",
        (G, U2, NOW - 4000, G, U2, NOW),
    )
    c.execute(
        "INSERT INTO streams (id, guild_id, streamer, title, url, started, ends, tips, tip_count, status) "
        "VALUES (1, ?, ?, '配信A', '', ?, ?, 0, 0, 'live'), (2, ?, ?, '配信B', '', ?, ?, 0, 0, 'live')",
        (G, U1, NOW, EXPIRY_FUTURE, G, U2, NOW, EXPIRY_FUTURE),
    )
    # 配信1に非連続 id (10, 30)、配信2に id=20 を入れて配信単位の round_no 採番を検証する
    c.execute(
        "INSERT INTO stream_rounds (id, stream_id, guild_id, label, status, created, settled) "
        "VALUES (10, 1, ?, '1戦目', 'win', ?, ?), (20, 2, ?, '別配信1戦目', 'open', ?, 0), "
        "(30, 1, ?, '2戦目', 'open', ?, 0)",
        (G, NOW - 100, NOW - 50, G, NOW - 20, G, NOW),
    )
    c.execute(
        "INSERT INTO stream_bets (round_id, user_id, side, amount) "
        "VALUES (10, ?, 'win', 1000), (20, ?, 'lose', 700), (30, ?, 'win', 500), (30, ?, 'lose', 800)",
        (U2, U1, U2, U3),
    )
    c.execute("PRAGMA user_version = 7")
    c.commit()
    c.close()


def test_v7_to_v8_migrates_surrogate_keys_to_natural_composite_keys(tmp_path):
    path = str(tmp_path / "v7_only.db")
    build_v7_db(path)

    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert os.path.exists(f"{path}.before-v8")

        # サロゲートキー廃止と複合自然キー・冗長インデックス削除の検証
        assert _pk_columns(conn, "horse_entries") == ["race_id", "lane"]
        assert "id" not in {r[1] for r in conn.execute("PRAGMA table_info(horse_entries)")}
        assert (
            conn.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name='horse_entries_race'").fetchone()
            is None
        )

        assert _pk_columns(conn, "market_events") == ["symbol", "start_ts"]
        assert "id" not in {r[1] for r in conn.execute("PRAGMA table_info(market_events)")}

        assert _pk_columns(conn, "earnings") == ["symbol", "release_at"]
        assert "id" not in {r[1] for r in conn.execute("PRAGMA table_info(earnings)")}
        assert _pk_columns(conn, "earnings_memos") == ["symbol", "release_at", "guild_id", "user_id"]
        assert _pk_columns(conn, "earnings_shop") == ["symbol", "release_at", "guild_id", "user_id"]
        assert "event_id" not in {r[1] for r in conn.execute("PRAGMA table_info(earnings_memos)")}
        assert "event_id" not in {r[1] for r in conn.execute("PRAGMA table_info(earnings_shop)")}

        assert _pk_columns(conn, "stream_rounds") == ["stream_id", "round_no"]
        assert {"id", "guild_id"}.isdisjoint({r[1] for r in conn.execute("PRAGMA table_info(stream_rounds)")})
        assert _pk_columns(conn, "stream_bets") == ["stream_id", "round_no", "user_id"]
        assert "round_id" not in {r[1] for r in conn.execute("PRAGMA table_info(stream_bets)")}

        g = eco.for_guild(G)
        # horse_entries: lane 順で無損失保持＋着順更新可能
        entries1 = g.races.race_entries(1)
        assert [(e["lane"], e["name"], e["finish"]) for e in entries1] == [(1, "帝愛1号", 2), (2, "カチドキ", 1)]
        assert "id" not in entries1[0]

        # market_events: 無損失移行＋vol_multipliers 動作
        evs = g.market_events.market_events(NOW)
        assert [(e["symbol"], e["start_ts"], e["factor"]) for e in evs] == [
            ("cs", NOW - 100, 2.5),
            ("numa", NOW + 900, 3.0),
        ]
        assert g.market_events.vol_multipliers(NOW) == {"cs": 2.5}

        # earnings + 子2表: 複合 FK で紐づき済み＋リポジトリ境界動作
        up = g.earnings.earnings_upcoming(NOW)
        assert up is not None and up["symbol"] == "numa" and up["release_at"] == EXPIRY_FUTURE
        stock = g.earnings.insider_stock(NOW)
        assert stock is not None and stock["left"] == stock["total"] - 1
        assert g.earnings.earnings_memo(U1, NOW) is None  # 既に U1 に配布済み（複合 PK 重複判定）

        # stream_rounds / stream_bets: 配信ごとの 1..N 採番と賭け合計・精算＋次ラウンド採番
        r1 = conn.execute(
            "SELECT round_no, label, status FROM stream_rounds WHERE stream_id=1 ORDER BY round_no"
        ).fetchall()
        assert [(r["round_no"], r["label"], r["status"]) for r in r1] == [(1, "1戦目", "win"), (2, "2戦目", "open")]
        s1 = g.streams.stream_get(1)
        assert s1 is not None and s1["round"] is not None
        assert (
            s1["round"]["round_no"],
            s1["round"]["win_total"],
            s1["round"]["lose_total"],
            s1["round"]["bettors"],
        ) == (
            2,
            500,
            800,
            2,
        )
        ok, settled = g.streams.stream_round_settle(U1, 1, "win", NOW + 10)
        assert ok and not isinstance(settled, Failure) and settled["round_no"] == 2
        ok3, s1_next = g.streams.stream_round_open(U1, 1, "3戦目", NOW + 20)
        assert ok3 and not isinstance(s1_next, Failure) and s1_next["round"] is not None
        assert s1_next["round"]["round_no"] == 3

        s2 = g.streams.stream_get(2)
        assert s2 is not None and s2["round"] is not None and s2["round"]["round_no"] == 1
        assert s2["round"]["lose_total"] == 700

        snap1 = schema.capture_invariants(conn)
    finally:
        eco.close()

    eco2 = open_repositories(path, strict=True)
    try:
        conn2 = eco2.db.conn
        assert conn2.execute("PRAGMA user_version").fetchone()[0] == 32
        assert conn2.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn2.execute("PRAGMA foreign_key_check").fetchall() == []
        assert schema.diff_invariants(snap1, schema.capture_invariants(conn2)) == []
        report = schema.initialize_db(conn2, path)
        assert report.applied == () and report.end_version == 32
    finally:
        eco2.close()


def build_v9_db(path: str) -> None:
    """v9 状態の DB を構築する（旧 kyosai_offers テーブルを持つ）。"""
    c = sqlite3.connect(path)
    c.execute("PRAGMA foreign_keys = OFF")
    schema.create_tables(c)
    c.execute("DROP TABLE IF EXISTS kyosai_offer_bids")
    c.execute("DROP TABLE IF EXISTS kyosai_offer_trades")
    c.execute("DROP TABLE IF EXISTS kyosai_offer_frames")
    c.execute(KYOSAI_OFFERS_V1_DDL)
    c.execute("INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 100000, ?)", (G, U1, NOW))
    c.execute("INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 200000, ?)", (G, U2, NOW))
    c.execute("INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 100000, ?)", (G, U3, NOW))
    c.execute("INSERT INTO kyosai_state (guild_id, house_units) VALUES (?, 9980)", (G,))
    c.execute("INSERT INTO kyosai_units (guild_id, user_id, units) VALUES (?, ?, 10), (?, ?, 10)", (G, U1, G, U2))
    c.execute(
        "INSERT INTO kyosai_offers (id, guild_id, seller, buyer, units, price, expires, status, done_at) "
        "VALUES (1, ?, ?, ?, 10, ?, ?, 'done', ?), "
        "(2, ?, ?, ?, 5, 1000, ?, 'open', 0), "
        "(3, ?, ?, ?, 2, 500, ?, 'cancelled', 0)",
        (G, U1, U2, 100_000, EXPIRY_FUTURE, NOW, G, U1, U3, EXPIRY_FUTURE, G, U1, U3, EXPIRY_FUTURE),
    )
    c.execute("PRAGMA user_version = 9")
    c.commit()
    c.close()


def test_v9_to_v10_migrates_kyosai_offers_to_offer_frames_and_trades(tmp_path):
    path = str(tmp_path / "v9_only.db")
    build_v9_db(path)

    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert os.path.exists(f"{path}.before-v10")
        assert os.path.exists(f"{path}.before-v11")
        assert (
            conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='kyosai_offers'").fetchone()
            is None
        )

        trades = conn.execute("SELECT * FROM kyosai_offer_trades WHERE guild_id=?", (G,)).fetchall()
        assert len(trades) == 1
        assert trades[0]["seller"] == U1 and trades[0]["buyer"] == U2
        assert trades[0]["total"] == 100_000 and trades[0]["fee"] == p2p.fee_of(100_000)

        g = eco.for_guild(G)
        # 移行済みの成立取引が P2P ペア上限に合算されていること
        with eco.db.tx():
            eco.db.conn.execute(
                "INSERT INTO inventory (guild_id, user_id, item_id, qty) VALUES (?, ?, ?, 1) "
                "ON CONFLICT(guild_id, user_id, item_id) DO UPDATE SET qty=qty+1",
                (G, U1, shop.CARROT),
            )
        ok_list, lid = g.p2p.p2p_list(U1, "item", shop.CARROT, 1, "fixed", 1_000, None, NOW)
        assert ok_list and not isinstance(lid, Failure)
        ok_buy, why = g.p2p.p2p_buy(U2, lid, NOW)
        assert not ok_buy and isinstance(why, Failure) and why.code == "p2p_pair_limit"

        # 移行された open オファー枠は U3 宛てのルート枠として購入でき、cancelled は移行されない
        buyable = g.kyosai.kyosai_buyable_offers(U3, NOW)
        assert len(buyable) == 1 and buyable[0]["effective_units"] == 5 and buyable[0]["unit_price"] == 200
        assert g.kyosai.kyosai_offer_buy(U3, buyable[0]["id"], 2, NOW)[0]
        assert g.kyosai.units_of_for(G, U3) == 2

        snap1 = schema.capture_invariants(conn)
    finally:
        eco.close()

    eco2 = open_repositories(path, strict=True)
    try:
        conn2 = eco2.db.conn
        assert conn2.execute("PRAGMA user_version").fetchone()[0] == 32
        assert schema.diff_invariants(snap1, schema.capture_invariants(conn2)) == []
        report = schema.initialize_db(conn2, path)
        assert report.applied == () and report.end_version == 32
    finally:
        eco2.close()


def build_v10_db(path: str) -> None:
    """v10 状態の DB を構築する（auction 列なしの kyosai_offer_frames を持つ）。"""
    c = sqlite3.connect(path)
    c.execute("PRAGMA foreign_keys = OFF")
    schema.create_tables(c)
    c.execute("DROP TABLE IF EXISTS kyosai_offer_bids")
    c.execute("DROP TABLE IF EXISTS kyosai_offer_frames")
    c.execute(KYOSAI_OFFER_FRAMES_V10_DDL)
    c.execute("INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 100000, ?)", (G, U1, NOW))
    c.execute("INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 100000, ?)", (G, U2, NOW))
    c.execute("INSERT INTO kyosai_state (guild_id, house_units) VALUES (?, 9990)", (G,))
    c.execute("INSERT INTO kyosai_units (guild_id, user_id, units) VALUES (?, ?, 10)", (G, U1))
    c.execute(
        "INSERT INTO kyosai_offer_frames "
        "(id, guild_id, seller, parent_id, units, unit_price, target_kind, target_user_id, expiration, status, created_at) "
        "VALUES (1, ?, ?, NULL, 5, 200, 'public', NULL, ?, 'active', ?)",
        (G, U1, EXPIRY_FUTURE, NOW),
    )
    c.execute("PRAGMA user_version = 10")
    c.commit()
    c.close()


def test_v10_to_v11_adds_auction_column_and_bids_table(tmp_path):
    path = str(tmp_path / "v10_only.db")
    build_v10_db(path)

    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert os.path.exists(f"{path}.before-v11")
        frame_cols = {r[1] for r in conn.execute("PRAGMA table_info(kyosai_offer_frames)")}
        assert "auction" in frame_cols
        assert conn.execute("SELECT auction FROM kyosai_offer_frames WHERE id=1").fetchone()[0] == 0
        assert (
            conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='kyosai_offer_bids'").fetchone()
            is not None
        )

        # 移行後の DB で既存定価枠の購入と新規競り枠の入札・精算の両方が動くこと
        g = eco.for_guild(G)
        assert g.kyosai.kyosai_offer_buy(U2, 1, 2, NOW)[0]
        ok_auc, auc = g.kyosai.kyosai_offer_frame_create(
            U1, NOW, min_delta=-4, unit_price=150, target=kyosai.PUBLIC_TARGET, expiration=NOW + 3600, auction=True
        )
        assert ok_auc and not isinstance(auc, Failure) and auc.auction is True
        ok_bid, _ = g.kyosai.kyosai_offer_bid(U2, auc.id, 180, 3, NOW)
        assert ok_bid
        res = g.kyosai.kyosai_settle_offer_auctions(NOW + 3601)
        assert len(res) == 1 and res[0]["sold_units"] == 3 and g.kyosai.units_of_for(G, U2) == 5

        snap1 = schema.capture_invariants(conn)
    finally:
        eco.close()

    eco2 = open_repositories(path, strict=True)
    try:
        conn2 = eco2.db.conn
        assert conn2.execute("PRAGMA user_version").fetchone()[0] == 32
        assert schema.diff_invariants(snap1, schema.capture_invariants(conn2)) == []
        report = schema.initialize_db(conn2, path)
        assert report.applied == () and report.end_version == 32
    finally:
        eco2.close()


def build_v11_db(path: str) -> None:
    """v11 状態の DB を構築する（kind 列なしの raffle と、card 列なしの raffle_entries。募集中のくじが1件）。"""
    c = sqlite3.connect(path)
    c.execute("PRAGMA foreign_keys = OFF")
    schema.create_tables(c)
    c.execute("DROP TABLE IF EXISTS raffle_entries")
    c.execute("DROP TABLE IF EXISTS raffle")
    c.execute(
        "CREATE TABLE raffle (id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, "
        "host_id INTEGER NOT NULL, fee INTEGER NOT NULL, closes REAL NOT NULL, "
        "status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'done', 'cancelled')))"
    )
    c.execute(
        "CREATE TABLE raffle_entries (raffle_id INTEGER NOT NULL, user_id INTEGER NOT NULL, "
        "PRIMARY KEY (raffle_id, user_id), FOREIGN KEY (raffle_id) REFERENCES raffle (id) ON DELETE CASCADE)"
    )
    for uid in (U1, U2):
        c.execute(
            "INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 100000, ?)", (G, uid, NOW)
        )
    c.execute("INSERT INTO raffle (id, guild_id, host_id, fee, closes) VALUES (1, ?, 99, 1000, ?)", (G, NOW + 3600))
    c.execute("INSERT INTO raffle_entries (raffle_id, user_id) VALUES (1, ?)", (U1,))
    c.execute("PRAGMA user_version = 11")
    c.commit()
    c.close()


def test_v11_to_v12_keeps_open_raffles_as_lottery_and_allows_bingo(tmp_path):
    path = str(tmp_path / "v11_only.db")
    build_v11_db(path)
    fresh = str(tmp_path / "fresh.db")
    open_repositories(fresh, strict=True).close()

    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert os.path.exists(f"{path}.before-v12")
        with sqlite3.connect(fresh) as f:
            for table in ("raffle", "raffle_entries"):
                migrated = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
                assert migrated == [r[1] for r in f.execute(f"PRAGMA table_info({table})")]
        g = eco.for_guild(G)
        view = g.raffle.raffle_get()
        assert view is not None and view["kind"] == "lottery" and view["entries"] == [U1] and view["cards"] == {}
        assert g.raffle.raffle_join(U2, NOW)[0]
        assert g.raffle.raffle_close(cancel=True) is not None
        assert g.raffle.raffle_open(99, 500, NOW + 60, 1, "bingo")[0]
        assert g.raffle.raffle_join(U1, NOW)[0]
        bingo_view = g.raffle.raffle_get()
        assert bingo_view is not None and U1 in bingo_view["cards"]
    finally:
        eco.close()


def build_v12_db(path: str) -> None:
    """v12 状態の DB を構築する（演出の枠が skin_dice と、パチンコ・ブラックジャック共用の skin_table）。"""
    c = sqlite3.connect(path)
    c.execute("PRAGMA foreign_keys = OFF")
    schema.create_tables(c)
    c.execute("DROP TABLE user_equipment")
    c.execute(
        "CREATE TABLE user_equipment (guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, "
        "slot TEXT NOT NULL CHECK (slot IN ('title', 'card_color', 'card_icon', 'skin_dice', 'skin_table')), "
        "item_id TEXT NOT NULL, PRIMARY KEY (guild_id, user_id, slot))"
    )
    for uid in (U1, U2):
        c.execute(
            "INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 100000, ?)", (G, uid, NOW)
        )
    rows = [
        (U1, "title", "title_rookie"),
        (U1, "skin_dice", "skin_kuro"),
        (U1, "skin_table", "skin_meme"),
        (U2, "skin_table", "skin_numa"),
    ]
    c.executemany(
        "INSERT INTO user_equipment (guild_id, user_id, slot, item_id) VALUES (?, ?, ?, ?)", [(G, *r) for r in rows]
    )
    c.execute("PRAGMA user_version = 12")
    c.commit()
    c.close()


def test_v12_to_v13_moves_the_shared_table_skin_to_the_pachinko_slot(tmp_path):
    path = str(tmp_path / "v12_only.db")
    build_v12_db(path)
    fresh = str(tmp_path / "fresh.db")
    open_repositories(fresh, strict=True).close()

    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert os.path.exists(f"{path}.before-v13")
        with sqlite3.connect(fresh) as f:
            ddl = "SELECT sql FROM sqlite_master WHERE name='user_equipment'"
            assert "'skin_table'" not in conn.execute(ddl).fetchone()[0]
            assert [r[1] for r in conn.execute("PRAGMA table_info(user_equipment)")] == [
                r[1] for r in f.execute("PRAGMA table_info(user_equipment)")
            ]
        # 行数は変わらない。共用の枠はパチンコの枠になり、ブラックジャックの枠には何も入らない
        assert sorted(tuple(r) for r in conn.execute("SELECT user_id, slot, item_id FROM user_equipment")) == sorted(
            [
                (U1, "title", "title_rookie"),
                (U1, "skin_dice", "skin_kuro"),
                (U1, "skin_pachinko", "skin_meme"),
                (U2, "skin_pachinko", "skin_numa"),
            ]
        )
        g = eco.for_guild(G)
        prof = g.shop.get_profile(U1, raw=True)
        assert prof["skin_pachinko"] == "skin_meme" and prof["skin_blackjack"] is None
        with pytest.raises(sqlite3.IntegrityError):  # 古い枠の名前は、もう入らない
            conn.execute("INSERT INTO user_equipment VALUES (?, ?, 'skin_table', 'skin_vip')", (G, U2))
    finally:
        eco.close()


def build_v13_db(path: str) -> None:
    """v13 状態の DB を構築する（共済オファー枠に side 列がなく、すべて売りオファー）。"""
    from infra.db.schema.ddl import KYOSAI_OFFER_FRAMES_V14_DDL

    c = sqlite3.connect(path)
    c.execute("PRAGMA foreign_keys = OFF")
    schema.create_tables(c)
    c.execute("DROP TABLE kyosai_offer_frames")
    v13_ddl = "\n".join(line for line in KYOSAI_OFFER_FRAMES_V14_DDL.splitlines() if "side" not in line)
    c.execute(v13_ddl)
    rows = [
        (1, U1, None, 5, 100, "public", None, 0),
        (2, U1, 1, 2, 300, "user", U2, 0),
        (3, U2, None, 3, 50, "private", None, 1),
    ]
    c.executemany(
        "INSERT INTO kyosai_offer_frames (id, guild_id, seller, parent_id, units, unit_price, target_kind, "
        "target_user_id, expiration, auction) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(i, G, s, p, u, pr, k, t, NOW + 86_400, a) for i, s, p, u, pr, k, t, a in rows],
    )
    c.execute("PRAGMA user_version = 13")
    c.commit()
    c.close()


def test_v13_to_v15_migrates_offer_frames_to_signed_relative_bands(tmp_path):
    """v13（side 列なし）から v14 を経て v15 の符号付き相対バンドへ無損失移行される。"""
    path = str(tmp_path / "v13_only.db")
    build_v13_db(path)
    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert os.path.exists(f"{path}.before-v14")
        assert os.path.exists(f"{path}.before-v15")
        # v14 で side が付き、v15 で [min_delta, max_delta] へ再構築される
        # （private の競り枠は売り由来のバンドへ。target は public 化・単価は NULL）
        assert [
            tuple(r)
            for r in conn.execute(
                "SELECT id, seller, side, min_delta, max_delta, net_delta, unit_price, target_kind, target_user_id, auction "
                "FROM kyosai_offer_frames ORDER BY id"
            )
        ] == [
            (1, U1, "sell", -5, 0, 0, 100, "public", None, 0),
            (2, U1, "sell", -2, 0, 0, 300, "user", U2, 0),
            (3, U2, "band", -3, 0, 0, None, "public", None, 1),
        ]
        with pytest.raises(sqlite3.IntegrityError):  # sell は単価必須
            conn.execute("UPDATE kyosai_offer_frames SET unit_price=NULL WHERE id=1")
        with pytest.raises(sqlite3.IntegrityError):  # band は単価 NULL 固定
            conn.execute("UPDATE kyosai_offer_frames SET side='band' WHERE id=1")
        with pytest.raises(sqlite3.IntegrityError):  # buy は単価必須（band 行は NULL）
            conn.execute("UPDATE kyosai_offer_frames SET side='buy' WHERE id=3")
        with pytest.raises(sqlite3.IntegrityError):  # min_delta <= max_delta
            conn.execute("UPDATE kyosai_offer_frames SET min_delta=1 WHERE id=1")
        # v17（#239）では auction の side 制限 CHECK は撤廃済み（買い枠の逆競りを許す。domain の _check_auction が制御）
        conn.execute(
            "UPDATE kyosai_offer_frames SET side='buy', max_delta=5, min_delta=0, unit_price=100, auction=1 WHERE id=1"
        )
        with pytest.raises(sqlite3.IntegrityError):  # band は単価 NULL のまま（auction の有無と無関係）
            conn.execute("UPDATE kyosai_offer_frames SET side='band', unit_price=100 WHERE id=3")
    finally:
        eco.close()


def build_v14_db(path: str) -> None:
    """v14 状態の DB を構築する（side 列つきの kyosai_offer_frames と進行中の競り入札を持つ）。"""
    from infra.db.schema.ddl import KYOSAI_OFFER_FRAMES_V14_DDL

    c = sqlite3.connect(path)
    c.execute("PRAGMA foreign_keys = OFF")
    schema.create_tables(c)
    c.execute("DROP TABLE kyosai_offer_frames")
    c.execute(KYOSAI_OFFER_FRAMES_V14_DDL)
    c.execute("INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 100000, ?)", (G, U1, NOW))
    c.execute("INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 100000, ?)", (G, U2, NOW))
    c.execute("INSERT INTO kyosai_state (guild_id, house_units) VALUES (?, 9980)", (G,))
    c.execute(
        "INSERT INTO kyosai_units (guild_id, user_id, units) VALUES (?, ?, 20)",
        (
            G,
            U1,
        ),
    )
    rows = [
        (1, U1, None, 5, 100, "public", None, 0, "sell"),
        (2, U1, 1, 2, 300, "user", U2, 0, "sell"),
        (3, U2, None, 3, 50, "private", None, 1, "sell"),
        (4, U1, None, 4, 80, "public", None, 0, "buy"),
        (5, U2, None, 7, 60, "private", None, 0, "buy"),
    ]
    c.executemany(
        "INSERT INTO kyosai_offer_frames (id, guild_id, seller, parent_id, units, unit_price, target_kind, "
        "target_user_id, expiration, status, created_at, auction, side) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)",
        [(i, G, s, p, u, pr, k, t, NOW + 86_400, NOW, a, sd) for i, s, p, u, pr, k, t, a, sd in rows],
    )
    c.execute(
        "INSERT INTO kyosai_offer_bids (guild_id, board_frame_id, entry_frame_id, bidder, unit_price, units, escrow, status, created_at) "
        "VALUES (?, 3, 3, ?, 120, 2, 240, 'active', ?)",
        (G, U2, NOW),
    )
    c.execute("PRAGMA user_version = 14")
    c.commit()
    c.close()


def test_v14_to_v15_converts_frames_to_signed_relative_bands_losslessly(tmp_path):
    """v14 の全行が v15 の [min_delta, max_delta, net_delta] へ無損失移行され、private はバンド化・入札は維持される。"""
    path = str(tmp_path / "v14_only.db")
    build_v14_db(path)
    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert os.path.exists(f"{path}.before-v15")
        # id は維持され、売りは [-units, 0]、買いは [0, +units]、private は public 化されてバンドへ
        assert [
            tuple(r)
            for r in conn.execute(
                "SELECT id, seller, parent_id, side, min_delta, max_delta, net_delta, unit_price, target_kind, target_user_id, auction "
                "FROM kyosai_offer_frames ORDER BY id"
            )
        ] == [
            (1, U1, None, "sell", -5, 0, 0, 100, "public", None, 0),
            (2, U1, 1, "sell", -2, 0, 0, 300, "user", U2, 0),
            (3, U2, None, "band", -3, 0, 0, None, "public", None, 1),
            (4, U1, None, "buy", 0, 4, 0, 80, "public", None, 0),
            (5, U2, None, "band", 0, 7, 0, None, "public", None, 0),
        ]
        # スパン和の不変量: v15 の SUM(max-min) は v14 の SUM(units) と一致（5+2+3+4+7=21）
        assert (
            conn.execute(
                "SELECT COALESCE(SUM(COALESCE(max_delta, 0) - COALESCE(min_delta, 0)), 0) FROM kyosai_offer_frames"
            ).fetchone()[0]
            == 21
        )
        # 進行中だった private 親競りの入札は id を保ったまま残る
        bids = conn.execute(
            "SELECT board_frame_id, entry_frame_id, bidder, unit_price, units, status FROM kyosai_offer_bids"
        ).fetchall()
        assert [tuple(b) for b in bids] == [(3, 3, U2, 120, 2, "active")]

        snap1 = schema.capture_invariants(conn)
    finally:
        eco.close()

    eco2 = open_repositories(path, strict=True)
    try:
        conn2 = eco2.db.conn
        assert conn2.execute("PRAGMA user_version").fetchone()[0] == 32
        assert schema.diff_invariants(snap1, schema.capture_invariants(conn2)) == []
        report = schema.initialize_db(conn2, path)
        assert report.applied == () and report.end_version == 32
    finally:
        eco2.close()


def build_v15_db(path: str) -> None:
    """v15 状態の DB を構築する（現行 DDL で作り、kyosai_offer_bids だけ v15 形状へ戻し、active/outbid の入札行を入れる）。"""
    from infra.db.schema.ddl import KYOSAI_OFFER_BIDS_V15_DDL

    c = sqlite3.connect(path)
    c.execute("PRAGMA foreign_keys = OFF")
    schema.create_tables(c)
    c.execute("DROP TABLE kyosai_offer_bids")
    c.execute(KYOSAI_OFFER_BIDS_V15_DDL)
    c.execute("INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 100000, ?)", (G, U1, NOW))
    c.execute("INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 100000, ?)", (G, U2, NOW))
    c.execute("INSERT INTO kyosai_state (guild_id, house_units) VALUES (?, 9980)", (G,))
    c.execute("INSERT INTO kyosai_units (guild_id, user_id, units) VALUES (?, ?, 20)", (G, U1))
    c.execute(
        "INSERT INTO kyosai_offer_frames (guild_id, seller, parent_id, min_delta, max_delta, net_delta, unit_price, "
        "target_kind, target_user_id, expiration, status, created_at, auction, side) "
        "VALUES (?, ?, NULL, -5, 0, 0, 100, 'public', NULL, ?, 'active', ?, 1, 'sell')",
        (G, U1, NOW + 86_400, NOW),
    )
    frame_id = c.execute("SELECT id FROM kyosai_offer_frames WHERE guild_id=? AND seller=?", (G, U1)).fetchone()[0]
    c.executemany(
        "INSERT INTO kyosai_offer_bids (guild_id, board_frame_id, entry_frame_id, bidder, unit_price, units, escrow, "
        "won_units, status, created_at, settled_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (G, frame_id, frame_id, U2, 120, 2, 240, 0, "active", NOW, None),
            (G, frame_id, frame_id, U1, 110, 1, 110, 0, "outbid", NOW - 10, NOW - 5),
        ],
    )
    c.execute("PRAGMA user_version = 15")
    c.commit()
    c.close()


def test_v15_to_v16_adds_standby_status_to_offer_bids_losslessly(tmp_path):
    """v15 の kyosai_offer_bids が v16（status に 'standby' 追加＋ standby は escrow=0 強制）へ無損失テーブル再構築される。"""
    path = str(tmp_path / "v15_only.db")
    build_v15_db(path)
    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert os.path.exists(f"{path}.before-v16")
        # 行は id・status・escrow を維持したまま移る
        bids = [
            tuple(r)
            for r in conn.execute(
                "SELECT id, bidder, unit_price, units, escrow, won_units, status FROM kyosai_offer_bids ORDER BY id"
            )
        ]
        assert bids == [(1, U2, 120, 2, 240, 0, "active"), (2, U1, 110, 1, 110, 0, "outbid")]
        frame_id = conn.execute("SELECT id FROM kyosai_offer_frames WHERE guild_id=? AND seller=?", (G, U1)).fetchone()[
            0
        ]
        # v16 の CHECK: standby は escrow=0 なら入るが、escrow>0 の standby と未知の status は拒否
        conn.execute(
            "INSERT INTO kyosai_offer_bids (guild_id, board_frame_id, entry_frame_id, bidder, unit_price, units, "
            "escrow, status, created_at) VALUES (?, ?, ?, ?, 130, 1, 0, 'standby', ?)",
            (G, frame_id, frame_id, U2, NOW),
        )
        with pytest.raises(sqlite3.IntegrityError):  # standby で escrow>0 は拒否
            conn.execute(
                "INSERT INTO kyosai_offer_bids (guild_id, board_frame_id, entry_frame_id, bidder, unit_price, units, "
                "escrow, status, created_at) VALUES (?, ?, ?, ?, 130, 1, 50, 'standby', ?)",
                (G, frame_id, frame_id, U2, NOW),
            )
        with pytest.raises(sqlite3.IntegrityError):  # 未知の status は拒否
            conn.execute(
                "INSERT INTO kyosai_offer_bids (guild_id, board_frame_id, entry_frame_id, bidder, unit_price, units, "
                "escrow, status, created_at) VALUES (?, ?, ?, ?, 130, 1, 0, 'pending', ?)",
                (G, frame_id, frame_id, U2, NOW),
            )
        # 不変条件: standby の escrow 合計は 0、active の escrow 合計は従来どおり
        snap = schema.capture_invariants(conn)
        assert snap["kyosai_offer_bids_standby_escrow_sum"] == 0
        assert snap["kyosai_offer_bids_active_escrow_sum"] == 240
    finally:
        eco.close()

    # 2 回目の起動でも冪等（v16 の再構築は走らない）
    eco2 = open_repositories(path, strict=True)
    try:
        conn2 = eco2.db.conn
        assert conn2.execute("PRAGMA user_version").fetchone()[0] == 32
        assert schema.diff_invariants(snap, schema.capture_invariants(conn2)) == []
        report = schema.initialize_db(conn2, path)
        assert report.applied == () and report.end_version == 32
    finally:
        eco2.close()


def build_v16_db(path: str) -> None:
    """v16 状態の DB を構築する（現行 DDL で作り、kyosai_offer_bids / kyosai_offer_frames を v16 形状へ戻し、active/standby の入札行を入れる）。"""
    from infra.db.schema.ddl import KYOSAI_OFFER_BIDS_V16_DDL, KYOSAI_OFFER_FRAMES_V16_DDL

    c = sqlite3.connect(path)
    c.execute("PRAGMA foreign_keys = OFF")
    schema.create_tables(c)
    c.execute("DROP TABLE kyosai_offer_bids")
    c.execute("DROP TABLE kyosai_offer_frames")
    c.execute(KYOSAI_OFFER_FRAMES_V16_DDL)
    c.execute(
        "CREATE INDEX IF NOT EXISTS idx_kyosai_offer_frames_active ON kyosai_offer_frames (guild_id, seller, expiration) WHERE status = 'active'"
    )
    c.execute(
        "CREATE INDEX IF NOT EXISTS idx_kyosai_offer_frames_parent ON kyosai_offer_frames (parent_id) WHERE parent_id IS NOT NULL"
    )
    c.execute(KYOSAI_OFFER_BIDS_V16_DDL)
    c.execute(
        "CREATE INDEX IF NOT EXISTS idx_kyosai_offer_bids_board ON kyosai_offer_bids (guild_id, board_frame_id, unit_price DESC, id ASC) WHERE status = 'active'"
    )
    c.execute(
        "CREATE INDEX IF NOT EXISTS idx_kyosai_offer_bids_bidder ON kyosai_offer_bids (guild_id, bidder) WHERE status = 'active'"
    )
    c.execute("INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 100000, ?)", (G, U1, NOW))
    c.execute("INSERT INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, 100000, ?)", (G, U2, NOW))
    c.execute("INSERT INTO kyosai_state (guild_id, house_units) VALUES (?, 9980)", (G,))
    c.execute("INSERT INTO kyosai_units (guild_id, user_id, units) VALUES (?, ?, 20)", (G, U1))
    c.execute(
        "INSERT INTO kyosai_offer_frames (guild_id, seller, parent_id, min_delta, max_delta, net_delta, unit_price, "
        "target_kind, target_user_id, expiration, status, created_at, auction, side) "
        "VALUES (?, ?, NULL, -5, 0, 0, 100, 'public', NULL, ?, 'active', ?, 1, 'sell')",
        (G, U1, NOW + 86_400, NOW),
    )
    frame_id = c.execute("SELECT id FROM kyosai_offer_frames WHERE guild_id=? AND seller=?", (G, U1)).fetchone()[0]
    c.executemany(
        "INSERT INTO kyosai_offer_bids (guild_id, board_frame_id, entry_frame_id, bidder, unit_price, units, escrow, "
        "won_units, status, created_at, settled_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (G, frame_id, frame_id, U2, 120, 2, 240, 0, "active", NOW, None),
            (G, frame_id, frame_id, U1, 110, 1, 0, 0, "standby", NOW - 10, None),
        ],
    )
    c.execute("PRAGMA user_version = 16")
    c.commit()
    c.close()


def test_v16_to_v17_adds_side_and_locked_units_to_offer_bids_losslessly(tmp_path):
    """v16 の kyosai_offer_bids / kyosai_offer_frames が v17（side・locked_units 追加＋auction side 制限撤廃）へ無損失テーブル再構築される。"""
    path = str(tmp_path / "v16_only.db")
    build_v16_db(path)
    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert os.path.exists(f"{path}.before-v17")
        # 入札行は id・status・escrow を維持し、side='buy'・locked_units=0 の既定値で移る
        bids = [
            tuple(r)
            for r in conn.execute(
                "SELECT id, bidder, unit_price, units, escrow, won_units, status, side, locked_units "
                "FROM kyosai_offer_bids ORDER BY id"
            )
        ]
        assert bids == [(1, U2, 120, 2, 240, 0, "active", "buy", 0), (2, U1, 110, 1, 0, 0, "standby", "buy", 0)]
        frame_id = conn.execute("SELECT id FROM kyosai_offer_frames WHERE guild_id=? AND seller=?", (G, U1)).fetchone()[
            0
        ]
        # v17 の CHECK: 売り入札（side='sell'）は escrow=0 かつ locked_units>0 なら入るが、escrow>0 や standby+locked は拒否
        conn.execute(
            "INSERT INTO kyosai_offer_bids (guild_id, board_frame_id, entry_frame_id, bidder, unit_price, units, "
            "escrow, status, side, locked_units, created_at) VALUES (?, ?, ?, ?, 90, 2, 0, 'active', 'sell', 2, ?)",
            (G, frame_id, frame_id, U2, NOW),
        )
        with pytest.raises(sqlite3.IntegrityError):  # 売り入札で escrow>0 は拒否
            conn.execute(
                "INSERT INTO kyosai_offer_bids (guild_id, board_frame_id, entry_frame_id, bidder, unit_price, units, "
                "escrow, status, side, locked_units, created_at) VALUES (?, ?, ?, ?, 90, 2, 100, 'active', 'sell', 2, ?)",
                (G, frame_id, frame_id, U2, NOW),
            )
        with pytest.raises(sqlite3.IntegrityError):  # 買い入札で locked_units>0 は拒否
            conn.execute(
                "INSERT INTO kyosai_offer_bids (guild_id, board_frame_id, entry_frame_id, bidder, unit_price, units, "
                "escrow, status, side, locked_units, created_at) VALUES (?, ?, ?, ?, 90, 2, 180, 'active', 'buy', 2, ?)",
                (G, frame_id, frame_id, U2, NOW),
            )
        with pytest.raises(sqlite3.IntegrityError):  # standby で locked_units>0 は拒否
            conn.execute(
                "INSERT INTO kyosai_offer_bids (guild_id, board_frame_id, entry_frame_id, bidder, unit_price, units, "
                "escrow, status, side, locked_units, created_at) VALUES (?, ?, ?, ?, 90, 2, 0, 'standby', 'sell', 2, ?)",
                (G, frame_id, frame_id, U2, NOW),
            )
        # v17 の frames CHECK: buy 枠の auction=1（逆競り）が入る（auction の side 制限は撤廃）
        conn.execute(
            "INSERT INTO kyosai_offer_frames (guild_id, seller, parent_id, min_delta, max_delta, net_delta, unit_price, "
            "target_kind, target_user_id, expiration, status, created_at, auction, side) "
            "VALUES (?, ?, NULL, 0, 8, 0, 200, 'public', NULL, ?, 'active', ?, 1, 'buy')",
            (G, U1, NOW + 86_400, NOW),
        )
        conn.commit()  # 検証用の挿入をコミットしてからスナップショットを取る
        # 不変条件: active 売り入札のロック合計・standby のロック合計・買い入札のロック合計・売り入札の escrow 合計
        snap = schema.capture_invariants(conn)
        assert snap["kyosai_offer_bids_sell_locked_active_sum"] == 2
        assert snap["kyosai_offer_bids_standby_locked_sum"] == 0
        assert snap["kyosai_offer_bids_buy_locked_sum"] == 0
        assert snap["kyosai_offer_bids_sell_escrow_sum"] == 0
        assert snap["kyosai_offer_bids_active_escrow_sum"] == 240  # 既存の active買い入札の預かり金は維持
        assert snap["kyosai_offer_frames_count"] == 2
    finally:
        eco.close()

    # 2 回目の起動でも冪等（v17 の再構築は走らない）
    eco2 = open_repositories(path, strict=True)
    try:
        conn2 = eco2.db.conn
        assert conn2.execute("PRAGMA user_version").fetchone()[0] == 32
        assert schema.diff_invariants(snap, schema.capture_invariants(conn2)) == []
        report = schema.initialize_db(conn2, path)
        assert report.applied == () and report.end_version == 32
    finally:
        eco2.close()


def test_manage_migrate_check_never_modifies_source_db(tmp_path, capsys):
    path = str(tmp_path / "prod_v0.db")
    build_legacy_v0_db(path)
    before_digest = hashlib.sha256(open(path, "rb").read()).hexdigest()

    rc_check = manage.main(["migrate", "--db", path, "--check"])
    assert rc_check == 0
    out_check = capsys.readouterr().out
    assert "integrity=ok" in out_check and "idempotent=ok" in out_check
    assert hashlib.sha256(open(path, "rb").read()).hexdigest() == before_digest
    assert not os.path.exists(f"{path}.before-v1")

    rc_apply = manage.main(["migrate", "--db", path])
    assert rc_apply == 0
    out_apply = capsys.readouterr().out
    assert "integrity=ok" in out_apply
    assert os.path.exists(f"{path}.before-v1")
    check = sqlite3.connect(path)
    try:
        assert check.execute("PRAGMA user_version").fetchone()[0] == 32
    finally:
        check.close()


def test_stage3_additive_schema_upgrade_is_idempotent_at_current_version(tmp_path):
    """v0 から開いた DB に Stage 3 の列・表が付き、2 回目の起動でも冪等（現行バージョンのまま）。"""
    from infra.db.schema.migrations import stage3_schema_needs_sync

    path = str(tmp_path / "stage3.db")
    build_legacy_v0_db(path)
    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert conn.execute("PRAGMA user_version").fetchone()[0] == schema.CURRENT_SCHEMA_VERSION
        tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "teiai_loan_tranches" in tables
        assert "living_cost_runs" in tables
        assert {"unseasoned_amount", "seasoned_ts"} <= {
            r["name"] for r in conn.execute("PRAGMA table_info(teiai_deposits)")
        }
        assert "face_value" in {r["name"] for r in conn.execute("PRAGMA table_info(bonds)")}
        assert "bank_claim" in {r["name"] for r in conn.execute("PRAGMA table_info(teiai_debts)")}
        assert "unpaid_fee" in {r["name"] for r in conn.execute("PRAGMA table_info(margin_positions)")}
        assert not stage3_schema_needs_sync(conn)
    finally:
        eco.close()

    # 2 回目の起動でも現行バージョンのまま冪等
    eco2 = open_repositories(path, strict=True)
    try:
        report = schema.initialize_db(eco2.db.conn, path)
        assert report.applied == () and report.end_version == schema.CURRENT_SCHEMA_VERSION
    finally:
        eco2.close()


def test_v17_to_v18_adds_band_abs_losslessly(tmp_path):
    """v17 の kyosai_offer_frames が v18（band_abs 許容 CHECK）へ無損失テーブル再構築され、2回目起動も冪等（#238）。"""
    from infra.db.schema.ddl import KYOSAI_OFFER_FRAMES_V17_DDL

    path = str(tmp_path / "prod_v17.db")
    eco0 = open_repositories(path, strict=True)
    try:
        conn0 = eco0.db.conn
        conn0.execute("DROP TABLE kyosai_offer_frames")
        conn0.execute(KYOSAI_OFFER_FRAMES_V17_DDL)
        conn0.execute(
            "INSERT INTO kyosai_offer_frames (id, guild_id, seller, parent_id, min_delta, max_delta, net_delta, "
            "unit_price, target_kind, target_user_id, expiration, status, created_at, auction, side) "
            "VALUES (1, ?, ?, NULL, -5, 0, 0, 100, 'public', NULL, ?, 'active', ?, 0, 'sell'), "
            "(2, ?, ?, 1, -20, 20, -3, NULL, 'public', NULL, ?, 'active', ?, 0, 'band'), "
            "(3, ?, ?, 2, -2, 0, -1, 300, 'user', ?, ?, 'active', ?, 0, 'sell'), "
            "(4, ?, ?, NULL, 0, 7, 2, 60, 'public', NULL, ?, 'active', ?, 0, 'buy')",
            (
                G,
                U1,
                NOW + 86_400,
                NOW,
                G,
                U1,
                NOW + 86_400,
                NOW,
                G,
                U1,
                U2,
                NOW + 86_400,
                NOW,
                G,
                U2,
                NOW + 86_400,
                NOW,
            ),
        )
        conn0.execute("PRAGMA user_version = 17")
        conn0.commit()
    finally:
        eco0.close()

    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert os.path.exists(f"{path}.before-v18")
        assert [
            tuple(r)
            for r in conn.execute(
                "SELECT id, seller, parent_id, side, min_delta, max_delta, net_delta, unit_price, target_kind, "
                "target_user_id, auction FROM kyosai_offer_frames ORDER BY id"
            )
        ] == [
            (1, U1, None, "sell", -5, 0, 0, 100, "public", None, 0),
            (2, U1, 1, "band", -20, 20, -3, None, "public", None, 0),
            (3, U1, 2, "sell", -2, 0, -1, 300, "user", U2, 0),
            (4, U2, None, "buy", 0, 7, 2, 60, "public", None, 0),
        ]
        snap1 = schema.capture_invariants(conn)
        conn.execute(
            "INSERT INTO kyosai_offer_frames (guild_id, seller, parent_id, min_delta, max_delta, net_delta, unit_price, "
            "target_kind, target_user_id, expiration, status, created_at, auction, side) "
            "VALUES (?, ?, NULL, 100, 300, 0, NULL, 'public', NULL, ?, 'active', ?, 0, 'band_abs')",
            (G, U1, NOW + 86_400, NOW),
        )
        conn.execute(
            "INSERT INTO kyosai_offer_frames (guild_id, seller, parent_id, min_delta, max_delta, net_delta, unit_price, "
            "target_kind, target_user_id, expiration, status, created_at, auction, side) "
            "VALUES (?, ?, NULL, 300, 300, 0, NULL, 'public', NULL, ?, 'active', ?, 0, 'band_abs')",
            (G, U1, NOW + 86_400, NOW),
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO kyosai_offer_frames (guild_id, seller, min_delta, max_delta, unit_price, target_kind, "
                "expiration, auction, side) VALUES (?, ?, 0, 10, 100, 'public', ?, 0, 'band_abs')",
                (G, U1, NOW + 86_400),
            )
        # v23（#302）で band_abs の auction=1 も許可
        conn.execute(
            "INSERT INTO kyosai_offer_frames (guild_id, seller, min_delta, max_delta, unit_price, target_kind, "
            "expiration, auction, side) VALUES (?, ?, 0, 10, NULL, 'public', ?, 1, 'band_abs')",
            (G, U1, NOW + 86_400),
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO kyosai_offer_frames (guild_id, seller, min_delta, max_delta, unit_price, target_kind, "
                "expiration, auction, side) VALUES (?, ?, -5, 10, NULL, 'public', ?, 0, 'band_abs')",
                (G, U1, NOW + 86_400),
            )
    finally:
        eco.close()

    eco2 = open_repositories(path, strict=True)
    try:
        conn2 = eco2.db.conn
        assert conn2.execute("PRAGMA user_version").fetchone()[0] == 32
        assert schema.diff_invariants(snap1, schema.capture_invariants(conn2)) == []
        report = schema.initialize_db(conn2, path)
        assert report.applied == () and report.end_version == 32
    finally:
        eco2.close()


def test_v19_to_v20_grants_initial_capital_once_and_notifies(tmp_path):
    """#257: v19→v20 で既存会社へ資本金 8 万を一度だけ付与し、再実行しても二重付与せず初回表示で通知する。"""
    from infra.db.schema.migrations_v20 import migrate_v19_to_v20

    path = str(tmp_path / "prod_v19.db")
    eco0 = open_repositories(path, strict=True)
    try:
        g0 = eco0.for_guild(G)
        g0.wallet.credit(U1, 500_000, "テスト")
        assert g0.company.company_found(U1, "既存商事", "mine", NOW)[0]
        conn0 = eco0.db.conn
        conn0.execute(
            "UPDATE companies SET funds = 5000, capital_grant_notified = 1 WHERE guild_id=? AND user_id=?", (G, U1)
        )
        conn0.execute("UPDATE teiai_house SET balance = 200000 WHERE guild_id=?", (G,))
        conn0.execute("DELETE FROM schema_flags WHERE key = 'v20_company_initial_capital_granted'")
        conn0.execute("PRAGMA user_version = 19")
        conn0.commit()
    finally:
        eco0.close()

    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32
        row = conn.execute(
            "SELECT funds, capital_grant_notified FROM companies WHERE guild_id=? AND user_id=?", (G, U1)
        ).fetchone()
        assert row["funds"] == 85_000 and row["capital_grant_notified"] == 0
        house_bal = conn.execute("SELECT balance FROM teiai_house WHERE guild_id=?", (G,)).fetchone()[0]
        assert house_bal == 120_000

        # 再実行しても二重付与されない
        migrate_v19_to_v20(conn)
        conn.commit()
        assert (
            conn.execute("SELECT funds FROM companies WHERE guild_id=? AND user_id=?", (G, U1)).fetchone()[0] == 85_000
        )

        # 初回の company_get で 1 回だけ通知される
        g = eco.for_guild(G)
        assert g.company.company_get(U1, NOW) is not None
        notes1 = g.notices.take_notices(U1)
        assert any(n.code == "company_capital_grant" and n.params["amount"] == 80_000 for n in notes1)
        assert g.company.company_get(U1, NOW) is not None
        assert g.notices.take_notices(U1) == []
    finally:
        eco.close()


def test_v20_to_v21_adds_company_bond_tables(tmp_path):
    """#273: v20→v21 で company_bond_offers / company_bonds 表が作成される。"""
    path = str(tmp_path / "prod_v20.db")
    eco0 = open_repositories(path, strict=True)
    try:
        conn0 = eco0.db.conn
        conn0.execute("DROP TABLE IF EXISTS company_bonds")
        conn0.execute("DROP TABLE IF EXISTS company_bond_offers")
        conn0.execute("PRAGMA user_version = 20")
        conn0.commit()
    finally:
        eco0.close()

    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert {"company_bond_offers", "company_bonds"} <= tables
    finally:
        eco.close()


def test_v21_to_v22_adds_cdx_tables_and_voids_legacy_cds(tmp_path):
    """#287: v21→v22 で cdx_epochs / cdx_positions が作成され、残存 active な個人 CDS は void になる。"""
    path = str(tmp_path / "prod_v21.db")
    eco0 = open_repositories(path, strict=True)
    try:
        g0 = eco0.for_guild(G)
        g0.wallet.balance(U1)
        g0.wallet.balance(U2)
        conn0 = eco0.db.conn
        conn0.execute(
            "INSERT INTO cds (guild_id, buyer_id, target_id, stake, odds, ts, expires, status) VALUES (?, ?, ?, 1000, 5.0, ?, ?, 'active')",
            (G, U1, U2, NOW, NOW + 86400),
        )
        conn0.execute("DROP TABLE IF EXISTS cdx_positions")
        conn0.execute("DROP TABLE IF EXISTS cdx_epochs")
        conn0.execute("PRAGMA user_version = 21")
        conn0.commit()
    finally:
        eco0.close()

    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert {"cdx_epochs", "cdx_positions"} <= tables
        assert conn.execute("SELECT COUNT(*) FROM cds WHERE status='active'").fetchone()[0] == 0
    finally:
        eco.close()


def test_v22_to_v23_allows_band_abs_auction_losslessly(tmp_path):
    """#302: v22→v23 で kyosai_offer_frames の band_abs auction=0 制約を外し、既存行を無損失で維持する。"""
    path = str(tmp_path / "prod_v22.db")
    eco0 = open_repositories(path, strict=True)
    try:
        conn0 = eco0.db.conn
        # v22 形状（auction = 0 OR side != 'band_abs' CHECK つき）へ戻してテスト行を入れる
        conn0.execute("DROP TABLE kyosai_offer_frames")
        conn0.execute(
            """
            CREATE TABLE kyosai_offer_frames (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id       INTEGER NOT NULL,
                seller         INTEGER NOT NULL CHECK (seller > 0),
                parent_id      INTEGER,
                min_delta      INTEGER,
                max_delta      INTEGER,
                net_delta      INTEGER NOT NULL DEFAULT 0,
                unit_price     INTEGER CHECK (unit_price IS NULL OR unit_price >= 0),
                target_kind    TEXT    NOT NULL CHECK (target_kind IN ('public', 'user')),
                target_user_id INTEGER,
                expiration     REAL    NOT NULL,
                status         TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'deleted', 'expired')),
                created_at     REAL    NOT NULL DEFAULT 0,
                auction        INTEGER NOT NULL DEFAULT 0 CHECK (auction IN (0, 1)),
                side           TEXT    NOT NULL DEFAULT 'sell' CHECK (side IN ('sell', 'buy', 'band', 'band_abs')),
                CHECK ((side IN ('band', 'band_abs') AND unit_price IS NULL) OR (side IN ('sell', 'buy') AND unit_price IS NOT NULL)),
                CHECK (min_delta IS NULL OR max_delta IS NULL OR min_delta <= max_delta),
                CHECK (auction = 0 OR side != 'band_abs'),
                CHECK (side != 'band_abs' OR (min_delta IS NOT NULL AND max_delta IS NOT NULL AND min_delta >= 0)),
                CHECK ((target_kind = 'user' AND target_user_id IS NOT NULL AND target_user_id > 0) OR (target_kind = 'public' AND target_user_id IS NULL)),
                FOREIGN KEY (parent_id) REFERENCES kyosai_offer_frames (id) ON DELETE CASCADE
            )
            """
        )
        conn0.execute(
            "INSERT INTO kyosai_offer_frames (guild_id, seller, parent_id, min_delta, max_delta, net_delta, unit_price, "
            "target_kind, target_user_id, expiration, status, created_at, auction, side) "
            "VALUES (?, ?, NULL, 100, 300, 0, NULL, 'public', NULL, ?, 'active', ?, 0, 'band_abs')",
            (G, U1, NOW + 86_400, NOW),
        )
        conn0.execute("PRAGMA user_version = 22")
        conn0.commit()
    finally:
        eco0.close()

    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32
        rows = conn.execute("SELECT id, side, min_delta, max_delta, auction FROM kyosai_offer_frames").fetchall()
        assert [tuple(r) for r in rows] == [(1, "band_abs", 100, 300, 0)]
        # v23 移行後は band_abs で auction=1 を INSERT できる
        conn.execute(
            "INSERT INTO kyosai_offer_frames (guild_id, seller, min_delta, max_delta, unit_price, target_kind, "
            "expiration, auction, side) VALUES (?, ?, 50, 200, NULL, 'public', ?, 1, 'band_abs')",
            (G, U1, NOW + 86_400),
        )
    finally:
        eco.close()


def test_v23_to_v24_adds_company_ir_and_flash_columns_losslessly(tmp_path):
    """v23→v24 で companies に IR・決算速報の列を足す。既存の会社の値は変えず、速報はオフで始まる。"""
    path = str(tmp_path / "prod_v23.db")
    eco0 = open_repositories(path, strict=True)
    try:
        g0 = eco0.for_guild(G)
        g0.wallet.credit(U1, 1_000_000, "テスト")
        ok, _ = g0.company.company_found(U1, "帝愛商事", "mine", NOW)
        assert ok
        conn0 = eco0.db.conn
        before = tuple(
            conn0.execute(
                "SELECT name, kind, level, funds, stock, upkeep_day, sold_total FROM companies WHERE guild_id=?", (G,)
            ).fetchone()
        )
        for col in (
            "day_sales",
            "day_costs",
            "close_day",
            "close_sales",
            "close_profit",
            "ir_day",
            "flash_on",
            "flash_posted_day",
        ):
            conn0.execute(f"ALTER TABLE companies DROP COLUMN {col}")
        conn0.execute("PRAGMA user_version = 23")
        conn0.commit()
    finally:
        eco0.close()

    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32
        row = conn.execute(
            "SELECT name, kind, level, funds, stock, upkeep_day, sold_total, day_sales, day_costs, close_day, "
            "close_sales, close_profit, ir_day, flash_on, flash_posted_day FROM companies WHERE guild_id=?",
            (G,),
        ).fetchone()
        assert tuple(row)[:7] == before
        assert tuple(row)[7:] == (0, 0, "", 0, 0, "", 0, "")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE companies SET flash_on = 2 WHERE guild_id=?", (G,))
    finally:
        eco.close()


def test_v24_to_v25_refunds_open_arena_bets_then_drops_arena_tables(tmp_path):
    """v24→v25: 未精算の闘技場の賭けを本人へ全額払い戻し（台帳つき）、闘技場の表と索引を消す。"""
    path = str(tmp_path / "prod_v24.db")
    holders = ((G, U1), (G, U2), (G, U3), (G2, U1))
    eco0 = open_repositories(path, strict=True)
    try:
        conn0 = eco0.db.conn
        for gid, uid in holders:
            eco0.for_guild(gid).wallet.credit(uid, 10_000, "テスト")
        before = {key: eco0.for_guild(key[0]).wallet.balance(key[1]) for key in holders}
        ledger_before = conn0.execute("SELECT COUNT(*) FROM ledger").fetchone()[0]
        conn0.execute("INSERT INTO features_off (guild_id, feature) VALUES (?, 'arena')", (G,))
        create_legacy_arena_tables(conn0)
        for tid, gid, status in (
            (1, G, "semi_betting"),
            (2, G, "final_betting"),
            (3, G, "done"),
            (4, G2, "semi_done"),
        ):
            conn0.execute(
                "INSERT INTO arena_tournaments (id, guild_id, day, format, status, created) "
                "VALUES (?, ?, ?, 'duel', ?, ?)",
                (tid, gid, f"2026-11-0{tid}", status, NOW),
            )
            conn0.execute(
                "INSERT INTO arena_fighters (id, tournament_id, name, base_power, group_no) VALUES (?, ?, '剛腕', 60, 1)",
                (tid, tid),
            )
        # (大会, 賭けた人, 額, 精算済みか)
        for tid, uid, amount, settled in (
            (1, U1, 500, 0),
            (1, U1, 300, 0),  # 同じ人の複数の賭けは合算して1回で払い戻す
            (1, U2, 200, 0),
            (2, U1, 1000, 1),  # 準決勝の賭けは決勝へ進む時点で精算済み: 二重に払わない
            (2, U2, 400, 0),
            (3, U3, 700, 1),  # 完了した大会
            (4, U1, 250, 0),  # 別サーバーの、途中の大会
            (1, 999, 600, 0),  # 口座が無い人には払い戻し先がない
        ):
            conn0.execute(
                "INSERT INTO arena_bets (tournament_id, stage, fighter_id, user_id, amount, settled, created) "
                "VALUES (?, 'semi', ?, ?, ?, ?, ?)",
                (tid, tid, uid, amount, settled, NOW),
            )
        conn0.execute(
            "INSERT INTO arena_npc_bets (tournament_id, stage, fighter_id, amount, created) "
            "VALUES (1, 'semi', 1, 900, ?)",
            (NOW,),
        )
        conn0.execute("PRAGMA user_version = 24")
        conn0.commit()
    finally:
        eco0.close()

    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        refund = {(G, U1): 800, (G, U2): 600, (G2, U1): 250}  # U2 は 200 + 400
        for key, bal in before.items():
            assert eco.for_guild(key[0]).wallet.balance(key[1]) == bal + refund.get(key, 0), key
        rows = conn.execute(
            "SELECT guild_id, user_id, delta, balance_after, reason, kind FROM ledger WHERE reason LIKE '闘技場:%'"
        ).fetchall()
        assert len(rows) == 3
        assert {(r[0], r[1]): (r[2], r[3], r[4], r[5]) for r in rows} == {
            key: (amt, before[key] + amt, "闘技場:廃止による払い戻し", "arena_payout") for key, amt in refund.items()
        }
        assert conn.execute("SELECT COUNT(*) FROM ledger").fetchone()[0] == ledger_before + 3
        # 表と索引は残らない
        assert [r[0] for r in conn.execute("SELECT name FROM sqlite_master") if "arena" in r[0]] == []
        # 廃止した機能のトグル行が残っていても、読み込みで落ちない
        assert eco.guild.features_off(G) == {"arena"}
    finally:
        eco.close()

    # 2 回目の起動では何も起きない（二重に払い戻さない）
    eco2 = open_repositories(path, strict=True)
    try:
        assert eco2.for_guild(G).wallet.balance(U1) == before[(G, U1)] + 800
    finally:
        eco2.close()


def test_v25_to_v26_adds_event_bonus_used_without_touching_other_tables(tmp_path):
    """v25→v26 で event_bonus_used を足す。既存の表・行は変えない。"""
    path = str(tmp_path / "prod_v25.db")
    eco0 = open_repositories(path, strict=True)
    try:
        g0 = eco0.for_guild(G)
        g0.wallet.credit(U1, 7_000, "テスト")
        balance = g0.wallet.balance(U1)
        g0.events.manual_event_start("スロット", 50, 10.0, 20.0)
        conn0 = eco0.db.conn
        conn0.execute("DROP TABLE event_bonus_used")
        conn0.execute("PRAGMA user_version = 25")
        conn0.commit()
    finally:
        eco0.close()

    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32
        assert os.path.exists(f"{path}.before-v26")
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert [r[1] for r in conn.execute("PRAGMA table_info(event_bonus_used)")] == [
            "guild_id",
            "user_id",
            "event_key",
            "total",
            "updated",
        ]
        assert eco.for_guild(G).wallet.balance(U1) == balance
        assert eco.for_guild(G).events.manual_event_get(15.0) is not None
        eco.for_guild(G).events.event_bonus_add(U1, "d:2026-11-02", 300, NOW, 7)
        assert eco.for_guild(G).events.event_bonus_used(U1, "d:2026-11-02") == 300
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO event_bonus_used (guild_id, user_id, event_key, total) VALUES (?, ?, 'x', -1)", (G, U1)
            )
        snap = schema.capture_invariants(conn)
    finally:
        eco.close()

    eco2 = open_repositories(path, strict=True)  # 2 回目の起動では何も起きない
    try:
        assert schema.diff_invariants(snap, schema.capture_invariants(eco2.db.conn)) == []
        assert eco2.for_guild(G).events.event_bonus_used(U1, "d:2026-11-02") == 300
    finally:
        eco2.close()


def test_v26_to_v27_adds_title_names_without_touching_other_tables(tmp_path):
    """v26→v27 で title_names（回収の記念称号の、人ごとの名前）を足す。既存の表・行は変えない。"""
    path = str(tmp_path / "prod_v26.db")
    eco0 = open_repositories(path, strict=True)
    try:
        g0 = eco0.for_guild(G)
        g0.wallet.credit(U1, 7_000, "テスト")
        balance = g0.wallet.balance(U1)
        conn0 = eco0.db.conn
        conn0.execute("DROP TABLE title_names")
        conn0.execute("PRAGMA user_version = 26")
        conn0.commit()
    finally:
        eco0.close()

    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert os.path.exists(f"{path}.before-v27")
        assert [r[1] for r in conn.execute("PRAGMA table_info(title_names)")] == [
            "guild_id",
            "user_id",
            "item_id",
            "name",
            "renames",
        ]
        g = eco.for_guild(G)
        assert g.wallet.balance(U1) == balance
        assert g.shop.grant_named_title(U1)
        assert g.shop.rename_title(U1, "インフレの王", shop.NAMED_TITLE_RENAME_PRICE) == (True, 0)
        assert g.shop.title_name(U1) == "インフレの王"
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO title_names (guild_id, user_id, item_id, renames) VALUES (?, 99, 'x', -1)", (G,))
        snap = schema.capture_invariants(conn)
    finally:
        eco.close()

    eco2 = open_repositories(path, strict=True)  # 2 回目の起動では何も起きない
    try:
        assert schema.diff_invariants(snap, schema.capture_invariants(eco2.db.conn)) == []
        assert eco2.for_guild(G).shop.title_name(U1) == "インフレの王"
    finally:
        eco2.close()


def test_v29_to_v30_redeems_legacy_company_stakes_in_cash_and_resets_dividend_rate(tmp_path):
    """v29→v30 で旧 #71 出資（company_stakes）を現在価値の現金で強制償還し、配当率を 0 へリセットする（#321）。"""
    path = str(tmp_path / "prod_v29.db")
    eco0 = open_repositories(path, strict=True)
    try:
        g0 = eco0.for_guild(G)
        g0.wallet.credit(U1, 500_000, "テスト")
        g0.wallet.credit(U2, 10_000, "テスト")
        g0.wallet.credit(U3, 20_000, "テスト")
        assert g0.company.company_found(U1, "帝愛商事", "mine", NOW)[0]
        bal_u2_before = g0.wallet.balance(U2)
        bal_u3_before = g0.wallet.balance(U3)
        conn0 = eco0.db.conn
        # 本番と同様のケース: funds=9,131, level=1, 出資者2名（228 + 3,270 = 3,498 <= funds）
        conn0.execute(
            "UPDATE companies SET funds = 9131, dividend_rate = 0.25 WHERE guild_id=? AND user_id=?",
            (G, U1),
        )
        conn0.execute(
            "INSERT INTO company_stakes (guild_id, owner_id, investor_id, amount, dividends) VALUES (?, ?, ?, 228, 0)",
            (G, U1, U2),
        )
        conn0.execute(
            "INSERT INTO company_stakes (guild_id, owner_id, investor_id, amount, dividends) VALUES (?, ?, ?, 3270, 50)",
            (G, U1, U3),
        )
        # 減損ケース（別サーバー G2）: net_company が総出資額を下回る場合、現在価値で按分償還される
        g2 = eco0.for_guild(G2)
        g2.wallet.credit(U1, 500_000, "テスト")
        g2.wallet.credit(U2, 5_000, "テスト")
        g2.wallet.credit(U3, 5_000, "テスト")
        assert g2.company.company_found(U1, "減損商事", "farm", NOW)[0]
        bal_g2_u2_before = g2.wallet.balance(U2)
        bal_g2_u3_before = g2.wallet.balance(U3)
        conn0.execute(
            "UPDATE companies SET funds = 1000, dividend_rate = 0.4 WHERE guild_id=? AND user_id=?",
            (G2, U1),
        )
        # 社債元本 95,000 を抱えており、net_company = 1,000 + 100,000 - 95,000 = 6,000 < 出資計 12,000
        conn0.execute(
            "INSERT INTO company_bonds "
            "(guild_id, owner_id, lender_id, principal, base_interest, bonus_rate, accrued_bonus, "
            "repaid, term_days, issued_at, due_at, status) "
            "VALUES (?, ?, ?, 95000, 950, 0.0, 0, 0, 5, ?, ?, 'active')",
            (G2, U1, U2, NOW, EXPIRY_FUTURE),
        )
        conn0.execute(
            "INSERT INTO company_stakes (guild_id, owner_id, investor_id, amount, dividends) VALUES (?, ?, ?, 4000, 0)",
            (G2, U1, U2),
        )
        conn0.execute(
            "INSERT INTO company_stakes (guild_id, owner_id, investor_id, amount, dividends) VALUES (?, ?, ?, 8000, 0)",
            (G2, U1, U3),
        )
        conn0.execute("PRAGMA user_version = 29")
        conn0.commit()
    finally:
        eco0.close()

    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32
        assert os.path.exists(f"{path}.before-v30")
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("SELECT COUNT(*) FROM company_stakes").fetchone()[0] == 0

        # 通常ケース: 満額償還 + funds 控除 + dividend_rate リセット
        assert eco.for_guild(G).wallet.balance(U2) == bal_u2_before + 228
        assert eco.for_guild(G).wallet.balance(U3) == bal_u3_before + 3270
        row_g = conn.execute(
            "SELECT funds, dividend_rate FROM companies WHERE guild_id=? AND user_id=?", (G, U1)
        ).fetchone()
        assert row_g["funds"] == 9131 - (228 + 3270)
        assert row_g["dividend_rate"] == pytest.approx(0.0)

        # 減損ケース: net_company=6,000 を 4,000:8,000 (=1:2) で按分 → 2,000 と 4,000
        assert eco.for_guild(G2).wallet.balance(U2) == bal_g2_u2_before + 2000
        assert eco.for_guild(G2).wallet.balance(U3) == bal_g2_u3_before + 4000
        row_g2 = conn.execute(
            "SELECT funds, dividend_rate FROM companies WHERE guild_id=? AND user_id=?", (G2, U1)
        ).fetchone()
        assert row_g2["funds"] == 0
        assert row_g2["dividend_rate"] == pytest.approx(0.0)

        # ledger に company_withdraw で記録されている
        led = conn.execute(
            "SELECT guild_id, user_id, delta, kind FROM ledger WHERE reason LIKE '%#321%' ORDER BY guild_id, user_id"
        ).fetchall()
        assert [(r["guild_id"], r["user_id"], r["delta"], r["kind"]) for r in led] == [
            (G, U2, 228, "company_withdraw"),
            (G, U3, 3270, "company_withdraw"),
            (G2, U2, 2000, "company_withdraw"),
            (G2, U3, 4000, "company_withdraw"),
        ]
        snap = schema.capture_invariants(conn)
    finally:
        eco.close()

    # 2 回目の起動では何も起きない（冪等）
    eco2 = open_repositories(path, strict=True)
    try:
        assert schema.diff_invariants(snap, schema.capture_invariants(eco2.db.conn)) == []
        assert eco2.for_guild(G).wallet.balance(U2) == bal_u2_before + 228
    finally:
        eco2.close()


def test_v30_to_v31_adds_escape_recovery_columns_idempotently(tmp_path):
    """v30→v31 で teiai_escapes に recovery_left / unlock_at / katagi_since 列を追加する（#422）。"""
    path = str(tmp_path / "prod_v30.db")
    eco0 = open_repositories(path, strict=True)
    try:
        eco0.for_guild(G).wallet.balance(U1)
        conn0 = eco0.db.conn
        conn0.execute("DROP TABLE teiai_escapes")
        conn0.execute(
            """
            CREATE TABLE teiai_escapes (
                guild_id        INTEGER NOT NULL,
                user_id         INTEGER NOT NULL,
                last_attempt_at REAL,
                tries           INTEGER NOT NULL DEFAULT 0 CHECK (tries >= 0),
                PRIMARY KEY (guild_id, user_id),
                FOREIGN KEY (guild_id, user_id) REFERENCES accounts (guild_id, user_id) ON DELETE CASCADE
            )
            """
        )
        conn0.execute(
            "INSERT INTO teiai_escapes (guild_id, user_id, last_attempt_at, tries) VALUES (?, ?, ?, 2)",
            (G, U1, NOW),
        )
        conn0.execute("PRAGMA user_version = 30")
        conn0.commit()
    finally:
        eco0.close()

    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32
        assert os.path.exists(f"{path}.before-v31")
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(teiai_escapes)")}
        assert {"recovery_left", "unlock_at", "katagi_since"} <= cols
        row = conn.execute(
            "SELECT tries, recovery_left, unlock_at, katagi_since FROM teiai_escapes WHERE guild_id=? AND user_id=?",
            (G, U1),
        ).fetchone()
        assert (row["tries"], row["recovery_left"], row["unlock_at"], row["katagi_since"]) == (2, 0.0, 0.0, None)
        snap = schema.capture_invariants(conn)
    finally:
        eco.close()

    eco2 = open_repositories(path, strict=True)
    try:
        assert schema.diff_invariants(snap, schema.capture_invariants(eco2.db.conn)) == []
    finally:
        eco2.close()


def test_v31_to_v32_refunds_old_workers_and_clears_table(tmp_path):
    """v31 -> v32: 契約中の旧作業員を契約料返金して labor_workers をクリアする（冪等）。"""
    path = str(tmp_path / "v31.db")
    eco0 = open_repositories(path, strict=True)
    try:
        conn0 = eco0.db.conn
        eco0.for_guild(G).wallet.credit(U1, 1_000, "初期")
        bal_before = eco0.for_guild(G).wallet.balance(U1)
        conn0.executemany(
            "INSERT INTO labor_workers (guild_id, user_id, kind, expires_at) VALUES (?, ?, ?, ?)",
            [
                (G, U1, "apprentice", NOW + 86400),
                (G, U1, "miner", NOW + 86400),
                (G, U1, "craftsman", NOW + 86400),
                (G, U1, "foreman", NOW + 86400),
            ],
        )
        conn0.execute("PRAGMA user_version = 31")
        conn0.commit()
    finally:
        eco0.close()

    eco = open_repositories(path, strict=True)
    try:
        conn = eco.db.conn
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 32
        assert os.path.exists(f"{path}.before-v32")
        assert conn.execute("SELECT COUNT(*) FROM labor_workers").fetchone()[0] == 0
        expected_refund = 150 + 520 + 1160 + 640
        assert eco.for_guild(G).wallet.balance(U1) == bal_before + expected_refund
        snap = schema.capture_invariants(conn)
    finally:
        eco.close()

    eco2 = open_repositories(path, strict=True)
    try:
        assert schema.diff_invariants(snap, schema.capture_invariants(eco2.db.conn)) == []
    finally:
        eco2.close()
