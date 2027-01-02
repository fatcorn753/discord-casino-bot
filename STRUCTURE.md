# ファイル・フォルダの案内

このリポジトリの、どのファイル・フォルダが、何のためのものかをまとめた一覧です。
遊び方・コマンド・導入手順は [README.md](README.md)、各ゲーム・機能のくわしい仕様は [docs/](docs/) にあります。このファイルは、**コードの置き場所の地図**だけを書きます。

> ファイルを足す・名前を変えるときは、この一覧も直してください。

## 全体のつくり（トップレベル 4 層アーキテクチャ）

依存の向きは外側から内側（`cogs/` → `services/`・`domain/`、`infra/` → `domain/`）に揃え、各層の責務を分離しています。

| 層 | フォルダ | 役目 |
|---|---|---|
| プレゼンテーション | `cogs/` | スラッシュコマンド・ボタン・埋め込み・ゲーム進行演出（Discord に直接触るのはここだけ） |
| アプリケーション | `services/` | ユースケース・実行制御（二重プレイ防止など）。`domain/` の契約とルールにのみ依存 |
| ドメイン | `domain/` | 純粋な業務ルール・ゲーム計算（`games/`）・値型・水平ポート契約（`ports/`）。SQLite にも Discord にも触らない |
| インフラストラクチャ | `infra/` | SQLite 永続化（`db/`）・YAML カタログ読み込み（`catalogs/`）・時刻・パス解決（`paths.py`） |
| 設定カタログ | `catalogs/` | 商品・確率表・配当表などの UI 非依存なゲームバランス/マスタ定義（YAML）。`infra/catalogs/` で型検証して読み込む |

## 最上位

| パス | 内容 |
|---|---|
| `main.py` | Composition Root（Bot 起動点）。設定を読み、`infra` と `services` を組み立て、`cogs/loader.py` で Cog を読み込む |
| `manage.py` | Composition Root（持ち主向け CLI 管理ツール）。`grant` でペリカ付与、`servers` で許可状況参照、`migrate [--db PATH] [--check] [--legacy-guild-id ID]` でスキーマ移行・事前検証（ここまでは `discord.py` 非依存）、`flows [--db PATH] [--days 7] [--guild ID]` で経済の蛇口・吐き口・お金の総量をサーバーごとに集計（読み取り専用。分類表は `domain/flows.py`）、`recall [--db PATH] [--apply] [--tag TAG] [--users] [--json PATH]` で資産の回収（インフレの巻き戻し・デノミ。一回きり。`--apply` は Bot を止めてから。本体は `infra/db/schema/recall.py`）と `recall-relief` でその補填 #377（`infra/db/schema/recall_relief.py`）、`announce 本文.txt [--title] [--guild] [--send]` で Bot と同じトークンで一時接続してお知らせを告知チャンネルへ出す |
| `config.example.json` | 設定ファイルの見本（トークンなどは空）。`config.json` を作るときのひな形 |
| `config.json` | 実際の設定（Bot のトークンなど）。**秘匿情報なので Git に入れない**（`.gitignore` 済み） |
| `config.json.migrated-to-server` | 古い設定ファイルの控え。`config.json.*` として Git に入れない |
| `catalogs/` | YAML の静的カタログ群（ショップ・スキン・遺物・債券・ミッション・イベント・地下作業・競馬・証券・帝愛・経済・ゲーム・会社） |
| `data/` | 実行時のデータ。`casino.db`（SQLite 本体）と `bot.lock`（二重起動の防止）。**Git に入れない** |
| `README.md` | 概要・コマンド一覧・導入手順・運用・docs への案内 |
| `CONTRIBUTING.md` | 開発環境の構築・検証コマンド・4 層アーキテクチャ規約・PR の出し方 |
| `docs/` | 機能ごとの、くわしい仕様（`casino.md`・`activity.md`（Discord Activity ポップアップモーダル UI 設定・運用）・`stocks.md`・`teiai.md`・`horse.md`・`labor.md`・`shop.md`・`admin.md`・`karakuri.md`・`adr/`（設計判断の記録）・`company.md`・`stream.md`・`tax.md`（週次の超過累進課税）・`glossary.md`（用語集の正本）・`financials.md`（台帳 kind と財務 3 表の集計 #185 ＋財務 3 表の画面 #186）・`consult.md`（`/相談` と GitHub issue・自動対応）・`denomination-plan.md`（デノミネーション計画・資産の回収）） |
| `STRUCTURE.md` | このファイル |
| `pyproject.toml` / `uv.lock` | Python のプロジェクト設定・ruff・pyright・pytest 設定と、依存の固定（uv） |
| `requirements.txt` / `requirements-dev.txt` | 実行に必要な依存 / 開発（テスト・lint・型検査）に必要な依存 |
| `LICENSE` | ライセンス |
| `.gitignore` | Git に入れないものの一覧（設定・DB・ログ・キャッシュなど） |
| `tests/` | 自動テスト（`domain/`・`infra/`・`cogs/`・`flows/`） |
| `scripts/` | 運用・素材ビルドスクリプト（`deploy.sh`: 本番へ配る。HEAD が `origin/main` と一致するときだけ、タグを打って rsync・再起動する / `build_visual_assets.py`: `rsvg-convert` で SVG 素材を `assets/visual/` の透過 PNG へ焼き込む / `build_3d_assets.py`: Blender Cycles PBR 3D 土台・立体サイコロ・チップ・筐体素材を `assets/visual/3d/` へ焼き込む / `fetch_emoji_icons.py`: スキンの絵柄のうち画像がまだない絵文字を Noto Emoji から `assets/visual/emoji/` へ取ってくる / `build_activity_sdk.sh`: `@discord/embedded-app-sdk` を `assets/activity/vendor/discord-sdk.mjs` へ単一 ESM バンドル化。`scripts/` 自体は本番配布から除外） |
| `assets/` | 同梱静的アセット（`fonts/MPLUS1p-*.ttf`・`fonts/ZenOldMincho-Bold.ttf`、`visual/`: 帝愛紋章・フィリグリー角飾り・チップ・裏面トランプ・スート・Eカード絵・黒札10役紋章・懐中時計・スロット絵柄・共通バッジ等の焼き込み PNG スプライト、`visual/emoji/`: スキンの絵柄の絵文字（Noto Emoji。出典は `NOTICE.md`）、`visual/3d/`: Blender PBR 焼き込みのポーカー楕円卓・チンチロ漆丼・ルーレット盤/球・5素材×6面の立体サイコロ・3Dチップ・スロット/パチンコ筐体・BJ/Eカード舞台・金属カード質感・金 IC チップ。ランタイムは Pillow のみで合成し最大幅 800px の WebP で軽量配信、`activity/`: Discord Activity ポップアップモーダル UI 一式 — `index.html`・`config.json`・`styles/`・`js/`・`vendor/discord-sdk.mjs`） |
| `.github/` | Issue テンプレート（`ISSUE_TEMPLATE/`）・PR テンプレート（`pull_request_template.md`）・GitHub Actions CI（`workflows/ci.yml`。main への push/PR で ruff・pyright・pytest を実行。`workflows/consult.yml` は `/相談` から公開した issue を Claude が下調べ・返信案・修正 PR まで進める。マージはしない） |

