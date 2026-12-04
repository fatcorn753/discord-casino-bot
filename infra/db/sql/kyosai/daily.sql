-- 毎日の配当と休眠口座の回収（kyosai_state / ledger / accounts 参照）

-- name: select_div_ts
SELECT div_ts
FROM kyosai_state
WHERE guild_id = ?;

-- name: upsert_div_ts
INSERT INTO kyosai_state (guild_id, div_ts) VALUES (?, ?)
ON CONFLICT (guild_id) DO UPDATE SET div_ts = excluded.div_ts;

-- name: set_div_ts
UPDATE kyosai_state
SET div_ts = ?
WHERE guild_id = ?;

-- name: add_paid
UPDATE kyosai_state
SET paid = paid + ?
WHERE guild_id = ?;

-- name: select_last_activity_ts
SELECT MAX(ts)
FROM ledger
WHERE
    guild_id = ? AND user_id = ?
    AND kind NOT IN ('kyosai_dividend', 'trust_interest', 'kyosai_excess_charge', 'gains_tax');

-- name: select_created_at
SELECT created_at
FROM accounts
WHERE guild_id = ? AND user_id = ?;
