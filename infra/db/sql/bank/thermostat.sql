-- サーモスタット（熱浴）の内部状態（teiai_thermostat）

-- name: get_thermo_state
SELECT
    load,
    capacity,
    ts
FROM teiai_thermostat
WHERE guild_id = ?;

-- name: upsert_thermo_state
INSERT INTO teiai_thermostat (guild_id, load, capacity, ts, burned, bailed)
VALUES (?, ?, ?, ?, ?, ?)
ON CONFLICT (guild_id) DO UPDATE SET
    load = excluded.load,
    capacity = excluded.capacity,
    ts = excluded.ts,
    burned = burned + excluded.burned,
    bailed = bailed + excluded.bailed;
