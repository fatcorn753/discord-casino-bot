-- 口の譲渡（kyosai_offers / market_listings・market_closures 参照）

-- name: sum_open_offered_units
SELECT COALESCE(SUM(units), 0)
FROM kyosai_offers
WHERE guild_id = ? AND seller = ? AND status = 'open' AND expires > ?;

-- name: sum_pair_kyosai_volume
SELECT COALESCE(SUM(price), 0)
FROM kyosai_offers
WHERE
    guild_id = ? AND status = 'done' AND done_at > ?
    AND ((seller = ? AND buyer = ?) OR (seller = ? AND buyer = ?));

-- name: sum_pair_market_volume
SELECT COALESCE(SUM(c.sold_price), 0)
FROM market_listings AS l
INNER JOIN market_closures AS c ON l.id = c.listing_id
WHERE
    l.guild_id = ? AND l.status = 'sold' AND c.closed_at > ?
    AND ((l.seller_id = ? AND c.buyer_id = ?) OR (l.seller_id = ? AND c.buyer_id = ?));

-- name: insert_offer
INSERT INTO kyosai_offers (guild_id, seller, buyer, units, price, expires) VALUES (?, ?, ?, ?, ?, ?);

-- name: get_open_offer_for_buyer
SELECT
    id,
    guild_id,
    seller,
    buyer,
    units,
    price,
    expires,
    status,
    done_at
FROM kyosai_offers
WHERE id = ? AND guild_id = ? AND buyer = ? AND status = 'open' AND expires > ?;

-- name: cancel_offer
UPDATE kyosai_offers
SET status = 'cancelled'
WHERE id = ?;

-- name: mark_offer_done
UPDATE kyosai_offers
SET status = 'done', done_at = ?
WHERE id = ?;

-- name: cancel_offer_if_open
UPDATE kyosai_offers
SET status = 'cancelled'
WHERE id = ? AND guild_id = ? AND status = 'open' AND (seller = ? OR buyer = ?);

-- name: list_open_offers_for_user
SELECT
    id,
    guild_id,
    seller,
    buyer,
    units,
    price,
    expires,
    status,
    done_at
FROM kyosai_offers
WHERE guild_id = ? AND status = 'open' AND expires > ? AND (seller = ? OR buyer = ?)
ORDER BY id;