## `cogs/` — コマンドと画面

`loader.py` に列挙された `*_cog.py` / `cog.py` が Discord に読み込まれる Cog です。静的文言テーブル・AA・ラベル定義は各サブパッケージの `texts.py`（プレゼンテーション静的テキスト層）に分離しています。

| パス | 内容 |
|---|---|
| `loader.py` | 読み込む Cog モジュール一覧（`COG_MODULES`）と `load_all_cogs()`（`main.py` とテストで共有） |
| `shared/` | 共通 Discord 基盤（`bot.py` / `bridges.py` / `ui.py` / `texts.py` / `tasks.py` / `confirm.py` / `messages/` / `approval_guard.py` / `ranking.py` / `announce.py` / `amount.py` / `horse_display.py` / `logthrottle.py` / `visual/`（帝愛・地下カジノ共通デザインシステム: `theme.py`・`fonts.py`・`canvas.py`（2.5D ベベル・Bloom 発光・3D 土台ロード・800px WebP / Animated WebP 出力・`libwebp` 事前ウォーム）・`cards.py`・`dice.py`・`emoji.py`（絵文字を絵として描く。スキンの絵柄を画像へ反映））。`CasinoBot` と Cog 間ブリッジ（`bridges.py`: `BotBridges`・`resolve_bridge` / `require_bridge`・名目的基底クラス群。運営パネル操作は各機能ブリッジが自分の操作だけを宣言（ISP）し `(成功か, 説明)` 返却の契約を明示）し Service Locator なしで疎結合に連携、`tasks.py` で承認済みギルド走査を共通化、`logthrottle.py` で同じ原因の警告ログを間引く。`ui.py` の応答ヘルパ（`reply_embed` / `reply_error` / `reply_warn` / `reply_ok`）が `interaction.response.is_done()` を見て `response.send_message` / `followup.send` を振り分けるので、全 Cog のエラー応答はそれらへ統一されている。画像添付ヘルパ（`attach_embed_image` / `keep_embed_image` / `send_response_with_file` / `followup_with_file` / `edit_original_with_file` / `edit_message_with_file`）もここに集約。`cogs/` は `infra/` を import しない（ログは標準 `logging`） |
| `casino/` | `/カジノ`（`activity.enabled` のときだけ、`開く` で Activity 起動）。`cog.py` と進行演出・静的台本（`common.py`・`simple.py`・`blackjack.py`・`chinchiro.py`・`chinchiro_engine.py`（チンチロの卓の進め方。Discord の投稿に依存しない）・`chinchiro_table.py`（チンチロの卓・賭け台の描画。#104）・`manhunt_engine.py`（黒服狙撃の試合進行。IClock ベース・Discord 非依存）・`manhunt_ui.py`（黒服狙撃の共有 Embed・潜伏者秘匿 UI）・`pachinko.py`・`poker_engine.py`（テキサスホールデム卓の非同期進行エンジン・タイマー・エスクロー精算）・`poker_ui.py`（ポーカー卓の Discord 表示とボタン操作）・`kurofuda_engine.py`（黒札 1on1 の試合進行・タイマー・精算）・`kurofuda_embeds.py`（黒札の公開/秘匿 Embed 整形）・`kurofuda_ui.py`（黒札のロビー・盤面・Ephemeral 操作 UI）・`skin_preview.py`（ショップの演出スキンの購入前プレビュー）・`texts.py`・`visuals/`（全9ゲームの Activity 統一テーマ 3D/2.5D WebP レンダラー＆Eカードの緊張脈動の Animated WebP。スロット・ルーレット・チンチロ・パチンコは途中を文字だけで進め、絵は結果の1枚だけ。卓のゲームは盤面を絵だけで見せ、文字では重ねない。複数コマの描画は `ui.render_off_loop` で別スレッド: `blackjack.py`・`poker.py`・`kurofuda.py`・`ecard.py`・`chinchiro.py`・`slot_roulette.py`・`pachinko.py`・`manhunt.py`）） |
| `activity/` | Discord Activity（ポップアップモーダル UI）の同一プロセス HTTP/WebSocket プレゼンテーション層（`cog.py`・`auth.py`（HMAC トークン・Discord OAuth2・`dev_bypass` loopback 制限）・`ecard_engine.py`（AI / PvP 対応 Eカードエンジン）・`schemas.py`（秘匿情報非漏洩シリアライザ）・`solo_manager.py`（ソロ 5 ゲーム実行・セッション共有）・`rooms.py`（マルチ 5 卓のルーム台帳・WebSocket 配信）・`server.py`（`aiohttp.web`・`/.proxy` 透過・静的配信）） |
| `economy/` | `/ペリカ`。`cog.py`・`embeds.py`（残高・デイリー・返済・破産・ミッション・履歴の画面）・`balance_card.py`（`/ペリカ 残高` の帝愛ブラックカード型ステータスカード WebP 描画・3D 金属質感＆IC チップ）・`boards.py`（ランキング・掲示板自動更新）・`financials.py`（財務 3 表ビュー：B/S・P/L・C/F タブと期間切替・残高の 📊財務3表 ボタン・`/ペリカ 財務`。#186） |
| `teiai/` | `/ペリカ 帝愛` のパネル（`panel.py`）と海外逃亡の演出（`escape.py`）、静的 AA・状態文言（`texts.py`） |
| `kyosai/` | `/共済`。帝愛共済（#34・#193・#194・#255・#253・#239）の持ち口のオファー枠（売り/買い/バンド）売買・枠競り・逆競り・帝愛競り・動議と配当。`cog.py`（`状況`・`板`・`オファー`・`動議` のコマンド・毎分の見回り（事後交差スキャン #251 を含む）・動議ボタンのブリッジ）・`panel.py`（`/共済 状況` の口座・ガバナンスのパネル（譲渡可能口数とロック内訳の表示 #239・最良気配サマリと `/共済 板` への案内・帝愛競り入札ボタン/モーダル・動議の投票 Select と投票画面）と動議・オファー競り・逆競りの告知整形 #239）・`board_panel.py`（`/共済 板` の P2P 市場パネル（気配板 #252 と選択中半板の併置・1 ステップ売買/逆競り売り入札モーダル #237・#239・row 2 の待機入札（standby。買い/売り両対応）取消 Select #255））・`offer_panel.py`（`/共済 オファー` の Composite オファー枠ツリー管理 UI のパネル本体（定価/競り切替（買いの競り=逆競り #239）・削除・公開競り/逆競り開始告知 #239）。部品は `offer_format.py`（枠の見出し・ツリー表示・半板・パネルの埋め込み）・`offer_modals.py`（作成・編集の3欄モーダル）・`offer_pickers.py`（売り/買い/バンドの向き・対象を選ぶ画面）に分けた）。ほかに `house_auction.py`（帝愛の競りへの入札の共通処理。`/共済 状況` のパネルと `/共済 板` のパネルの両方から使う） |
| `poll/` | `/投票`。誰でも作れる賛成・反対の二択投票（`cog.py`・`views.py`） |
| `consult/` | `/相談`。運営への相談の受付（`cog.py`: 送る前のプレビュー・持ち主への DM・判断ボタン・issue が閉じたときの DM。`views.py`: フォーム・プレビュー・判断ボタン・表示） |
| `shop/` | `/ショップ`。`cog.py`・`actions.py`・`embeds.py`・`texts.py`・`views.py`・`discord_ops.py`（ロール・ニックネーム反映） |
| `horse/` | `/競馬`。`cog.py`・`cards.py`・`betting.py`・`stable.py`・`views.py`（ファサード） |
| `market/` | `/証券` と債券定期処理。`cog.py`・`feed.py`・`bond_cog.py`・`embeds.py`・`bond_embeds.py`・`market_chart.py`・`fund_chart.py`（PNG チャート描画。Pillow）・`fund_views.py`（投資信託ファンドの投資家パネル `/証券 ファンド` と社長運用パネル `/会社 状況`）・`orders/`（注文フローのパッケージ: `common.py`（確認・セッション・口数計算）・`spot.py`・`margin.py`・`option.py`・`bond.py`、`__init__.py` で従来どおり全シンボルを再エクスポート）・`views.py` |
| `loan/` | `/貸付`。ユーザー同士の貸し借り（`cog.py`・`embeds.py`・`views.py`） |
| `p2p/` | プレイヤー間の市場と競り（`cog.py`・`embeds.py`・`views.py`） |
| `labor/` | `/地下 作業`・`/地下 ランキング`。クリッカー、作業員の雇用、鉱石の掘り出し（`cog.py`・`embeds.py`・`views.py`） |
| `company/` | `/会社`。会社の設立・事業所の増築・出荷・維持費・会社一覧（`cog.py`・`embeds.py`・`pick.py`・`texts.py`・`views.py`・`broadcast.py`（お知らせ IR・決算速報の告知チャンネルへの投稿）） |
| `quiz/` | `/クイズ`。`cog.py`・`embeds.py`・`texts.py`・`views.py`（4 択クイズと報酬） |
| `raffle/` | 抽選（くじ・ビンゴ）。毎日の自動開催、参加費の預かり、締切の精算、ビンゴの実況（1 つの投稿を書き換える）（`cog.py`・`embeds.py`・`views.py`） |
| `event/` | 突発イベントの告知（`cog.py`・`texts.py`、1 日 1 回、30 分だけ勝ち分が増える）。からくりが決めた特別イベントも、時間が来たら開く |
| `weekly/` | 週間ランキングの自動発表（毎週月曜 0 時）と限定称号の付与（`cog.py`・`embeds.py`） |
| `karakuri/` | からくり（自動運営）の定期処理。週を締めた日誌（持ち主の DM とみんな向けの週報）と、見張りの知らせ（`cog.py`・`embeds.py`）。調速機の予告と判断の知らせ（`governor_embeds.py`）。呼び込み・お題・店番の知らせ（`promo_embeds.py`） |
| `admin/` | サーバー承認と `/運営` コマンド。`cog.py` はコマンド宣言・ブリッジ提供・リスナの薄い入口で、ビジネスロジックとハンドラ本体は `approval_ops.py`（承認・`owner_only`・パネル操作・`handle_button`）・`economy_ops.py`・`content_ops.py`・`feature_ops.py` へ、対象ギルド解決は `targets.py` へ寄せている（お知らせの一斉送信は `broadcast.py` で、`manage.py announce` と共有。ほかに `embeds.py`・`texts.py`・`views.py`・`purge.py`、`/運営 相談` は `consult_ops.py`） |
| `help/` | `/help`。カテゴリ別の案内（`cog.py`・`texts.py`） |
| `stream/` | `/配信`。誰かの配信へのスパチャ（送金と同じ規則）と、配信者の勝敗への山分け賭け（`cog.py`・`views.py`） |

