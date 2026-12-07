-- 台帳・口座残高プリミティブ（accounts / ledger / teiai_debts / user_play_stats）

-- name: insert_account
INSERT OR IGNORE INTO accounts (guild_id, user_id, balance, created_at) VALUES (?, ?, ?, ?);

-- name: insert_ledger
INSERT INTO ledger (guild_id, user_id, delta, balance_after, reason, ts, kind, counterparty_id, ref_id)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);

-- name: select_balance
SELECT balance
FROM accounts
WHERE guild_id = ? AND user_id = ?;

-- name: select_debt
SELECT debt
FROM teiai_debts
WHERE guild_id = ? AND user_id = ?;

-- name: select_bank_claim
SELECT bank_claim
FROM teiai_debts
WHERE guild_id = ? AND user_id = ?;

-- name: delete_debt
DELETE FROM teiai_debts
WHERE guild_id = ? AND user_id = ?;

-- name: upsert_debt
INSERT INTO teiai_debts (guild_id, user_id, debt, principal, interest_at, bank_claim)
VALUES (?, ?, ?, ?, ?, 0)
ON CONFLICT (guild_id, user_id) DO UPDATE SET
    debt = excluded.debt,
    principal = excluded.principal,
    interest_at = excluded.interest_at,
    bank_claim = MIN(teiai_debts.bank_claim, excluded.debt);

-- name: upsert_debt_with_claim
INSERT INTO teiai_debts (guild_id, user_id, debt, principal, interest_at, bank_claim)
VALUES (?, ?, ?, ?, ?, ?)
ON CONFLICT (guild_id, user_id) DO UPDATE SET
    debt = excluded.debt,
    principal = excluded.principal,
    interest_at = excluded.interest_at,
    bank_claim = excluded.bank_claim;

-- name: add_debt_principal
INSERT INTO teiai_debts (guild_id, user_id, debt, principal, interest_at, bank_claim)
VALUES (?, ?, ?, ?, 0.0, ?)
ON CONFLICT (guild_id, user_id) DO UPDATE SET
    debt = teiai_debts.debt + excluded.debt,
    principal = CASE
        WHEN teiai_debts.debt <= 0 THEN excluded.principal
        WHEN teiai_debts.principal <= 0 THEN teiai_debts.debt + excluded.principal
        ELSE teiai_debts.principal + excluded.principal
    END,
    bank_claim = teiai_debts.bank_claim + excluded.bank_claim;

-- name: pay_balance
UPDATE accounts
SET balance = balance - ?
WHERE guild_id = ? AND user_id = ?;

-- name: pay_debt
UPDATE teiai_debts
SET
    debt = debt - ?,
    principal = CASE
        WHEN debt - ? <= 0 THEN 0
        ELSE MIN(CASE WHEN principal <= 0 THEN debt ELSE principal END, debt - ?)
    END,
    interest_at = CASE WHEN debt - ? <= 0 THEN 0 ELSE interest_at END,
    bank_claim = MAX(0, bank_claim - ?)
WHERE guild_id = ? AND user_id = ?;

-- name: delete_debt_nonpositive
DELETE FROM teiai_debts
WHERE guild_id = ? AND user_id = ? AND debt <= 0;

-- name: set_balance
UPDATE accounts
SET balance = ?
WHERE guild_id = ? AND user_id = ?;

-- name: reduce_debt
UPDATE teiai_debts
SET debt = debt - ?, bank_claim = MAX(0, bank_claim - ?)
WHERE guild_id = ? AND user_id = ?;

-- name: upsert_wager
INSERT INTO user_play_stats (guild_id, user_id, total_wagered) VALUES (?, ?, ?)
ON CONFLICT (guild_id, user_id) DO UPDATE SET
    total_wagered = user_play_stats.total_wagered + excluded.total_wagered;

-- name: upsert_game_result
INSERT INTO user_play_stats (guild_id, user_id, games_played, total_won, biggest_win) VALUES (?, ?, 1, ?, ?)
ON CONFLICT (guild_id, user_id) DO UPDATE SET
    games_played = user_play_stats.games_played + 1,
    total_won = user_play_stats.total_won + excluded.total_won,
    biggest_win = MAX(user_play_stats.biggest_win, excluded.biggest_win);

-- name: select_money_cash
-- 景気連動: プレイヤーの現金（負の残高は 0 とみなす）
SELECT COALESCE(SUM(MAX(balance, 0)), 0)
FROM accounts
WHERE guild_id = ?;

-- name: select_money_deposits
-- 景気連動: 帝愛への預金
SELECT COALESCE(SUM(amount), 0)
FROM teiai_deposits
WHERE guild_id = ?;

-- name: select_money_company_funds
-- 景気連動: 会社の資金
SELECT COALESCE(SUM(funds), 0)
FROM companies
WHERE guild_id = ?;

-- name: select_active_users
-- 景気連動: 指定時刻以降に台帳の記録がある人数
SELECT COUNT(DISTINCT user_id)
FROM ledger
WHERE guild_id = ? AND ts >= ?;
