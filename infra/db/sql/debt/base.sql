-- 借金リポジトリの基礎: 身分の読み取り（accounts / teiai_debts / teiai_bankruptcies）

-- name: get_status_row
SELECT
    b.bankrupt_at,
    b.blacklist_until,
    COALESCE(d.debt, 0) AS debt
FROM accounts AS a
LEFT JOIN teiai_debts AS d ON a.guild_id = d.guild_id AND a.user_id = d.user_id
LEFT JOIN teiai_bankruptcies AS b ON a.guild_id = b.guild_id AND a.user_id = b.user_id
WHERE a.guild_id = ? AND a.user_id = ?;

-- name: get_bankruptcy_row
SELECT
    bankrupt_at,
    blacklist_until
FROM teiai_bankruptcies
WHERE guild_id = ? AND user_id = ?;

-- name: delete_bankruptcy
DELETE FROM teiai_bankruptcies
WHERE guild_id = ? AND user_id = ?;
