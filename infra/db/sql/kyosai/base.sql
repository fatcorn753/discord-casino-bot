-- 帝愛共済の基礎: 口の管理（kyosai_units / kyosai_state / kyosai_offers / kyosai_auctions / teiai_grace 参照）

-- name: list_unit_holders
SELECT
    user_id,
    units
FROM kyosai_units
WHERE guild_id = ? AND units > 0
ORDER BY user_id;

-- name: select_house_units
SELECT house_units
FROM kyosai_state
WHERE guild_id = ?;

-- name: select_units
SELECT units
FROM kyosai_units
WHERE guild_id = ? AND user_id = ?;

-- name: decrease_house_units
UPDATE kyosai_state
SET house_units = house_units - ?
WHERE guild_id = ?;

-- name: increase_house_units
UPDATE kyosai_state
SET house_units = house_units + ?
WHERE guild_id = ?;

-- name: decrease_units
UPDATE kyosai_units
SET units = units - ?
WHERE guild_id = ? AND user_id = ?;

-- name: upsert_units_add
INSERT INTO kyosai_units (guild_id, user_id, units) VALUES (?, ?, ?)
ON CONFLICT (guild_id, user_id) DO UPDATE SET units = units + excluded.units;

-- name: cancel_open_offers
UPDATE kyosai_offers
SET status = 'cancelled'
WHERE guild_id = ? AND seller = ? AND status = 'open';

-- name: list_open_top_bidder_auctions
SELECT
    id,
    top_bid
FROM kyosai_auctions
WHERE guild_id = ? AND status = 'open' AND top_bidder = ?;

-- name: reset_top_bid
UPDATE kyosai_auctions
SET top_bid = 0, top_bidder = NULL
WHERE id = ?;

-- name: ensure_state
INSERT OR IGNORE INTO kyosai_state (guild_id) VALUES (?);

-- name: sum_circulating_units
SELECT COALESCE(SUM(units), 0)
FROM kyosai_units
WHERE guild_id = ?;

-- name: set_house_units
UPDATE kyosai_state
SET house_units = ?
WHERE guild_id = ?;

-- name: count_grace_debtors
SELECT COUNT(*)
FROM teiai_grace
WHERE guild_id = ? AND grace_until IS NOT NULL;
