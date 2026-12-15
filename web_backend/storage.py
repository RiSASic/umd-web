"""受控下载目录管理与路径安全校验（统一服务于 Python 视频核心、Go pan-engine 与 Telegram）。

安全红线：
- 仅允许访问 Docker 明确授权挂载的下载根目录（UMD_ALLOWED_DOWNLOAD_ROOTS，默认 /downloads,/data/downloads）。
- 严格拦截路径穿越（..）、空字节、相对路径越界与软链接逃逸（逐级解析并校验真实路径）。
- 修改默认下载目录不影响正在执行的任务与历史已下载文件（媒体库自动兼容全部授权目录）。
"""
from __future__ import annotations

import os
import re
import secrets
import shutil
from pathlib import Path
from typing import Any

from app.config import DEFAULT_DOWNLOAD_DIR

_BAD_SEG_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def _raw_allowed_roots() -> list[str]:
    env_val = os.environ.get("UMD_ALLOWED_DOWNLOAD_ROOTS", "").strip()
    items: list[str] = []
    if env_val:
        for part in env_val.split(","):
            p = part.strip()
            if p:
                items.append(p)
    else:
        items = ["/downloads", "/data/downloads"]
    if DEFAULT_DOWNLOAD_DIR and DEFAULT_DOWNLOAD_DIR not in items:
        items.append(DEFAULT_DOWNLOAD_DIR)
    return items


def get_allowed_roots() -> list[Path]:
    """返回所有已授权下载根目录的规范绝对路径（去重、仅保留真实绝对路径）。"""
    seen: set[str] = set()
    roots: list[Path] = []
    for raw in _raw_allowed_roots():
        if not os.path.isabs(raw):
            continue
        p = Path(raw)
        try:
            resolved = p.resolve(strict=False)
        except OSError:
            continue
        # 禁止把系统根目录 / 或敏感目录当作下载根
        if str(resolved) in ("/", "/etc", "/proc", "/sys", "/dev", "/root", "/app", "/data"):
            continue
        key = str(resolved)
        if key not in seen:
            seen.add(key)
            roots.append(resolved)
    return roots


def _root_for_resolved(resolved: Path, roots: list[Path]) -> Path | None:
    for r in roots:
        try:
            resolved.relative_to(r)
            return r
        except ValueError:
            continue
    return None


def _check_no_symlink_escape(raw_path: Path, roots: list[Path]) -> None:
    """逐级检查路径中的每一段，禁止任何软链接指向授权目录之外。"""
    cur = Path("/")
    for part in raw_path.parts:
        if part in ("", "/"):
            continue
        cur = cur / part
        if cur.is_symlink():
            target = cur.resolve(strict=False)
            if _root_for_resolved(target, roots) is None:
                raise ValueError("检测到软链接指向未授权目录，已拒绝访问")


def is_path_authorized(path: str | Path) -> bool:
    """判断任意文件或目录路径是否位于已授权下载目录内（用于媒体库多目录读取/播放/删除）。"""
    try:
        resolve_authorized_path(path, must_exist=False, allow_file=True)
        return True
    except ValueError:
        return False


def resolve_authorized_path(
    path: str | Path,
    *,
    must_exist: bool = False,
    allow_file: bool = False,
) -> Path:
    """校验并返回规范绝对路径；任何越界、路径穿越、软链接逃逸均抛出 ValueError。"""
    raw_str = str(path or "").strip()
    if not raw_str:
        raise ValueError("目录路径不能为空")
    if "\x00" in raw_str:
        raise ValueError("路径包含非法字符")
    if not os.path.isabs(raw_str):
        raise ValueError("仅允许使用容器内绝对路径（例如 /downloads）")
    # 显式拦截 .. 段（防目录穿越）
    raw_p = Path(raw_str)
    if ".." in raw_p.parts:
        raise ValueError("禁止使用相对路径穿越（..）")

    roots = get_allowed_roots()
    if not roots:
        raise ValueError("未配置任何已授权的下载根目录")

    _check_no_symlink_escape(raw_p, roots)
    resolved = raw_p.resolve(strict=False)
    if _root_for_resolved(resolved, roots) is None:
        allowed_desc = "、".join(str(r) for r in roots)
        raise ValueError(f"路径超出 Docker 已授权下载目录范围（允许：{allowed_desc}）")

    if must_exist and not resolved.exists():
        raise ValueError(f"目录不存在：{resolved}")
    if resolved.exists() and not allow_file and not resolved.is_dir():
        raise ValueError(f"目标不是目录：{resolved}")
    return resolved


def resolve_authorized_dir(path: str | Path, *, create: bool = False) -> Path:
    """校验目录路径处于授权范围内；可选自动创建。"""
    resolved = resolve_authorized_path(path, must_exist=not create, allow_file=False)
    if create:
        try:
            resolved.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise ValueError(f"无法创建目录 {resolved}：{e}") from e
        # 创建后再次校验无软链接逃逸
        resolve_authorized_path(resolved, must_exist=True, allow_file=False)
    return resolved


def sanitize_segment(name: str, max_len: int = 64) -> str:
    """清洗用于子目录名称的平台/作者/频道名，防路径注入。"""
    s = _BAD_SEG_RE.sub("_", (name or "").strip())
    s = s.strip(". _")
    if not s or s in (".", ".."):
        return ""
    return s[:max_len]