## `services/` — アプリケーションサービス

`cogs/` と `domain/`・`infra/` を仲介し、ユースケース単位のトランザクション・時刻取得・状態遷移を調停します（Constructor DI でリポジトリ・ポートを受け取り、`: Any` 抜け道や Service Locator を持たない）。

**Cog は Repository を持たない。** 状態を変える処理・時刻を伴う処理・表示用の読み取りは、すべて Service のメソッドを通す。例外は `IGuildRepo`（サーバーの許可・告知先・表示の設定。全 Cog が共有する Discord 側の設定）だけで、`tests/infra/test_architecture_ports.py` が守る。Service は Repository を公開属性にしない（`svc.wallet.for_guild(...)` のような素通りを作らない）。

| パス | 内容 |
|---|---|
| `container.py` / `__init__.py` | `ServiceRegistry`、`build_services()` |
| `session.py` | `Sessions(ISessionGuard)`。同じ人が同時に複数のゲームを始めないようにする排他制御 |
| `casino.py` | `CasinoService`。カジノ開始検証・escrow預かり・RTP/イベント補正・精算・記録 |
| `market.py` | `MarketService`。市場価格進行・ボラティリティ/決算更新・保有スナップショット |
| `horse.py` | `HorseService`。定時レース生成・締切オッズ確定・発走精算の調整。`desk(guild_id)` でサーバーごとの競馬窓口 `HorseDesk`（出走表・馬券・厩舎）を返す |
| `economy.py` | `EconomyService`。デイリー受取・送金・残高カード・ミッション・履歴・週間ランキングの発表と補完 |
| `labor.py` | `LaborService`。地下作業の操作（働く・受け取る・雇用・強化・発掘品の合体）・ランキング・クリック履歴レポート |
| `loan.py` | `LoanService`。個人間貸付（提案・募集・承諾・辞退・取り下げ・返済・期日チェック）の調停 |
| `company.py` | `CompanyService`。会社の設立・出資・引き出し・出荷・増築・種類の変更・定時精算 |
| `fund.py` | `FundService`。投資信託（ファンド運用会社）の一覧・詳細・購入・解約・リバランス・報酬設定・定期更新 |
| `teiai.py` | `TeiaiService`。帝愛への返済・種銭・自己破産・海外逃亡・帝愛銀行（預金・CDS）・破産猶予の時間切れ |
| `kyosai.py` | `KyosaiService`。帝愛共済（#34・#193・#194・#255・#251）の持ち口の照会・オファー枠（符号付き相対バンド）管理と分割購入・マルチユニット競り入札/精算・帝愛競り・動議・配当・事後交差スキャンの調停 |
| `ranking.py` | `RankingService`。ランキング描画の読み取り専用の問い合わせ（`for_guild` でサーバーを絞る） |
| `quiz.py` | `QuizService`。クイズの出題・挑戦・回答・取り下げ・期限の精算・運営の追加と削除 |
| `raffle.py` | `RaffleService`。抽選の募集・参加・中止・締切の精算と、自動開催の判定（`scheduled_due`） |
| `p2p.py` | `P2PService`。プレイヤー間の出品・購入・入札・取り消し・締切の精算 |
| `poll.py` | `PollService`。投票（/投票）の作成・投票・票数の書き換え・締切の精算 |
| `consult.py` | `ConsultService`。相談（/相談）の受付・持ち主の判断（公開すると GitHub issue）・非表示・閉じた issue の見回り |
| `event.py` | `EventService`。突発イベントの告知状態と、持ち主が開く特別イベント |
| `admin.py` | `AdminService`。運営の付与・残高の設定・還元率・パチンコの集計 |
| `financials.py` | `FinancialsService`。台帳（ledger）の期間を切った P/L・C/F（財務 3 表）の集計（#185。集計ルールは `domain/financials.py` の純粋ロジック） |
| `shop.py` | `ShopService`。ショップ・帝愛の競売・持ち物・称号解決の調停 |
| `karakuri.py` | `KarakuriService`。からくりの週の締め（`karakuri_weeks` への記録）と、見張りの材料集め |
| `governor.py` | `GovernorService`。からくりの調速機の案・予告後の記録・本番とお試しの切り替え |
| `promo.py` | `PromoService`。からくりの呼び込み・お題・店番の、週の計画作りと、開く時間のイベントの判定 |
| `stream.py` | `StreamService`。配信（/配信）のスパチャ（送金と同じ規則）と勝敗賭けの調停 |

