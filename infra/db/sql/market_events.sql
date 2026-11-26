-- 市場イベント（ボラティリティ予告）

-- name: list_recent
SELECT
    symbol,
    announce_ts,
    start_ts,
    end_ts,
    factor
FROM market_events
WHERE end_ts >= :min_end_ts
ORDER BY start_ts;

-- name: prune_old
DELETE FROM market_events
WHERE end_ts < :before_ts;

-- name: exists_recent
SELECT 1
FROM market_events
WHERE end_ts >= :min_end_ts
ORDER BY start_ts
LIMIT 1;

-- name: insert_event
INSERT INTO market_events (
    symbol,
    announce_ts,
    start_ts,
    end_ts,
    factor
) VALUES (
    :symbol,
    :announce_ts,
    :start_ts,
    :end_ts,
    :factor
);
