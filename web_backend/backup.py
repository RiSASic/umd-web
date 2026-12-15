"""SQLite 在线一致性备份与快照管理（修复旧版 backup.sh/restore.sh 的全部缺陷）。"""
from __future__ import annotations

import os
import re
import shutil
import sqlite3
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Any

from app.config import DATA

BACKUPS_DIR = Path(DATA) / "backups"
_SAFE_NAME_RE = re.compile(r"^umd-web-backup-\d{8}-\d{6}(?:-media)?\.tar\.gz$")


def _sqlite_online_backup(src_path: Path, dst_path: Path) -> None:
    if not src_path.is_file():
        return
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(str(src_path), timeout=30)
    dst = sqlite3.connect(str(dst_path))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def create_backup(with_media: bool = False) -> dict[str, Any]:
    """执行在线一致性快照备份：history.db + secrets/web_auth.db + config/secrets/cookies/pan/thumbs（可选 downloads）。"""
    BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
    data_root = Path(DATA)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
    suffix = "-media" if with_media else ""
    filename = f"umd-web-backup-{stamp}{suffix}.tar.gz"
    out_path = BACKUPS_DIR / filename

    with tempfile.TemporaryDirectory(prefix="umd-bak-") as tmp:
        stage = Path(tmp) / "data"
        stage.mkdir(parents=True, exist_ok=True)

        # 1. SQLite 在线一致性热备（不拷贝脏 -wal/-shm）
        _sqlite_online_backup(data_root / "history.db", stage / "history.db")
        _sqlite_online_backup(data_root / "secrets" / "web_auth.db", stage / "secrets" / "web_auth.db")

        # 2. 配置文件与加密密钥/凭据
        for rel in ("config.json", "tasks.json", "bilibili.bin", "bilibili_meta.bin"):
            src = data_root / rel
            if src.is_file():
                shutil.copy2(src, stage / rel)

        sec_src = data_root / "secrets"
        if sec_src.is_dir():
            (stage / "secrets").mkdir(parents=True, exist_ok=True)
            for item in sec_src.iterdir():
                if item.name.startswith("web_auth.db"):
                    continue  # 已做在线热备，不拷贝脏 wal/shm
                if item.is_file():
                    shutil.copy2(item, stage / "secrets" / item.name)

        for folder in ("cookies", "pan", "thumbs"):
            src_dir = data_root / folder
            if src_dir.is_dir():
                shutil.copytree(src_dir, stage / folder, dirs_exist_ok=True)

        if with_media:
            dl_dir = data_root / "downloads"
            if dl_dir.is_dir():
                shutil.copytree(dl_dir, stage / "downloads", dirs_exist_ok=True)

        tmp_tar = BACKUPS_DIR / f".{filename}.tmp"
        with tarfile.open(tmp_tar, "w:gz") as tar:
            tar.add(stage, arcname="data")
        os.replace(tmp_tar, out_path)

    st = out_path.stat()
    return {
        "filename": filename,
        "size": st.st_size,
        "created_at": st.st_mtime,
        "with_media": with_media,
    }


def list_backups() -> list[dict[str, Any]]:
    BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
    items: list[dict[str, Any]] = []
    for p in sorted(BACKUPS_DIR.glob("umd-web-backup-*.tar.gz"), key=lambda x: x.stat().st_mtime, reverse=True):
        if not _SAFE_NAME_RE.match(p.name):
            continue
        st = p.stat()
        items.append(
            {
                "filename": p.name,
                "size": st.st_size,
                "created_at": st.st_mtime,
                "with_media": "-media" in p.name,
            }
        )
    return items


def resolve_backup_file(filename: str) -> Path:
    if not _SAFE_NAME_RE.match(filename or ""):
        raise ValueError("非法的备份文件名")
    p = (BACKUPS_DIR / filename).resolve()
    p.relative_to(BACKUPS_DIR.resolve())
    if not p.is_file():
        raise FileNotFoundError("备份文件不存在")
    return p


def delete_backup(filename: str) -> None:
    p = resolve_backup_file(filename)
    p.unlink()
