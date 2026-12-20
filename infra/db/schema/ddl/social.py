"""個人間融資・P2P市場・クイズ・抽選・投票・配信の DDL。"""

import random


def new_quiz_order(count: int = 4) -> list[int]:
    """クイズの選択肢の表示順（添字を並べ替えたもの）。登録時に1回だけ決めて固定する。"""
    order = list(range(count))
    random.SystemRandom().shuffle(order)
    return order


LOANS_DDL = """
    CREATE TABLE IF NOT EXISTS loans (              -- 個人間融資（募集時は lender_id が NULL）
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id      INTEGER NOT NULL,
        lender_id     INTEGER CHECK (lender_id IS NULL OR lender_id > 0),
        borrower_id   INTEGER NOT NULL CHECK (borrower_id > 0),
        principal     INTEGER NOT NULL CHECK (principal > 0),
        rate_tenths   INTEGER NOT NULL CHECK (rate_tenths >= 0),
        term_days     INTEGER NOT NULL CHECK (term_days > 0),
        status        TEXT    NOT NULL CHECK (
            status IN ('request', 'offer', 'active', 'overdue', 'repaid', 'declined', 'cancelled', 'expired', 'discharged')
        ),
        created       REAL    NOT NULL,
        offer_expires REAL    NOT NULL
    )"""

LOAN_TERMS_DDL = """
    CREATE TABLE IF NOT EXISTS loan_terms (         -- 成立済み貸付の約定期間・返済額・通知状態
        loan_id     INTEGER PRIMARY KEY,
        accepted_at REAL    NOT NULL,
        due         REAL    NOT NULL,
        paid        INTEGER NOT NULL DEFAULT 0 CHECK (paid >= 0),
        reminded    INTEGER NOT NULL DEFAULT 0 CHECK (reminded IN (0, 1)),
        FOREIGN KEY (loan_id) REFERENCES loans (id) ON DELETE CASCADE
    )"""

LOANS_INDEX_DDL = """
    CREATE INDEX IF NOT EXISTS idx_loans ON loans (guild_id, borrower_id, status)"""


MARKET_LISTINGS_DDL = """
    CREATE TABLE IF NOT EXISTS market_listings (   -- P2P 市場の出品コア（帝愛出品時は seller_id が NULL）
        id        INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id  INTEGER NOT NULL,
        seller_id INTEGER CHECK (seller_id IS NULL OR seller_id > 0),
        kind      TEXT    NOT NULL CHECK (kind IN ('item', 'horse')),
        ref       TEXT    NOT NULL,
        qty       INTEGER NOT NULL DEFAULT 1 CHECK (qty > 0),
        mode      TEXT    NOT NULL CHECK (mode IN ('fixed', 'auction')),
        price     INTEGER NOT NULL CHECK (price > 0),
        created   REAL    NOT NULL,
        end_at    REAL    NOT NULL,
        status    TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'sold', 'cancelled', 'expired'))
    )"""

MARKET_AUCTION_BIDS_DDL = """
    CREATE TABLE IF NOT EXISTS market_auction_bids ( -- 進行中・終了直前の競りにおける最高入札（預かり中）
        listing_id INTEGER PRIMARY KEY,
        bidder_id  INTEGER NOT NULL CHECK (bidder_id > 0),
        amount     INTEGER NOT NULL CHECK (amount > 0),
        FOREIGN KEY (listing_id) REFERENCES market_listings (id) ON DELETE CASCADE
    )"""

MARKET_AUCTION_BIDS_BIDDER_INDEX_DDL = """
    CREATE INDEX IF NOT EXISTS idx_market_auction_bids_bidder ON market_auction_bids (bidder_id)"""

MARKET_CLOSURES_DDL = """
    CREATE TABLE IF NOT EXISTS market_closures (   -- 終了した出品の決済・終了時刻（キャンセル・期限切れは buyer_id NULL）
        listing_id INTEGER PRIMARY KEY,
        closed_at  REAL    NOT NULL,
        buyer_id   INTEGER CHECK (buyer_id IS NULL OR buyer_id > 0),
        sold_price INTEGER NOT NULL DEFAULT 0 CHECK (sold_price >= 0),
        FOREIGN KEY (listing_id) REFERENCES market_listings (id) ON DELETE CASCADE
    )"""

MARKET_LISTINGS_INDEX_DDL = """
    CREATE INDEX IF NOT EXISTS market_listings_active ON market_listings (guild_id, status, end_at)"""


QUIZ_QUESTIONS_DDL = """
    CREATE TABLE IF NOT EXISTS quiz_questions (     -- クイズ問題本体（選択肢は quiz_choices、ユーザー出題情報は quiz_user_submissions）
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        question     TEXT    NOT NULL,
        explanation  TEXT    NOT NULL DEFAULT '',
        creator_name TEXT    NOT NULL DEFAULT '',
        msg_right    TEXT    NOT NULL DEFAULT '',
        msg_wrong    TEXT    NOT NULL DEFAULT '',
        reward       INTEGER NOT NULL,
        expires      REAL,
        created      REAL    NOT NULL
    )"""

