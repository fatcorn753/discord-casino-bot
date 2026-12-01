-- 貸し借り（loans / loan_terms）と関連テーブルの参照

-- name: exists_overdue
SELECT 1
FROM loans
WHERE guild_id = ? AND borrower_id = ? AND status = 'overdue'
ORDER BY id
LIMIT 1;

-- name: count_overdue
SELECT COUNT(*)
FROM loans
WHERE guild_id = ? AND borrower_id = ? AND status = 'overdue';

-- name: count_status_by_borrower
SELECT
    status,
    COUNT(*) AS n
FROM loans
WHERE guild_id = ? AND borrower_id = ?
GROUP BY status;

-- name: sum_live_loans
SELECT
    COUNT(*) AS n,
    COALESCE(SUM(l.principal - MIN(COALESCE(t.paid, 0), l.principal)), 0) AS owed
FROM loans AS l
LEFT JOIN loan_terms AS t ON l.id = t.loan_id
WHERE l.guild_id = ? AND l.borrower_id = ? AND l.status IN ('active', 'overdue');

-- name: select_bankrupt_at
SELECT bankrupt_at
FROM teiai_bankruptcies
WHERE guild_id = ? AND user_id = ?;

-- name: select_games_played
SELECT games_played
FROM user_play_stats
WHERE guild_id = ? AND user_id = ?;

-- name: count_open_requests
SELECT COUNT(*)
FROM loans
WHERE guild_id = ? AND borrower_id = ? AND status = 'request';

-- name: count_open_offers
SELECT COUNT(*)
FROM loans
WHERE guild_id = ? AND lender_id = ? AND status = 'offer';

-- name: count_lender_active
SELECT COUNT(*)
FROM loans
WHERE guild_id = ? AND lender_id = ? AND status IN ('active', 'overdue');

-- name: insert_loan_request
INSERT INTO loans (guild_id, lender_id, borrower_id, principal, rate_tenths, term_days, status, created, offer_expires)
VALUES (?, NULL, ?, ?, ?, ?, 'request', ?, ?);

-- name: insert_loan_offer
INSERT INTO loans (guild_id, lender_id, borrower_id, principal, rate_tenths, term_days, status, created, offer_expires)
VALUES (?, ?, ?, ?, ?, ?, 'offer', ?, ?);

-- name: set_loan_status
UPDATE loans
SET status = ?
WHERE id = ?;

-- name: cancel_loan
UPDATE loans
SET status = 'cancelled'
WHERE id = ?;

-- name: activate_loan
UPDATE loans
SET status = 'active'
WHERE id = ?;

-- name: activate_loan_with_lender
UPDATE loans
SET status = 'active', lender_id = ?
WHERE id = ?;

-- name: insert_loan_terms
INSERT INTO loan_terms (loan_id, accepted_at, due, paid, reminded) VALUES (?, ?, ?, 0, 0);

-- name: set_terms_paid
UPDATE loan_terms
SET paid = ?
WHERE loan_id = ?;

-- name: mark_reminded
UPDATE loan_terms
SET reminded = 1
WHERE loan_id = ?;

-- name: get_loan
SELECT
    l.id,
    l.guild_id,
    l.borrower_id,
    l.principal,
    l.rate_tenths,
    l.term_days,
    l.status,
    l.created,
    l.offer_expires,
    t.accepted_at,
    t.due,
    COALESCE(l.lender_id, 0) AS lender_id,
    COALESCE(t.paid, 0) AS paid,
    COALESCE(t.reminded, 0) AS reminded,
    COALESCE(p.channel_id, 0) AS channel_id,
    COALESCE(p.message_id, 0) AS message_id
FROM loans AS l
LEFT JOIN loan_terms AS t ON l.id = t.loan_id
LEFT JOIN discord_posts AS p ON p.entity_type = 'loan' AND l.id = p.entity_id
WHERE l.id = ? AND l.guild_id = ?;

-- name: list_borrower_active
SELECT
    l.id,
    l.guild_id,
    l.borrower_id,
    l.principal,
    l.rate_tenths,
    l.term_days,
    l.status,
    l.created,
    l.offer_expires,
    t.accepted_at,
    t.due,
    COALESCE(l.lender_id, 0) AS lender_id,
    COALESCE(t.paid, 0) AS paid,
    COALESCE(t.reminded, 0) AS reminded,
    COALESCE(p.channel_id, 0) AS channel_id,
    COALESCE(p.message_id, 0) AS message_id
FROM loans AS l
LEFT JOIN loan_terms AS t ON l.id = t.loan_id
LEFT JOIN discord_posts AS p ON p.entity_type = 'loan' AND l.id = p.entity_id
WHERE l.guild_id = ? AND l.borrower_id = ? AND l.status IN ('active', 'overdue')
ORDER BY l.id;

-- name: list_lender_active
SELECT
    l.id,
    l.guild_id,
    l.borrower_id,
    l.principal,
    l.rate_tenths,
    l.term_days,
    l.status,
    l.created,
    l.offer_expires,
    t.accepted_at,
    t.due,
    COALESCE(l.lender_id, 0) AS lender_id,
    COALESCE(t.paid, 0) AS paid,
    COALESCE(t.reminded, 0) AS reminded,
    COALESCE(p.channel_id, 0) AS channel_id,
    COALESCE(p.message_id, 0) AS message_id
