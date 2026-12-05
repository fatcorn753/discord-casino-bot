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

-- サーバー全体 CDX トランチ（#287: cdx_epochs / cdx_positions）
-- name: get_active_cdx_epoch
SELECT
    id,
    guild_id,
    started_at,
    ends_at,
    attach_point,
    detach_point,
    realized_loss,
    settled_rate,
    status
FROM cdx_epochs
WHERE guild_id = ? AND status = 'active'
ORDER BY id DESC
LIMIT 1;

-- name: insert_cdx_epoch
INSERT INTO cdx_epochs (guild_id, started_at, ends_at, attach_point, detach_point)
VALUES (?, ?, ?, ?, ?);

-- name: add_cdx_realized_loss
UPDATE cdx_epochs
SET realized_loss = realized_loss + ?
WHERE id = ?;

-- name: mark_cdx_epoch_settled
UPDATE cdx_epochs
SET status = 'settled', settled_rate = ?
WHERE id = ?;

-- name: insert_cdx_position
INSERT INTO cdx_positions (guild_id, epoch_id, buyer_id, cost, notional, ts)
VALUES (?, ?, ?, ?, ?, ?);

-- name: list_active_cdx_positions
SELECT
    id,
    guild_id,
    epoch_id,
    buyer_id,
    cost,
    notional,
    paid,
    ts,
    status
FROM cdx_positions
WHERE epoch_id = ? AND status = 'active'
ORDER BY id;

-- name: list_user_cdx_positions
SELECT
    id,
    guild_id,
    epoch_id,
    buyer_id,
    cost,
    notional,
    paid,
    ts,
    status
FROM cdx_positions
WHERE guild_id = ? AND epoch_id = ? AND buyer_id = ? AND status = 'active'
ORDER BY id;

-- name: sum_active_cdx_notional
SELECT COALESCE(SUM(notional), 0)
FROM cdx_positions
WHERE guild_id = ? AND epoch_id = ? AND status = 'active';

-- name: mark_cdx_position_settled
UPDATE cdx_positions
SET status = 'settled', paid = ?
WHERE id = ?;

-- name: mark_cdx_position_sold
UPDATE cdx_positions
SET status = 'sold', paid = ?
WHERE id = ?;