QUIZ_CHOICES_DDL = """
    CREATE TABLE IF NOT EXISTS quiz_choices (       -- クイズ選択肢（choice_idx=0 が正解、display_pos が固定表示順）
        question_id INTEGER NOT NULL,
        choice_idx  INTEGER NOT NULL CHECK (choice_idx >= 0),
        label       TEXT    NOT NULL,
        display_pos INTEGER NOT NULL CHECK (display_pos >= 0),
        PRIMARY KEY (question_id, choice_idx),
        UNIQUE (question_id, display_pos),
        FOREIGN KEY (question_id) REFERENCES quiz_questions (id) ON DELETE CASCADE
    )"""

QUIZ_USER_SUBMISSIONS_DDL = """
    CREATE TABLE IF NOT EXISTS quiz_user_submissions ( -- ユーザー投稿クイズのサーバー・出題者・精算状態
        question_id INTEGER PRIMARY KEY,
        guild_id    INTEGER NOT NULL DEFAULT 0,
        author_id   INTEGER NOT NULL CHECK (author_id > 0),
        settled     INTEGER NOT NULL DEFAULT 0 CHECK (settled IN (0, 1)),
        earned      INTEGER NOT NULL DEFAULT 0 CHECK (earned >= 0),
        FOREIGN KEY (question_id) REFERENCES quiz_questions (id) ON DELETE CASCADE
    )"""

QUIZ_USER_SUBMISSIONS_INDEX_DDL = """
    CREATE INDEX IF NOT EXISTS idx_quiz_user_submissions_guild_author ON quiz_user_submissions (guild_id, author_id, settled)"""

QUIZ_ANSWERS_DDL = """
    CREATE TABLE IF NOT EXISTS quiz_answers (       -- 回答（1問につき1人1回。サーバーごとに別の口座なので guild_id も持つ）
        question_id INTEGER NOT NULL,
        guild_id    INTEGER NOT NULL,
        user_id     INTEGER NOT NULL,
        correct     INTEGER NOT NULL CHECK (correct IN (0, 1)),
        ts          REAL    NOT NULL,
        counted     INTEGER NOT NULL DEFAULT 1 CHECK (counted IN (0, 1)),   -- 出題者の報酬に数えるか。ゲームを3回遊んでいない人の回答は 0（複数アカウントで稼ぐのを防ぐ）
        PRIMARY KEY (question_id, guild_id, user_id),
        FOREIGN KEY (question_id) REFERENCES quiz_questions (id) ON DELETE CASCADE
    )"""


RAFFLE_DDL = """
    CREATE TABLE IF NOT EXISTS raffle (             -- 抽選（持ち主が開催。1サーバーに募集中は1つだけ）
        id       INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id INTEGER NOT NULL,
        host_id  INTEGER NOT NULL,
        fee      INTEGER NOT NULL,
        closes   REAL    NOT NULL,
        status   TEXT    NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'done', 'cancelled')),
        kind     TEXT    NOT NULL DEFAULT 'lottery' CHECK (kind IN ('lottery', 'bingo'))  -- v12: くじ / ビンゴ
    )"""

RAFFLE_ENTRIES_DDL = """
    CREATE TABLE IF NOT EXISTS raffle_entries (     -- 抽選の参加者。参加費は締切まで預かる
        raffle_id INTEGER NOT NULL,
        user_id   INTEGER NOT NULL,
        card      TEXT,                       -- v12: ビンゴのカード（25 個の数を JSON。中央は 0）。くじでは NULL
        PRIMARY KEY (raffle_id, user_id),
        FOREIGN KEY (raffle_id) REFERENCES raffle (id) ON DELETE CASCADE
    )"""


POLLS_DDL = """
    CREATE TABLE IF NOT EXISTS polls (             -- 投票（/投票。誰でも作れる賛成・反対の二択）
        id       INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id INTEGER NOT NULL,
        creator  INTEGER NOT NULL,
        title    TEXT    NOT NULL,
        closes   REAL    NOT NULL,
        adj_yes  INTEGER NOT NULL DEFAULT 0,
        adj_no   INTEGER NOT NULL DEFAULT 0,
        rigs     INTEGER NOT NULL DEFAULT 0 CHECK (rigs >= 0),
        status   TEXT    NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed'))
    )"""