FROM loans AS l
LEFT JOIN loan_terms AS t ON l.id = t.loan_id
LEFT JOIN discord_posts AS p ON p.entity_type = 'loan' AND l.id = p.entity_id
WHERE l.guild_id = ? AND l.lender_id = ? AND l.status IN ('active', 'overdue')
ORDER BY l.id;

-- name: list_overdue
SELECT
    l.id,
    l.guild_id,
    l.borrower_id,
    l.principal,
    l.rate_tenths,
    l.term_days,
    l.status,
    l.created,
    l.offer_expires,
    t.accepted_at,
    t.due,
    COALESCE(l.lender_id, 0) AS lender_id,
    COALESCE(t.paid, 0) AS paid,
    COALESCE(t.reminded, 0) AS reminded,
    COALESCE(p.channel_id, 0) AS channel_id,
    COALESCE(p.message_id, 0) AS message_id
FROM loans AS l
LEFT JOIN loan_terms AS t ON l.id = t.loan_id
LEFT JOIN discord_posts AS p ON p.entity_type = 'loan' AND l.id = p.entity_id
WHERE l.guild_id = ? AND l.borrower_id = ? AND l.status = 'overdue'
ORDER BY l.id;

-- name: list_due_active
SELECT
    l.id,
    l.guild_id,
    l.borrower_id,
    l.principal,
    l.rate_tenths,
    l.term_days,
    l.status,
    l.created,
    l.offer_expires,
    t.accepted_at,
    t.due,
    COALESCE(l.lender_id, 0) AS lender_id,
    COALESCE(t.paid, 0) AS paid,
    COALESCE(t.reminded, 0) AS reminded,
    COALESCE(p.channel_id, 0) AS channel_id,
    COALESCE(p.message_id, 0) AS message_id
FROM loans AS l
LEFT JOIN loan_terms AS t ON l.id = t.loan_id
LEFT JOIN discord_posts AS p ON p.entity_type = 'loan' AND l.id = p.entity_id
WHERE l.guild_id = ? AND l.status = 'active' AND t.due <= ?
ORDER BY l.id;

-- name: list_due_soon
SELECT
    l.id,
    l.guild_id,
    l.borrower_id,
    l.principal,
    l.rate_tenths,
    l.term_days,
    l.status,
    l.created,
    l.offer_expires,
    t.accepted_at,
    t.due,
    COALESCE(l.lender_id, 0) AS lender_id,
    COALESCE(t.paid, 0) AS paid,
    COALESCE(t.reminded, 0) AS reminded,
    COALESCE(p.channel_id, 0) AS channel_id,
    COALESCE(p.message_id, 0) AS message_id
FROM loans AS l
LEFT JOIN loan_terms AS t ON l.id = t.loan_id
LEFT JOIN discord_posts AS p ON p.entity_type = 'loan' AND l.id = p.entity_id
WHERE l.guild_id = ? AND l.status = 'active' AND COALESCE(t.reminded, 0) = 0 AND t.due > ? AND t.due <= ?;

-- name: list_expiring_offers
SELECT
    l.id,
    l.guild_id,
    l.borrower_id,
    l.principal,
    l.rate_tenths,
    l.term_days,
    l.status,
    l.created,
    l.offer_expires,
    t.accepted_at,
    t.due,
    COALESCE(l.lender_id, 0) AS lender_id,
    COALESCE(t.paid, 0) AS paid,
    COALESCE(t.reminded, 0) AS reminded,
    COALESCE(p.channel_id, 0) AS channel_id,
    COALESCE(p.message_id, 0) AS message_id
FROM loans AS l
LEFT JOIN loan_terms AS t ON l.id = t.loan_id
LEFT JOIN discord_posts AS p ON p.entity_type = 'loan' AND l.id = p.entity_id
WHERE l.guild_id = ? AND l.status IN ('offer', 'request') AND l.offer_expires <= ?;

-- name: list_user_open_loans
SELECT
    l.id,
    l.guild_id,
    l.borrower_id,
    l.principal,
    l.rate_tenths,
    l.term_days,
    l.status,
    l.created,
    l.offer_expires,
    t.accepted_at,
    t.due,
    COALESCE(l.lender_id, 0) AS lender_id,
    COALESCE(t.paid, 0) AS paid,
    COALESCE(t.reminded, 0) AS reminded,
    COALESCE(p.channel_id, 0) AS channel_id,
    COALESCE(p.message_id, 0) AS message_id
FROM loans AS l
LEFT JOIN loan_terms AS t ON l.id = t.loan_id
LEFT JOIN discord_posts AS p ON p.entity_type = 'loan' AND l.id = p.entity_id
WHERE
    l.guild_id = ? AND (l.borrower_id = ? OR l.lender_id = ?)
    AND l.status IN ('offer', 'request', 'active', 'overdue')
ORDER BY l.id;
