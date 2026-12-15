"""Bounded tdata archive handling. Work directories never contain live sessions."""
import os
import stat
import tempfile
import zipfile
from pathlib import Path

MB = 1024**2
MAX_UPLOAD = 150 * MB


def capacity(size, entries=1):
    root = os.environ.get("TMPDIR") or tempfile.gettempdir()
    fs = os.statvfs(root)
    if fs.f_bavail * fs.f_frsize < size + 64 * MB:
        raise ValueError(f"临时盘空间不足，至少需要 {size // MB + 65} MiB（含预留）")
    if fs.f_files and fs.f_favail < entries + 128:
        raise ValueError("临时盘可用 inode 不足")


def extract(source, root, progress):
    source.seek(0, 2)
    if not 0 < source.tell() <= MAX_UPLOAD:
        raise ValueError("请选择非空 ZIP，最大 150 MiB")
    source.seek(0)
    # Bound central directory memory before ZipFile creates a ZipInfo per entry.
    end = zipfile._EndRecData(source)
    if not end or end[zipfile._ECD_SIZE] > 4 * MB or end[zipfile._ECD_ENTRIES_TOTAL] > 4096:
        raise ValueError("ZIP 无效或目录过大（最多 4096 项）")
    with zipfile.ZipFile(source) as archive:
        if len(archive.filelist) > 4096:
            raise ValueError("ZIP 超过 4096 项")
        paths = {}
        total = 0
        parents = set()
        for entry in archive.filelist:
            name = entry.orig_filename.replace(chr(92), "/")
            path = Path(name)
            kind = stat.S_IFMT(entry.external_attr >> 16)
            if (not path.parts or path.is_absolute() or ".." in path.parts or ":" in name
                    or chr(0) in name or len(path.parts) > 32 or path in paths
                    or kind not in (0, stat.S_IFREG, stat.S_IFDIR) or entry.flag_bits & 1):
                raise ValueError("ZIP 含非法路径、重复文件、链接或加密条目")
            paths[path] = entry
            parents.update(path.parents)
            total += entry.file_size
            if total > 512 * MB or entry.file_size > 200 * max(entry.compress_size, 1):
                raise ValueError("解压超过 512 MiB 或单项压缩比超过 200 倍")
        count = len(paths) + len(parents)
        capacity(total + count * 4096, count)
        done = 0
        for path, entry in paths.items():
            if entry.is_dir():
                continue
            dest = root / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(entry) as src, dest.open("xb") as out:
                while chunk := src.read(MB):
                    done += len(chunk)
                    if done > total:
                        raise ValueError("ZIP 实际解压量异常")
                    progress(f"解压 {done * 100 // max(total, 1)}%")
                    out.write(chunk)
