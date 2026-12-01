-- オプション（options / option_pairs / option_short_margins）と市場価格の参照

-- name: price_at
SELECT price
FROM market_prices
WHERE symbol = ? AND ts <= ?
ORDER BY ts DESC
LIMIT 1;

-- name: insert_option_long
INSERT INTO options (guild_id, user_id, kind, symbol, strike, units, premium, expiry, spot, ts, side)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'long');

-- name: insert_option_short
INSERT INTO options (guild_id, user_id, kind, symbol, strike, units, premium, expiry, spot, ts, side)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'short');

-- name: insert_option_pair
INSERT INTO option_pairs (option_id, symbol2, spot2) VALUES (?, ?, ?);

-- name: insert_short_margin
INSERT INTO option_short_margins (option_id, margin) VALUES (?, ?);

-- name: list_active_options
SELECT
    o.id,
    o.guild_id,
    o.user_id,
    o.kind,
    o.symbol,
    o.strike,
    o.units,
    o.premium,
    o.expiry,
    o.spot,
    o.ts,
    o.status,
    o.paid,
    o.final,
    op.symbol2,
    op.spot2,
    o.side,
    COALESCE(sm.margin, 0) AS margin
FROM options AS o
LEFT JOIN option_pairs AS op ON o.id = op.option_id
LEFT JOIN option_short_margins AS sm ON o.id = sm.option_id
WHERE o.guild_id = ? AND o.status = 'active';

-- name: list_options
SELECT
    o.id,
    o.guild_id,
    o.user_id,
    o.kind,
    o.symbol,
    o.strike,
    o.units,
    o.premium,
    o.expiry,
    o.spot,
    o.ts,
    o.status,
    o.paid,
    o.final,
    op.symbol2,
    op.spot2,
    o.side,
    COALESCE(sm.margin, 0) AS margin
FROM options AS o
LEFT JOIN option_pairs AS op ON o.id = op.option_id
LEFT JOIN option_short_margins AS sm ON o.id = sm.option_id
WHERE o.guild_id = ? AND o.user_id = ?
ORDER BY o.id;

-- name: get_active_option
SELECT
    o.id,
    o.guild_id,
    o.user_id,
    o.kind,
    o.symbol,
    o.strike,
    o.units,
    o.premium,
    o.expiry,
    o.spot,
    o.ts,
    o.status,
    o.paid,
    o.final,
    op.symbol2,
    op.spot2,
    o.side,
    COALESCE(sm.margin, 0) AS margin
FROM options AS o
LEFT JOIN option_pairs AS op ON o.id = op.option_id
LEFT JOIN option_short_margins AS sm ON o.id = sm.option_id
WHERE o.id = ? AND o.guild_id = ? AND o.user_id = ? AND o.status = 'active';

-- name: list_due_options
SELECT
    o.id,
    o.guild_id,
    o.user_id,
    o.kind,
    o.symbol,
    o.strike,
    o.units,
    o.premium,
    o.expiry,
    o.spot,
    o.ts,
    o.status,
    o.paid,
    o.final,
    op.symbol2,
    op.spot2,
    o.side,
    COALESCE(sm.margin, 0) AS margin
FROM options AS o
LEFT JOIN option_pairs AS op ON o.id = op.option_id
LEFT JOIN option_short_margins AS sm ON o.id = sm.option_id
WHERE o.guild_id = ? AND o.status = 'active' AND o.expiry <= ?
ORDER BY o.id;

-- name: list_active_option_ids
SELECT id
FROM options
WHERE guild_id = ? AND user_id = ? AND status = 'active'
ORDER BY id;

-- name: get_active_option_side
SELECT
    kind,
    symbol,
    side
FROM options
WHERE id = ? AND guild_id = ? AND user_id = ? AND status = 'active';

-- name: mark_sold
UPDATE options
SET status = 'sold', paid = ?
WHERE id = ?;

-- name: settle_option
UPDATE options
SET status = ?, paid = ?, final = ?
WHERE id = ?;
