#!/usr/bin/env bash
# UMD-Web online consistent backup script.
# Uses sqlite3.backup() for hot SQLite snapshots (history.db & secrets/web_auth.db),
# avoiding corrupt -wal/-shm copies. Pass --with-media to include downloaded files.
set -euo pipefail

PROJ_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [ -f "$PROJ_DIR/.env" ]; then
    set -a
    # shellcheck disable=SC1091
    source "$PROJ_DIR/.env"
    set +a
fi

DATA_DIR="${UMD_DATA_DIR:-$PROJ_DIR/data}"
DOWNLOAD_DIR="${UMD_DOWNLOAD_DIR:-$PROJ_DIR/downloads}"
[[ "$DATA_DIR" != /* ]] && DATA_DIR="$PROJ_DIR/$DATA_DIR"
[[ "$DOWNLOAD_DIR" != /* ]] && DOWNLOAD_DIR="$PROJ_DIR/$DOWNLOAD_DIR"

WITH_MEDIA=0
[ "${1:-}" = "--with-media" ] && WITH_MEDIA=1

[ -d "$DATA_DIR" ] || { echo "[umd-web] Error: data directory not found: $DATA_DIR" >&2; exit 1; }

STAMP="$(date +%Y%m%d-%H%M%S)"
OUT_DIR="${UMD_BACKUP_DIR:-$DATA_DIR/backups}"
mkdir -p "$OUT_DIR"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
STAGE="$TMP/data"
mkdir -p "$STAGE/secrets"

python3 - "$DATA_DIR" "$STAGE" <<'PY'
import shutil, sqlite3, sys
from pathlib import Path

src_root, dst_root = Path(sys.argv[1]), Path(sys.argv[2])

def hot_backup(src: Path, dst: Path):
    if not src.is_file():
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    s = sqlite3.connect(str(src), timeout=30)
    d = sqlite3.connect(str(dst))
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()

hot_backup(src_root / "history.db", dst_root / "history.db")
hot_backup(src_root / "secrets" / "web_auth.db", dst_root / "secrets" / "web_auth.db")

for rel in ("config.json", "tasks.json", "traffic.json", "bilibili.bin", "bilibili_meta.bin"):
    p = src_root / rel
    if p.is_file():
        shutil.copy2(p, dst_root / rel)

sec = src_root / "secrets"
if sec.is_dir():
    for item in sec.iterdir():
        if item.name.startswith("web_auth.db"):
            continue
        if item.is_file():
            shutil.copy2(item, dst_root / "secrets" / item.name)

for folder in ("cookies", "pan", "thumbs"):
    d = src_root / folder
    if d.is_dir():
        shutil.copytree(d, dst_root / folder, dirs_exist_ok=True)
PY

if [ "$WITH_MEDIA" = "1" ] && [ -d "$DOWNLOAD_DIR" ]; then
    echo "[umd-web] Archiving downloaded media (--with-media)..."
    cp -a "$DOWNLOAD_DIR" "$STAGE/downloads"
fi

SUFFIX=""
[ "$WITH_MEDIA" = "1" ] && SUFFIX="-media"
OUT="$OUT_DIR/umd-web-backup-${STAMP}${SUFFIX}.tar.gz"
tar -czf "$OUT" -C "$TMP" data
chmod 600 "$OUT" 2>/dev/null || true
echo "[umd-web] Backup completed: $OUT"
echo "[umd-web] Restore command: $PROJ_DIR/scripts/restore.sh $OUT"