## `domain/` — 純粋なルール・値型・ポート契約

### `ports/` — DIP 水平インターフェース（名目的基底クラス群）

**契約の住み分け（Wave 4）**: 静的型だけで LSP を 100% 保証できる単一コールバック契約は `Callable` 型エイリアス＋`noop_*` / `compose_*` 関数（形式的型付け。関数・クロージャ・束縛メソッドをそのまま渡せる）で表し、複数メソッド・状態・不変条件・実行時 `isinstance` 契約を持つ領域（`ports/repos/`・`ports/contracts/`・`cogs/shared/bridges.py` の `BotBridges` 登録対象・`infra/db/` の逐次継承チェーン）は名目的基底クラス（`I*`、`raise NotImplementedError`）のまま維持する。`Protocol` / `Callable` は純粋契約層（`ports/bridges/`・`games/`）に限り許可し、それ以外の本番コードでは `abc` / `Protocol` / `ABC` を禁止するガードが `tests/infra/test_architecture_ports.py` にある。

| パス | 内容 |
|---|---|
| `catalogs.py` / `catalog_types/` | `ICatalogs` カタログ取得契約と責務別公称データ契約（`shop`・`economy`・`market`・`games`・`company`） |
| `clock.py` | `IClock`（現在時刻・日付・UTCオフセット・タイムスタンプの抽象契約） |
| `issues.py` | `IIssueTracker`（相談を公開の issue にする・閉じたものを見つける契約）と、設定が無いときの `DisabledIssueTracker` |
| `session.py` | `ISessionGuard`（二重プレイ防止セッション管理の契約） |
| `repos/` | 領域別 DB リポジトリ用名目的基底クラス群（`base.py`・`economy.py`・`teiai.py`・`market.py`・`social.py`・`games.py`・`karakuri.py`・`bundle.py` / `__init__.py` で `IRepositoryBundle` 等を集約再エクスポート）。全リポジトリポートの引数・戻り値の辞書契約は `contracts/` の `TypedDict` または正確な組み込み型で型付け済み（`dict[str, Any]` は 0 件。`tests/infra/test_architecture_ports.py::test_ports_repos_no_dict_any` が AST で恒久検証） |
| `contracts/` | ポートの戻り値に使う型付きの値型・行モデル（catalogs 非依存）。責務別サブモジュール（`core.py`（値型とジェネリックな `HoldingBook[RowT]`・`LoanBook[RowT]`）・`social.py`（出品/抽選/投票/クイズ/労働等の行）・`games.py`（馬/レースの行）・`market.py`（現物/建玉/オプション/債券/決算/市場イベント/チャートの行と派生ペイロード）・`teiai.py`（共済の競り/オファー枠/動議・貸付・CDS の行と値型・派生ペイロード））に分割し、`__init__.py` で全シンボルを再エクスポート。`from domain.ports.contracts import X` は従来どおり使える。`ports/repos/` の全リポジトリメソッドの辞書引数・戻り値はここの `TypedDict` で表され、`dict[str, Any]` は使わない |
| `bridges/` | リポジトリ・サービス間の循環を防ぐ細粒度ブリッジ契約。住み分け: 単一メソッドの純粋コールバックは `Callable` 型エイリアス（`GraceEnterHook`・`ExcessLossSink`・`BankruptExecutor`・`ValuationSource`・`AssetSeizureStep` 等）＋ `noop_*`（LSP 準拠の既定動作）・`compose_*`（OCP の束ね）関数、複数メソッド・不変条件の契約は名目的基底 `I*` ＋ `NoOp*` のまま。責務別サブモジュール（`debt.py`・`bank.py`・`margin.py`・`seizure.py`・`loans.py`）に分割し、`__init__.py` で全シンボル（クラス・関数・型エイリアス）を再エクスポート |

