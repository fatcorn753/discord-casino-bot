-- パチンコのテレメトリ記録と統計集計（pachinko_sets / pachinko_spins）

-- name: insert_set
INSERT INTO pachinko_sets (
    guild_id,
    user_id,
    ts,
    bet,
    balls,
    starts,
    hits,
    chains,
    chain_max,
    mult
) VALUES (
    :guild_id,
    :user_id,
    :ts,
    :bet,
    :balls,
    :starts,
    :hits,
    :chains,
    :chain_max,
    :mult
);

-- name: insert_spin
INSERT INTO pachinko_spins (
    guild_id,
    user_id,
    ts,
    omen,
    tier,
    hit
) VALUES (
    :guild_id,
    :user_id,
    :ts,
    :omen,
    :tier,
    :hit
);

-- name: stats_by_omen
SELECT
    omen AS k,
    COUNT(*) AS n,
    SUM(hit) AS h
FROM pachinko_spins
WHERE (:guild_id IS NULL OR guild_id = :guild_id) AND ts >= :since
GROUP BY omen;

-- name: stats_by_tier
SELECT
    tier AS k,
    COUNT(*) AS n,
    SUM(hit) AS h
FROM pachinko_spins
WHERE (:guild_id IS NULL OR guild_id = :guild_id) AND ts >= :since
GROUP BY tier;

-- name: stats_sets
SELECT
    COUNT(*) AS set_count,
    COALESCE(SUM(mult > 0), 0) AS win_sets,
    COALESCE(SUM(bet), 0) AS bet_total,
    COALESCE(SUM(bet * mult), 0) AS payout_total,
    COALESCE(SUM(balls), 0) AS balls_total,
    COALESCE(SUM(starts), 0) AS starts_total,
    COALESCE(MAX(chain_max), 0) AS max_chain
FROM pachinko_sets
WHERE (:guild_id IS NULL OR guild_id = :guild_id) AND ts >= :since;

-- name: stats_spins
SELECT
    COUNT(*) AS spin_count,
    COALESCE(SUM(hit), 0) AS hit_count
FROM pachinko_spins
WHERE (:guild_id IS NULL OR guild_id = :guild_id) AND ts >= :since;
