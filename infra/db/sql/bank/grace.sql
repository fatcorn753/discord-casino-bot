-- 破産猶予（teiai_grace / accounts・teiai_debts・cds 参照）

-- name: account_exists
SELECT 1
FROM accounts
WHERE guild_id = ? AND user_id = ?;

-- name: select_debt
SELECT debt
FROM teiai_debts
WHERE guild_id = ? AND user_id = ?;

-- name: get_grace_row
SELECT
    grace_until,
    penalty,
    penalty_at
FROM teiai_grace
WHERE guild_id = ? AND user_id = ?;

-- name: upsert_grace
INSERT INTO teiai_grace (guild_id, user_id, grace_until, penalty, penalty_at)
VALUES (?, ?, ?, ?, ?)
ON CONFLICT (guild_id, user_id) DO UPDATE SET
    grace_until = excluded.grace_until,
    penalty = excluded.penalty,
    penalty_at = excluded.penalty_at;

-- name: clear_grace_until
UPDATE teiai_grace
SET grace_until = NULL
WHERE guild_id = ? AND user_id = ?;

-- name: select_grace_until
SELECT grace_until
FROM teiai_grace
WHERE guild_id = ? AND user_id = ?;

-- name: list_grace
SELECT
    g.user_id,
    g.grace_until,
    COALESCE(d.debt, 0) AS debt
FROM teiai_grace AS g
LEFT JOIN teiai_debts AS d ON g.guild_id = d.guild_id AND g.user_id = d.user_id
WHERE g.guild_id = ? AND g.grace_until IS NOT NULL
ORDER BY g.grace_until;

-- name: expire_cds
UPDATE cds
SET status = 'expired'
WHERE guild_id = ? AND status = 'active' AND expires <= ?;

-- name: list_expired_grace
SELECT user_id
FROM teiai_grace
WHERE guild_id = ? AND grace_until IS NOT NULL AND grace_until <= ?
ORDER BY grace_until;
