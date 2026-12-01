-- 配信パネル・勝負・賭け（streams / stream_voice_channels / stream_rounds / stream_bets）

-- name: get_active_round
SELECT
    stream_id,
    round_no,
    label,
    status,
    created
FROM stream_rounds
WHERE stream_id = :stream_id AND status IN ('open', 'locked')
ORDER BY round_no DESC
LIMIT 1;

-- name: round_bet_sums
SELECT
    COALESCE(SUM(CASE WHEN side = 'win' THEN amount END), 0) AS w,
    COALESCE(SUM(CASE WHEN side = 'lose' THEN amount END), 0) AS l,
    COUNT(*) AS n
FROM stream_bets
WHERE stream_id = :stream_id AND round_no = :round_no;

-- name: get_stream
SELECT
    s.id,
    s.guild_id,
    s.streamer,
    s.title,
    s.url,
    s.started,
    s.ends,
    s.tips,
    s.tip_count,
    s.status,
    COALESCE(p.channel_id, 0) AS channel_id,
    COALESCE(p.message_id, 0) AS message_id,
    COALESCE(vc.voice_channel_id, 0) AS voice_channel_id,
    COALESCE(vc.created_vc, 0) AS created_vc
FROM streams AS s
LEFT JOIN discord_posts AS p
    ON s.id = p.entity_id AND p.entity_type = 'stream'
LEFT JOIN stream_voice_channels AS vc
    ON s.id = vc.stream_id
WHERE s.guild_id = :guild_id AND s.id = :stream_id;

-- name: get_live_of_streamer
SELECT
    s.id,
    s.guild_id,
    s.streamer,
    s.title,
    s.url,
    s.started,
    s.ends,
    s.tips,
    s.tip_count,
    s.status,
    COALESCE(p.channel_id, 0) AS channel_id,
    COALESCE(p.message_id, 0) AS message_id,
    COALESCE(vc.voice_channel_id, 0) AS voice_channel_id,
    COALESCE(vc.created_vc, 0) AS created_vc
FROM streams AS s
LEFT JOIN discord_posts AS p
    ON s.id = p.entity_id AND p.entity_type = 'stream'
LEFT JOIN stream_voice_channels AS vc
    ON s.id = vc.stream_id
WHERE s.guild_id = :guild_id AND s.id = :stream_id AND s.streamer = :streamer AND s.status = 'live';

-- name: exists_live_streamer
SELECT 1
FROM streams
WHERE guild_id = :guild_id AND streamer = :streamer AND status = 'live';

-- name: insert_stream
INSERT INTO streams (
    guild_id,
    streamer,
    title,
    url,
    started,
    ends
) VALUES (
    :guild_id,
    :streamer,
    :title,
    :url,
    :started,
    :ends
);

-- name: exists_stream_in_guild
SELECT 1
FROM streams
WHERE id = :stream_id AND guild_id = :guild_id;

-- name: delete_voice_channel
DELETE FROM stream_voice_channels
WHERE stream_id = :stream_id;

-- name: upsert_voice_channel
INSERT INTO stream_voice_channels (
    stream_id,
    voice_channel_id,
    created_vc
) VALUES (
    :stream_id,
    :voice_channel_id,
    :created_vc
)
ON CONFLICT (stream_id) DO UPDATE SET
    voice_channel_id = excluded.voice_channel_id,
    created_vc = excluded.created_vc;

-- name: add_tip
UPDATE streams
SET
    tips = tips + :amount,
    tip_count = tip_count + 1
WHERE guild_id = :guild_id AND id = :stream_id;

-- name: next_round_no
SELECT COALESCE(MAX(round_no), 0) + 1
FROM stream_rounds
WHERE stream_id = :stream_id;

-- name: insert_round
INSERT INTO stream_rounds (
    stream_id,
    round_no,
    label,
    created
) VALUES (
    :stream_id,
    :round_no,
    :label,
    :created
);

-- name: lock_round
UPDATE stream_rounds
SET status = 'locked'
WHERE stream_id = :stream_id AND round_no = :round_no;

-- name: get_live_stream_header
SELECT
    id,
    streamer
FROM streams
WHERE guild_id = :guild_id AND id = :stream_id AND status = 'live';

-- name: get_user_bet
SELECT
    side,
    amount
FROM stream_bets
WHERE stream_id = :stream_id AND round_no = :round_no AND user_id = :user_id;

-- name: upsert_bet
INSERT INTO stream_bets (
    stream_id,
    round_no,
    user_id,
    side,
    amount
) VALUES (
    :stream_id,
    :round_no,
    :user_id,
    :side,
    :amount
)
ON CONFLICT (stream_id, round_no, user_id) DO UPDATE SET
    amount = stream_bets.amount + excluded.amount;

-- name: list_round_bets
SELECT
    user_id,
    side,
    amount
FROM stream_bets
WHERE stream_id = :stream_id AND round_no = :round_no;

-- name: settle_round
UPDATE stream_rounds
SET
    status = :status,
    settled = :settled
WHERE stream_id = :stream_id AND round_no = :round_no;

-- name: end_stream
UPDATE streams
SET
    status = 'ended',
    ends = :ends
WHERE id = :stream_id;

-- name: list_due_streams
SELECT id
FROM streams
WHERE guild_id = :guild_id AND status = 'live' AND ends <= :now;
