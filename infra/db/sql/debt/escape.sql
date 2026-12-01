-- 海外逃亡（teiai_escapes）

-- name: select_escape_tries
SELECT tries
FROM teiai_escapes
WHERE guild_id = ? AND user_id = ?;

-- name: get_escape_row
SELECT
    last_attempt_at,
    tries
FROM teiai_escapes
WHERE guild_id = ? AND user_id = ?;

-- name: upsert_escape_attempt
INSERT INTO teiai_escapes (guild_id, user_id, last_attempt_at, tries) VALUES (?, ?, ?, 1)
ON CONFLICT (guild_id, user_id) DO UPDATE SET
    last_attempt_at = excluded.last_attempt_at,
    tries = teiai_escapes.tries + 1;
