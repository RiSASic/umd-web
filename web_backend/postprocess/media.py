"""Local processing. Only the job runner publishes files from its staging directory."""

import datetime
import html
import json
import math
import os
from pathlib import Path
import re
import selectors
import shutil
import subprocess
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET
from zipfile import ZIP_STORED, ZipFile

from app.config import ffmpeg_bin, ffprobe_bin

_THREADS = str(max(1, min(16, int(os.getenv("UMD_FFMPEG_THREADS", "2")))))
# Reject playlists and nested concat manifests even when named *.mp4.
_LOCAL = ["-protocol_whitelist", "file", "-format_whitelist",
          "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mpegts,mpeg,flv,asf,ogg"]
_VIDEO = ("codec_name", "width", "height", "pix_fmt", "r_frame_rate", "time_base", "profile")
_AUDIO = ("codec_name", "sample_rate", "channels", "channel_layout", "time_base")
_IMAGES = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif"}
_SUBS = {".srt", ".ass", ".vtt"}


def _probe(path):
    if not path.is_file() or not path.stat().st_size:
        raise ValueError("视频文件为空或不存在")
    cmd = [ffprobe_bin(), "-v", "error", *_LOCAL, "-show_entries",
           "format=duration:stream=codec_type," + ",".join(_VIDEO + _AUDIO)
           + ":stream_disposition=attached_pic", "-of", "json", str(path.absolute())]
    try:
        raw = subprocess.check_output(cmd, timeout=30, stderr=subprocess.DEVNULL)
        info = json.loads(raw)
        streams = info["streams"]
        video = next(s for s in streams if s["codec_type"] == "video"
                     and not s.get("disposition", {}).get("attached_pic"))
        audio = next((s for s in streams if s["codec_type"] == "audio"), {})
        duration = float(info["format"]["duration"])
        if not (video.get("width") and video.get("height") and math.isfinite(duration) and duration > 0):
            raise ValueError
        return video, audio, duration
    except (KeyError, StopIteration, ValueError, subprocess.SubprocessError) as exc:
        raise ValueError("ffprobe 无法确认有效视频流与时长") from exc


def verify(path):
    _probe(path)


def _same(probes):
    signatures = {
        tuple(v.get(k) for k in _VIDEO) + tuple(a.get(k) for k in _AUDIO)
        for v, a, _ in probes
    }
    return len(signatures) == 1


def compatible(paths):
    return _same([_probe(p) for p in paths])


def _check(cancelled):
    if cancelled():
        raise InterruptedError("已取消")


