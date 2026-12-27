#!/usr/bin/env bash
# UMD-Web rollback script:
# Reverts to the previously tagged umd-web:rollback image and optionally restores a backup archive.
set -euo pipefail

PROJ_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [ -f "$PROJ_DIR/.env" ]; then
    set -a
    # shellcheck disable=SC1091
    source "$PROJ_DIR/.env"
    set +a
fi

COMPOSE_FILE="${UMD_COMPOSE_FILE:-$PROJ_DIR/compose.yaml}"
compose_args=(-f "$COMPOSE_FILE")
if [[ "${UMD_HOST_NETWORK:-0}" == 1 ]]; then
    compose_args+=(-f "$PROJ_DIR/compose.hostnet.yaml")
fi
PORT="${UMD_PORT:-8090}"
TARGET_IMAGE="${1:-umd-web:rollback}"
BACKUP_ARCHIVE="${2:-}"

if ! docker image inspect "$TARGET_IMAGE" >/dev/null 2>&1; then
    echo "[umd-web] Error: rollback image not found locally: $TARGET_IMAGE" >&2
    echo "Usage: $0 [image_tag] [optional_backup.tar.gz]" >&2
    exit 1
fi

if [ -n "$BACKUP_ARCHIVE" ]; then
    echo "[umd-web] Restoring backup archive before rollback: $BACKUP_ARCHIVE"
    UMD_RESTORE_NO_START=1 "$PROJ_DIR/scripts/restore.sh" "$BACKUP_ARCHIVE" --force
fi

echo "[umd-web] Starting umd-web with rollback image: $TARGET_IMAGE"
UMD_IMAGE="$TARGET_IMAGE" docker compose "${compose_args[@]}" up -d --no-build --no-deps --pull never umd-web

for _ in $(seq 1 15); do
    if curl -fs "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then
        curl -fs "http://127.0.0.1:${PORT}/api/health" && echo ""
        echo "[umd-web] Rollback succeeded"
        exit 0
    fi
    sleep 2
done

echo "[umd-web] Rollback health check failed" >&2
exit 1
