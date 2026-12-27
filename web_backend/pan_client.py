"""无 Qt 依赖的 Go pan-engine 通信桥接（完整复用上游 pan/cmd/pan-engine 的 stdio JSON 协议）。"""
from __future__ import annotations

import itertools
import json
import logging
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from app import APP_VERSION
from app.config import DATA, ROOT

from .crypto import master_key_hex

log = logging.getLogger("umd.pan")

PAN_DATA_DIR = os.path.join(DATA, "pan")


def find_pan_engine() -> str:
    env_bin = os.environ.get("PAN_ENGINE_BIN", "").strip()
    if env_bin and os.path.isfile(env_bin):
        return env_bin
    exe = "pan-engine.exe" if os.name == "nt" else "pan-engine"
    candidates = [
        os.path.join("/app/bin", exe),
        os.path.join(ROOT, "pan", "bin", exe),
        shutil.which(exe) or "",
    ]
    for p in candidates:
        if p and os.path.isfile(p):
            return p
    return os.path.join(ROOT, "pan", "bin", exe)


class PanClient:
    """管理后台 Go pan-engine 进程，转发 RPC 请求与事件流。"""

    def __init__(self, on_event: Callable[[str, Any], None], on_log: Callable[[str, str], None]) -> None:
        self._on_event = on_event
        self._on_log = on_log
        self.proc: subprocess.Popen | None = None
        self.alive = False
        self.error = ""
        self.version = ""
        self.settings: dict[str, Any] = {}
        self.tasks: dict[str, dict[str, Any]] = {}
        self.total_speed = 0
        self._ids = itertools.count(1)
        self._waiters: dict[int, tuple[threading.Event, dict[str, Any]]] = {}
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._stopping = False
        self._download_dir = ""

    def start(self, download_dir: str) -> None:
        self._download_dir = download_dir
        exe = find_pan_engine()
        if not os.path.isfile(exe):
            self.error = f"找不到网盘引擎可执行文件：{exe}"
            self.alive = False
            self._on_log("warning", self.error)
            return
        os.makedirs(PAN_DATA_DIR, exist_ok=True)
        os.makedirs(download_dir, exist_ok=True)
        env = os.environ.copy()
        env["PAN_ENGINE_KEY"] = master_key_hex()
        env["UMD_WEB_QUEUE"] = "1"
        try:
            self.proc = subprocess.Popen(
                [exe, "-data", PAN_DATA_DIR, "-download", download_dir, "-app-version", APP_VERSION],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
            )
        except OSError as e:
            self.error = f"网盘引擎启动失败：{e}"
            self.alive = False
            self._on_log("error", self.error)
            return
        self._stopping = False
        self.error = ""
        threading.Thread(target=self._read_stdout, args=(self.proc,), daemon=True, name="pan-stdout").start()
        threading.Thread(target=self._read_stderr, args=(self.proc,), daemon=True, name="pan-stderr").start()

    def stop(self, timeout: float = 8.0) -> None:
        self._stopping = True
        p = self.proc
        if p is None or p.poll() is not None:
            return
        try:
            self.call("shutdown", timeout=timeout)
        except Exception:
            pass
        try:
            if p.stdin:
                p.stdin.close()
            p.wait(timeout=3)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass
        self.alive = False

    def call(self, method: str, params: dict[str, Any] | None = None, timeout: float = 30.0) -> Any:
        rid = next(self._ids)
        ev = threading.Event()
        box: dict[str, Any] = {}
        with self._lock:
            self._waiters[rid] = (ev, box)
        try:
            if not self._send({"id": rid, "method": method, "params": params or {}}):
                raise RuntimeError(self.error or "网盘/Telegram/BT 引擎未运行")
            if not ev.wait(timeout):
                self._send({"id": 0, "method": "cancel", "params": {"request": rid}})
                raise RuntimeError(f"引擎请求超时（{method}）")
        finally:
            with self._lock:
                self._waiters.pop(rid, None)
        if box.get("error"):
            raise RuntimeError(str(box["error"]))
        return box.get("result")

    def _send(self, msg: dict[str, Any]) -> bool:
        p = self.proc
        if p is None or p.poll() is not None or p.stdin is None:
            return False
        data = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            with self._write_lock:
                p.stdin.write(data)
                p.stdin.flush()
            return True
        except (OSError, ValueError) as e:
            self._on_log("warning", f"发送指令到网盘引擎失败：{e}")
            return False

    def _read_stdout(self, proc: subprocess.Popen) -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            rid = msg.get("id")
            if rid:
                with self._lock:
                    waiter = self._waiters.get(rid)
                if waiter:
                    ev, box = waiter
                    box["result"] = msg.get("result")
                    box["error"] = msg.get("error")
                    ev.set()
                continue
            ev_name = msg.get("event")
            if ev_name:
                self._handle_event(ev_name, msg.get("data"))
        # 进程退出
        self.alive = False
        with self._lock:
            for ev, box in list(self._waiters.values()):
                box["error"] = "网盘引擎已退出"
                ev.set()
            self._waiters.clear()
        if not self._stopping:
            self.error = f"网盘引擎意外退出（code={proc.poll()}）"
            self._on_log("error", self.error)
            self._on_event("pan_status", {"alive": False, "error": self.error})
            time.sleep(2.0)
            if not self._stopping and self._download_dir:
                self._on_log("info", "尝试自动重启网盘引擎…")
                self.start(self._download_dir)

    def _read_stderr(self, proc: subprocess.Popen) -> None:
        assert proc.stderr is not None
        for raw in proc.stderr:
            text = raw.decode("utf-8", errors="replace").rstrip()
            if text:
                self._on_log("info", f"[pan-engine] {text}")

    def _handle_event(self, ev_name: str, data: Any) -> None:
        if ev_name == "xunleiWeb":
            import asyncio
            from .xunlei import respond
            asyncio.run_coroutine_threadsafe(respond(self, data), self.loop)
            return
        if ev_name == "ready":
            self.alive = True
            self.error = ""
            if isinstance(data, dict):
                self.version = str(data.get("version") or "")
                self.settings = dict(data.get("settings") or {})
            self._on_log("info", f"网盘/Telegram/BT 引擎已就绪（v{self.version}）")
            # 拉取全量历史任务
            threading.Thread(target=self._sync_initial_tasks, daemon=True).start()
            self._on_event("pan_status", {"alive": True, "version": self.version, "settings": self.settings})
        elif ev_name == "tasks":
            if isinstance(data, dict):
                changed = data.get("updated") or data.get("tasks") or []
                removed = data.get("removed") or []
                with self._lock:
                    for tid in removed:
                        self.tasks.pop(str(tid), None)
                    for t in changed:
                        if isinstance(t, dict) and t.get("id"):
                            self.tasks[str(t["id"])] = t
                self._on_event("pan_tasks", {"tasks": changed, "removed": removed})
        elif ev_name == "progress":
            if isinstance(data, dict):
                self.total_speed = int(data.get("totalSpeed") or 0)
                items = data.get("items") or []
                with self._lock:
                    for it in items:
                        tid = str(it.get("id") or "")
                        if tid in self.tasks:
                            self.tasks[tid].update(it)
                self._on_event("pan_progress", data)
        elif ev_name in ("addProgress", "listProgress", "tgScanProgress", "captcha", "fatal"):
            if ev_name == "fatal":
                self.error = str(data or "网盘引擎致命错误")
                self.alive = False
            self._on_event(f"pan_{ev_name}", data)

    def _sync_initial_tasks(self) -> None:
        try:
            res = self.call("listTasks", timeout=10)
            if isinstance(res, list):
                with self._lock:
                    self.tasks = {str(t["id"]): t for t in res if isinstance(t, dict) and t.get("id")}
                self._on_event("pan_tasks", {"tasks": res, "removed": [], "full": True})
        except Exception as e:
            self._on_log("warning", f"初始化拉取网盘任务失败：{e}")

    def list_tasks_snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self.tasks.values())
