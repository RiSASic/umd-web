"""媒体库增强：服务端 FFmpeg 抽帧缩略图、ffprobe 真实元数据与 SHA-256 完整性校验（带严格路径边界守卫）。"""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

from app.config import DATA, ffmpeg_bin, ffprobe_bin

THUMBS_DIR = Path(DATA) / "thumbs"
META_CACHE_DIR = Path(DATA) / "cache" / "media_meta"

VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi", ".ts", ".flv"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}


def _ensure_dirs() -> None:
    THUMBS_DIR.mkdir(parents=True, exist_ok=True)
    META_CACHE_DIR.mkdir(parents=True, exist_ok=True)


def safe_under(path: Path, root: Path) -> Path:
    resolved = path.resolve()
    resolved.relative_to(root.resolve())
    return resolved


async def _run(cmd: list[str], timeout: float = 20.0) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return -1, "", "timeout"
    return proc.returncode or 0, out.decode("utf-8", errors="replace"), err.decode("utf-8", errors="replace")


async def ffprobe_info(filepath: Path) -> dict[str, Any]:
    cmd = [
        ffprobe_bin(),
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(filepath),
    ]
    code, out, _ = await _run(cmd, timeout=15.0)
    if code != 0:
        return {}
    try:
        return json.loads(out)
    except ValueError:
        return {}


async def sha256_file(filepath: Path) -> str:
    def _calc() -> str:
        h = hashlib.sha256()
        with open(filepath, "rb") as f:
            while True:
                b = f.read(4 * 1024 * 1024)
                if not b:
                    break
                h.update(b)
        return h.hexdigest()

    return await asyncio.to_thread(_calc)


async def ensure_thumbnail(row_id: int, filepath: Path) -> Path | None:
    """为指定历史记录生成并缓存 480px 缩略图（安全路径，严格位于 THUMBS_DIR 内）。"""
    _ensure_dirs()
    thumb = safe_under(THUMBS_DIR / f"{int(row_id)}.jpg", THUMBS_DIR)
    if thumb.is_file() and thumb.stat().st_size > 0:
        return thumb

    ext = filepath.suffix.lower()
    if ext in VIDEO_EXTS:
        probe = await ffprobe_info(filepath)
        dur = 0.0
        try:
            dur = float((probe.get("format") or {}).get("duration") or 0)
        except (TypeError, ValueError):
            pass
        at = max(1.0, min(dur * 0.1, 600.0)) if dur > 2 else 0.2
        cmd = [
            ffmpeg_bin(),
            "-y",
            "-v",
            "quiet",
            "-ss",
            f"{at:.2f}",
            "-i",
            str(filepath),
            "-frames:v",
            "1",
            "-vf",
            "scale=480:-2",
            "-q:v",
            "4",
            str(thumb),
        ]
        code, _, _ = await _run(cmd, timeout=20.0)
        if code == 0 and thumb.is_file() and thumb.stat().st_size > 0:
            return thumb
        return None
    if ext in IMAGE_EXTS:
        cmd = [
            ffmpeg_bin(),
            "-y",
            "-v",
            "quiet",
            "-i",
            str(filepath),
            "-frames:v",
            "1",
            "-vf",
            "scale=480:-2",
            "-q:v",
            "4",
            str(thumb),
        ]
        code, _, _ = await _run(cmd, timeout=15.0)
        if code == 0 and thumb.is_file() and thumb.stat().st_size > 0:
            return thumb
    return None


async def get_or_build_meta(row_id: int, filepath: Path) -> dict[str, Any]:
    """提取并缓存 ffprobe 分辨率/编码/时长与 SHA-256 哈希。"""
    _ensure_dirs()
    cache_file = safe_under(META_CACHE_DIR / f"{int(row_id)}.json", META_CACHE_DIR)
    st = filepath.stat()
    if cache_file.is_file():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if cached.get("size") == st.st_size and cached.get("mtime") == int(st.st_mtime):
                return cached
        except Exception:
            pass

    probe = await ffprobe_info(filepath)
    streams = probe.get("streams") or []
    vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
    astream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = probe.get("format") or {}
    digest = await sha256_file(filepath)

    meta = {
        "row_id": int(row_id),
        "size": st.st_size,
        "mtime": int(st.st_mtime),
        "duration": float(fmt.get("duration") or 0),
        "width": int((vstream or {}).get("width") or 0),
        "height": int((vstream or {}).get("height") or 0),
        "vcodec": str((vstream or {}).get("codec_name") or ""),
        "acodec": str((astream or {}).get("codec_name") or ""),
        "ext": filepath.suffix.lstrip(".").lower(),
        "sha256": digest,
    }
    try:
        cache_file.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    return meta


def delete_cached_artifacts(row_id: int) -> None:
    for p, root in ((THUMBS_DIR / f"{int(row_id)}.jpg", THUMBS_DIR), (META_CACHE_DIR / f"{int(row_id)}.json", META_CACHE_DIR)):
        try:
            safe_under(p, root).unlink(missing_ok=True)
        except Exception:
            pass