### `games/` — ゲームのルール（純粋な計算）

| パス | 内容 |
|---|---|
| `slot.py` | スロット（3×3 の盤面・#180）。出目の重み、縦・横・斜め 8 ラインの揃い判定と払い戻し倍率、還元率（RTP）の計算 |
| `roulette.py` | ルーレット。賭け方と払い戻し |
| `blackjack.py` | ブラックジャックのルール |
| `chinchiro.py` | チンチロの役と勝敗 |
| `jackpot.py` | チンチロのジャックポット抽選と配当計算（#104） |
| `pachinko.py` | パチンコ。当たりの確率、リーチ・予告の抽選、還元率の計算 |
| `manhunt.py` | 黒服狙撃。環状4部屋・NPC 思考（期待値＋バースト回避重み付き抽選）・90秒チェスクロック・倍プッシュ・6ターン心理戦の純粋ルール |
| `poker.py` | テキサスホールデム（`/カジノ ポーカー`）。純粋なルール・役判定・ポット計算・帝愛ディーラー AI |
| `kurofuda.py` | 黒札（`/カジノ 黒札`）。地下カジノ序列心理戦・全 10 種 18 枚の 1on1 純粋ルール・状態機械 |
| `rtplevel.py` | 還元率のレベル（1〜6）と `MIN_BET`。RTP プロファイルは単一メソッドの純粋戦略なので `RtpProfile`（Callable エイリアス）＋ `fixed/roulette/pachinko_rtp_profile` ファクトリ関数で表す（`IRtpPolicy` は不変条件を持つため名目的基底のまま） |

### ドメインモジュール（DB・Discord 非依存）

