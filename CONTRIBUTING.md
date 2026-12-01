# 貢献ガイド（CONTRIBUTING）

`discord-casino-bot` へのバグ報告・機能提案・改善提案・Pull Request（PR）を歓迎します。このガイドでは、開発環境の構築、検証コマンド、設計・コーディング規約、および PR 提出時の手順をまとめています。

> **前提**: 本プロジェクトは、ゲーム内仮想通貨「ペリカ」で遊ぶ友達向けの Discord Bot です。現実の金銭・換金・課金とは一切関係のない設計を維持してください。

## 開発環境のセットアップ

### 1. Python 環境（Bot 本体・テスト）

推奨環境は Python `>=3.11` と `uv` です（設定は [pyproject.toml](pyproject.toml) と `uv.lock` に固定されています）。

```sh
git clone https://github.com/fatcorn753/discord-casino-bot.git
cd discord-casino-bot
uv sync --locked
```

`uv` を使わない場合は、`.venv` を作成して実行用・開発用の依存をインストールします。

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt -r requirements-dev.txt
```

Bot をローカルで起動する場合は `config.example.json` を `config.json` にコピーして設定します（`config.json` と `data/` は `.gitignore` 済みです。テスト実行のみであれば `config.json` は不要です）。

### 2. Node.js 環境（Discord Activity フロントエンド）

`web/activity/` を変更・検証する場合は、TypeScript / Vite の依存をインストールします。

```sh
cd web/activity
npm ci
```

### 3. エディタ設定

VS Code 向けの設定が `.vscode/settings.json` に用意されており、Python ファイル保存時に `ruff` による整形・自動修正・import 整理が有効になります。

## PR 提出前の検証コマンド

変更を加えたら、PR を出す前に以下のチェックをすべて通してください。

```sh
# 1. Lint とフォーマット確認
uv run ruff check .
uv run ruff format --check .

# 2. 静的型検査（0 errors が基準）
uv run pyright

