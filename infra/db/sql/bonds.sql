-- 債券（bonds / bond_default_checks）

-- name: insert_bond
INSERT INTO bonds (guild_id, user_id, kind, principal, due, ts, rate, face_value)
VALUES (?, ?, ?, ?, ?, ?, ?, ?);

-- name: sum_active_principal_by_user
SELECT
    user_id,
    SUM(principal) AS p
FROM bonds
WHERE guild_id = ? AND status = 'active'
GROUP BY user_id;

-- name: list_bonds
SELECT
    b.id,
    b.guild_id,
    b.user_id,
    b.kind,
    b.principal,
    b.due,
    b.status,
    b.paid,
    b.ts,
    c.checked_at AS checked,
    b.rate,
    b.face_value
FROM bonds AS b
LEFT JOIN bond_default_checks AS c ON b.id = c.bond_id
WHERE b.guild_id = ? AND b.user_id = ?
ORDER BY b.id;

-- name: list_active_bonds
SELECT
    b.id,
    b.guild_id,
    b.user_id,
    b.kind,
    b.principal,
    b.due,
    b.status,
    b.paid,
    b.ts,
    c.checked_at AS checked,
    b.rate,
    b.face_value
FROM bonds AS b
LEFT JOIN bond_default_checks AS c ON b.id = c.bond_id
WHERE b.guild_id = ? AND b.status = 'active'
ORDER BY b.id;

-- name: mark_defaulted
UPDATE bonds
SET status = 'defaulted', paid = 0
WHERE id = ?;

-- name: upsert_default_check
INSERT INTO bond_default_checks (bond_id, checked_at) VALUES (?, ?)
ON CONFLICT (bond_id) DO UPDATE SET checked_at = excluded.checked_at;

-- name: mark_paid
UPDATE bonds
SET status = 'paid', paid = ?
WHERE id = ?;

-- name: mark_cancelled
UPDATE bonds
SET status = 'cancelled', paid = ?
WHERE id = ?;

-- name: get_active_bond_kind_principal
SELECT
    kind,
    principal
FROM bonds
WHERE id = ? AND guild_id = ? AND user_id = ? AND status = 'active';

-- name: get_active_bond_principal
SELECT principal
FROM bonds
WHERE id = ? AND guild_id = ? AND user_id = ? AND status = 'active';

-- name: get_active_bond_row
SELECT
    id,
    guild_id,
    user_id,
    kind,
    principal,
    due,
    status,
    paid,
    ts,
    rate,
    face_value
FROM bonds
WHERE id = ? AND guild_id = ? AND user_id = ? AND status = 'active';

-- name: list_active_bond_ids
SELECT
    id,
    kind,
    principal
FROM bonds
WHERE guild_id = ? AND user_id = ? AND status = 'active'
ORDER BY id;
