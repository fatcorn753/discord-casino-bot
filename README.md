# ペリカカジノ（Discord カジノ＆経済シミュレーション Bot）

ゲーム内の仮想通貨「**ペリカ**」で遊ぶ、友達サーバー向けのカジノ＆経済ゲーム Bot です。
**現実のお金とは一切関係なく、換金・課金の仕組みもありません。**

> **基本ルール**
> - ペリカ・資産・成績・履歴は **サーバーごとに独立** しています（初回参加時に **1,000 ペリカ** 付与）。
> - 賭け金は **10 ペリカ以上**（上限なし・残高が上限）、同時に遊べるゲームは 1 人 1 つです。
> - ペリカが尽きても `/ペリカ デイリー`（6時間ごと）や `/地下 作業`（元手0）から何度でもやり直せます。

---

## 🎮 主な機能とコマンド

### 🎰 カジノ・対戦ゲーム（`/カジノ`）
| コマンド | 内容 |
|---|---|
| `/カジノ 開く` | 帝愛・地下カジノを Discord Activity（ポップアップモーダル UI・全9ゲーム＆残高カード）で開く（`activity.enabled` のときだけ出る） |
| `/カジノ チンチロ` / `チンチロ卓` | 親と一騎打ち、または 2〜6 人で振るマルチ卓（最強役が総取り・場代 2%） |
| `/カジノ ポーカー` | 2〜6 人テキサスホールデム（1人なら自動で **帝愛ディーラー** と 1on1・ゲーム数選択＆持ち越し・場代 2%） |
| `/カジノ 黒服狙撃` | NPC 7体に紛れた潜伏者を 180 秒・全 6 ターンで見抜く 1on1 心理戦（場代 2%） |
| `/カジノ 黒札` | 地下カジノ序列心理戦（全 18 枚・2〜4 人戦＆観戦対応・再起札・公開粛清あり・場代 2%） |
| `/カジノ パチンコ` | 100 発打ち出し型（`回数` で連続プレイ可・連チャンあり） |
| `/カジノ スロット` | 3×3 盤面・8 ライン判定（複数ライン合算・`7️⃣` 揃いで 100 倍） |
| `/カジノ ブラックジャック` | ヒット・スタンド・ダブルで 21 を目指す定番勝負 |
| `/カジノ ルーレット` | 赤黒・偶奇・範囲（2〜3倍）〜数字ぴったり（36倍） |
| *(自動)* 共有ジャックポット・抽選 | 負け額の 2% がサーバー共通プールへ積立 ／ 毎日 9時〜21時にくじ・ビンゴ開催 |

### 💴 ペリカ・金融・市場
| コマンド | 内容 |
|---|---|
| `/ペリカ デイリー` `ミッション` | 6時間ごとのログインボーナス（0・6・12・18時）と日替わりミッション 6 題 |
| `/ペリカ 残高` `財務` `履歴` `送金` | 残高確認・財務3表（B/S・P/L・C/F）・収支履歴・友達への送金（手数料 10%） |
| `/ペリカ ランキング` `ランキング掲示` | 純資産・総資産・流動資産・運転資本・採掘（通算/今日）の切替 ／ 自動更新掲示板（サーバー管理） |
| `/ペリカ 帝愛` `返済` `破産` | 帝愛銀行（帝愛信託・準備率）・破産猶予・CDS・種銭・海外逃亡・返済・自己破産 |
| `/証券 注文` `保有` `市況` `決済` | 4銘柄の現物・信用（レバ/空売り）・オプション・ペア・債券（元本保証 3 種＆ジャンク債） |
| `/共済 状況` `板` `オファー` `動議` | 総口数 10,000 口の帝愛共済（配当と損失負担・気配板売買・競り・金利動議） |
| `/貸付 提案` `募集` `返済` `一覧` | プレイヤー同士の日割り単利ローン（募集/提案は 24 時間自動ピン留め・複数募集可） |

### 🏢 育成・仕事・コミュニティ
| コマンド | 内容 |
|---|---|
| `/会社 設立` `状況` `募集` `一覧` `融資` `社債` | 農場・採掘場・漁業の経営と出荷、IR 発信、業績連動型の会社債による個人間融資 |
| `/地下 作業` | 元手 0 のクリッカー採掘＆ 4 役職の作業員（鉱夫・鉱脈師・発掘師・賄い係）・発掘品合体 |
| `/競馬 厩舎` `出馬表` | 競走馬の育成と毎日 20 時のレース出走・馬券購入 |
| `/ショップ` | 称号・カード装飾・消耗品・競馬券・帝愛市（噂メモ）・帝愛の競売＆プレイヤー間取引（P2P） |
| `/クイズ` `/投票` `/配信` `/相談` `/イベント` | 4択クイズ、賛否投票、配信スパチャ＆勝敗ベット、匿名相談（GitHub連携）、イベント予定 |
| `/help` | 画面下のメニューからカテゴリ別に確認できるプレイヤー向けガイド |

---

## 📚 詳しい仕様（`docs/`）

数値の正は `catalogs/*.yaml` と `domain/*.py` にあり、`docs/` はその仕様解説です。