# 3. 自動テスト（アーキテクチャ境界ガード・コマンド整合テストを含む）
uv run pytest -q
```

`web/activity/` を変更した場合は、あわせてフロントエンドの型検査とビルドも確認してください。

```sh
cd web/activity
npm run check
npm run build
```

## アーキテクチャと設計規約

全体のディレクトリ構成と各ファイルの責務は [STRUCTURE.md](STRUCTURE.md) を参照してください。変更時は次の境界と制約を守る必要があります。

### 1. トップレベル 4 層アーキテクチャ

依存の向きは外側から内側（`cogs/` → `services/`・`domain/`、`infra/` → `domain/`）に統一しています。

1. **プレゼンテーション（`cogs/`）**:
   - スラッシュコマンド、Embed、View、ボタン・モーダル等の Discord UI を担当します。
   - `infra/` を直接 import せず、状態変更や読み取りは `services/` 経由で行います（例外は共有設定の `IGuildRepo` のみ）。
   - 時刻取得は `IClock`、ユーザーへの応答は `cogs/shared/ui.py` のヘルパ（`reply_embed` / `reply_error` / `reply_warn` / `reply_ok`）を通します。
2. **アプリケーション（`services/`）**:
   - ユースケース単位のトランザクション・セッション排他制御・調停を担当します。
   - `domain/` のルールとポート契約のみに依存し、`infra/` や `cogs/` を import しません。Repository を公開属性として露出させないよう注意してください。
3. **ドメイン（`domain/`）**:
   - 純粋な業務ルール、ゲーム計算（`domain/games/`）、値型、水平ポート契約（`domain/ports/`）を置きます。
   - Discord（`discord.py`）にも SQLite にも依存させないでください。
4. **インフラストラクチャ（`infra/`）と設定カタログ（`catalogs/`）**:
   - SQLite 永続化（`infra/db/`）、YAML カタログの型検証ローダー（`infra/catalogs/`）、時刻（`infra/clock.py`）・パス解決（`infra/paths.py`）を担当します。
   - ゲームバランス・商品・確率表・配当表などの静的マスタはコードに直書きせず `catalogs/*.yaml` に定義します。

### 2. 自動ガードレールで強制される主な規約

以下の規約は [tests/infra/test_architecture_ports.py](tests/infra/test_architecture_ports.py) および [tests/infra/test_bridge_ocp_lsp.py](tests/infra/test_bridge_ocp_lsp.py) により AST レベルで自動検査されます。

- **ポート契約と抽象化の住み分け**:
  - `abc.ABC` および `abc` モジュールの使用は本番コード全体で禁止されています。
  - 複数メソッド・状態・実行時 `isinstance` 契約を持つ層（`domain/ports/repos/`、`domain/ports/contracts/`、`cogs/shared/bridges.py` 等）は名目的基底クラス（`I*`）を使用し、`Protocol` は使いません。
  - 単一メソッドの純粋コールバック契約（`domain/ports/bridges/`、`domain/games/`）は `Callable` 型エイリアスやファクトリ関数で表現します。
- **厳格な型付け（`Any` 抜け道の排除）**:
  - `domain/ports/repos/` では `dict[str, Any]` を使用せず、`domain/ports/contracts/` の `TypedDict` 等で契約を明示します。
  - 本番コードでは `rng: Any` や `tuple[Any, ...]` を避け、`Optional[X]` ではなく Python 3.11+ の `X | None`（PEP 604）に統一します（`pyproject.toml` の Ruff `UP` ルール）。
- **構造の簡潔さとパッケージ再エクスポート**:
  - 本番コードの `if` / `for` / `while` のネスト深さは 3 以内に保ち、早期 return やヘルパー関数で平坦化します。
  - 責務別に分割したパッケージ（`domain/ports/bridges/`、`domain/ports/contracts/`、`infra/db/bank/` 等）では、`__init__.py` からサブモジュールの公開シンボルを再エクスポートして互換性を維持します。

## 変更時の同期チェックリスト

コードを触る際は、関連する定義やドキュメントの同期もあわせて確認してください。

1. **ファイルを追加・改名・削除したとき**: [STRUCTURE.md](STRUCTURE.md) の一覧を更新する。
2. **コマンド・仕様・数値が変わったとき**: [README.md](README.md)、[docs/](docs/) 配下の該当仕様書、および `/help`（`cogs/help/`）を同期する。
3. **DB スキーマが変わったとき**: `infra/db/schema/ddl/` 配下のドメイン別 DDL と連番マイグレーション（`infra/db/schema/migrations_v*.py`・`runner.py`・必要に応じて `invariants.py`）を更新し、`uv run python manage.py migrate --check` および [tests/infra/test_migrations.py](tests/infra/test_migrations.py) で既存 DB からのマイグレーション互換性と不変条件を検証する。
4. **スラッシュコマンドを変更したとき**: `tests/flows/test_flows.py`（Discord コマンド文字数・制約検査）が通ることを確認する。

## ブランチ・コミット・PR の出し方

1. **ブランチ作成**: 最新の `main` から作業用ブランチを作成します（例: `feat/...`, `fix/...`, `refactor/...`, `docs/...`）。1 つの PR には 1 つの論理的変更・目的を対応させることを推奨します。
2. **コミットメッセージ**: Conventional Commits 形式（`<type>(<scope>): <日本語の要約>`）を推奨します（例: `fix(market): オプション満期時の二重決済を防ぐ`）。
3. **PR 記載内容**:
   - **Overview**: 変更の目的・背景と関連 Issue 番号（例: `#123`）
   - **Key Changes**: 主な変更点（どの層・機能に何を加えたか）
   - **Verification / Review Notes**: 実行した `ruff` / `pyright` / `pytest`（および必要に応じ `npm run check`）の結果と確認観点

## バグ報告・機能提案

- **バグ報告**: 再現手順、実行したコマンド、期待される挙動と実際の挙動、エラーログ（トークン等の秘匿情報は除外）を添えて Issue を立ててください。
- **機能提案・設計相談**: 変更したい機能名、背景（既存のどのゲーム・金融仕組みとどう接続するか）、期待される挙動を日本語で記載してください。
