-- 定期決算イベントと裏情報メモ（earnings / earnings_memos / earnings_shop）

-- name: exists_unreleased
SELECT 1
FROM earnings
WHERE released = 0
ORDER BY release_at
LIMIT 1;

-- name: insert_earnings
INSERT INTO earnings (
    symbol,
    announce_at,
    release_at,
    direction,
    size,
    leak_hint
) VALUES (
    :symbol,
    :announce_at,
    :release_at,
    :direction,
    :size,
    :leak_hint
);

-- name: prune_released
DELETE FROM earnings
WHERE released = 1 AND release_at < :before_ts;

-- name: list_jumps
SELECT
    symbol,
    release_at
FROM earnings
WHERE released = 0 AND release_at > :now AND release_at <= :until_ts;

-- name: get_upcoming
SELECT
    symbol,
    announce_at,
    release_at
FROM earnings
WHERE released = 0 AND announce_at <= :now
ORDER BY release_at
LIMIT 1;

-- name: list_to_announce
SELECT
    symbol,
    release_at
FROM earnings
WHERE released = 0 AND announced = 0 AND announce_at <= :now;

-- name: mark_announced
UPDATE earnings
SET announced = 1
WHERE symbol = :symbol AND release_at = :release_at;

-- name: list_release_due
SELECT
    symbol,
    announce_at,
    release_at,
    direction,
    size,
    announced,
    released
FROM earnings
WHERE released = 0 AND release_at <= :now
ORDER BY release_at;

-- name: mark_released
UPDATE earnings
SET released = 1
WHERE symbol = :symbol AND release_at = :release_at;

-- name: get_next_unreleased
SELECT
    symbol,
    direction,
    announce_at,
    release_at,
    leak_hint
FROM earnings
WHERE released = 0 AND release_at > :now
ORDER BY release_at
LIMIT 1;

-- name: has_memo
SELECT 1
FROM earnings_memos
WHERE
    symbol = :symbol
    AND release_at = :release_at
    AND guild_id = :guild_id
    AND user_id = :user_id;

-- name: insert_memo
INSERT INTO earnings_memos (
    symbol,
    release_at,
    guild_id,
    user_id,
    hint
) VALUES (
    :symbol,
    :release_at,
    :guild_id,
    :user_id,
    :hint
);

-- name: get_next_unreleased_key
SELECT
    symbol,
    release_at
FROM earnings
WHERE released = 0 AND release_at > :now
ORDER BY release_at
LIMIT 1;

-- name: count_shop_sold
SELECT COUNT(*)
FROM earnings_shop
WHERE
    symbol = :symbol
    AND release_at = :release_at
    AND guild_id = :guild_id;

-- name: has_shop_purchase
SELECT 1
FROM earnings_shop
WHERE
    symbol = :symbol
    AND release_at = :release_at
    AND guild_id = :guild_id
    AND user_id = :user_id;

-- name: insert_shop_purchase
INSERT INTO earnings_shop (
    symbol,
    release_at,
    guild_id,
    user_id,
    hint,
    price,
    ts
) VALUES (
    :symbol,
    :release_at,
    :guild_id,
    :user_id,
    :hint,
    :price,
    :ts
);
