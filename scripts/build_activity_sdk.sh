#!/usr/bin/env bash
# 公式 @discord/embedded-app-sdk をブラウザ向け単一 ESM バンドルへ固める（外部 CDN 依存ゼロ）。
# 使い方: scripts/build_activity_sdk.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$ROOT/assets/activity/vendor/discord-sdk.mjs"
mkdir -p "$(dirname "$OUT")"

TMP_ENTRY="$(mktemp -t discord-activity-sdk.XXXXXX.ts)"
trap 'rm -f "$TMP_ENTRY"' EXIT

cat >"$TMP_ENTRY" <<'EOF'
export {
  DiscordSDK,
  DiscordSDKMock,
  Events,
  patchUrlMappings,
} from "npm:@discord/embedded-app-sdk@2.5.0";
EOF

deno bundle \
  --platform=browser \
  --format=esm \
  --packages=bundle \
  --minify \
  --no-check \
  -o "$OUT" \
  "$TMP_ENTRY"

echo "Bundled: $OUT ($(wc -c <"$OUT" | tr -d ' ') bytes)"
