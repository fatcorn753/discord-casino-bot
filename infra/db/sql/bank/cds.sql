-- CDS（破綻保証。cds / accounts 参照）

-- name: account_exists
SELECT 1
FROM accounts
WHERE guild_id = ? AND user_id = ?;

-- name: sum_self_cds
SELECT COALESCE(SUM(stake * odds), 0)
FROM cds
WHERE guild_id = ? AND buyer_id = ? AND target_id = ? AND status = 'active' AND expires > ?;

-- name: insert_cds
INSERT INTO cds (guild_id, buyer_id, target_id, stake, odds, ts, expires) VALUES (?, ?, ?, ?, ?, ?, ?);

-- name: list_my_cds
SELECT
    id,
    guild_id,
    buyer_id,
    target_id,
    stake,
    odds,
    ts,
    expires,
    status,
    paid
FROM cds
WHERE guild_id = ? AND buyer_id = ? AND status = 'active'
ORDER BY id;

-- name: count_cds_on_me
SELECT COUNT(*)
FROM cds
WHERE guild_id = ? AND target_id = ? AND buyer_id != target_id AND status = 'active';

-- name: sum_cds_claims_total
SELECT COALESCE(SUM(stake * odds), 0)
FROM cds
WHERE guild_id = ? AND status = 'active';

-- name: list_self_active_cds
SELECT
    id,
    stake,
    odds
FROM cds
WHERE guild_id = ? AND buyer_id = ? AND target_id = ? AND status = 'active' AND expires > ?
ORDER BY id;

-- name: list_target_active_cds
SELECT
    id,
    buyer_id,
    stake,
    odds
FROM cds
WHERE guild_id = ? AND target_id = ? AND buyer_id != target_id AND status = 'active' AND expires > ?
ORDER BY id;

-- name: mark_cds_paid
UPDATE cds
SET status = 'paid', paid = ?
WHERE id = ?;

-- name: void_cds
UPDATE cds
SET status = 'void'
WHERE guild_id = ? AND target_id = ? AND status = 'active';
