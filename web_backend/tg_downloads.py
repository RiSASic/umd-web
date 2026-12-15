"""Telegram Hub 统一下载队列（服务于 Route A/B Telethon 与 Route D 公开频道）。

特性：
- 统一进入 UMD 服务器下载目录（storage.resolve_task_dir，支持单任务指定目录与按平台/频道自动分目录）。
- 支持并发控制、任务去重（dedup_key）、暂停/恢复（公开直链支持 HTTP Range 断点续传，Telethon 支持取消重下）、取消、移除。
- 实时推送 SSE 事件（tg_hub_tasks），下载完成后自动计算文件大小并登记到 UMD 媒体库（history.db）。
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

import httpx

from . import outbound, storage
from .traffic import public_transport
from app import secure_store
from app.config import DATA

SNAPSHOT = str(Path(DATA)/"secrets"/"tg_queue.bin")


class TgHubDownloadManager:
    """管理 Telegram Hub（Telethon 媒体 & 公开频道直链）的统一下载任务。"""

    def __init__(
        self,
        get_settings: Callable[[], Any],
        on_event: Callable[[str, Any], None],
        on_log: Callable[[str, str], None],
        register_history: Callable[[dict[str, Any]], None],
    ) -> None:
        self._get_settings = get_settings
        self._on_event = on_event
        self._on_log = on_log
        self._register_history = register_history
        self._lock = threading.Lock()
        self._tasks: dict[str, dict[str, Any]] = {}
        self._order: list[str] = []
        self._dedup: dict[str, str] = {}
        self._cancels: dict[str, asyncio.Event] = {}
        self._pauses: dict[str, asyncio.Event] = {}
        self._runners: dict[str, Callable[[dict[str, Any], asyncio.Event, asyncio.Event], Any]] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._guards = {}

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        for t in secure_store.read_json(SNAPSHOT,[]) or []:
            if not storage.is_path_authorized(t["filepath"]):
                continue
            if t.get("_stage") and not storage.is_path_authorized(t["_stage"]):
                continue
            tid = t["id"]
            t.update(status="paused",stage="重启后可继续",speed=0)
            self._tasks[tid] = t
            self._order.append(tid)
            self._dedup[t["dedup_key"]] = tid
            self._cancels[tid] = asyncio.Event()
            self._pauses[tid] = asyncio.Event()
            self._runners[tid] = self._restore

    async def _restore(self,t,ce,pe):
        if t["source"]=="public":
            return await self.download_public_media(t,ce,pe,fallback_proxy=self._get_settings().proxy)
        _,dialog,msg = t["dedup_key"].split(":")
        return await self.traffic.svc.tg_hub.download_message_media(int(dialog),int(msg),t,ce,pe,self.update_task)

    def save(self):
        with self._lock:
            unfinished = [{k:v for k,v in t.items() if k!="_route"} for t in self._tasks.values()
                          if t["status"] not in ("done","canceled")]
            secure_store.write_json(SNAPSHOT,unfinished)

    @staticmethod
    def _public(t: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in t.items() if not k.startswith("_")}

    def list_tasks(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._public(self._tasks[tid]) for tid in self._order if tid in self._tasks]

    def _emit(self, task: dict[str, Any]) -> None:
        self._on_event("tg_hub_task", self._public(task))

    def enqueue(
        self,
        *,
        source: str,  # "telethon" | "public"
        title: str,
        filename: str,
        channel: str,
        url: str,
        dedup_key: str,
        out_dir: str | None,
        total_size: int = 0,
        runner: Callable[[dict[str, Any], asyncio.Event, asyncio.Event], Any],
    ) -> tuple[dict[str, Any], bool]:
        """入队并返回 (task_dict, deduplicated)。"""
        s = self._get_settings()
        base_dir = (out_dir or "").strip() or s.download_dir
        target_dir = storage.resolve_task_dir(
            base_dir,
            platform="Telegram",
            channel=channel,
            subfolder_mode=s.subfolder,
            create=True,
        )
        safe_name = storage.sanitize_segment(filename, max_len=140) or f"tg_{uuid.uuid4().hex[:8]}"
        # 保留扩展名
        if "." in filename and "." not in safe_name:
            ext = filename.rsplit(".", 1)[-1][:12]
            safe_name = f"{safe_name}.{storage.sanitize_segment(ext, max_len=12)}"

        with self._lock:
            existing_id = self._dedup.get(dedup_key)
            if existing_id and existing_id in self._tasks:
                ex = self._tasks[existing_id]
                if ex["status"] in ("queued", "running", "paused", "done"):
                    return self._public(ex), True

            tid = f"tgh-{uuid.uuid4().hex[:10]}"
            target = Path(target_dir) / safe_name
            n = 1
            while target.exists() or any(t["filepath"]==str(target) for t in self._tasks.values()):
                n += 1
                target = Path(target_dir) / f"{Path(safe_name).stem} ({n}){Path(safe_name).suffix}"
            safe_name = target.name
            task: dict[str, Any] = {
                "id": tid,
                "_stage": self.traffic.cfg.stage,
                "source": source,
                "title": title or safe_name,
                "filename": safe_name,
                "channel": channel or "Telegram",
                "url": url,
                "out_dir": target_dir,
                "filepath": str(Path(target_dir) / safe_name),
                "status": "queued",
                "stage": "排队中…",
                "progress": 0.0,
                "downloaded": 0,
                "total": int(total_size or 0),
                "speed": 0.0,
                "error": "",
                "sha256": "",
                "dedup_key": dedup_key,
                "created_at": time.time(),
            }
            self._tasks[tid] = task
            self._order.insert(0, tid)
            self._dedup[dedup_key] = tid
            self._cancels[tid] = asyncio.Event()
            self._pauses[tid] = asyncio.Event()
            self._runners[tid] = runner

        self.save()
        self._emit(task)
        self._schedule(tid)
        return self._public(task), False

    def priority(self,tid,value):
        self.update_task(tid,priority=value)
        self.save()

    def _next(self,tid):
        with self._lock:
            waiting = [t for t in self._tasks.values() if t["status"]=="queued" and t["id"] not in self.traffic.active]
            return not waiting or max(waiting,key=lambda t:(t.get("priority",0),-t["created_at"]))["id"]==tid

    def _schedule(self, tid: str) -> None:
        loop = self._loop
        if not loop or loop.is_closed():
            return
        loop.call_soon_threadsafe(lambda: asyncio.create_task(self._run_wrapper(tid)))

    async def _run_wrapper(self, tid: str) -> None:
        async with self._guards.setdefault(tid,asyncio.Lock()):
            with self._lock:
                if self._tasks.get(tid,{}).get("status")!="queued":
                    return
            await self._execute(tid)

    async def _execute(self,tid):
        with self._lock:
            task = self._tasks.get(tid)
            runner = self._runners.get(tid)
            cancel_ev = self._cancels.get(tid)
            pause_ev = self._pauses.get(tid)
        if not task or not runner or not cancel_ev or not pause_ev:
            return
        if cancel_ev.is_set():
            return

        if pause_ev.is_set():
            return
        traffic = self.traffic
        try:
            while True:
                if cancel_ev.is_set() or pause_ev.is_set():
                    return
                if self._next(tid):
                    route = await asyncio.to_thread(traffic.acquire,tid,"telegram",
                        lambda: self._loop.call_soon_threadsafe(pause_ev.set),
                        lambda: cancel_ev.is_set() or pause_ev.is_set(),task["source"]=="telethon",True)
                    if route is not None:
                        break
                await asyncio.sleep(.2)
            task["_route"] = route
        except InterruptedError:
            return
        except Exception as exc:
            self.update_task(tid,status="paused",stage=str(exc),error=str(exc))
            return
        try:
            if cancel_ev.is_set() or pause_ev.is_set():
                return
            self.update_task(tid, status="running", stage="正在下载…", error="")
            try:
                cfg = traffic.cfg
                for attempt in range(cfg.retries+1):
                    try:
                        final_path = await runner(task, cancel_ev, pause_ev)
                        break
                    except (httpx.TransportError,TimeoutError,ConnectionError) as exc:
                        if attempt==cfg.retries or pause_ev.is_set() or cancel_ev.is_set():
                            raise
                        self.update_task(tid,stage=f"等待重试 {attempt+1}/{cfg.retries}",speed=0)
                        for _ in range(cfg.delay*5):
                            if cancel_ev.is_set() or pause_ev.is_set():
                                raise InterruptedError()
                            await asyncio.sleep(.2)
                if cancel_ev.is_set():
                    self.update_task(tid, status="canceled", stage="已取消", speed=0.0)
                    return
                if pause_ev.is_set():
                    self.update_task(tid, status="paused", stage="已暂停", speed=0.0)
                    return
                p = Path(final_path)
                size = p.stat().st_size if p.is_file() else 0
                sha = await asyncio.to_thread(_sha256_file, p) if p.is_file() else ""
                self.update_task(
                    tid,
                    status="done",
                    stage="已完成",
                    progress=100.0,
                    downloaded=size,
                    total=size,
                    speed=0.0,
                    filepath=str(p),
                    sha256=sha,
                )
                self._on_log("info", f"Telegram Hub 下载完成：{p.name}（{size} 字节，SHA-256: {sha[:12]}…）")
                try:
                    self._register_history(self._public(self._tasks[tid]))
                except Exception as e:
                    self._on_log("warning", f"登记 Telegram 下载到媒体库失败：{e}")
            except asyncio.CancelledError:
                if cancel_ev.is_set():
                    self.update_task(tid,status="canceled",stage="已取消",speed=0)
                else:
                    self.update_task(tid,status="paused",stage="已暂停",speed=0)
            except Exception as e:
                if cancel_ev.is_set():
                    self.update_task(tid, status="canceled", stage="已取消", speed=0.0)
                elif pause_ev.is_set():
                    self.update_task(tid, status="paused", stage="已暂停", speed=0.0)
                else:
                    self._on_log("warning", f"Telegram Hub 下载失败（{task['filename']}）：{e}")
                    self.update_task(tid, status="failed", stage="下载失败", error=str(e), speed=0.0)

        finally:
            await asyncio.to_thread(traffic.release,tid)
            if not traffic.stop.is_set():
                self.save()

    def update_task(self, tid: str, **fields: Any) -> None:
        with self._lock:
            task = self._tasks.get(tid)
            if not task:
                return
            task.update(fields)
            snap = self._public(task)
        self._on_event("tg_hub_task", snap)

    def pause(self, tid: str) -> dict[str, Any]:
        with self._lock:
            task = self._tasks.get(tid)
            pe = self._pauses.get(tid)
            if not task or not pe:
                raise ValueError("任务不存在")
            pe.set()
            if task["status"] in ("queued", "running"):
                task["status"] = "paused"
                task["stage"] = "已暂停"
                task["speed"] = 0.0
            snap = self._public(task)
        self._on_event("tg_hub_task", snap)
        return snap

    def resume(self, tid: str) -> dict[str, Any]:
        with self._lock:
            task = self._tasks.get(tid)
            pe = self._pauses.get(tid)
            ce = self._cancels.get(tid)
            if not task or not pe or not ce:
                raise ValueError("任务不存在")
            if task["status"] not in ("paused","failed","canceled"):
                raise ValueError("当前任务不能重复启动")
            pe.clear()
            ce.clear()
            task["status"] = "queued"
            task["stage"] = "排队续传…"
            task["error"] = ""
            snap = self._public(task)
        self._on_event("tg_hub_task", snap)
        self._schedule(tid)
        return snap

    def cancel(self, tid: str) -> dict[str, Any]:
        with self._lock:
            task = self._tasks.get(tid)
            ce = self._cancels.get(tid)
            if not task or not ce:
                raise ValueError("任务不存在")
            ce.set()
            task["status"] = "canceled"
            task["stage"] = "已取消"
            task["speed"] = 0.0
            snap = self._public(task)
        self.save()
        self._on_event("tg_hub_task", snap)
        return snap

    def remove(self, tid: str) -> None:
        with self._lock:
            task = self._tasks.get(tid)
            if not task:
                return
            if task["status"] == "running":
                raise ValueError("进行中的任务请先暂停或取消后再移除")
            self._tasks.pop(tid, None)
            if tid in self._order:
                self._order.remove(tid)
            self._cancels.pop(tid, None)
            self._pauses.pop(tid, None)
            self._runners.pop(tid, None)
            dk = task.get("dedup_key")
            if dk and self._dedup.get(dk) == tid:
                self._dedup.pop(dk, None)
        self.save()
        self._on_event("tg_hub_task_removed", {"id": tid})

    async def download_public_media(
        self,
        task: dict[str, Any],
        cancel_ev: asyncio.Event,
        pause_ev: asyncio.Event,
        fallback_proxy: str = "",
    ) -> str:
        """支持 HTTP Range 断点续传的公开频道媒体直链下载器。"""
        url = task["url"]
        dest = Path(task["filepath"])
        stage = task.get("_stage")
        part = Path(stage)/(task["id"]+".part") if stage else Path(str(dest)+".part")
        dest.parent.mkdir(parents=True, exist_ok=True)
        existing = part.stat().st_size if part.is_file() else 0

        eff = outbound.resolve_for_platform("Telegram", fallback_proxy)
        px = eff.get("proxy") or None
        headers = {"User-Agent": "Mozilla/5.0"}
        if existing > 0:
            headers["Range"] = f"bytes={existing}-"

        last_emit = 0.0
        last_bytes = existing
        last_ts = time.time()

        route = task.get("_route") or {}
        transport = public_transport(route,px)
        async with httpx.AsyncClient(
            transport=transport, trust_env=False,
            timeout=httpx.Timeout(30.0, connect=12.0),
            follow_redirects=True,
        ) as client:
            async with client.stream("GET", url, headers=headers) as resp:
                if resp.status_code not in (200, 206):
                    raise RuntimeError(f"媒体下载失败（HTTP {resp.status_code}）")
                stream = resp.extensions.get("network_stream")
                if stream and (addr:=stream.get_extra_info("client_addr")):
                    self.traffic.last["telegram-public"] = addr[0]
                if resp.status_code==206 and not resp.headers.get("Content-Range","").startswith(f"bytes {existing}-"):
                    raise ValueError("服务器返回的续传位置不一致")
                mode = "ab" if resp.status_code == 206 and existing > 0 else "wb"
                if mode == "wb":
                    existing = 0
                cl = int(resp.headers.get("content-length") or 0)
                total = (existing + cl) if resp.status_code == 206 and cl > 0 else cl
                downloaded = existing
                with open(part, mode) as f:
                    async for chunk in resp.aiter_bytes(chunk_size=128 * 1024):
                        if cancel_ev.is_set() or pause_ev.is_set():
                            return str(dest)
                        await asyncio.to_thread(self.traffic.charge,task["id"],len(chunk),lambda:cancel_ev.is_set() or pause_ev.is_set())
                        f.write(chunk)
                        downloaded += len(chunk)
                        now = time.time()
                        if now - last_emit >= 0.35:
                            dt = max(now - last_ts, 0.01)
                            spd = (downloaded - last_bytes) / dt
                            pct = round(downloaded * 100.0 / total, 1) if total > 0 else 0.0
                            self.update_task(
                                task["id"],
                                downloaded=downloaded,
                                total=total,
                                progress=min(99.9, pct),
                                speed=max(0.0, spd),
                            )
                            last_emit = now
                            last_bytes = downloaded
                            last_ts = now

        os.link(part,dest)
        part.unlink()
        return str(dest)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()
