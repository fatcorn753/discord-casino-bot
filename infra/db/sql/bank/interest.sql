-- 無リスク金利の遷移・信託利息の支払い（teiai_trust）

-- name: select_rf
SELECT rf
FROM teiai_trust
WHERE guild_id = ?;

-- name: select_global_rf
SELECT AVG(rf)
FROM teiai_trust
WHERE rf > 0;

-- name: select_rf_ts
SELECT
    rf,
    rf_ts
FROM teiai_trust
WHERE guild_id = ?;

-- name: upsert_rf
INSERT INTO teiai_trust (guild_id, rf, rf_ts) VALUES (?, ?, ?)
ON CONFLICT (guild_id) DO UPDATE SET rf = excluded.rf, rf_ts = excluded.rf_ts;

-- name: select_trust_accrual
SELECT
    trust_ts,
    accrued
FROM teiai_trust
WHERE guild_id = ?;

-- name: upsert_trust_ts
INSERT INTO teiai_trust (guild_id, trust_ts) VALUES (?, ?)
ON CONFLICT (guild_id) DO UPDATE SET trust_ts = excluded.trust_ts;

-- name: upsert_trust_accrual
INSERT INTO teiai_trust (guild_id, trust_ts, accrued, paid) VALUES (?, ?, ?, ?)
ON CONFLICT (guild_id) DO UPDATE SET
    trust_ts = excluded.trust_ts,
    accrued = excluded.accrued,
    paid = paid + excluded.paid;
