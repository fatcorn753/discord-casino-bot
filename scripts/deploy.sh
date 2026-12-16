#!/usr/bin/env bash
# 本番へ配る。HEAD が origin/main と一致するときだけ動く（古い checkout で VERSION を上書きしないため）。
#
# 使い方: scripts/deploy.sh <タグ（例: 2026.12.29）> [--dry-run]
#   --dry-run: rsync の差分を見るだけ（タグ・VERSION・再起動はしない）
# 事前に: PR をマージし、この checkout を origin/main に合わせておく。
set -euo pipefail

TAG="${1:?タグを渡す（例: 2026.12.29）}"
DRY="${2:-}"
HOST="ubuntu@100.111.168.41"
DEST="~/bots/casino-bot"

cd "$(git rev-parse --show-toplevel)"
git fetch -q origin main --tags
if [ "$(git rev-parse HEAD)" != "$(git rev-parse origin/main)" ]; then
  echo "HEAD が origin/main と違う。git checkout --detach origin/main してから" >&2
  exit 1
fi
if [ -n "$(git status --porcelain)" ]; then
  echo "未コミットの変更がある" >&2
  exit 1
fi

EXCLUDES=(
  --exclude .venv --exclude .DS_Store --exclude __pycache__ --exclude .pytest_cache --exclude .ruff_cache
  --exclude ruff.toml --exclude requirements-dev.txt --exclude pyproject.toml --exclude uv.lock
  --exclude config.json --exclude 'config.json.*' --exclude data --exclude tests --exclude node_modules
  --exclude .git --exclude LICENSE --exclude .claude --exclude .vscode --exclude scripts --exclude 'announce-*.md'
)

if [ "$DRY" = "--dry-run" ]; then
  rsync -acn --delete --itemize-changes "${EXCLUDES[@]}" ./ "$HOST:$DEST/"
  exit 0
fi

git tag -a "$TAG" -m "$TAG"
git push -q origin "$TAG"
git describe --tags > VERSION
rsync -ac --delete "${EXCLUDES[@]}" ./ "$HOST:$DEST/"
ssh "$HOST" "cd $DEST && .venv/bin/python -m compileall -q . >/dev/null && sudo -n /usr/bin/systemctl restart casino-bot && systemctl is-active casino-bot"