def _ffmpeg(args, output, duration, progress, cancelled):
    _check(cancelled)
    cmd = [ffmpeg_bin(), "-nostdin", "-hide_banner", "-loglevel", "error",
           "-n", "-filter_threads", _THREADS, "-progress", "pipe:1", *args,
           "-threads", _THREADS, str(output.absolute())]
    # Consume progress without waiting for the next frame when cancellation is requested.
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                pending = b""
                while True:
                    _check(cancelled)
                    if not selector.select(0.2):
                        continue
                    chunk = os.read(proc.stdout.fileno(), 8192)
                    if not chunk:
                        break
                    *lines, pending = (pending + chunk).split(b"\n")
                    for line in lines:
                        key, _, val = line.partition(b"=")
                        if key == b"out_time_us" and val.isdigit():
                            progress(min(99, int(val) // max(1, int(duration * 10000))))
            if proc.wait(timeout=10):
                raise ValueError("FFmpeg 处理失败，请检查磁盘空间、编码与封装格式")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def _encode(params, geometry=None):
    crf = int(params.get("crf", 20))
    preset = params.get("preset", "veryfast")
    presets = "ultrafast superfast veryfast faster fast medium slow slower veryslow".split()
    if preset not in presets or not 0 <= crf <= 51:
        raise ValueError("无效的 CRF 或编码预设")
    vf = "pad=ceil(iw/2)*2:ceil(ih/2)*2"
    if geometry:
        w, h = geometry
        vf = (f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
              f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30")
    return ["-vf", vf, "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "48000", "-ac", "2"]


def _input(path):
    return [*_LOCAL, "-threads", _THREADS, "-i", str(path.absolute())]


def _merge(paths, params, probes, work, output, progress, cancelled):
    duration = sum(d for _, _, d in probes)
    normalize = not _same(probes)
    if normalize:
        if not params.get("reencode"):
            raise ValueError("规格不同，需确认统一编码后再合并")
        # One decoder at a time bounds peak RAM and CPU regardless of segment count.
        first = probes[0][0]
        geometry = tuple((first[k] + 1) // 2 * 2 for k in ("width", "height"))
        encoding = _encode(params, geometry)
        sound = any(a for _, a, _ in probes)
        parts = []
        (work / "segments").mkdir()
        elapsed = 0
        for i, (path, (_, audio, seconds)) in enumerate(zip(paths, probes)):
            part = work / "segments" / f"{i}.mp4"
            args = _input(path)
            if sound and not audio:
                args += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
            args += ["-map", "0:V:0"]
            if sound:
                args += ["-map", "0:a:0" if audio else "1:a:0", "-af", "apad"]
            _ffmpeg([*args, *encoding, "-t", str(seconds)], part, seconds,
                    lambda pct: progress(int(90 * (elapsed + seconds * pct / 100) / duration)),
                    cancelled)
            elapsed += seconds
            parts.append(part)
        paths = parts

    manifest = work / "list.txt"
    with manifest.open("w", encoding="utf-8") as out:
        for p in paths:
            name = str(p.absolute())
            if "\n" in name or "\r" in name:
                raise ValueError("文件名含非法换行")
            out.write("file '" + name.replace("'", "'\\''") + "'\n")
    args = ["-protocol_whitelist", "file", "-f", "concat", "-safe", "0",
            "-i", str(manifest.absolute()), "-map", "0:V:0", "-map", "0:a:0?", "-c", "copy"]
    _ffmpeg(args, output, duration,
            (lambda pct: progress(90 + pct // 10)) if normalize else progress, cancelled)
    if _probe(output)[2] < duration * 0.95:
        raise ValueError("合并时长明显不足，未发布产物")


def _trim(path, params, duration, output, progress, cancelled):
    start, end = float(params.get("start_sec", 0)), float(params["end_sec"])
    if not 0 <= start < end <= duration + 0.05:
        raise ValueError("裁剪范围超出视频时长")
    encoding = _encode(params) if params.get("precise") else ["-c", "copy"]
    args = ["-ss", str(start), "-to", str(end), *_input(path),
            "-map", "0:V:0", "-map", "0:a:0?", *encoding]
    _ffmpeg(args, output, end - start, progress, cancelled)
    verify(output)


def companions(path):
    """Only files matching the exact media stem and supported language suffixes."""
    tail = re.compile(r"(?:\.(?:nfo|md|txt|jpg|jpeg|png|webp)|-poster\.jpg|"
                      r"(?:\.(?:[a-z]{2,3}(?:[-_][a-z0-9]{2,8})*|danmaku|forced|default))*"
                      r"\.(?:srt|vtt|ass))", re.I)
    return sorted(p for p in path.parent.iterdir()
                  if p != path and p.name.startswith(path.stem)
                  and tail.fullmatch(p.name[len(path.stem):])
                  and not p.is_symlink() and p.is_file())


def _metadata(row, stem):
    extra = row.get("meta") or {}
    if isinstance(extra, str):
        extra = json.loads(extra)
    data = {**row, **extra}
    date = str(data.get("date") or data.get("upload_date") or "")
    if data.get("pub"):
        date = datetime.datetime.fromtimestamp(data["pub"]).date().isoformat()
    elif re.fullmatch(r"\d{8}", date):
        date = f"{date[:4]}-{date[4:6]}-{date[6:]}"
    return (data.get("custom_title") or data.get("title") or stem,
            data.get("author") or data.get("uploader") or "",
            data.get("url") or "", data.get("desc") or data.get("description") or "",
            date, data.get("tags") or [])


def _xml(root, **fields):
    for k, v in fields.items():
        ET.SubElement(root, k).text = re.sub(
            r"[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", "", str(v)
        )


def _nfo(path, meta, work, cancelled):
    title, author, url, desc, date, tags = meta
    movie = ET.Element("movie")
    _xml(movie, title=title, plot=desc, premiered=date, studio=author, website=url)
    if author:
        _xml(ET.SubElement(movie, "actor"), name=author)
    for tag in tags:
        _xml(movie, tag=tag)
    dest = work / (path.stem + ".nfo")
    ET.ElementTree(movie).write(dest, encoding="utf-8", xml_declaration=True)
    poster = work / (path.stem + "-poster.jpg")
    for ext in (".jpg", ".jpeg", ".png", ".webp"):
        cover = path.with_suffix(ext)
        if cover == path or cover.is_symlink() or not cover.is_file():
            continue
        if ext in (".jpg", ".jpeg"):
            shutil.copyfile(cover, poster)
        else:
            args = ["-protocol_whitelist", "file", "-f", "image2", "-pattern_type", "none",
                    "-threads", _THREADS, "-i", str(cover.absolute()), "-frames:v", "1"]
            _ffmpeg(args, poster, 1, lambda pct: None, cancelled)
        return [dest, poster]
    return [dest]


def _natural(path):
    return [int(s) if s.isdigit() else s.casefold() for s in re.split(r"(\d+)", path.name)]


def _cbz(paths, meta, params, dest, progress, cancelled):
    if len(paths) == 1 and paths[0].is_dir():
        paths = [p for p in paths[0].iterdir() if not p.is_symlink()
                 and p.is_file() and p.suffix.lower() in _IMAGES]
    if not paths or any(p.suffix.lower() not in _IMAGES or not p.is_file()
                        or p.is_symlink() or not p.stat().st_size for p in paths):
        raise ValueError("CBZ 需要有效的图片")
    title, author, url, *_ = meta
    duplicate = len({p.name.casefold() for p in paths}) != len(paths)
    with ZipFile(dest, "x", compression=ZIP_STORED) as archive:
        for i, p in enumerate(sorted(paths, key=_natural), 1):
            _check(cancelled)
            archive.write(p, f"{i:06d}-{p.name}" if duplicate else p.name)
            progress(i * 99 // len(paths))
        if params.get("comic_info", True):
            comic = ET.Element("ComicInfo")
            _xml(comic, Title=title, Writer=author, Web=url, PageCount=len(paths))
            archive.writestr("ComicInfo.xml", ET.tostring(comic, encoding="utf-8", xml_declaration=True))
    return [dest]


def _transcript(path):
    if path.stat().st_size > 32 * 1024 * 1024:
        raise ValueError("单个字幕文件超过 32 MiB")
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    if path.suffix.lower() == ".ass":
        for line in text.splitlines():
            if line.lower().startswith("dialogue:"):
                fields = line.split(",", 9)
                if len(fields) == 10:
                    yield re.sub(r"\{[^}]*\}", "", fields[9]).replace(r"\N", "\n").strip()
    else:
        active = False
        for line in text.splitlines():
            if not line.strip():
                active = False
            elif "-->" in line:
                active = True
            elif active:
                yield html.unescape(re.sub("<[^>]+>", "", line)).strip()


def _export(path, meta, params, work, cancelled):
    title, author, url, desc, date, _ = meta
    fmt = params.get("text_format", "md")
    if fmt not in ("md", "txt"):
        raise ValueError("仅支持 md / txt")
    dest = work / (path.stem + "." + fmt)
    with dest.open("x", encoding="utf-8") as out:
        if fmt == "md":
            out.write("# ")
        out.write(f"{title}\n\n作者：{author}\n\n发布时间：{date}\n\n来源：{url}\n\n{desc}\n")
        for sub in companions(path):
            if sub.suffix.lower() in _SUBS:
                _check(cancelled)
                out.write(f"\n字幕（{sub.name}）\n\n")
                for line in _transcript(sub):
                    out.write(line + "\n")
    return [dest]


def _filename(params, default, extensions):
    name = str(params.get("filename") or default).strip()
    if not name or name in (".", "..") or re.search(r"[/\\\x00-\x1f]", name):
        raise ValueError("只允许输入文件名")
    return name if Path(name).suffix.lower() in extensions else name + extensions[0]


def run(kind, paths, params, meta, temp, progress, cancelled):
    """Stage complete outputs only. The caller owns temp and its final cleanup."""
    _check(cancelled)
    path = paths[0]
    stem = path.name if path.is_dir() else path.stem
    with TemporaryDirectory(dir=temp) as staging:
        work = Path(staging)
        if kind in ("merge", "trim"):
            if (kind == "trim" and len(paths) != 1) or (kind == "merge" and len(paths) < 2):
                raise ValueError("输入文件数不符合要求")
            probes = []
            for p in paths:
                _check(cancelled)
                probes.append(_probe(p))
            name = _filename(params, stem + "-" + kind, (".mp4", ".mkv"))
            output = work / name
            if kind == "merge":
                _merge(paths, params, probes, work, output, progress, cancelled)
            else:
                _trim(path, params, probes[0][2], output, progress, cancelled)
            result = [output]
        else:
            fields = _metadata(meta, stem)
            if kind == "sidecar_cbz":
                dest = work / _filename(params, stem, (".cbz",))
                result = _cbz(paths, fields, params, dest, progress, cancelled)
            elif kind == "sidecar_nfo":
                result = _nfo(path, fields, work, cancelled)
            elif kind == "sidecar_text":
                result = _export(path, fields, params, work, cancelled)
            else:
                raise ValueError("未知后处理类型")
        _check(cancelled)
        return [p.rename(temp / p.name) for p in result]
