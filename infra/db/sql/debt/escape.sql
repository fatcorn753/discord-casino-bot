-- 海外逃亡（teiai_escapes）

-- name: get_escape_row
SELECT
    last_attempt_at,
    tries,
    recovery_left,
    unlock_at,
    katagi_since
FROM teiai_escapes
WHERE guild_id = ? AND user_id = ?;

-- name: update_escape_recovery
UPDATE teiai_escapes
SET
    recovery_left = ?,
    unlock_at = ?,
    katagi_since = ?
WHERE guild_id = ? AND user_id = ?;

-- name: upsert_escape_attempt
INSERT INTO teiai_escapes (
    guild_id, user_id, last_attempt_at, tries, recovery_left, unlock_at, katagi_since
) VALUES (?, ?, ?, 1, ?, ?, ?)
ON CONFLICT (guild_id, user_id) DO UPDATE SET
    last_attempt_at = excluded.last_attempt_at,
    tries = teiai_escapes.tries + 1,
    recovery_left = excluded.recovery_left,
    unlock_at = excluded.unlock_at,
    katagi_since = excluded.katagi_since;

-- name: last_transfer_out_ts
SELECT MAX(ts)
FROM ledger
WHERE guild_id = ? AND user_id = ? AND kind = 'transfer_out';

-- name: delete_escape
DELETE FROM teiai_escapes
WHERE guild_id = ? AND user_id = ?;
