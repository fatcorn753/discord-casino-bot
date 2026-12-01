-- 借金のライフサイクル（teiai_debts / teiai_grace / teiai_bankruptcies）

-- name: get_debt_row
SELECT
    debt,
    principal,
    bank_claim
FROM teiai_debts
WHERE guild_id = ? AND user_id = ?;

-- name: get_debt_with_grace
SELECT
    d.debt,
    d.principal,
    d.interest_at,
    d.bank_claim,
    g.grace_until
FROM teiai_debts AS d
LEFT JOIN teiai_grace AS g ON d.guild_id = g.guild_id AND d.user_id = g.user_id
WHERE d.guild_id = ? AND d.user_id = ?;

-- name: list_debtors
SELECT user_id
FROM teiai_debts
WHERE guild_id = ? AND debt > 0
ORDER BY user_id;

-- name: select_debt
SELECT debt
FROM teiai_debts
WHERE guild_id = ? AND user_id = ?;

-- name: set_blacklist_until
UPDATE teiai_bankruptcies
SET blacklist_until = ?
WHERE guild_id = ? AND user_id = ? AND blacklist_until IS NULL;
