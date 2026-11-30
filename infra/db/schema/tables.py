"""SQLite テーブル定義（DDL）と初期化。"""

import random
import sqlite3

USERS_DDL = """
    CREATE TABLE IF NOT EXISTS users (
        guild_id     INTEGER NOT NULL,
        user_id      INTEGER NOT NULL,
        balance      INTEGER NOT NULL,
        daily_streak INTEGER NOT NULL DEFAULT 0,
        last_daily   TEXT,
        games_played INTEGER NOT NULL DEFAULT 0,
        total_wagered INTEGER NOT NULL DEFAULT 0,
        total_won    INTEGER NOT NULL DEFAULT 0,
        biggest_win  INTEGER NOT NULL DEFAULT 0,
        created_at   REAL NOT NULL,
        last_slot    INTEGER,                 -- 最後にボーナスを受け取った「時間帯」の番号（6時間ごとの受け取り用）
        debt         INTEGER NOT NULL DEFAULT 0,   -- 帝愛からの借金（シニア債権）。収入から天引きで返済する（domain/teiai.py）
        debt_principal INTEGER NOT NULL DEFAULT 0, -- 借金の元本（利息の上限計算用。元本の2倍が上限）
        grace_penalty REAL NOT NULL DEFAULT 0,     -- 破産猶予ペナルティ（入るたび +1、時間経過で減衰）
        grace_penalty_at REAL NOT NULL DEFAULT 0,  -- 最後に破産猶予に入った時刻（ペナルティ減衰の起点）
        bankrupt_at  REAL,                         -- 自己破産した時刻（NULL なら破産者ではない）
        blacklist_until REAL,                      -- 破産者の身分が終わる時刻（完済のときに、完済から7日後を入れる）
        PRIMARY KEY (guild_id, user_id)
    )"""
INVENTORY_DDL = """
    CREATE TABLE IF NOT EXISTS inventory (
        guild_id INTEGER NOT NULL,
        user_id  INTEGER NOT NULL,
        item_id  TEXT    NOT NULL,
        qty      INTEGER NOT NULL,
        PRIMARY KEY (guild_id, user_id, item_id)
    )"""
SHOP_STOCK_DDL = """
    CREATE TABLE IF NOT EXISTS shop_stock (        -- ショップの在庫（買える数）。1人ずつ別々。時間で補充される（domain/shop.py の STOCK_RULES）
        guild_id INTEGER NOT NULL,
        user_id  INTEGER NOT NULL,
        item_id  TEXT    NOT NULL,
        stock    REAL    NOT NULL,                  -- updated の時点の在庫（小数）
        updated  REAL    NOT NULL,
        PRIMARY KEY (guild_id, user_id, item_id)
    )"""
PROFILE_DDL = """
    CREATE TABLE IF NOT EXISTS profile (
        guild_id    INTEGER NOT NULL,
        user_id     INTEGER NOT NULL,
        title       TEXT,
        card_color  TEXT,
        card_icon   TEXT,
        skin_dice   TEXT,     -- 装備中の演出の変更品（チンチロ用）
        skin_table  TEXT,     -- 装備中の演出の変更品（パチンコ・ブラックジャック用）
        daily_boost INTEGER NOT NULL DEFAULT 0,
        insurance   INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (guild_id, user_id)
    )"""


def new_quiz_order() -> list:
    """クイズの選択肢の表示順（添字を並べ替えたもの）。登録時に1回だけ決めて固定する。"""
    order = [0, 1, 2, 3]
    random.SystemRandom().shuffle(order)
    return order


