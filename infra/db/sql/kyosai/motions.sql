-- 動議と投票（kyosai_motions / kyosai_votes / discord_posts 参照）

-- name: list_open_motions
SELECT
    m.id,
    m.guild_id,
    m.proposer,
    m.premium,
    m.created,
    m.closes,
    m.status,
    m.yes,
    m."no",
    COALESCE(p.channel_id, 0) AS channel_id,
    COALESCE(p.message_id, 0) AS message_id
FROM kyosai_motions AS m
LEFT JOIN discord_posts AS p ON p.entity_type = 'kyosai_motion' AND m.id = p.entity_id
WHERE m.guild_id = ? AND m.status = 'open'
ORDER BY m.closes, m.id;

-- name: get_motion
SELECT
    m.id,
    m.guild_id,
    m.proposer,
    m.premium,
    m.created,
    m.closes,
    m.status,
    m.yes,
    m."no",
    COALESCE(p.channel_id, 0) AS channel_id,
    COALESCE(p.message_id, 0) AS message_id
FROM kyosai_motions AS m
LEFT JOIN discord_posts AS p ON p.entity_type = 'kyosai_motion' AND m.id = p.entity_id
WHERE m.id = ? AND m.guild_id = ?;

-- name: select_last_motion_created
SELECT MAX(created)
FROM kyosai_motions
WHERE guild_id = ? AND proposer = ?;

-- name: motion_exists
SELECT 1
FROM kyosai_motions
WHERE id = ? AND guild_id = ?;

-- name: insert_motion
INSERT INTO kyosai_motions (guild_id, proposer, premium, created, closes) VALUES (?, ?, ?, ?, ?);

-- name: insert_proposer_vote
INSERT INTO kyosai_votes (motion_id, user_id, yes) VALUES (?, ?, 1);

-- name: upsert_vote
INSERT INTO kyosai_votes (motion_id, user_id, yes) VALUES (?, ?, ?)
ON CONFLICT (motion_id, user_id) DO UPDATE SET yes = excluded.yes;

-- name: list_votes
SELECT
    user_id,
    yes
FROM kyosai_votes
WHERE motion_id = ?;

-- name: close_motion
UPDATE kyosai_motions
SET status = ?, yes = ?, "no" = ?
WHERE id = ?;
