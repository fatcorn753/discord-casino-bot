-- 準備率・引当金ロック・銀行状態の表示（bonds / teiai_debts / teiai_grace / cds / teiai_thermostat / teiai_trust 参照）

-- name: sum_active_bond_principal
SELECT COALESCE(SUM(principal), 0)
FROM bonds
WHERE guild_id = ? AND status = 'active';

-- name: list_debtors_with_grace
SELECT
    d.user_id,
    d.debt,
    g.grace_until
FROM teiai_debts AS d
LEFT JOIN teiai_grace AS g ON d.guild_id = g.guild_id AND d.user_id = g.user_id
WHERE d.guild_id = ? AND d.debt > 0;

-- name: sum_cds_claims
SELECT COALESCE(SUM(stake * odds), 0)
FROM cds
WHERE guild_id = ? AND target_id = ? AND buyer_id != target_id AND status = 'active';

-- name: select_thermo_totals
SELECT
    burned,
    bailed
FROM teiai_thermostat
WHERE guild_id = ?;

-- name: select_trust_totals
SELECT
    paid,
    excess_unpaid
FROM teiai_trust
WHERE guild_id = ?;