| ドキュメント | 内容 |
|---|---|
| [docs/casino.md](docs/casino.md) | チンチロ・パチンコ・クイズ・抽選・突発イベント・還元率レベル |
| [docs/activity.md](docs/activity.md) | Discord Activity ポップアップモーダル UI の設定・運用手順 |
| [docs/stocks.md](docs/stocks.md) | 証券 4 銘柄と相関・信用取引・オプション・債券・決算・市場イベント |
| [docs/teiai.md](docs/teiai.md) | ペリカの流れ・借金と身分・帝愛銀行・破産猶予・CDS・帝愛共済・個人貸付 |
| [docs/tax.md](docs/tax.md) | 週次のキャピタルゲイン税（対象・税率・繰越・徴収）と、毎日かかる費用の一覧 |
| [docs/financials.md](docs/financials.md) | 台帳（`ledger`）の `kind` 体系と財務 3 表（B/S・P/L・C/F） |
| [docs/company.md](docs/company.md) | 会社経営・業種相場・帝愛物産の買取プール・会社債 |
| [docs/labor.md](docs/labor.md) | 地下作業（手掘り・疲労・作業員・鉱石・発掘品） |
| [docs/horse.md](docs/horse.md) | 競馬（開催・ステータス・馬券・オッズ・引退） |
| [docs/shop.md](docs/shop.md) | ショップ・称号・名前の色・帝愛の競売・プレイヤー間取引 |
| [docs/stream.md](docs/stream.md) | 配信パネル・スパチャ・勝敗ベット |
| [docs/consult.md](docs/consult.md) | `/相談` の匿名公開・GitHub Issue 連携 |
| [docs/admin.md](docs/admin.md) | サーバー承認制・ランキング掲示板・持ち主向け DM コマンド（`/運営`） |
| [docs/karakuri.md](docs/karakuri.md) | からくり（自動運営）のはかり・見張り・日誌・調速機・呼び込み・お題・店番 |
| [docs/glossary.md](docs/glossary.md) | ゲーム内・金融用語集 |

---

## 🛠️ 開発者・運用者向けガイド

### 1. Discord Bot の準備
1. [Discord Developer Portal](https://discord.com/developers/applications) でアプリケーションを作成し、**Bot** タブからトークンを取得します。
2. **特権インテントは不要** です（メッセージ本文・メンバー一覧は読み取りません）。

### 2. セットアップと起動
**uv を使う場合（推奨）:**
```bash
uv sync
cp config.example.json config.json   # Windows: copy config.example.json config.json
uv run main.py
```

**pip / venv を使う場合:**
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp config.example.json config.json
.venv/bin/python main.py             # Windows: .venv\Scripts\python main.py
```

### 3. `config.json` の主な項目
| 項目 | 説明 |
|---|---|
| `token` | Bot トークン（必須） |
| `owner_ids` | Bot 持ち主のユーザー ID 配列（DM の `/運営` コマンド・サーバー承認通知の対象） |
| `allowed_guild_ids` | 事前許可するサーバー ID 配列（`require_approval: false` かつ空 `[]` なら全サーバー許可） |
| `require_approval` | `true` にすると新規サーバー参加時に持ち主へ DM 承認依頼を送る（初期 `false`） |
| `test_guild_id` | 開発用ギルド ID（即時同期用。**本番では必ず `null`**） |
| `utc_offset_hours` | デイリー・日付切替の基準時差（日本は `9`） |

### 4. サーバーへ招待
`CLIENT_ID` をアプリケーション ID に置き換えて開きます。
```text
https://discord.com/oauth2/authorize?client_id=CLIENT_ID&scope=bot+applications.commands&permissions=402738192
```
主な必要権限: チャンネル閲覧・メッセージ送信・埋め込みリンク・メッセージ管理（ピン留め用）・ロール/ニックネーム管理（ショップ用）・チャンネル管理（配信用 VC 作成時）。最小構成なら `permissions=19456` でも動作します。

### 5. テスト・Lint・型チェック
```bash
uv run ruff format --check .
uv run ruff check .
uv run pyright --pythonpath .venv/bin/python
uv run pytest
```
SQL ファイル（`infra/db/sql/**/*.sql`）を変更した場合は `uv run sqlfluff lint infra/db/sql/` も実行してください。

### 6. アーキテクチャとディレクトリ構成
各ファイルの詳細は [STRUCTURE.md](STRUCTURE.md) を参照してください。依存方向は外側から内側（`cogs` / `infra` → `services` → `domain`）へ一方向に保たれ、`tests/infra/test_architecture_ports.py` で自動検証されています。

```text
casino-bot/
├── main.py              # Composition Root（Bot 起動点）
├── manage.py            # 持ち主向け CLI 管理ツール
├── domain/              # 純粋ドメインルール・計算（games/）・ポート契約（ports/）※I/O 禁止
├── services/            # アプリケーションサービス（ユースケース調整・セッション管理）
├── infra/               # 永続化・外部 I/O（db/ 配下の SQLite リポジトリ・schema・sql/、catalogs/、clock.py）
├── cogs/                # Discord UI・スラッシュコマンド群（loader.py、shared/、機能別パッケージ）
├── catalogs/            # ゲーム・経済バランス定義（YAML）
├── docs/                # 機能別仕様ドキュメント
├── tests/               # domain/ ・ infra/ ・ cogs/ ・ flows/
└── data/                # 実行時 SQLite DB（自動生成・gitignore 済）
```

---

## 🔒 仕組みと安全・運用
- **エスクロー精算**: 賭け金・バイインは開始時に預かり、結果確定時に台帳（`ledger`）へ一括記録します。Bot が途中停止しても、次回起動時に未精算のエスクローは全額返還されます。
- **排他セッション**: 連打や同時操作による二重賭けを防ぐため、1 人につき同時プレイは 1 ゲームに制限しています。
- **運用メモ**: 同じトークンでの二重起動は禁止です。バックアップは Bot 停止後に `data/casino.db` をコピーしてください。デプロイは `scripts/deploy.sh <タグ>` で行います（HEAD が origin/main のときだけ動き、`git describe --tags > VERSION` で版番号を埋め込みます）。

## 謝辞・ライセンス
- 謝辞: [@iotaish](https://github.com/iotaish)
- ライセンス: [MIT License](LICENSE)（現状のまま提供され、利用による損害について作者は責任を負いません）
