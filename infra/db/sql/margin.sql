-- 信用取引（margin_positions）と保有中債券の担保評価参照

-- name: get_position
SELECT
    units,
    entry_value,
    margin
FROM margin_positions
WHERE guild_id = ? AND user_id = ? AND symbol = ? AND side = ?;

-- name: get_position_with_fee
SELECT
    units,
    entry_value,
    margin,
    unpaid_fee
FROM margin_positions
WHERE guild_id = ? AND user_id = ? AND symbol = ? AND side = ?;

-- name: list_positions
SELECT
    side,
    symbol,
    units,
    entry_value,
    margin
FROM margin_positions
WHERE guild_id = ? AND user_id = ? AND units > 0
ORDER BY CASE side WHEN 'short' THEN 0 ELSE 1 END, symbol;

-- name: list_positions_with_fees
SELECT
    side,
    symbol,
    units,
    entry_value,
    margin,
    unpaid_fee
FROM margin_positions
WHERE guild_id = ? AND user_id = ? AND units > 0
ORDER BY CASE side WHEN 'short' THEN 0 ELSE 1 END, symbol;

-- name: list_short_holders
SELECT
    user_id,
    units,
    entry_value
FROM margin_positions
WHERE guild_id = ? AND symbol = ? AND side = 'short' AND units > 0
ORDER BY units DESC, user_id ASC
LIMIT ?;

-- name: list_all_positions
SELECT
    user_id,
    symbol,
    side,
    units,
    entry_value,
    margin
FROM margin_positions
WHERE guild_id = ?;

-- name: list_all_positions_with_fees
SELECT
    user_id,
    symbol,
    side,
    units,
    entry_value,
    margin,
    unpaid_fee
FROM margin_positions
WHERE guild_id = ?;

-- name: list_unpaid_fees
SELECT
    side,
    symbol,
    unpaid_fee
FROM margin_positions
WHERE guild_id = ? AND user_id = ? AND units > 0 AND unpaid_fee > 0;

-- name: list_position_user_ids
SELECT DISTINCT user_id
FROM margin_positions
WHERE guild_id = ? AND units > 0;

-- name: list_all_position_accounts
SELECT DISTINCT
    guild_id,
    user_id
FROM margin_positions;

-- name: list_open_positions_all_guilds
SELECT
    guild_id,
    user_id,
    symbol,
    side,
    units,
    entry_value,
    margin,
    interest_at,
    accrued,
    unpaid_fee
FROM margin_positions
WHERE units > 0;

-- name: list_active_bonds_for_collateral
SELECT
    kind,
    principal,
    due,
    rate,
    face_value
FROM bonds
WHERE guild_id = ? AND user_id = ? AND status = 'active';

-- name: get_active_bond_for_collateral
SELECT
    kind,
    principal,
    due,
    rate,
    face_value
FROM bonds
WHERE id = ? AND guild_id = ? AND user_id = ? AND status = 'active';

-- name: upsert_position
INSERT INTO margin_positions (guild_id, user_id, symbol, side, units, entry_value, margin)
VALUES (?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (guild_id, user_id, symbol, side) DO UPDATE SET
    units = units + excluded.units,
    entry_value = entry_value + excluded.entry_value,
    margin = margin + excluded.margin;

-- name: delete_position
DELETE FROM margin_positions
WHERE guild_id = ? AND user_id = ? AND symbol = ? AND side = ?;

-- name: reduce_position
UPDATE margin_positions
SET
    units = units - ?,
    entry_value = entry_value - ?,
    margin = margin - ?,
    unpaid_fee = MAX(0.0, unpaid_fee - ?)
WHERE guild_id = ? AND user_id = ? AND symbol = ? AND side = ?;

-- name: reset_interest_at
UPDATE margin_positions
SET interest_at = ?
WHERE guild_id = ? AND user_id = ? AND symbol = ? AND side = ?;

-- name: apply_interest
UPDATE margin_positions
SET margin = margin - ?, accrued = ?, unpaid_fee = ?, interest_at = ?
WHERE guild_id = ? AND user_id = ? AND symbol = ? AND side = ?;

-- name: add_short_rebate
UPDATE margin_positions
SET margin = margin + ?
WHERE guild_id = ? AND user_id = ? AND symbol = ? AND side = 'short';
