# Discord Activity（帝愛・地下カジノ ポップアップモーダル UI）

`/カジノ 開く`（および App Launcher の Entry Point・結果画面/残高の「カジノで開く」ボタン）から、全 9 ゲームと帝愛ブラックカードを Discord 内のポップアップモーダル UI で遊べる拡張機能です。`activity.enabled` の初期値は `false` で、そのあいだは `/カジノ 開く` もボタンも出ません。

`/カジノ ブラックジャック` などの各ゲームコマンドは、有効にしても従来のチャット版のままです。`activity.replace_commands: true` にすると、各ゲームコマンドも Activity を開きます（このとき引き継ぐのは賭け金だけで、賭け方・数字・回数などの指定は画面で選び直します）。

## 有効にする前に必要なこと

- **途中経過と結果を Discord のチャンネルにも出す（未実装）**: 操作は Activity の中だけでよいが、ほかの人の勝負が見えるように、対局の途中経過と結果はチャンネルへ投稿する。ポーカーの伏せ札などの秘匿情報は投稿に含めない。投稿先は、起動したチャンネル（セッションの `channel_id` は画面側の自己申告なので、そのサーバーのチャンネルかを確かめてから使う）。
- `/help` のゲームのページに `/カジノ 開く` の案内を足す。
- 下の「`config.json` の設定」と「Developer Portal の設定手順」を済ませ、実際の Discord で全ゲームを確かめる。

## 認証

- ログインのとき、Discord の OAuth2 で本人を確かめたうえで、そのサーバーのメンバーかを Bot から Discord に問い合わせます。確かめられないときは通しません。
- セッショントークンは 12 時間有効です。REST は `Authorization` ヘッダ、WebSocket は最初のメッセージ（`{"type": "auth", "token": "..."}`）で送ります。URL には付けません（ログに残るため）。

## 対象範囲

- **ソロ 5 ゲーム**: ブラックジャック（信用ダブル確認含む）・ルーレット（3D 回転盤 + 玉）・スロット（3×3 8 ライン）・地下チンチロ（3D 漆丼 + サイコロ）・沼パチンコ（インタラクティブ PUSH 演出）
- **マルチプレイヤー / 対人 5 卓（WebSocket リアルタイム同期）**: ポーカー・Eカード（利根川 AI / PvP 2 戦交代・利根川の時計）・黒札（2〜4 人）・チンチロ卓（2〜6 人）・黒服狙撃（1on1 心理戦）
- **会員証**: 帝愛ブラックカード（3D 傾き・純資産・借金・戦績）

すべて Bot プロセス内の `Services` / `Sessions` / SQLite エスクローを共有します。対人戦の秘匿情報（ポーカーの伏せ札、Eカードの未公開ピック、黒札の手札・秘匿メモ、黒服狙撃の潜伏者正体・部屋・予約）はサーバ側で厳格にフィルタリングされ、本人または決着後以外に配信されません。

## `config.json` の設定

```json
"activity": {
    "enabled": false,
    "replace_commands": false,
    "client_id": "",
    "client_secret": "",
    "host": "127.0.0.1",
    "port": 8765,
    "public_url": "https://casino.example.com",
    "dev_bypass": false
}
```

- `enabled`: `true` にすると Bot 起動時に同一プロセス内で `aiohttp.web` HTTP/WebSocket サーバが立ち上がります。
- `replace_commands`: `true` にすると、`/カジノ <ゲーム>` もチャット版ではなく Activity を開きます。
- `client_id` / `client_secret`: Discord Developer Portal の OAuth2 資格情報。
- `host` / `port`: リッスン先。本番では `127.0.0.1` にバインドし、リバースプロキシ（Caddy / nginx / Cloudflare Tunnel）で HTTPS 終端してください。
- `dev_bypass`: **ローカル検証専用**。`host` が loopback（`127.0.0.1` / `localhost` / `::1`）かつ接続元が loopback の場合のみ `/api/auth/dev` が有効になります。本番では必ず `false` にしてください。

## Discord Developer Portal の設定手順

1. 対象アプリケーションの **Activities → Settings** で **Enable Activities** を有効化します。
2. **Activities → URL Mappings** で `/` を HTTPS 公開 URL（例: `https://casino.example.com`）へマッピングします。
3. **OAuth2 → Redirects** に必要なリダイレクト先（Embedded App SDK は iframe 経由で `authorize()` → サーバ側 `/api/auth/token` 交換）を登録します。
4. Bot のグローバル同期時、`main.py` の `sync_global_preserving_entry_points()` が既存の `PRIMARY_ENTRY_POINT`（`type == 4`）コマンドを消さずに同期します。

## SDK バンドルの再生成

実行時は Node.js / Deno / 外部 CDN 不要です（`assets/activity/vendor/discord-sdk.mjs` に単一 ESM バンドルを同梱）。`@discord/embedded-app-sdk` を更新するときのみローカルで以下を実行してください。

```sh
scripts/build_activity_sdk.sh
```