def resolve_task_dir(
    base_dir: str,
    *,
    platform: str = "",
    uploader: str = "",
    channel: str = "",
    subfolder_mode: str = "none",
    create: bool = True,
) -> str:
    """统一解析单任务目标目录（支持按平台 / 作者 / 频道自动建子目录），严格限定在授权根内。"""
    base = resolve_authorized_dir(base_dir, create=create)
    mode = (subfolder_mode or "none").strip()
    parts: list[str] = []
    plat = sanitize_segment(platform)
    owner = sanitize_segment(uploader or channel)
    if mode == "platform" and plat:
        parts.append(plat)
    elif mode == "platform_uploader":
        if plat:
            parts.append(plat)
        if owner:
            parts.append(owner)
    target = base.joinpath(*parts) if parts else base
    resolved = resolve_authorized_dir(target, create=create)
    return str(resolved)


def _disk_info(p: Path) -> dict[str, int]:
    try:
        du = shutil.disk_usage(p if p.exists() else p.parent)
        return {"total_bytes": int(du.total), "used_bytes": int(du.used), "free_bytes": int(du.free)}
    except OSError:
        return {"total_bytes": 0, "used_bytes": 0, "free_bytes": 0}


def list_roots(current_default: str) -> list[dict[str, Any]]:
    """列出全部已授权下载根目录及其磁盘容量和可写状态。"""
    cur_res = ""
    try:
        cur_res = str(Path(current_default).resolve(strict=False))
    except OSError:
        cur_res = current_default

    out: list[dict[str, Any]] = []
    for r in get_allowed_roots():
        exists = r.is_dir()
        writable = os.access(r, os.W_OK | os.X_OK) if exists else False
        info = _disk_info(r)
        out.append(
            {
                "path": str(r),
                "exists": exists,
                "writable": writable,
                "is_default": str(r) == cur_res,
                **info,
            }
        )
    return out


def browse_dir(path: str | None, current_default: str) -> dict[str, Any]:
    """浏览已授权目录的子文件夹列表（跳过指向授权范围外的软链接）。"""
    roots = get_allowed_roots()
    if not path:
        target = resolve_authorized_dir(current_default or str(roots[0]), create=True)
    else:
        target = resolve_authorized_dir(path, create=False)

    root = _root_for_resolved(target, roots)
    parent: str | None = None
    if root and target != root:
        cand_parent = target.parent
        if _root_for_resolved(cand_parent, roots) is not None:
            parent = str(cand_parent)

    dirs: list[dict[str, Any]] = []
    file_count = 0
    try:
        with os.scandir(target) as it:
            entries = sorted(it, key=lambda e: e.name.lower())
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                ep = Path(entry.path)
                if entry.is_symlink():
                    real = ep.resolve(strict=False)
                    if _root_for_resolved(real, roots) is None:
                        continue
                if entry.is_dir(follow_symlinks=True):
                    dirs.append(
                        {
                            "name": entry.name,
                            "path": str(ep.resolve(strict=False)),
                            "writable": os.access(ep, os.W_OK | os.X_OK),
                        }
                    )
                elif entry.is_file(follow_symlinks=False):
                    file_count += 1
    except OSError as e:
        raise ValueError(f"读取目录失败：{e}") from e

    return {
        "path": str(target),
        "root": str(root) if root else "",
        "parent": parent,
        "writable": os.access(target, os.W_OK | os.X_OK),
        "file_count": file_count,
        "dirs": dirs,
        "roots": list_roots(current_default),
        **_disk_info(target),
    }


def create_subdir(parent_path: str, name: str) -> dict[str, Any]:
    """在已授权父目录下新建单个子文件夹。"""
    parent = resolve_authorized_dir(parent_path, create=False)
    clean = (name or "").strip()
    if not clean:
        raise ValueError("文件夹名称不能为空")
    if "/" in clean or "\\" in clean or clean in (".", "..") or "\x00" in clean:
        raise ValueError("文件夹名称不能包含路径分隔符或特殊符号")
    if clean.startswith("."):
        raise ValueError("文件夹名称不能以点号开头")
    if len(clean) > 80:
        raise ValueError("文件夹名称过长（上限 80 字符）")
    target = resolve_authorized_dir(parent / clean, create=True)
    return {"path": str(target), "name": target.name, "writable": os.access(target, os.W_OK | os.X_OK)}


def test_writable(path: str) -> dict[str, Any]:
    """真实写入临时探测文件并回读校验，随后立即清理。"""
    target = resolve_authorized_dir(path, create=False)
    probe = target / f".umd_write_probe_{secrets.token_hex(6)}"
    token = f"umd-probe-{secrets.token_hex(8)}".encode("ascii")
    try:
        probe.write_bytes(token)
        got = probe.read_bytes()
        probe.unlink(missing_ok=True)
        if got != token:
            return {"writable": False, "path": str(target), "error": "写入后回读校验不一致"}
        return {"writable": True, "path": str(target), "message": "目录可正常读写", **_disk_info(target)}
    except OSError as e:
        try:
            probe.unlink(missing_ok=True)
        except OSError:
            pass
        return {"writable": False, "path": str(target), "error": f"写入测试失败：{e}"}
