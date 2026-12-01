-- 帝愛信託の預金（teiai_deposits / teiai_trust）

-- name: list_depositors
SELECT
    user_id,
    amount
FROM teiai_deposits
WHERE guild_id = ? AND amount > 0
ORDER BY user_id;

-- name: sum_deposits
SELECT
    COALESCE(SUM(amount), 0) AS total,
    COALESCE(SUM(unseasoned_amount), 0) AS unseasoned
FROM teiai_deposits
WHERE guild_id = ? AND amount > 0;

-- name: get_deposit
SELECT
    amount,
    unseasoned_amount
FROM teiai_deposits
WHERE guild_id = ? AND user_id = ?;

-- name: select_deposit_amount
SELECT amount
FROM teiai_deposits
WHERE guild_id = ? AND user_id = ?;

-- name: select_trust_premium
SELECT premium
FROM teiai_trust
WHERE guild_id = ?;

-- name: upsert_trust_premium
INSERT INTO teiai_trust (guild_id, premium) VALUES (?, ?)
ON CONFLICT (guild_id) DO UPDATE SET premium = excluded.premium;

-- name: upsert_deposit_add
INSERT INTO teiai_deposits (guild_id, user_id, amount, unseasoned_amount, seasoned_ts)
VALUES (?, ?, ?, ?, ?)
ON CONFLICT (guild_id, user_id) DO UPDATE SET
    amount = amount + excluded.amount,
    unseasoned_amount = unseasoned_amount + excluded.unseasoned_amount,
    seasoned_ts = excluded.seasoned_ts;

-- name: set_deposit_layers
UPDATE teiai_deposits
SET amount = ?, unseasoned_amount = ?, seasoned_ts = ?
WHERE guild_id = ? AND user_id = ?;
