#!/usr/bin/env bash
# UMD-Web consistent restore script.
# Verifies SQLite PRAGMA integrity_check, stops container, cleans stale -wal/-shm,
# restores data & strict file permissions, and restarts the service.
set -euo pipefail

[ $# -ge 1 ] || { echo "Usage: $0 <backup.tar.gz> [--force]"; exit 1; }
BAK="$1"; shift || true
FORCE=0
[ "${1:-}" = "--force" ] && FORCE=1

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

[ -f "$BAK" ] || { echo "[umd-web] Error: backup archive not found: $BAK" >&2; exit 1; }

if [ "$FORCE" != "1" ]; then
    read -r -p "This will stop umd-web and overwrite databases/config in $DATA_DIR. Continue? (y/N) " ans
    [ "$ans" = "y" ] || { echo "Cancelled"; exit 0; }
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
tar -xzf "$BAK" -C "$TMP"
[ -d "$TMP/data" ] || { echo "[umd-web] Error: backup archive is missing data/ directory" >&2; exit 1; }

python3 - "$TMP/data" <<'PY'
import sqlite3, sys
from pathlib import Path

root = Path(sys.argv[1])
for rel in ("history.db", "secrets/web_auth.db"):
    p = root / rel
    if p.is_file():
        c = sqlite3.connect(str(p))
        res = c.execute("PRAGMA integrity_check").fetchone()[0]
        c.close()
        if res != "ok":
            raise SystemExit(f"SQLite integrity check failed for {rel}: {res}")
print("[umd-web] SQLite integrity check passed")
PY

echo "[umd-web] Stopping umd-web for consistent restore..."
if [ -f "$COMPOSE_FILE" ]; then
    docker compose -f "$COMPOSE_FILE" stop umd-web
fi

mkdir -p "$DATA_DIR/secrets"
rm -f "$DATA_DIR/history.db-wal" "$DATA_DIR/history.db-shm" \
      "$DATA_DIR/secrets/web_auth.db-wal" "$DATA_DIR/secrets/web_auth.db-shm"

cp -a "$TMP/data/." "$DATA_DIR/"

chmod 700 "$DATA_DIR/secrets" 2>/dev/null || true
for secret_file in master.key outbound_policy.bin tg_hub_session.bin; do
    [ -f "$DATA_DIR/secrets/$secret_file" ] && chmod 600 "$DATA_DIR/secrets/$secret_file" || true
done

if [ -f "$COMPOSE_FILE" ] && [ "${UMD_RESTORE_NO_START:-0}" != 1 ]; then
    echo "[umd-web] Starting umd-web..."
    docker compose -f "$COMPOSE_FILE" up -d umd-web
fi
echo "[umd-web] Restore completed"
