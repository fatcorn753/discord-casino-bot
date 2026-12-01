-- 帝愛物産の買取プールと日次買取枠（teiai_house / teiai_house_grants）

-- name: add_house_income
INSERT INTO teiai_house (guild_id, balance, skimmed) VALUES (?, ?, ?)
ON CONFLICT (guild_id) DO UPDATE SET
    balance = balance + excluded.balance,
    skimmed = skimmed + excluded.skimmed;

-- name: add_house_receive
INSERT INTO teiai_house (guild_id, balance, skimmed) VALUES (?, ?, 0)
ON CONFLICT (guild_id) DO UPDATE SET balance = balance + excluded.balance;

-- name: select_house_balance
SELECT balance
FROM teiai_house
WHERE guild_id = ?;

-- name: pay_house
UPDATE teiai_house
SET balance = balance - ?
WHERE guild_id = ?;

-- name: select_grant_used
SELECT used
FROM teiai_house_grants
WHERE guild_id = ? AND day = ?;

-- name: ensure_house
INSERT OR IGNORE INTO teiai_house (guild_id) VALUES (?);

-- name: add_grant_used
INSERT INTO teiai_house_grants (guild_id, day, used) VALUES (?, ?, ?)
ON CONFLICT (guild_id, day) DO UPDATE SET used = used + excluded.used;

-- name: get_house_account
SELECT
    balance,
    skimmed
FROM teiai_house
WHERE guild_id = ?;