POLL_VOTES_DDL = """
    CREATE TABLE IF NOT EXISTS poll_votes (        -- 投票の票（1人1票。あとから変えられる）
        poll_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        yes     INTEGER NOT NULL CHECK (yes IN (0, 1)),
        PRIMARY KEY (poll_id, user_id),
        FOREIGN KEY (poll_id) REFERENCES polls (id) ON DELETE CASCADE
    )"""


STREAMS_DDL = """
    CREATE TABLE IF NOT EXISTS streams (           -- 配信（/配信。UI・VC 情報は子表へ分離）
        id        INTEGER PRIMARY KEY AUTOINCREMENT,
        guild_id  INTEGER NOT NULL,
        streamer  INTEGER NOT NULL,
        title     TEXT    NOT NULL,
        url       TEXT    NOT NULL DEFAULT '',
        started   REAL    NOT NULL,
        ends      REAL    NOT NULL,
        tips      INTEGER NOT NULL DEFAULT 0 CHECK (tips >= 0),
        tip_count INTEGER NOT NULL DEFAULT 0 CHECK (tip_count >= 0),
        status    TEXT    NOT NULL DEFAULT 'live' CHECK (status IN ('live', 'ended'))
    )"""


STREAM_ROUNDS_DDL = """
    CREATE TABLE IF NOT EXISTS stream_rounds (     -- 配信の勝負（勝敗の賭けの1回分）
        stream_id INTEGER NOT NULL,
        round_no  INTEGER NOT NULL CHECK (round_no >= 1),
        label     TEXT    NOT NULL,
        status    TEXT    NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'locked', 'win', 'lose', 'void')), -- open / locked / win / lose / void
        created   REAL    NOT NULL,
        settled   REAL    NOT NULL DEFAULT 0,
        PRIMARY KEY (stream_id, round_no),
        FOREIGN KEY (stream_id) REFERENCES streams (id) ON DELETE CASCADE
    )"""


STREAM_BETS_DDL = """
    CREATE TABLE IF NOT EXISTS stream_bets (       -- 配信の勝負への賭け（1人1つの側。同じ側なら足せる）。賭け金は精算まで預かる
        stream_id INTEGER NOT NULL,
        round_no  INTEGER NOT NULL,
        user_id   INTEGER NOT NULL,
        side      TEXT    NOT NULL CHECK (side IN ('win', 'lose')),             -- win / lose
        amount    INTEGER NOT NULL CHECK (amount > 0),
        PRIMARY KEY (stream_id, round_no, user_id),
        FOREIGN KEY (stream_id, round_no) REFERENCES stream_rounds (stream_id, round_no) ON DELETE CASCADE
    )"""

CONSULT_TICKETS_DDL = """
    CREATE TABLE IF NOT EXISTS consult_tickets (   -- 相談（/相談）の受付。だれが出したかは、この表にだけ残す（v29）
        id           INTEGER PRIMARY KEY AUTOINCREMENT,   -- 相談番号（S-0042 の 42）
        guild_id     INTEGER NOT NULL,
        user_id      INTEGER NOT NULL,
        kind         TEXT    NOT NULL,             -- request / bug / assets / private（domain/consult.py）
        title        TEXT    NOT NULL,
        body         TEXT    NOT NULL,
        created      REAL    NOT NULL,
        issue_number INTEGER,                      -- 公開した GitHub issue（private・公開に失敗したものは NULL）
        issue_url    TEXT    NOT NULL DEFAULT '',
        status       TEXT    NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending', 'open', 'closed', 'hidden', 'rejected')),  -- 運営の判断待ち・受付中・済み・非表示・却下
        closed       REAL                          -- 済み・非表示・却下にした時刻
    )"""

CONSULT_TICKETS_INDEX_DDL = (
    "CREATE INDEX IF NOT EXISTS idx_consult_tickets_user ON consult_tickets (guild_id, user_id, created)"
)

STATEMENTS: tuple[str, ...] = (
    LOANS_DDL,
    LOANS_INDEX_DDL,
    LOAN_TERMS_DDL,
    MARKET_LISTINGS_DDL,
    MARKET_LISTINGS_INDEX_DDL,
    MARKET_AUCTION_BIDS_DDL,
    MARKET_AUCTION_BIDS_BIDDER_INDEX_DDL,
    MARKET_CLOSURES_DDL,
    QUIZ_QUESTIONS_DDL,
    QUIZ_CHOICES_DDL,
    QUIZ_USER_SUBMISSIONS_DDL,
    QUIZ_USER_SUBMISSIONS_INDEX_DDL,
    QUIZ_ANSWERS_DDL,
    RAFFLE_DDL,
    RAFFLE_ENTRIES_DDL,
    POLLS_DDL,
    POLL_VOTES_DDL,
    STREAMS_DDL,
    STREAM_ROUNDS_DDL,
    STREAM_BETS_DDL,
    CONSULT_TICKETS_DDL,
    CONSULT_TICKETS_INDEX_DDL,
)
