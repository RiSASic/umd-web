"""Route C：官方 Telegram Desktop Docker 接力下载目录自动扫描、去重与媒体库登记。"""
from __future__ import annotations

import hashlib
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

from . import storage

_SKIP_EXTS = {".part", ".tmp", ".crdownload", ".aria2", ".tdownload"}


def desktop_download_dir() -> Path:
    """官方 Telegram Desktop 共享下载目录（容器内 /downloads/tg_desktop）。"""
    env_dir = os.environ.get("UMD_TG_DESKTOP_DOWNLOAD_DIR", "/downloads/tg_desktop").strip()
    return storage.resolve_authorized_dir(env_dir, create=True)


def _file_sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while True:
            buf = f.read(1024 * 1024)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


class TgDesktopSyncWatcher:
    """定时扫描官方 Telegram Desktop 共享下载目录，稳定后去重并登记至 UMD 媒体库。"""

    def __init__(
        self,
        register_file: Callable[[Path, str, int], bool],
        on_log: Callable[[str, str], None],
        interval_sec: float = 15.0,
    ) -> None:
        self._register_file = register_file
        self._on_log = on_log
        self._interval = interval_sec
        self._stop = threading.Event()
        self._seen_sizes: dict[str, tuple[int, float]] = {}
        self._imported_hashes: set[str] = set()
        self._imported_paths: set[str] = set()
        self._last_scan: float = 0.0
        self._total_imported: int = 0
        self._lock = threading.Lock()

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True, name="tg-desktop-sync").start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                self.scan_once(require_stability=True)
            except Exception as e:
                self._on_log("warning", f"Telegram Desktop 目录同步扫描异常：{e}")

    def scan_once(self, *, require_stability: bool = False) -> dict[str, Any]:
        root = desktop_download_dir()
        now = time.time()
        added: list[dict[str, Any]] = []
        skipped_dup = 0
        total_files = 0

        for dirpath, _dirs, filenames in os.walk(root):
            for name in filenames:
                if name.startswith("."):
                    continue
                p = Path(dirpath) / name
                if p.suffix.lower() in _SKIP_EXTS:
                    continue
                if not p.is_file() or p.is_symlink():
                    continue
                total_files += 1
                try:
                    st = p.stat()
                except OSError:
                    continue
                if st.st_size <= 0:
                    continue
                key = str(p.resolve())
                with self._lock:
                    if key in self._imported_paths:
                        continue
                    prev = self._seen_sizes.get(key)
                    self._seen_sizes[key] = (st.st_size, st.st_mtime)

                if require_stability:
                    # 连续两次扫描大小与 mtime 一致且距上次修改至少 3 秒，确保官方客户端已写完
                    if not prev or prev != (st.st_size, st.st_mtime) or (now - st.st_mtime) < 3.0:
                        continue

                sha = _file_sha256(p)
                with self._lock:
                    if sha in self._imported_hashes:
                        self._imported_paths.add(key)
                        skipped_dup += 1
                        continue
                ok = self._register_file(p, sha, st.st_size)
                with self._lock:
                    self._imported_paths.add(key)
                    self._imported_hashes.add(sha)
                    if ok:
                        self._total_imported += 1
                        added.append({"name": p.name, "path": key, "size": st.st_size, "sha256": sha})
                    else:
                        skipped_dup += 1

        with self._lock:
            self._last_scan = now

        if added:
            self._on_log("info", f"官方 Telegram Desktop 同步入库 {len(added)} 个文件到媒体库")
        return {
            "dir": str(root),
            "total_files": total_files,
            "added": added,
            "added_count": len(added),
            "skipped_dup": skipped_dup,
            "last_scan": now,
            "total_imported": self._total_imported,
        }

    def status(self) -> dict[str, Any]:
        root = desktop_download_dir()
        with self._lock:
            return {
                "dir": str(root),
                "last_scan": self._last_scan,
                "total_imported": self._total_imported,
                "tracked_files": len(self._imported_paths),
            }