| パス | 内容 |
|---|---|
| `types.py` | 結果データクラス（`DailyResult` 等）と共有定数（`INITIAL_BALANCE`・`DAILY_*`・`asset_groups` 等） |
| `errors.py` | 構造化エラー・通知イベント（`Failure`・`Notice`・`fail`・`notice`） |
| `approval.py` | サーバー許可リストと承認状態の純粋判定 |
| `features.py` | 機能のオン・オフ（サーバーごと。#99）。止めるのは「新しく始めること」だけで、進行中のものはいつもどおり精算する |
| `nick.py` | 称号をニックネームの後ろに付け外しする文字列処理 |
| `relics.py` | 発掘品の効果（持っている間、種類ごとに +1%） |
| `labor.py` | 地下作業の数字・鉱石の表・抽選・契約の決済の計算 |
| `horse.py` | 競馬の数字とレースのシミュレーション |
| `market.py` / `market_events.py` / `rumor.py` | 証券の価格変動・売買計算・チャート / ボラティリティ予報と相関崩壊警報 / 平時の噂イベントと情報漏洩度 PIN（#155） |
| `options.py` | オプションの値付け・銘柄表示名 |
| `bonds.py` | 債券の種類・利率・期間と、銀行の超過準備 S に連動するジャンク債の信用スプレッド λ(t) = λ0 + Δλ(S)（#190） |
| `rates.py` | 金利の共通計算（1日あたり・連続複利。#33・#18。r_f は帝愛銀行の準備率に連動）。発行見積もりの λ(t) 反映と満期前売却価格（HJB 無差別買戻 × 生存確率 exp(-λ(t)τ)。#190） |
| `yield_curve.py` | 厳密無裁定 CIR 期間構造＋流動性凸ポテンシャルのイールドカーブ純粋モデル（#131）。HJB 無差別価格から限界利回りカーブと信用取引基準金利を導出 |
| `stream.py` | 配信（/配信）の数字と計算（スパチャは送金と同じ規則、勝敗賭けは山分け） |
| `teiai.py` | 帝愛ファイナンス（借金・身分・銀行）の数字 |
| `teiai_market.py` | 帝愛の期間限定出品（#72）。1日の出品計画・競売の値下がり・闇市品の開封（乱数は呼び出し側から渡す） |
| `kyosai.py` | 帝愛共済（#34・#193・#194・#255・#251・#239）の数字と計算（固定総口数の持分・配当・超過損失の負担・符号付き相対バンドのオファー枠・継承/自動単価/実効口数/マルチユニット競り配分・事後交差の幾何平均約定価格 `geometric_cross_price`・band 競り盤の同時ネッティング精算 `allocate_band_auction_netting` #239 Phase B） |
| `kyosai_auction.py` | 帝愛共済の競りの配分（マルチユニット競り `allocate_auction_bids`・逆競り `allocate_reverse_auction_bids` #239 Phase A・band 競り盤の同時ネッティング精算 `allocate_band_auction_netting` #239 Phase B・必要入札額と押し出し判定）。純粋関数だけ |
| `cdx.py` | サーバー全体 CDX トランチの数理モデル（#287。Merton 構造型 × 1ファクター・ガウス・コピュラ × HJB） |
| `fund.py` | 投資信託（ファンド運用会社）の純粋な計算・ルール（運用・売買・積立） |
| `recall.py` | 資産の回収（インフレの巻き戻し・デノミ）の計算。一回きりの移行で使う（`docs/denomination-plan.md`） |
| `schedule.py` / `schedule_order.py` | 今日・明日の予定表（くじ・ビンゴ・競馬・突発イベントの時刻を日付とサーバーIDから並べる）/ 証券の時間指定（予約）注文の時刻パースと定数（#438） |
| `flows.py` | 経済の蛇口と吐き口の集計（`manage.py flows`）の純粋ロジック |
| `company.py` | 会社の数字（建設費・生産と倉庫・日替わりの状態と相場・出荷額・維持費） |
| `living_cost.py` | 資産比例の生活費の純粋計算（#259。免除額を超えた純流動資産に対する日次徴収額） |
| `thermostat.py` | 帝愛銀行の最前線サーモスタット（熱量と器の時間推移・符号付きの熱量・分割不変な流入/損失の配分・バッチの純額） |
| `loans.py` | 貸し借りの利息計算（日割りの単利） |
| `p2p.py` | プレイヤー間取引のルール（値段幅・手数料・入札幅・延長） |
| `poll.py` | 投票（/投票）の数字と、表示する票数の計算（書き換えの上限など） |
| `consult.py` | 相談（/相談）の種類・上限、利用者の文字の無害化（`clean`）、相談番号・仮名（HMAC）、公開する issue の題名と本文 |
| `raffle.py` | 抽選の形式（くじ・ビンゴ）と、毎日の自動開催の時刻・日替わりの形式の計算 |
| `bingo.py` | ビンゴ（75 球・5×5・中央 FREE）のカード作成、球を引いて最初のビンゴまで進める計算、賞金の山分け |
| `shop.py` | ショップの商品カタログ |
| `skins.py` | ゲーム演出スキン定義 |
| `karakuri.py` | からくりのはかり（お金の増え方を地力・運・その他に分ける）と見張りの純粋ロジック |
| `governor.py` | からくりの調速機。利息・生活費・還元率の段の決め方の純粋ロジック |
| `promo.py` | からくりの呼び込み・お題・店番。イベントのゲームと時刻、ミッションの出やすさ、特価の決め方の純粋ロジック |
| `missions.py` / `events.py` / `weekly.py` / `earnings.py` | デイリーミッション / 突発イベント / 週間集計 / 決算ジャンプ |
| `history.py` | ペリカの増減履歴の行整形 |
| `financials.py` | `ledger.kind` の語彙・C/F 3 区分（営業/投資/財務）・P/L（収益/費用/振替除外）の分類と期間集計の純粋ロジック。旧行（kind=''）の reason フォールバック分類と期間（今日/今週/通算/任意 `[since, until)`）の切り方もここ（#185） |
| `quizimport.py` / `quizpay.py` / `duration.py` | クイズ一括入力 / 出題報酬 / 期間文字列パース |

## `infra/` — 技術詳細・永続化・I/O

| パス | 内容 |
|---|---|
| `paths.py` | ルート・`catalogs/`・`config.json`・`data/casino.db` の基準パス解決 |
| `catalogs/` | `catalogs/*.yaml` を責務別に読み込み・Pydantic 型検証・キャッシュするパッケージ（`loader.py`・`shop.py`・`economy.py`・`games.py`・`market.py`・`company.py`、`YamlCatalogs(ICatalogs)`） |
| `clock.py` | `ConfigClock(IClock)` とタイムゾーンに基づく現在時刻・日付の取得 |
| `github_issues.py` | `GitHubIssueTracker(IIssueTracker)`。GitHub REST API で相談の issue を作る・閉じたものを探す・非表示にする（aiohttp。トークンはログに出さない） |
| `version.py` | `read_version()`。デプロイ時にタグから書き出す `VERSION` を読む（無ければ `dev`）。`main.py` が `CasinoBot.version` へ渡し、`/help` と起動ログに出す |

### `infra/db/` — SQLite 永続化・独立リポジトリ群

