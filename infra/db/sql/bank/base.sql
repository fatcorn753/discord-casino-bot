-- 帝愛銀行の基礎: 手元現金・信託・サーモスタットの初期化と同期
-- （teiai_bank / teiai_trust / teiai_thermostat / teiai_deposits / teiai_loan_tranches / bonds 参照）

-- name: ensure_thermostat
INSERT OR IGNORE INTO teiai_thermostat (guild_id) VALUES (?);

-- name: ensure_trust
INSERT OR IGNORE INTO teiai_trust (guild_id) VALUES (?);

-- name: select_rf
SELECT rf
FROM teiai_trust
WHERE guild_id = ?;

-- name: list_unseasoned_deposits
SELECT
    user_id,
    amount,
    unseasoned_amount,
    seasoned_ts
FROM teiai_deposits
WHERE guild_id = ? AND unseasoned_amount > 0;

-- name: set_seasoning
UPDATE teiai_deposits
SET unseasoned_amount = ?, seasoned_ts = ?
WHERE guild_id = ? AND user_id = ?;

-- name: list_active_tranches
SELECT
    id,
    principal,
    rate_per_day,
    due_at,
    last_coupon_at
FROM teiai_loan_tranches
WHERE guild_id = ? AND status = 'active'
ORDER BY id;

-- name: mark_tranche_matured
UPDATE teiai_loan_tranches
SET status = 'matured', last_coupon_at = ?
WHERE id = ?;

-- name: set_tranche_coupon_at
UPDATE teiai_loan_tranches
SET last_coupon_at = ?
WHERE id = ?;

-- name: set_tranche_principal
UPDATE teiai_loan_tranches
SET principal = ?
WHERE id = ?;

-- name: sum_active_tranches
SELECT COALESCE(SUM(principal), 0.0)
FROM teiai_loan_tranches
WHERE guild_id = ? AND status = 'active';

-- name: sum_deposits
SELECT
    COALESCE(SUM(amount), 0) AS total,
    COALESCE(SUM(unseasoned_amount), 0) AS unseasoned
FROM teiai_deposits
WHERE guild_id = ? AND amount > 0;

-- name: list_active_bonds_full
SELECT
    kind,
    principal,
    due,
    rate,
    face_value
FROM bonds
WHERE guild_id = ? AND status = 'active';

-- name: insert_tranche
INSERT INTO teiai_loan_tranches (guild_id, principal, rate_per_day, issued_at, due_at, last_coupon_at, status)
VALUES (?, ?, ?, ?, ?, ?, 'active');

-- name: get_bank_row
SELECT
    cash,
    loaned,
    ts
FROM teiai_bank
WHERE guild_id = ?;

-- name: insert_bank
INSERT INTO teiai_bank (guild_id, cash, loaned, ts) VALUES (?, 0, 0, ?);

-- name: set_bank_state
UPDATE teiai_bank
SET cash = ?, loaned = ?, ts = ?
WHERE guild_id = ?;

-- name: set_bank_cash_loaned
UPDATE teiai_bank
SET cash = ?, loaned = ?
WHERE guild_id = ?;
