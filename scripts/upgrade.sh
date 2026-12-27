#!/usr/bin/env bash
# UMD-Web safe upgrade script:
# 1) Performs an online consistent backup
# 2) Records the currently running image digest for rollback
# 3) Pulls the target image (or builds locally if --build is passed)
# 4) Restarts and verifies /api/health
set -euo pipefail

PROJ_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [ -f "$PROJ_DIR/.env" ]; then
    set -a
    # shellcheck disable=SC1091
    source "$PROJ_DIR/.env"
    set +a
fi

COMPOSE_FILE="${UMD_COMPOSE_FILE:-$PROJ_DIR/compose.yaml}"
DATA_DIR="${UMD_DATA_DIR:-$PROJ_DIR/data}"
[[ "$DATA_DIR" != /* ]] && DATA_DIR="$PROJ_DIR/$DATA_DIR"
compose_args=(-f "$COMPOSE_FILE")
if [[ "${UMD_HOST_NETWORK:-0}" == 1 ]]; then
    compose_args+=(-f "$PROJ_DIR/compose.hostnet.yaml")
fi
PORT="${UMD_PORT:-8090}"
BUILD_MODE=0
[ "${1:-}" = "--build" ] && BUILD_MODE=1

echo "[umd-web] 1/4 Creating pre-upgrade backup..."
"$PROJ_DIR/scripts/backup.sh"

mkdir -p "$DATA_DIR/backups"
PREV_IMG="$(docker inspect --format='{{.Image}}' umd-web 2>/dev/null || true)"
if [ -n "$PREV_IMG" ]; then
    docker tag "$PREV_IMG" umd-web:rollback 2>/dev/null || true
    echo "$PREV_IMG" > "$DATA_DIR/backups/.last-image-id"
    echo "[umd-web] Saved rollback image tag: umd-web:rollback ($PREV_IMG)"
fi

cd "$PROJ_DIR"
if [ "$BUILD_MODE" = "1" ]; then
    echo "[umd-web] 2/4 Building local image..."
    docker compose "${compose_args[@]}" -f "$PROJ_DIR/compose.build.yaml" build umd-web
    echo "[umd-web] 3/4 Restarting umd-web..."
    docker compose "${compose_args[@]}" -f "$PROJ_DIR/compose.build.yaml" up -d umd-web
else
    echo "[umd-web] 2/4 Pulling configured image (${UMD_IMAGE:-ghcr.io/risasic/umd-web:0.2.0})..."
    docker compose "${compose_args[@]}" pull umd-web
    echo "[umd-web] 3/4 Restarting umd-web..."
    docker compose "${compose_args[@]}" up -d umd-web
fi

echo "[umd-web] 4/4 Waiting for health check on port $PORT..."
for _ in $(seq 1 20); do
    if curl -fs "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then
        curl -fs "http://127.0.0.1:${PORT}/api/health" && echo ""
        echo "[umd-web] Upgrade succeeded"
        exit 0
    fi
    sleep 2
done

echo "[umd-web] Health check failed! Run ./scripts/rollback.sh to revert." >&2
exit 1