| パス | 内容 |
|---|---|
| `base.py` | `EcoDb`（共有 DB 接続・ロック・`tx()`・`close()`）、`ScopedRepo`（ギルドスコープ共通基底。`_one()`/`_all()` は行→辞書の定型取得）、`validate_guild_id()` |
| `sql_loader.py` / `sql/` | 外部 `.sql` ファイル（`-- name: <query>` 規約）の軽量ローダー・キャッシュと SQLFluff 管理対象クエリ群。`earnings.sql`・`market_events.sql`・`pachinko.sql`・`stream.sql` に加え、`account.sql`・`bonds.sql`・`margin.sql`・`options.sql`・`loans.sql` と `bank/`・`kyosai/`・`debt/` 配下の各モジュールのクエリを収録（対応する `infra/db/*.py` は `sql("<名前空間>", "<クエリ名>")` で参照） |
| `schema/` | ドメイン別 DDL（`ddl/__init__.py`・`core.py`・`teiai.py`・`market.py`・`horse.py`・`labor.py`・`company.py`・`shop.py`・`social.py`・`discord_ui.py`・`telemetry.py`・`karakuri.py`（からくりの週の記録・調速機の判断・週の計画）・`fund.py`（投資信託）・`legacy_arena.py`（廃止済みの地下闘技場。凍結））と互換ファサード（`tables.py`）、`PRAGMA user_version` ベースの連番マイグレーションランナー（`runner.py`）、移行前後の会計・資産不変条件検証（`invariants.py`）、v0 補助移行（`migrations.py`）、一回きりの資産の回収とその補填（`recall.py`・`recall_relief.py`。`manage.py recall`・`recall-relief` から使う）、および v0→v35 段階移行（`migrations_v1.py`〜`migrations_v35.py`。v8 は複合自然キー移行、v9 は噂イベント・PIN・裏情報メモの共通シグナル #155、v10 は共済のオファー枠 #193、v11 はオファー枠の競り #194、v12 は抽選のビンゴ、v13 は演出の装備の枠をゲームごとに分割、v14 はオファー枠の向き side 列 #234、v15 はオファー枠の符号付き相対バンド [L, U] + net_delta への表再構築 #255、v16 はオファー枠競り入札の status に standby（返金済み補欠。escrow=0 強制）を追加する表再構築 #255、v17 はオファー枠競り入札に side（buy/sell）・locked_units（譲渡ロック）を追加し auction の side 制限を撤廃する表再構築 #239、v18 はオファー枠の side に絶対バンド band_abs を追加する表再構築 #238、v19 は週次期間課税・損益通算・損失繰越テーブル #280、v20 は会社の生産停止フラグ paused 追加と既存会社への資本金 8 万の一度きり付与 #257、v21 は業績連動型の会社債テーブル #273、v22 は個人別破産 CDS の廃止とサーバー全体 CDX トランチテーブル #287、v23 は絶対バンド band_abs の競り一時ガード解除 #302、v24 は会社側からの発信（お知らせ IR・決算速報）、v25 は地下闘技場の廃止（未精算の賭けを払い戻し、表を削除）、v26 は突発イベントの上乗せの 1人あたり合計上限、v27 は名前を変えられる限定称号の人ごとの名前、v28 は資産の回収の実行履歴、v29 は相談の受付、v30 は旧 #71 出資 company_stakes の現在価値現金強制償還 #321、v31 は海外逃亡のカタギ時間回復タイマー列 #422、v32 は地下作業員の 4 役職リニューアルに伴う契約中作業員の返金リセット、v33 は投資信託ファンドのテーブル追加、v34 は投資信託の自動積立プラン fund_sip_plans テーブル追加、v35 は証券の時間指定予約注文 scheduled_orders テーブル追加 #438） |
| `repositories.py` | `RepositoryBundle` と `open_repositories()`（全リポジトリの構築・ブリッジ接続・`for_guild(gid)` スコープ切り替え・`db` 管理） |
| `lazy_bridges.py` | 初期化時の循環参照を 1 パスの Constructor DI へ解決する遅延デリゲート。複数メソッドの名目的契約（`IDebtLifecycleHook`・`IStatusReader`・`IMarginCollateralGuard`・`IOverdueLoanCollector`）は `LazyBridgeBase[T]` 多重継承の `Lazy*` クラス（全メソッド明示で Pyright の完全な型検証を維持）、単一メソッドの `Callable` 契約は `lazy_*` ファクトリ関数（解決した束縛メソッドを呼ぶクロージャを返す。例: `lazy_excess_sink(lambda: kyosai.charge_excess_for)`） |
| `account.py` / `inventory.py` / `profile.py` / `discord_posts.py` | 複数リポジトリが共有する単一所有プリミティブ。`AccountCore`（口座残高・台帳記帳・借金ライフサイクルフック）、`InventoryCore`（`inventory` 所持数の読み書き）、`ProfileCore`（`user_equipment` / `user_buffs` 装備・消耗バフの読み書き）、`discord_posts.py`（全 9 ドメインの Discord 投稿メタデータ単一書込ヘルパー） |
| `escrow.py` / `wallet.py` | 賭け金預かり・精算（`EscrowRepo`）と残高・デイリー・ランキング・統計・送金（`WalletRepo`）。`WalletRepo` は台帳の期間読み出し（`ledger_rows_between`・`balance_at`。財務 3 表の集計用・#185）も持つ |
| `assets.py` / `auction.py` / `bonds.py` / `company.py` / `crypto.py` / `earnings.py` / `events.py` / `guild.py` / `horse.py` / `labor.py` / `loans.py` / `margin.py` / `market.py` / `market_events.py` / `notices.py` / `options.py` / `p2p.py` / `pachinko.py` / `poll.py` / `consult.py` / `quiz.py` / `race.py` / `raffle.py` / `records.py` / `relics.py` / `rtp.py` / `shop.py` / `stream.py` | 機能別の独立リポジトリ群。`assets.py` の資産コレクタと `debt/`・`company.py` の差し押さえ/換金/競売ステップは、単一メソッドのラッパークラスではなく `AssetCollector` / `AssetSeizureStep` / `LiquidationStep` / `SeizureValueStep`（Callable）を返すファクトリ関数（各 `domain/ports/repos/` 契約を実装するリポジトリの束縛メソッドもそのまま渡せる） |
| `karakuri.py` | `KarakuriRepo`。からくりの集計の読み取り（`flows_reader.py` を再利用）と、`karakuri_` で始まる表の読み書き |
| `governor.py` | 調速機がいま効かせている段の読み取り。利息（`bank/`）・還元率（`rtp.py`）・生活費の計算から使う関数 |
| `promo.py` | からくりの週の計画のうち、いま効いているものの読み取り。ミッション（`records.py`）とショップの特価から使う関数 |
| `flows_reader.py` / `fund.py` | `manage.py flows` の経済集計の読み取り専用クエリ（DB には一切書かない）と、投資信託（ファンド運用会社）の永続化リポジトリ |
| `bank/` | `BankRepo`（帝愛銀行・破産猶予・CDS）の責務別パッケージ。逐次継承チェーンで `base.py`（コンストラクタ・手元現金の同期）→ `thermostat.py`（熱浴の内部状態）→ `deposits.py`（信託預金の読取・利率・入出金）→ `reserve.py`（準備率・ロック・`bank_status`）→ `flow.py`（入出金ウォーターフォール）→ `interest.py`（金利遷移・信託利息・利得税）→ `house.py`（胴元口座）→ `grace.py`（破産猶予）→ `cds.py`（CDS）。`__init__.py` が最終クラス `BankRepo` を再エクスポートし、`from infra.db.bank import BankRepo` は従来どおり使える |
| `debt/` | `DebtRepo`（借金・身分・強制執行・種銭・自己破産・海外逃亡）の責務別パッケージ。逐次継承チェーンで `base.py`（コンストラクタ・身分と借金の読み取り）→ `lifecycle.py`（利息・後始末・天引き）→ `ops.py`（強制執行と借金の発生）→ `repay.py`（返済）→ `escape.py`（海外逃亡）→ `bankrupt.py`（自己破産）。差し押さえ `seizure.py`・換金 `liquidation.py`・競売査定 `seizure_value.py` は `AssetSeizureStep` / `LiquidationStep` / `SeizureValueStep`（Callable）を返すファクトリ関数群。`__init__.py` が最終クラス `DebtRepo` と戦略ステップ群を再エクスポートし、`from infra.db.debt import DebtRepo` は従来どおり使える |
| `kyosai/` | `KyosaiRepo`（帝愛共済 #34・#193・#194・#255・#251・#239。口・配当・超過損失の請求・回収と帝愛の持ち口の競り・ネスト可能な符号付き相対バンドのオファー枠・枠競り・逆競り・両建て band 競り盤・動議・事後交差スキャン `kyosai_post_cross_scan`）の責務別パッケージ。逐次継承チェーンで `base.py`（コンストラクタ・口の管理と引き戻し・`DAY`）→ `excess.py`（超過損失の請求）→ `daily.py`（毎日の配当と休眠回収）→ `offer_frames.py`（オファー枠の作成・編集・削除・失効とペア上限）→ `offers.py`（分割購入・売却・事後交差スキャン #251・譲渡可能口数による売り側実効の制限 #239）→ `auction.py`（帝愛競り）→ `offer_auctions.py`（オファー枠競りの入札・押し出しの standby 降格と全額返金・待機入札の一覧と手動取消 #255。逆競り（buy 枠の競り）の売り入札（譲渡ロック locked_units）・安い順優先の押し出し #239 Phase A。両建て band 競り盤の両サイド入札・押し出し #239 Phase B）→ `offer_settle.py`（締切の精算: active 優先＋standby 遅延評価の動的調節精算 #255・逆競り盤の締切配分 #239 Phase A・両建て band 競り盤の同時ネッティング精算 #239 Phase B・入札エスクローの回収）→ `motions.py`（動議と投票）→ `status.py`（表示用まとめ）。`__init__.py` が最終クラス `KyosaiRepo` と `DAY` を再エクスポートし、`from infra.db.kyosai import KyosaiRepo` は従来どおり使える |

