-- 共済の状態の表示用まとめ（kyosai_state）

-- name: get_state_summary
SELECT
    paid,
    charged,
    div_ts
FROM kyosai_state
WHERE guild_id = ?;
