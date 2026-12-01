-- 自己破産の記録（teiai_bankruptcies）

-- name: upsert_bankruptcy
INSERT INTO teiai_bankruptcies (guild_id, user_id, bankrupt_at, blacklist_until)
VALUES (?, ?, ?, NULL)
ON CONFLICT (guild_id, user_id) DO UPDATE SET
    bankrupt_at = excluded.bankrupt_at,
    blacklist_until = NULL;
