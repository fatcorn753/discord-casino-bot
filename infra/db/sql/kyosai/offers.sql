-- 共済のオファー枠のペア上限（kyosai_offer_trades / market_listings・market_closures 参照）

-- name: sum_pair_kyosai_volume
SELECT COALESCE(SUM(total), 0)
FROM kyosai_offer_trades
WHERE
    guild_id = ? AND traded_at > ?
    AND ((seller = ? AND buyer = ?) OR (seller = ? AND buyer = ?));

-- name: sum_pair_market_volume
SELECT COALESCE(SUM(c.sold_price), 0)
FROM market_listings AS l
INNER JOIN market_closures AS c ON l.id = c.listing_id
WHERE
    l.guild_id = ? AND l.status = 'sold' AND c.closed_at > ?
    AND ((l.seller_id = ? AND c.buyer_id = ?) OR (l.seller_id = ? AND c.buyer_id = ?));
