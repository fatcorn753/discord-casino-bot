-- 銀行の入出金ウォーターフォール（teiai_trust / teiai_deposits）

-- name: add_excess_unpaid
INSERT INTO teiai_trust (guild_id, excess_unpaid) VALUES (?, ?)
ON CONFLICT (guild_id) DO UPDATE SET excess_unpaid = excess_unpaid + excluded.excess_unpaid;

-- name: list_depositors_with_layers
SELECT
    user_id,
    amount,
    unseasoned_amount
FROM teiai_deposits
WHERE guild_id = ? AND amount > 0
ORDER BY user_id;

-- name: set_deposit_amounts
UPDATE teiai_deposits
SET amount = ?, unseasoned_amount = ?
WHERE guild_id = ? AND user_id = ?;
