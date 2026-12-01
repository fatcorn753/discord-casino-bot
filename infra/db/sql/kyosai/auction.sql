-- 帝愛の持ち口の競り（kyosai_auctions）

-- name: get_open_auction
SELECT
    id,
    guild_id,
    units,
    top_bid,
    top_bidder,
    ends,
    status
FROM kyosai_auctions
WHERE guild_id = ? AND status = 'open'
ORDER BY id
LIMIT 1;

-- name: mark_auction_sold
UPDATE kyosai_auctions
SET status = 'sold'
WHERE id = ?;

-- name: mark_auction_unsold
UPDATE kyosai_auctions
SET status = 'unsold'
WHERE id = ?;

-- name: insert_auction
INSERT INTO kyosai_auctions (guild_id, units, ends) VALUES (?, ?, ?);

-- name: set_top_bid
UPDATE kyosai_auctions
SET top_bid = ?, top_bidder = ?, ends = ?
WHERE id = ?;
