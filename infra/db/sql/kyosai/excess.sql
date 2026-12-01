-- 超過損失の請求の記録（kyosai_state）

-- name: add_charged
INSERT INTO kyosai_state (guild_id, charged) VALUES (?, ?)
ON CONFLICT (guild_id) DO UPDATE SET charged = charged + excluded.charged;