## `tests/` — 自動テスト

`uv run pytest -q` で実行します。本体の 4 層構成に対応したディレクトリに分かれています。

| パス | 内容 |
|---|---|
| `conftest.py` | テスト共通の準備（`ScopedRepo.for_guild`・`RepositoryBundle.for_guild` シングルスコーピング、ミッション・イベント固定など） |
| `support.py` | テスト共有ビルダー（`make_test_bot`・`make_*_cog`・`make_casino_deps` 等） |
| `fakes.py` | discord の型を受け取る関数へテスト用フェイクを渡すための型検査境界（#62） |
| `domain/` | 純粋ドメインロジック・`domain/games/` の単体テスト |
| `infra/` | `catalogs/*.yaml` 検証・DB 永続化・v0 からの無損失マイグレーション＆冪等性検証（`test_migrations.py`）・`RepositoryBundle` ギルド分離・ポート境界＆規約ガード（`test_architecture_ports.py`）・Bridge OCP/ISP/LSP 検証（`test_bridge_ocp_lsp.py`）・外部 `.sql` 規約＆`EXPLAIN` 静的検証（`test_sql_files.py`）・銀行・証拠金・P2P 等のテスト |
| `cogs/` | Cog・埋め込み・モーダル・承認・共通 UI 部品・ビジュアル描画（`test_luxury_visuals.py`・`test_skin_visuals.py`（スキンの色・絵柄が画像に届いているか））のテスト |
| `flows/` | コマンド一覧・画面フロー全体の統合検証（`test_flows.py`） |

## 変更するとき、どこを見るか

- 数字・商品・確率・ヘルプ定義などを調整したい: `catalogs/*.yaml`（型検証は `infra/catalogs/`）または `domain/`。
- 画面・文言・Discord 操作を変えたい: `cogs/` 配下の各機能サブパッケージと `cogs/shared/`。
- DB の表や列を足したい: `infra/db/schema/` と対応する `infra/db/*.py`。
- 新しい機能を足す: ルールと契約を `domain/`、永続化を `infra/db/`、コマンドと UI を `cogs/`、テストを `tests/` に置く。