def create_tables(conn: sqlite3.Connection) -> None:
    """表と索引を、無ければ作る（あれば何もしない）。"""
    conn.execute(USERS_DDL)
    conn.execute(INVENTORY_DDL)
    conn.execute(SHOP_STOCK_DDL)
    conn.execute(PROFILE_DDL)
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS ledger (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id      INTEGER NOT NULL DEFAULT 0,
            user_id       INTEGER NOT NULL,
            delta         INTEGER NOT NULL,
            balance_after INTEGER NOT NULL,
            reason        TEXT NOT NULL,
            ts            REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ledger_user ON ledger (guild_id, user_id, id);
        CREATE TABLE IF NOT EXISTS jackpot (          -- 共有ジャックポット（サーバーごと。domain/games/jackpot.py）
            guild_id    INTEGER PRIMARY KEY,
            pool        INTEGER NOT NULL DEFAULT 0,  -- いまの積み立て
            last_user   INTEGER,                     -- 最後に当てた人
            last_amount INTEGER NOT NULL DEFAULT 0,
            last_at     REAL    NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS escrow (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id   INTEGER NOT NULL DEFAULT 0,
            user_id    INTEGER NOT NULL,
            amount     INTEGER NOT NULL,
            game       TEXT NOT NULL,
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS horses (          -- 馬主が持つ競走馬
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id  INTEGER NOT NULL,
            owner_id  INTEGER NOT NULL,
            name      TEXT NOT NULL,
            coat      TEXT NOT NULL,
            silks     TEXT NOT NULL,
            speed     INTEGER NOT NULL,
            stamina   INTEGER NOT NULL,
            power     INTEGER NOT NULL,
            guts      INTEGER NOT NULL,
            races     INTEGER NOT NULL DEFAULT 0,
            wins      INTEGER NOT NULL DEFAULT 0,
            places    INTEGER NOT NULL DEFAULT 0,   -- 3着以内
            earnings  INTEGER NOT NULL DEFAULT 0,   -- 賞金の合計
            bonus     INTEGER NOT NULL DEFAULT 0,   -- 金にんじんで増えた、ステータス合計の増加分
            created   REAL NOT NULL,
            listed_at REAL,                         -- 破産で差し押さえられて、帝愛の競売に出た時刻（owner_id=-1 のとき）
            rented_day TEXT,                         -- 廃止したレンタル制の名残り（互換のため列は残す）。常に NULL
            style     TEXT                           -- 選んだ脚質（nige/senko/sashi/oikomi）。NULL なら、ステータスから自動
        );
        CREATE INDEX IF NOT EXISTS horses_owner ON horses (guild_id, owner_id);
        CREATE TABLE IF NOT EXISTS horse_races (     -- レース（定時と臨時）
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id    INTEGER NOT NULL,
            kind        TEXT NOT NULL,              -- regular / special
            grade       TEXT NOT NULL DEFAULT '',   -- ''（通常）/ 'G1'（重賞）
            start_at    REAL NOT NULL,
            entry_close REAL NOT NULL,
            bet_close   REAL NOT NULL,
            status      TEXT NOT NULL,              -- entry / betting / done
            distance    INTEGER NOT NULL DEFAULT 0,
            going       TEXT NOT NULL DEFAULT '',
            channel_id  INTEGER NOT NULL DEFAULT 0,
            message_id  INTEGER NOT NULL DEFAULT 0,
            created     REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS horse_races_status ON horse_races (guild_id, status, start_at);
        CREATE TABLE IF NOT EXISTS horse_entries (   -- 出走馬（申し込みと、レース時点のステータスのコピー）
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            race_id   INTEGER NOT NULL,
            lane      INTEGER NOT NULL DEFAULT -1,  -- 枠番（-1 は、締切前の申し込み）
            horse_id  INTEGER NOT NULL DEFAULT 0,   -- 0 は帝愛の馬（NPC）
            owner_id  INTEGER NOT NULL DEFAULT 0,
            name      TEXT NOT NULL,
            coat      TEXT NOT NULL DEFAULT '',
            silks     TEXT NOT NULL DEFAULT '',
            speed     INTEGER NOT NULL DEFAULT 50,
            stamina   INTEGER NOT NULL DEFAULT 50,
            power     INTEGER NOT NULL DEFAULT 50,
            guts      INTEGER NOT NULL DEFAULT 50,
            tactic    TEXT NOT NULL DEFAULT 'pace', -- 作戦のコピー
            style     TEXT,                         -- 脚質のコピー（締切後のにんじん・脚質変更の影響を受けない）
            form      INTEGER NOT NULL DEFAULT 0,
            races     INTEGER NOT NULL DEFAULT 0,   -- 戦績のコピー（オッズに使う。帝愛の馬は作りもの）
            wins      INTEGER NOT NULL DEFAULT 0,
            places    INTEGER NOT NULL DEFAULT 0,
            odds_win  REAL NOT NULL DEFAULT 0,
            odds_place REAL NOT NULL DEFAULT 0,
            finish    INTEGER NOT NULL DEFAULT 0    -- 着順（0 は、まだ）
        );
        CREATE INDEX IF NOT EXISTS horse_entries_race ON horse_entries (race_id, lane);
        CREATE TABLE IF NOT EXISTS horse_bets (      -- 馬券
            id       INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            race_id  INTEGER NOT NULL,
            user_id  INTEGER NOT NULL,
            kind     TEXT NOT NULL,                 -- win / place / quinella / wide / exacta / trio
            lane     INTEGER NOT NULL,              -- 単勝・複勝の枠（組み合わせの馬券では、最初の枠）
            picks    TEXT NOT NULL DEFAULT '',      -- 組み合わせの馬券の選び方（domain/horse.py の combo_key。例 "2-5"・"5>2"）
            stake    INTEGER NOT NULL,
            odds     REAL NOT NULL,                 -- 賭けた時点のオッズ（確定）
            payout   INTEGER NOT NULL DEFAULT 0,
            settled  INTEGER NOT NULL DEFAULT 0,
            created  REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS horse_bets_race ON horse_bets (race_id, user_id);
        CREATE TABLE IF NOT EXISTS horse_odds (      -- 組み合わせの馬券のオッズ（レースごと。単勝・複勝は horse_entries にある）
            race_id INTEGER NOT NULL,
            kind    TEXT NOT NULL,
            key     TEXT NOT NULL,
            odds    REAL NOT NULL,
            PRIMARY KEY (race_id, kind, key)
        );
        CREATE TABLE IF NOT EXISTS labor (           -- 地下作業（クリッカー）。工具・疲労・まだ受け取っていない稼ぎ
            guild_id     INTEGER NOT NULL,
            user_id      INTEGER NOT NULL,
            pick         INTEGER NOT NULL DEFAULT 0,
            glove        INTEGER NOT NULL DEFAULT 0,
            helmet       INTEGER NOT NULL DEFAULT 0,
            fatigue      REAL NOT NULL DEFAULT 0,
            fatigue_at   REAL NOT NULL DEFAULT 0,
            pot          INTEGER NOT NULL DEFAULT 0,   -- 受け取る前の稼ぎ
            pot_workers  INTEGER NOT NULL DEFAULT 0,   -- そのうち、作業員が稼いだ分（作業員の稼ぎと鉱石の売値。受け取ると 0 に戻る）
            donated      INTEGER NOT NULL DEFAULT 0,   -- 慈善団体への寄付（帝愛のピンハネ）の、これまでの合計
            relics       TEXT NOT NULL DEFAULT '',     -- 受け取る前の発掘品（JSON {品のID: 個数}。受け取ると持ち物に入る）
            day          TEXT NOT NULL DEFAULT '',
            day_earned   INTEGER NOT NULL DEFAULT 0,   -- 今日の稼ぎ（画面に出す額）
            day_click    INTEGER NOT NULL DEFAULT 0,   -- 今日の「働く」を押した回数（1日の上限の判定。作業員の分は入らない）
            last_click   REAL NOT NULL DEFAULT 0,
            rest_until   REAL NOT NULL DEFAULT 0,
            clicks       INTEGER NOT NULL DEFAULT 0,
            earned_total INTEGER NOT NULL DEFAULT 0,
            apprentice   INTEGER NOT NULL DEFAULT 0,   -- 雇っている作業員の人数
            miner        INTEGER NOT NULL DEFAULT 0,
            craftsman    INTEGER NOT NULL DEFAULT 0,
            foreman      INTEGER NOT NULL DEFAULT 0,
            dorm         INTEGER NOT NULL DEFAULT 0,   -- 寮の段（1段ごとに、雇える人数 +1）
            idle_at      REAL NOT NULL DEFAULT 0,      -- 作業員の稼ぎを、最後に数えた時刻
            renew        INTEGER NOT NULL DEFAULT 1,   -- 作業員の契約の自動更新（1=オン）
            ores         TEXT NOT NULL DEFAULT '',     -- 受け取る前の稼ぎに含まれる鉱石（JSON {鉱石: 個数}）
            PRIMARY KEY (guild_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS labor_finds (      -- 作業員の掘り出しの履歴（古いものは消す）
            id       INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            user_id  INTEGER NOT NULL,
            at       REAL NOT NULL,
            kind     TEXT NOT NULL,                   -- 掘った作業員の種類
            ore      TEXT NOT NULL,
            qty      INTEGER NOT NULL DEFAULT 1,
            collected INTEGER NOT NULL DEFAULT 0        -- 受け取り（労働 collect）済みなら 1。画面には、まだのものだけ出す
        );
        CREATE INDEX IF NOT EXISTS labor_finds_owner ON labor_finds (guild_id, user_id, at);
        CREATE TABLE IF NOT EXISTS labor_click_hours (  -- 「働く」を押した記録（1時間ごとの集計）。自動操作の疑いを、持ち主が確かめるためのもの
            guild_id INTEGER NOT NULL,
            user_id  INTEGER NOT NULL,
            hour     INTEGER NOT NULL,                -- epoch秒 ÷ 3600
            clicks   INTEGER NOT NULL DEFAULT 0,
            pay      INTEGER NOT NULL DEFAULT 0,
            gaps     INTEGER NOT NULL DEFAULT 0,      -- 間隔を数えた回数（前の押下から10分以内のもの）
            sum_gap  REAL NOT NULL DEFAULT 0,
            sum_gap2 REAL NOT NULL DEFAULT 0,         -- 間隔の2乗の合計（ばらつきを出す）
            min_gap  REAL,
            PRIMARY KEY (guild_id, user_id, hour)
        );
        CREATE TABLE IF NOT EXISTS labor_workers (    -- 雇っている作業員（1人1行。契約の期限つき）
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id   INTEGER NOT NULL,
            user_id    INTEGER NOT NULL,
            kind       TEXT NOT NULL,
            expires_at REAL NOT NULL,
            legacy     INTEGER NOT NULL DEFAULT 0   -- 1 = 鉱石版より前の契約（起動時に、契約料を返して解約した）
        );
        CREATE INDEX IF NOT EXISTS labor_workers_owner ON labor_workers (guild_id, user_id);
        CREATE TABLE IF NOT EXISTS market_listings (   -- プレイヤー間の市場の出品（定価と競り）。出した品・馬は、出品中は預かる
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id   INTEGER NOT NULL,
            seller_id  INTEGER NOT NULL,
            kind       TEXT NOT NULL,                  -- item / horse
            ref        TEXT NOT NULL,                  -- 品のID、または馬の番号
            qty        INTEGER NOT NULL DEFAULT 1,
            mode       TEXT NOT NULL,                  -- fixed（定価）/ auction（競り）
            price      INTEGER NOT NULL,               -- 定価、または競りの開始価格（まとめて1つの値段）
            bid        INTEGER NOT NULL DEFAULT 0,     -- いまの最高入札額（預かり中）
            bidder_id  INTEGER NOT NULL DEFAULT 0,
            created    REAL NOT NULL,
            end_at     REAL NOT NULL,                  -- 競りの締切 / 定価の有効期限
            status     TEXT NOT NULL DEFAULT 'active', -- active / sold / cancelled / expired
            buyer_id   INTEGER NOT NULL DEFAULT 0,
            sold_price INTEGER NOT NULL DEFAULT 0,
            closed_at  REAL,
            channel_id INTEGER NOT NULL DEFAULT 0,     -- 告知を投稿したチャンネル（0 は、投稿していない）
            message_id INTEGER NOT NULL DEFAULT 0,     -- 告知の投稿（入札・売れたときに書き換える）
            post_done  INTEGER NOT NULL DEFAULT 0      -- 終わった出品の、告知の書き換えが済んでいるか（1 = 済み）
        );
        CREATE INDEX IF NOT EXISTS market_listings_active ON market_listings (guild_id, status, end_at);
        CREATE TABLE IF NOT EXISTS seized_items (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id  INTEGER NOT NULL,
            item_id   TEXT NOT NULL,
            qty       INTEGER NOT NULL,
            listed_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS seized_items_item ON seized_items (guild_id, item_id, listed_at);
        CREATE TABLE IF NOT EXISTS teiai_market (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id    INTEGER NOT NULL,
            day         REAL NOT NULL,
            item_id     TEXT NOT NULL,
            mode        TEXT NOT NULL,
            qty         INTEGER NOT NULL,
            start_price INTEGER NOT NULL,
            end_price   INTEGER NOT NULL,
            black       INTEGER NOT NULL,
            listed_at   REAL NOT NULL,
            expires_at  REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS teiai_market_day ON teiai_market (guild_id, day);
        CREATE TABLE IF NOT EXISTS teiai_market_days (
            guild_id INTEGER NOT NULL,
            day      REAL NOT NULL,
            PRIMARY KEY (guild_id, day)
        );
        CREATE TABLE IF NOT EXISTS guild_users (
            guild_id INTEGER NOT NULL,
            user_id  INTEGER NOT NULL,
            PRIMARY KEY (guild_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS guild_status (
            guild_id    INTEGER PRIMARY KEY,
            status      TEXT NOT NULL,       -- pending / approved / denied
            name        TEXT,
            decided_by  INTEGER,
            updated_at  REAL NOT NULL,
            notified_at REAL
        );
        CREATE TABLE IF NOT EXISTS features_off (       -- 管理者が止めた機能（行があるあいだ止まる。domain/features.py）
            guild_id INTEGER NOT NULL,
            feature  TEXT    NOT NULL,
            PRIMARY KEY (guild_id, feature)
        );
        CREATE TABLE IF NOT EXISTS leaderboards (

            guild_id   INTEGER PRIMARY KEY,
            channel_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS play_state (
            guild_id   INTEGER NOT NULL,
            user_id    INTEGER NOT NULL,
            win_streak INTEGER NOT NULL DEFAULT 0,
            best_streak INTEGER NOT NULL DEFAULT 0,
            day_streak INTEGER NOT NULL DEFAULT 0,      -- ミッション用: その日の、賭け金が最低額以上の連勝
            streak_day TEXT,
            plays      INTEGER NOT NULL DEFAULT 0,       -- 成績の集計（勝率・損益）は、この記録を付け始めてからの分
            wins       INTEGER NOT NULL DEFAULT 0,
            net_total  INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (guild_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS missions (
            guild_id   INTEGER NOT NULL,
            user_id    INTEGER NOT NULL,
            day        TEXT    NOT NULL,
            mission_id TEXT    NOT NULL,
            progress   INTEGER NOT NULL DEFAULT 0,
            done       INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (guild_id, user_id, day, mission_id)
        );
        CREATE TABLE IF NOT EXISTS market_prices (     -- 証券の価格（銘柄ごと）。全サーバー共通
            symbol TEXT    NOT NULL DEFAULT 'cs',
            ts     REAL    NOT NULL,
            price  INTEGER NOT NULL,
            event  INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (symbol, ts)
        );
        CREATE TABLE IF NOT EXISTS market_fair (       -- 裏の理論価格（値幅制限に関係なく動く）と、ストップ高・安の張り付き。全サーバー共通
            symbol TEXT PRIMARY KEY,
            fair   REAL NOT NULL,
            pin    INTEGER NOT NULL DEFAULT 0,          -- 1 ストップ高に張り付き / -1 ストップ安に張り付き / 0 なし
            ts     REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS crypto (            -- 銘柄ごとの現物の保有
            guild_id INTEGER NOT NULL,
            user_id  INTEGER NOT NULL,
            symbol   TEXT    NOT NULL DEFAULT 'cs',
            units    INTEGER NOT NULL,        -- 保有する口数（1000口 = 1枚）
            cost     INTEGER NOT NULL,        -- 買うのにかかった総額（損益の表示用）
            PRIMARY KEY (guild_id, user_id, symbol)
        );
        CREATE TABLE IF NOT EXISTS crypto_short (      -- 銘柄ごとの空売り（1人が、銘柄ごとに1つの建玉）
            guild_id    INTEGER NOT NULL,
            user_id     INTEGER NOT NULL,
            symbol      TEXT    NOT NULL DEFAULT 'cs',
            units       INTEGER NOT NULL,         -- 売り建てた口数
            entry_value REAL NOT NULL,            -- 建てたときの総額（口数×価格）。損益 = これ − いまの総額
            margin      INTEGER NOT NULL,         -- 預けた担保
            interest_at REAL NOT NULL DEFAULT 0,  -- 信用金利（貸株料）を、ここまで数えた時刻
            accrued     REAL NOT NULL DEFAULT 0,  -- 数えたが、まだ担保から引いていない金利（小数）
            PRIMARY KEY (guild_id, user_id, symbol)
        );
        CREATE TABLE IF NOT EXISTS crypto_long (       -- 銘柄ごとの信用買い（レバレッジをかけた買い建て。空売りと同じ形）
            guild_id    INTEGER NOT NULL,
            user_id     INTEGER NOT NULL,
            symbol      TEXT    NOT NULL,
            units       INTEGER NOT NULL,         -- 買い建てた口数
            entry_value REAL NOT NULL,            -- 建てたときの総額（口数×価格）。損益 = いまの総額 − これ
            margin      INTEGER NOT NULL,         -- 預けた担保
            interest_at REAL NOT NULL DEFAULT 0,  -- 信用金利（借入金利）を、ここまで数えた時刻
            accrued     REAL NOT NULL DEFAULT 0,  -- 数えたが、まだ担保から引いていない金利（小数）
            PRIMARY KEY (guild_id, user_id, symbol)
        );
        CREATE TABLE IF NOT EXISTS teiai_bank (        -- 帝愛銀行の手元（サーバーごとに1行）
            guild_id INTEGER PRIMARY KEY,
            cash     REAL NOT NULL DEFAULT 0,          -- すぐ払い出せる現金
            loaned   REAL NOT NULL DEFAULT 0,          -- 地下融資に回している額（時間がたつと現金に戻る）
            ts       REAL NOT NULL DEFAULT 0,          -- 融資の回収を、ここまで反映した時刻
            thermo_load     REAL NOT NULL DEFAULT 0,   -- サーモスタットの短期熱量 L
            thermo_capacity REAL NOT NULL DEFAULT 0,   -- サーモスタットの長期キャパシティ E（0 は未初期化。下限から始める）
            thermo_ts       REAL NOT NULL DEFAULT 0,   -- L・E を、ここまで冷ました時刻
            bailout_debt    REAL NOT NULL DEFAULT 0,   -- 未使用（#32 の見直しで廃止。列だけ残す）
            thermo_burned   REAL NOT NULL DEFAULT 0,   -- 熱浴へ消えた（観測中は、消えるはずだった）額の累計
            thermo_bailed   REAL NOT NULL DEFAULT 0,   -- 熱浴が肩代わりした（観測中は、するはずだった）額の累計
            trust_ts        REAL NOT NULL DEFAULT 0,   -- 帝愛信託の利息を、ここまで払った時刻（0 は未開始）
            trust_accrued   REAL NOT NULL DEFAULT 0,   -- まだ払っていない利息の端数
            trust_paid      REAL NOT NULL DEFAULT 0,   -- これまでに払った信託の利息の累計
            excess_unpaid   REAL NOT NULL DEFAULT 0,   -- 信託でも熱浴・共済でも払えなかった超過損失の累計
            rf              REAL NOT NULL DEFAULT 0,   -- 無リスク金利 r_f（1日あたり。0 は未開始で、基準の金利。#18）
            rf_ts           REAL NOT NULL DEFAULT 0,   -- r_f を、ここまで進めた時刻
            kyosai_div_ts   REAL NOT NULL DEFAULT 0,   -- 帝愛共済の配当を、最後に配った時刻（0 は未開始。#34）
            kyosai_paid     REAL NOT NULL DEFAULT 0,   -- これまでに配った共済の配当の累計
            kyosai_charged  REAL NOT NULL DEFAULT 0,   -- これまでに共済へ請求した超過損失の累計
            kyosai_house_ts REAL NOT NULL DEFAULT 0,   -- 帝愛の持ち口の値段を数え始めた時刻（回収した時刻）
            trust_premium   REAL                       -- 動議で決まった信託の上乗せ金利（NULL は設定の既定値）
        );
        CREATE TABLE IF NOT EXISTS teiai_house (       -- 帝愛物産の買取プール（サーバーごとに1行）。/会社 の資金が出入りする。銀行の手元（預金の準備）とは別
            guild_id INTEGER PRIMARY KEY,
            balance  INTEGER NOT NULL DEFAULT 0,       -- いまの残高
            skimmed  INTEGER NOT NULL DEFAULT 0,       -- 後方互換用の累計列（現在は未使用）
            grant_day  TEXT NOT NULL DEFAULT '',       -- 会社の買取枠（新しく出す分）を使った日
            grant_used INTEGER NOT NULL DEFAULT 0      -- その日に、買取枠から出した額
        );
        CREATE TABLE IF NOT EXISTS companies (         -- 会社（1人1社。事業所は1社に1つ）
            guild_id    INTEGER NOT NULL,
            user_id     INTEGER NOT NULL,
            name        TEXT NOT NULL,
            kind        TEXT NOT NULL,                 -- 事業所の種類（catalogs/company.yaml の kinds）
            level       INTEGER NOT NULL DEFAULT 1,    -- 事業所のレベル
            funds       INTEGER NOT NULL DEFAULT 0,    -- 会社資金（個人の残高とは別）
            stock       REAL NOT NULL DEFAULT 0,       -- 倉庫の在庫（買取価格 1.0 倍のときの額）
            stock_ts    REAL NOT NULL,                 -- 在庫を、ここまで積んだ時刻
            upkeep_day  TEXT NOT NULL,                 -- 維持費を、この日（現地の日付）まで精算した
            unpaid_days INTEGER NOT NULL DEFAULT 0,    -- 維持費を払えなかった日が、続いている日数
            sold_total  INTEGER NOT NULL DEFAULT 0,    -- これまでの出荷で、会社に入った額の合計
            created     REAL NOT NULL,
            dividend_rate REAL NOT NULL DEFAULT 0,      -- 出荷の買取代金のうち、出資者へ配る割合（#71）
            PRIMARY KEY (guild_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS company_stakes (    -- ほかの人の会社への出資（#71）
            guild_id    INTEGER NOT NULL,
            owner_id    INTEGER NOT NULL,              -- 会社の社長
            investor_id INTEGER NOT NULL,
            amount      INTEGER NOT NULL,              -- 出資額の合計（払い戻しはできない）
            dividends   INTEGER NOT NULL DEFAULT 0,    -- これまでに受け取った配当の合計
            PRIMARY KEY (guild_id, owner_id, investor_id)
        );
        CREATE TABLE IF NOT EXISTS kyosai_units (      -- 帝愛共済の口（人ごと。user_id=0 は帝愛の持ち口。#34）
            guild_id INTEGER NOT NULL,
            user_id  INTEGER NOT NULL,
            units    INTEGER NOT NULL DEFAULT 0,        -- サーバーの合計は常に総口数（10,000。#93）。0 の行も残る
            PRIMARY KEY (guild_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS kyosai_auctions (   -- 帝愛の持ち口の競り（入札で値段が決まる。#93）
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id   INTEGER NOT NULL,
            units      INTEGER NOT NULL,                -- 出した口数（帝愛の持ち口から、落札のときに移す）
            top_bid    INTEGER NOT NULL DEFAULT 0,      -- いまの最高値（入札した人の手元から預かっている）
            top_bidder INTEGER,
            ends       REAL    NOT NULL,
            status     TEXT    NOT NULL DEFAULT 'open'  -- open / sold / unsold
        );
        CREATE TABLE IF NOT EXISTS kyosai_offers (     -- 口の譲渡の申し出（売り手 → 買い手。買い手が受けると成立）
            id       INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            seller   INTEGER NOT NULL,
            buyer    INTEGER NOT NULL,
            units    INTEGER NOT NULL,
            price    INTEGER NOT NULL,                  -- 全部でいくら
            expires  REAL    NOT NULL,
            status   TEXT    NOT NULL DEFAULT 'open',   -- open / done / cancelled
            done_at  REAL    NOT NULL DEFAULT 0         -- 成立した時刻（同じ2人の、24時間の取引額の上限に使う）
        );
        CREATE TABLE IF NOT EXISTS kyosai_motions (    -- 動議（信託の上乗せ金利を premium にする）。いくつも並行できる（#94）
            id       INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            proposer INTEGER NOT NULL,
            premium  REAL    NOT NULL,
            created  REAL    NOT NULL DEFAULT 0,        -- 出した時刻（同じ人のクールダウンに使う）
            closes   REAL    NOT NULL,

            status   TEXT    NOT NULL DEFAULT 'open',   -- open / passed / rejected
            yes      INTEGER NOT NULL DEFAULT 0,        -- 締めたときの賛成の口数
            no       INTEGER NOT NULL DEFAULT 0,
            channel_id INTEGER NOT NULL DEFAULT 0,      -- 告知の投稿（締めたときに結果へ書き換え、ボタンを外す）
            message_id INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS kyosai_votes (
      -- 動議への投票（締めるときに、そのときの口数で数える）
            motion_id INTEGER NOT NULL,
            user_id   INTEGER NOT NULL,
            yes       INTEGER NOT NULL,
            PRIMARY KEY (motion_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS teiai_deposits (    -- 帝愛への預金（人ごと）
            guild_id INTEGER NOT NULL,
            user_id  INTEGER NOT NULL,
            amount   INTEGER NOT NULL,
            PRIMARY KEY (guild_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS cds (               -- CDS（破綻保証）。買い手が掛け金を払い、対象が強制破産すると配当（自分への CDS は借金を肩代わり）
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id  INTEGER NOT NULL,
            buyer_id  INTEGER NOT NULL,
            target_id INTEGER NOT NULL,
            stake     INTEGER NOT NULL,               -- 掛け金
            odds      REAL    NOT NULL,               -- 買ったときのオッズ（配当の見込み = 掛け金 × オッズ）
            ts        REAL    NOT NULL,
            expires   REAL    NOT NULL,
            status    TEXT    NOT NULL DEFAULT 'active',   -- active / paid / expired / void
            paid      INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS options (           -- オプション（爆騰コール・暴落プット）。買った分ごとに1行。相手は帝愛銀行
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id  INTEGER NOT NULL,
            user_id   INTEGER NOT NULL,
            kind      TEXT    NOT NULL,           -- call / put
            symbol    TEXT    NOT NULL,
            strike    REAL    NOT NULL,           -- 権利行使価格（買った時点の価格の ±5%）
            units     INTEGER NOT NULL,           -- 口数（1000口 = 1枚）
            premium   INTEGER NOT NULL,           -- 払った掛け金（最大の損失）
            expiry    REAL    NOT NULL,           -- 満期（epoch秒）
            spot      REAL    NOT NULL,           -- 買った時点の価格
            ts        REAL    NOT NULL,
            status    TEXT    NOT NULL DEFAULT 'active',   -- active / exercised / expired / sold
            paid      INTEGER NOT NULL DEFAULT 0, -- 満期・売却で受け取った額
            final     REAL,                       -- 満期の価格（ペア・ワラントは A の価格）
            symbol2   TEXT,                       -- ペア・ワラントの、比べる相手の銘柄（なければ NULL）
            spot2     REAL,                       -- 買った時点の、相手の価格
            side      TEXT    NOT NULL DEFAULT 'long',   -- long（買い）/ short（オプション売り。帝愛に売って、プレミアムを先にもらう）
            margin    INTEGER NOT NULL DEFAULT 0  -- オプション売りで預けた証拠金（買いは 0）
        );
        CREATE TABLE IF NOT EXISTS market_events (     -- 市場イベント（ボラティリティ予告）。市場は全サーバー共通なので、サーバーに属さない
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol      TEXT NOT NULL,
            announce_ts REAL NOT NULL,                -- 予告した時刻
            start_ts    REAL NOT NULL,                -- 値動きが大きくなり始める時刻
            end_ts      REAL NOT NULL,
            factor      REAL NOT NULL                 -- 値動きの大きさ σ の倍率
        );
        CREATE TABLE IF NOT EXISTS earnings (           -- 定期決算（毎週火曜13:30）。市場は全サーバー共通なので、サーバーに属さない
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol      TEXT NOT NULL,
            announce_at REAL NOT NULL,                -- 予告の時刻（月曜9:00）
            release_at  REAL NOT NULL,                -- 発表の時刻
            direction   INTEGER NOT NULL,             -- 1 好決算 / -1 悪決算（発表まで、だれにも分からない）
            size        REAL NOT NULL,                -- 理論価格の動きの大きさ
            announced   INTEGER NOT NULL DEFAULT 0,
            released    INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS earnings_memos (     -- 届けた裏情報メモ（1つの決算に、1人1回まで）
            event_id INTEGER NOT NULL,
            guild_id INTEGER NOT NULL,
            user_id  INTEGER NOT NULL,
            hint     INTEGER NOT NULL,                -- 噂の方向（本当とは限らない）
            PRIMARY KEY (event_id, guild_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS earnings_shop (      -- 帝愛市で売った裏情報メモ（1つの決算に、1人1枚・サーバーごとに数が限られる）
            event_id INTEGER NOT NULL,
            guild_id INTEGER NOT NULL,
            user_id  INTEGER NOT NULL,
            hint     INTEGER NOT NULL,
            price    INTEGER NOT NULL,
            ts       REAL NOT NULL,
            PRIMARY KEY (event_id, guild_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS quiz_questions (     -- クイズの問題（全サーバー共通。持ち主が登録する）
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            question    TEXT    NOT NULL,
            choices     TEXT    NOT NULL,         -- JSON の配列。先頭が正解（表示のたびにシャッフルする）
            explanation TEXT    NOT NULL DEFAULT '',
            shown_order TEXT    NOT NULL DEFAULT '',   -- 表示する並び（choices の添字を並べ替えた JSON。登録時に1回だけシャッフルして固定）
            author_id   INTEGER NOT NULL DEFAULT 0,    -- 出題者。0 なら持ち主の問題（全サーバー共通・システムが報酬を払う）
            guild_id    INTEGER NOT NULL DEFAULT 0,    -- ユーザーの問題は、出題したサーバーの中だけ（出題者のペリカがサーバー別なので）
            channel_id  INTEGER NOT NULL DEFAULT 0,
            message_id  INTEGER NOT NULL DEFAULT 0,
            settled     INTEGER NOT NULL DEFAULT 0,    -- 出題者への報酬を決着させたか
            earned      INTEGER NOT NULL DEFAULT 0,    -- 出題者が、回答のたびにここまで受け取った累計
            creator_name TEXT   NOT NULL DEFAULT '',   -- 制作者の表示名（登録したときの名前。問題に出す）
            msg_right   TEXT    NOT NULL DEFAULT '',   -- 正解のときの見出しの文言（出題者が決める。空なら既定の「正解！」）
            msg_wrong   TEXT    NOT NULL DEFAULT '',   -- 不正解のときの見出しの文言（空なら既定の「不正解…」）
            reward      INTEGER NOT NULL,
            expires     REAL,                     -- 期限（epoch秒）。NULL なら無期限
            created     REAL    NOT NULL
        );
        CREATE TABLE IF NOT EXISTS quiz_answers (       -- 回答（1問につき1人1回。サーバーごとに別の口座なので guild_id も持つ）
            question_id INTEGER NOT NULL,
            guild_id    INTEGER NOT NULL,
            user_id     INTEGER NOT NULL,
            correct     INTEGER NOT NULL,
            ts          REAL    NOT NULL,
            counted     INTEGER NOT NULL DEFAULT 1,   -- 出題者の報酬に数えるか。ゲームを3回遊んでいない人の回答は 0（複数アカウントで稼ぐのを防ぐ）
            PRIMARY KEY (question_id, guild_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS bonds (              -- 債券（買った分ごとに1行）。元本は買った時点で残高から預かる
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id  INTEGER NOT NULL,
            user_id   INTEGER NOT NULL,
            kind      TEXT    NOT NULL,           -- normal / junk
            principal INTEGER NOT NULL,
            due       REAL    NOT NULL,           -- 満期（epoch秒）
            status    TEXT    NOT NULL DEFAULT 'active',   -- active / paid / defaulted / cancelled
            paid      INTEGER NOT NULL DEFAULT 0, -- 満期・売却で戻した額
            ts        REAL    NOT NULL,           -- 買った時刻
            checked   REAL,                       -- ジャンク債の倒産抽選を、ここまで済ませた時刻（NULL なら買った時刻）
            rate      REAL                        -- 買ったときに決まった利率（満期までの ％。#18。NULL は種類の基準の利率）
        );
        CREATE TABLE IF NOT EXISTS raffle (             -- 抽選（持ち主が開催。1サーバーに募集中は1つだけ）
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id   INTEGER NOT NULL,
            host_id    INTEGER NOT NULL,
            fee        INTEGER NOT NULL,          -- 参加費（全員同じ額）
            closes     REAL    NOT NULL,          -- 締切（epoch秒）
            channel_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL DEFAULT 0,
            status     TEXT    NOT NULL DEFAULT 'open'   -- open / done / cancelled
        );
        CREATE TABLE IF NOT EXISTS raffle_entries (     -- 抽選の参加者。参加費は締切まで預かる
            raffle_id INTEGER NOT NULL,
            user_id   INTEGER NOT NULL,
            PRIMARY KEY (raffle_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS polls (             -- 投票（/投票。誰でも作れる賛成・反対の二択）
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id   INTEGER NOT NULL,
            creator    INTEGER NOT NULL,
            title      TEXT    NOT NULL,
            closes     REAL    NOT NULL,          -- 締切（epoch秒）
            channel_id INTEGER NOT NULL DEFAULT 0,
            message_id INTEGER NOT NULL DEFAULT 0,
            adj_yes    INTEGER NOT NULL DEFAULT 0, -- 票の書き換えで足した数（表示 = 本物の票 + これ）
            adj_no     INTEGER NOT NULL DEFAULT 0,
            rigs       INTEGER NOT NULL DEFAULT 0, -- 書き換えられた回数
            status     TEXT    NOT NULL DEFAULT 'open'   -- open / closed
        );
        CREATE TABLE IF NOT EXISTS poll_votes (        -- 投票の票（1人1票。あとから変えられる）
            poll_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            yes     INTEGER NOT NULL,
            PRIMARY KEY (poll_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS streams (           -- 配信（/配信。スパチャと勝敗の賭けを受ける配信パネル）
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id   INTEGER NOT NULL,
            streamer   INTEGER NOT NULL,
            title      TEXT    NOT NULL,
            url        TEXT    NOT NULL DEFAULT '',
            channel_id INTEGER NOT NULL DEFAULT 0,
            message_id INTEGER NOT NULL DEFAULT 0,
            started    REAL    NOT NULL,
            ends       REAL    NOT NULL,          -- これを過ぎたら見回りで自動で閉じる（epoch秒）
            tips       INTEGER NOT NULL DEFAULT 0, -- スパチャの合計（配信者が受け取った額）
            tip_count  INTEGER NOT NULL DEFAULT 0,
            status     TEXT    NOT NULL DEFAULT 'live',  -- live / ended
            voice_channel_id INTEGER NOT NULL DEFAULT 0, -- 配信している場所（Discord のボイスチャンネル。なければ 0）
            created_vc       INTEGER NOT NULL DEFAULT 0  -- 1 なら Bot が作った VC（配信を閉じたら消す）
        );
        CREATE TABLE IF NOT EXISTS stream_rounds (     -- 配信の勝負（勝敗の賭けの1回分）
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            stream_id INTEGER NOT NULL,
            guild_id  INTEGER NOT NULL,
            label     TEXT    NOT NULL,
            status    TEXT    NOT NULL DEFAULT 'open', -- open / locked / win / lose / void
            created   REAL    NOT NULL,
            settled   REAL    NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS stream_bets (       -- 配信の勝負への賭け（1人1つの側。同じ側なら足せる）。賭け金は精算まで預かる
            round_id INTEGER NOT NULL,
            user_id  INTEGER NOT NULL,
            side     TEXT    NOT NULL,             -- win / lose
            amount   INTEGER NOT NULL,
            PRIMARY KEY (round_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS chart_posts (       -- /証券 市況 で出したチャート（1チャンネルに1つ。最後に使ってから一定時間だけ自動で更新）
            channel_id INTEGER PRIMARY KEY,
            message_id INTEGER NOT NULL,
            guild_id   INTEGER NOT NULL DEFAULT 0,
            period     TEXT    NOT NULL DEFAULT '24h',
            ts         REAL    NOT NULL DEFAULT 0,     -- 出した時刻（ここから一定時間、更新する）
            live       INTEGER NOT NULL DEFAULT 1,     -- 1: 更新中 / 0: 更新は終了
            symbol     TEXT    NOT NULL DEFAULT 'cs'       -- 出した銘柄のチャート
        );
        CREATE TABLE IF NOT EXISTS chart_boards (
            guild_id   INTEGER PRIMARY KEY,
            channel_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS weekly_stats (      -- 週ごとのゲームの稼ぎ（週間ランキング用）
            guild_id INTEGER NOT NULL,
            week     TEXT    NOT NULL,             -- その週の月曜日（2026-10-26 の形）
            user_id  INTEGER NOT NULL,
            net      INTEGER NOT NULL DEFAULT 0,
            plays    INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (guild_id, week, user_id)
        );
        CREATE TABLE IF NOT EXISTS weekly_champions (
            guild_id INTEGER NOT NULL,
            week     TEXT    NOT NULL,
            user_id  INTEGER NOT NULL,
            net      INTEGER NOT NULL,
            PRIMARY KEY (guild_id, week)
        );
        CREATE TABLE IF NOT EXISTS event_state (       -- 突発イベントの告知の進み具合（0=まだ 1=開始を告知 2=終了を告知）。再起動しても二重に告知しない
            guild_id INTEGER NOT NULL, day TEXT NOT NULL, phase INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (guild_id, day)
        );
        CREATE TABLE IF NOT EXISTS manual_event (      -- 持ち主が開いた特別イベント（1サーバーに1つ。新しく開くと置き換わる）
            guild_id INTEGER PRIMARY KEY,
            game     TEXT    NOT NULL,
            boost    INTEGER NOT NULL,             -- 勝ち分に上乗せする割合（％）
            starts   REAL    NOT NULL,
            ends     REAL    NOT NULL,
            ended    INTEGER NOT NULL DEFAULT 0,   -- 終了を告知したか（時間切れ・手動終了のどちらでも 1）
            channel_id INTEGER NOT NULL DEFAULT 0  -- 開始を告知したチャンネル（終了の告知も同じ所へ。0 なら告知チャンネル）
        );
        CREATE TABLE IF NOT EXISTS pachinko_spins (     -- パチンコの1回転ごとの記録（設計した当たり率と実績を比べる統計用）
            id       INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            user_id  INTEGER NOT NULL,
            ts       REAL    NOT NULL,
            omen     TEXT    NOT NULL,            -- 予告の色（'' は予告なし）
            tier     TEXT    NOT NULL,            -- リーチの格（'' はリーチなし）
            hit      INTEGER NOT NULL             -- 当たったら 1
        );
        CREATE TABLE IF NOT EXISTS pachinko_sets (      -- パチンコの1セット（100発）ごとの記録
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id  INTEGER NOT NULL,
            user_id   INTEGER NOT NULL,
            ts        REAL    NOT NULL,
            bet       INTEGER NOT NULL,           -- そのセットの賭け金
            balls     INTEGER NOT NULL,           -- 打った玉の数
            starts    INTEGER NOT NULL,           -- スタートに入った玉の数（回転数）
            hits      INTEGER NOT NULL,           -- 大当たりの始まりの数
            chains    INTEGER NOT NULL,           -- 大当たりのラウンドの合計（連チャンを含む）
            chain_max INTEGER NOT NULL,           -- 1回の大当たりでの最大連チャン
            mult      INTEGER NOT NULL            -- 払い戻しの倍数（上限をかけたあと。還元率レベルをかける前）
        );
        CREATE INDEX IF NOT EXISTS idx_pachinko_spins ON pachinko_spins (guild_id, ts);
        CREATE INDEX IF NOT EXISTS idx_pachinko_sets ON pachinko_sets (guild_id, ts);
        CREATE TABLE IF NOT EXISTS rtp_level (          -- ゲームごとの還元率レベル（1〜6。3は標準＝保存しない）
            guild_id INTEGER NOT NULL,
            game     TEXT    NOT NULL,
            level    INTEGER NOT NULL,
            PRIMARY KEY (guild_id, game)
        );
        CREATE TABLE IF NOT EXISTS loans (              -- 貸し借り（ユーザー同士）
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id      INTEGER NOT NULL,
            lender_id     INTEGER NOT NULL,
            borrower_id   INTEGER NOT NULL,
            principal     INTEGER NOT NULL,
            rate_tenths   INTEGER NOT NULL,           -- 日利（0.1%を1とした整数。20 なら 2.0%/日）
            term_days     INTEGER NOT NULL,
            status        TEXT    NOT NULL,           -- offer / active / overdue / repaid / declined / cancelled / expired
            created       REAL    NOT NULL,
            offer_expires REAL    NOT NULL,           -- 承諾の期限
            accepted_at   REAL,
            due           REAL,
            paid          INTEGER NOT NULL DEFAULT 0, -- これまでの返済の合計
            reminded      INTEGER NOT NULL DEFAULT 0, -- 期限前の知らせを出したか
            channel_id    INTEGER NOT NULL DEFAULT 0,
            message_id    INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_loans ON loans (guild_id, borrower_id, status);
        CREATE TABLE IF NOT EXISTS weekly_state (      -- サーバーごとの、最後に発表した週（guild_id=0 は、過去分の補完を済ませた印）
            guild_id  INTEGER PRIMARY KEY,
            last_week TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS nick_prefs (
            guild_id INTEGER NOT NULL,
            user_id  INTEGER NOT NULL,
            original_nick TEXT,          -- 称号を付ける前のニックネーム（NULL はニックネームなし）
            applied_nick  TEXT,          -- Bot が設定したニックネーム（NULL は未適用）
            enabled INTEGER NOT NULL DEFAULT 1,   -- 1: 称号の表示を、自分で選んだ人。0: 身分の【地下労働者】だけを、Bot が付けている人
            PRIMARY KEY (guild_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS arena_tournaments (  -- 地下闘技場の、1日1回の大会（形式ごとに別の大会として、毎日両方開く）
            id       INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            day      TEXT    NOT NULL,
            format   TEXT    NOT NULL,              -- duel（1on1）/ royale（バトロワ）
            status   TEXT    NOT NULL DEFAULT 'semi_betting',  -- semi_betting -> semi_done -> final_betting -> done
            created  REAL    NOT NULL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS idx_arena_tournaments_day ON arena_tournaments (guild_id, day, format);
        CREATE TABLE IF NOT EXISTS arena_fighters (     -- 戦士（NPC。大会ごとに生成）
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            tournament_id INTEGER NOT NULL,
            name          TEXT    NOT NULL,
            base_power    INTEGER NOT NULL,
            group_no      INTEGER NOT NULL,          -- 準決勝の組（1on1は1〜2・バトロワは1〜4）
            stage         TEXT    NOT NULL DEFAULT 'semi',  -- semi / final / out（脱落）
            bet_total     INTEGER NOT NULL DEFAULT 0, -- 大会を通じた、この戦士への賭け総額（武器の強さに使う）
            result        TEXT                       -- いまの段の結果（NULL 未決着 / won / lost）
        );
        CREATE INDEX IF NOT EXISTS idx_arena_fighters ON arena_fighters (tournament_id);
        CREATE TABLE IF NOT EXISTS arena_bets (         -- 戦士への賭け（観客＝NPCの分は user_id が負の特定値）
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            tournament_id INTEGER NOT NULL,
            stage         TEXT    NOT NULL,           -- semi / final（どの段への賭けか）
            fighter_id    INTEGER NOT NULL,
            user_id       INTEGER NOT NULL,
            amount        INTEGER NOT NULL,
            payout        INTEGER NOT NULL DEFAULT 0,
            settled       INTEGER NOT NULL DEFAULT 0,
            created       REAL    NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_arena_bets ON arena_bets (tournament_id, stage, fighter_id);
        CREATE INDEX IF NOT EXISTS idx_arena_bets_user ON arena_bets (tournament_id, user_id);
        """
    )
