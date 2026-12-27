"""Web 核心服务编排层：桥接上游 app.core / app.history / app.task_store / app.bilibili / Go pan-engine 到 FastAPI + SSE。"""
from __future__ import annotations

import asyncio
import collections
import dataclasses
import io
import json
import os
import re
import threading
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any

import segno

from app import APP_VERSION, bilibili, core, greetings, history, logsafe, secure_store, task_store, tg
from app.config import (
    CODEC_PREFERENCES,
    COOKIE_MODES,
    DANMAKU_AREAS,
    DATA,
    DEFAULT_DOWNLOAD_DIR,
    FILENAME_TEMPLATES,
    SUBFOLDER_MODES,
    SUB_LANG_MODES,
    Settings,
)
from . import outbound, ssrf, storage
from .crypto import init_crypto
from .integrations.quality import details
from .pan_client import PanClient
from .tg_desktop_sync import TgDesktopSyncWatcher
from .tg_downloads import TgHubDownloadManager
from .tg_hub import TgHubAdapter

# 复用上游 pan.py 的网盘/磁力链接识别规则（不引入 PySide6）
_PAN_URL_RE = re.compile(
    r"^(?:https?://(?:(?:pan|yun)\.baidu\.com/(?:s/|p/s/|share/|wap/)|drive\.uc\.cn/s/|pan\.quark\.cn/s/|pan\.xunlei\.com/s/"
    r"|(?:www\.)?(?:123pan\.com|123pan\.cn|123684\.com|123865\.com|123912\.com|123592\.com)/s/"
    r"|\d+\.share\.123pan\.cn/|mega\.(?:nz|co\.nz|io)/|(?:www\.)?mypikpak\.(?:com|net)/s/)"
    r"|magnet:\?|https?://[^?#\s]+\.torrent(?:[?#]|$))",
    re.I,
)
_PAN_TEXT_RE = re.compile(
    r"(?:pan|yun)\.baidu\.com/|drive\.uc\.cn/s/|pan\.quark\.cn/s/|pan\.xunlei\.com/s/|123pan\.c(?:om|n)|123684\.com|123865\.com|123912\.com|123592\.com"
    r"|mega\.(?:nz|co\.nz|io)/|mypikpak\.(?:com|net)/s/|magnet:\?|\.torrent\b",
    re.I,
)
_MAGNET_RE = re.compile(r"magnet:\?[^\s\"'<>，。；！？、（）【】《》「」]+", re.I)

PAN_PROVIDERS = {
    "baidu": "百度网盘",
    "uc": "UC网盘",
    "xunlei": "迅雷云盘",
    "quark": "夸克网盘",
    "pan123": "123云盘",
    "mega": "Mega",
    "pikpak": "PikPak",
    "torrent": "BT 种子",
    "telegram": "Telegram",
}


def is_pan_url(url: str) -> bool:
    return bool(_PAN_URL_RE.match(url or ""))


def has_pan_link(text: str) -> bool:
    return bool(_PAN_TEXT_RE.search(text or ""))


def without_magnets(text: str) -> str:
    return _MAGNET_RE.sub(" ", text or "")


def qr_svg_data_uri(text: str) -> str:
    qr = segno.make(text, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="svg", scale=6, border=2, dark="#131313", light="#ffffff")
    import base64

    return "data:image/svg+xml;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def qr_png_data_uri(text: str) -> str:
    """生成高清晰 PNG 二维码（手机端保存到相册后可被 B站/网盘/Telegram App 直接识别）。"""
    qr = segno.make(text, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="png", scale=8, border=2, dark="#131313", light="#ffffff")
    import base64

    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def serialize_option(opt: core.QualityOption, idx: int, formats=None) -> dict[str, Any]:
    return {
        "index": idx,
        "label": opt.label,
        "height": opt.res,
        "format_spec": opt.format,
        "ext": opt.convert or "",
        "size": opt.size,
        "size_text": core.fmt_size(opt.size) if opt.size else "",
        "audio_only": opt.kind == "audio",
        **details(opt, formats or {}),
        "hdr": "HDR" in (opt.label or "").upper() or "杜比" in (opt.label or ""),
        "kind": opt.kind,
        "note": "",
    }


def serialize_video(v: core.ParsedVideo) -> dict[str, Any]:
    info = v.info or {}
    formats = {str(f.get("format_id")): f for f in info.get("formats") or []}
    is_gal = core.is_gallery(info)
    items = core.gallery_items(info) if is_gal else []
    return {
        "url": v.url,
        "title": v.title,
        "platform": v.platform,
        "duration": v.duration,
        "uploader": v.uploader,
        "thumbnail": info.get("thumbnail") or "",
        "locked": v.locked or "",
        "is_gallery": is_gal,
        "gallery_summary": core.gallery_summary(info) if is_gal else "",
        "gallery_count": len(items),
        "gallery_items": [
            {
                "index": i,
                "kind": it.get("kind") or "image",
                "thumb": it.get("thumb") or it.get("url") or "",
                "live": bool(it.get("live")),
                "width": it.get("width"), "height": it.get("height"),
                "original": bool(it.get("url")),
            }
            for i, it in enumerate(items)
        ],
        "has_danmaku": core.has_danmaku(info),
        "has_subs": bool(info.get("subtitles") or info.get("automatic_captions")),
        "is_live": bool(info.get("is_live")),
        "collection": v.collection,
        "bili_cookie": bilibili.is_logged_in() if "bili" in v.url.lower() or "b23.tv" in v.url else False,
        "options": [serialize_option(o, i, formats) for i, o in enumerate(v.options or [])],
    }


_STATUS_LABELS = {
    "queued": "排队中",
    "running": "下载中",
    "merging": "合并中",
    "done": "已完成",
    "exists": "已存在",
    "paused": "已暂停",
    "failed": "失败",
    "canceled": "已取消",
}


def serialize_task(t: core.DownloadTask) -> dict[str, Any]:
    return {
        "id": t.id,
        "priority": getattr(t,"priority",0),
        "url": t.video.url,
        "title": t.video.title,
        "platform": t.video.platform,
        "uploader": t.video.uploader,
        "thumbnail": (t.video.info or {}).get("thumbnail") or "",
        "quality": t.option.label,
        "ext": t.option.convert or "",
        "status": t.status,
        "status_label": _STATUS_LABELS.get(t.status, t.status),
        "stage": t.stage or "",
        "progress": round(float(t.progress or 0.0), 1),
        "speed": float(t.speed or 0.0),
        "eta": t.eta,
        "downloaded": int(t.downloaded or 0),
        "total": int(t.total or 0),
        "filepath": t.filepath or "",
        "out_dir": t.out_dir or "",
        "error": t.error or "",
        "note": t.note or "",
        "live": bool(t.live),
        "extras": list(t.extras or []),
        "created_at": getattr(t, "_created_at", 0.0),
    }


class EventBus:
    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._subs: set[asyncio.Queue[tuple[int, str]]] = set()
        self._lock = threading.Lock()
        self._seq = 0
        self._history: collections.deque[tuple[int, str]] = collections.deque(maxlen=200)

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self, last_event_id: int = 0) -> tuple[asyncio.Queue[tuple[int, str]], list[tuple[int, str]]]:
        q: asyncio.Queue[tuple[int, str]] = asyncio.Queue(maxsize=400)
        with self._lock:
            self._subs.add(q)
            replay = [item for item in self._history if item[0] > last_event_id] if last_event_id > 0 else []
        return q, replay

    def unsubscribe(self, q: asyncio.Queue[tuple[int, str]]) -> None:
        with self._lock:
            self._subs.discard(q)

    def publish(self, event_type: str, data: Any) -> None:
        with self._lock:
            self._seq += 1
            seq = self._seq
            payload = json.dumps(
                {"seq": seq, "type": event_type, "data": data, "ts": time.time()},
                ensure_ascii=False,
                default=str,
            )
            self._history.append((seq, payload))
            subs = list(self._subs)
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        for q in subs:
            loop.call_soon_threadsafe(self._put_nowait, q, (seq, payload))

    @staticmethod
    def _put_nowait(q: asyncio.Queue[tuple[int, str]], item: tuple[int, str]) -> None:
        try:
            q.put_nowait(item)
        except asyncio.QueueFull:
            pass


class WebAppService:
    """单例核心服务：封装上游所有引擎与状态，供 FastAPI 路由调用。"""

    def __init__(self) -> None:
        init_crypto()
        self.bus = EventBus()
        self.logs: collections.deque[dict[str, Any]] = collections.deque(maxlen=600)
        self._log_lock = threading.Lock()
        self._parse_lock = threading.Lock()
        self.parse_cards: dict[str, dict[str, Any]] = {}  # card_id -> state + _video obj
        self._parse_order: list[str] = []
        self._bili_sessions: dict[str, dict[str, Any]] = {}
        self._bili_active_id: str = ""
        self._bili_qr_lock = threading.Lock()
        self._pan_qr_sessions: dict[str, dict[str, Any]] = {}
        self._pan_qr_lock = threading.Lock()

        self.settings: Settings = Settings.load()
        # 确保默认下载目录在授权范围内；若宿主机已映射 /downloads 且配置仍指向旧默认，保持兼容
        try:
            resolved_dl = storage.resolve_authorized_dir(self.settings.download_dir or DEFAULT_DOWNLOAD_DIR, create=True)
            self.settings.download_dir = str(resolved_dl)
        except ValueError:
            fallback = storage.resolve_authorized_dir(DEFAULT_DOWNLOAD_DIR, create=True)
            self.settings.download_dir = str(fallback)
            self.settings.save()
        from .integrations.service import Hub
        self.history = history.History()
        self.integrations = Hub(self, history.DB_PATH)
        self.parser = core.Parser(self.get_settings, self.log, workers=4)
        self.dl = core.DownloadManager(self.get_settings, self._on_task_update, self.log)
        self.pan = PanClient(self._on_pan_event, self.log)
        self.tg_hub = TgHubAdapter(self.get_settings, self._on_pan_event, self.log)
        self.tg_downloads = TgHubDownloadManager(
            self.get_settings,
            self._on_pan_event,
            self.log,
            self._register_tg_hub_download,
        )
        self.tg_desktop_sync = TgDesktopSyncWatcher(
            self._register_desktop_file,
            self.log,
            interval_sec=15.0,
        )
        from .traffic import Traffic
        self.traffic = Traffic(self)
        self.dl.traffic = self.parser.traffic = self.tg_downloads.traffic = self.tg_hub.traffic = self.traffic
        self._started = False
        self._task_recorded: set[int] = set()
        self._last_task_emit: dict[int, float] = {}

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        if self._started:
            return
        self._started = True
        self.bus.bind_loop(loop)
        self.pan.loop = loop
        self.tg_downloads.bind_loop(loop)
        core.OUTBOUND_POLICY_FN = outbound.resolve_for_url
        self.log("info", f"UMD Web (link-downloader v{APP_VERSION}) 启动中，数据目录：{DATA}")
        # 恢复上次未完成的视频下载任务（与上游一致：恢复为 paused 状态，用户可一键续传）
        restored = task_store.load()
        self.integrations.restore(restored)
        for t in restored:
            t._created_at = time.time()
            self.dl.restore(t)
        if restored:
            self.log("info", f"已恢复 {len(restored)} 个未完成的视频下载任务（暂停状态，可继续下载）")
        # 启动 Go pan-engine（网盘 / BT / Telegram）
        self.integrations.start()
        self.pan.start(self.settings.download_dir)
        threading.Thread(target=self.traffic.run,daemon=True).start()
        # 启动官方 Telegram Desktop 共享目录自动同步扫描器
        self.tg_desktop_sync.start()
        # 若设置了全局代理，同步给 pan-engine
        threading.Thread(target=self._sync_proxy_to_pan, daemon=True).start()

    def stop(self) -> None:
        self.log("info", "服务正在停止，保存未完成任务进度…")
        # Freeze new snapshots before stopping the shared RPC process. An
        # interrupted read during shutdown must not erase a resumable entry.
        self.traffic.stop.set()
        for task in list(self.dl.tasks):
            if task.status == core.RUNNING and not task.live and not task._stop:
                task._stop = "pause"
        self.tg_downloads.save()
        self.tg_desktop_sync.stop()
        try:
            n = task_store.save(self.dl.tasks)
            self.integrations.snapshot(self.dl.tasks)
            self.log("info", f"已持久化 {n} 个未完成视频任务")
        except Exception as e:
            self.log("warning", f"保存任务快照失败：{e}")
        self.pan.stop()
        self.integrations.close()

    def _insert_media_history(
        self,
        *,
        vkey: str,
        title: str,
        platform: str,
        uploader: str,
        url: str,
        quality: str,
        filepath: str,
        size: int,
        integration_id: str = "",
    ) -> bool:
        """将 Telegram Hub / 官方 Desktop 下载完成的文件去重登记到 UMD 媒体库（history.db）。"""
        with self.history._lock:
            exists = self.history.conn.execute(
                "SELECT id FROM downloads WHERE vkey=? OR filepath=? LIMIT 1",
                (vkey, filepath),
            ).fetchone()
            if exists:
                return False
            sec = self.history.conn.execute(
                "SELECT id FROM sections WHERE builtin=1 AND platform='telegram' LIMIT 1"
            ).fetchone()
            sec_id = sec[0] if sec else None
            cur = self.history.conn.execute(
                "INSERT INTO downloads (vkey, title, platform, uploader, url, quality, filepath, size, ts, section_id, kind, count) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (vkey, title, platform, uploader, url, quality, filepath, int(size or 0), time.time(), sec_id, history.VIDEO, 1),
            )
            self.history.conn.commit()
        self.integrations.events.put(dict(tid=integration_id or f"h-{cur.lastrowid}", hid=cur.lastrowid))
        self.bus.publish("history_update", {"reason": "tg_hub_done", "filepath": filepath})
        return True

    def _register_tg_hub_download(self, task: dict[str, Any]) -> None:
        src = task.get("source") or "telethon"
        quality = "Telegram 公开频道" if src == "public" else "Telegram MTProto"
        self._insert_media_history(
            integration_id="tg-" + str(task["id"]),
            vkey=f"tghub:{task.get('dedup_key') or task['id']}",
            title=task.get("title") or task.get("filename") or "Telegram 媒体",
            platform="Telegram",
            uploader=task.get("channel") or "",
            url=task.get("url") or "",
            quality=quality,
            filepath=task.get("filepath") or "",
            size=int(task.get("total") or 0),
        )

    def _register_desktop_file(self, path: Path, sha256: str, size: int) -> bool:
        return self._insert_media_history(
            vkey=f"tgdesktop:{sha256}",
            title=path.stem or path.name,
            platform="Telegram",
            uploader="Telegram Desktop",
            url="",
            quality="官方 Desktop 接力",
            filepath=str(path),
            size=size,
        )

    def _sync_proxy_to_pan(self) -> None:
        for _ in range(30):
            if self.pan.alive:
                break
            time.sleep(0.3)
        if not self.pan.alive:
            return
        eff = outbound.resolve_for_platform("Telegram", self.settings.proxy or "")
        px = eff["proxy"]
        try:
            self.pan.call("tgConfig", {"proxy": px}, timeout=5)
        except Exception:
            pass
        self._sync_download_dir_to_pan()
        self._sync_tg_env_api()

    def _sync_download_dir_to_pan(self) -> None:
        """同步默认下载目录到 Go pan-engine（不影响正在执行的任务和历史文件）。"""
        if not self.pan.alive:
            return
        try:
            cur = self.pan.call("getSettings", timeout=5)
            if isinstance(cur, dict) and cur.get("downloadDir") != self.settings.download_dir:
                cur["downloadDir"] = self.settings.download_dir
                self.pan.call("saveSettings", {"settings": cur}, timeout=5)
                self.log("info", f"已同步默认下载目录至 pan-engine：{self.settings.download_dir}")
        except Exception as e:
            self.log("warning", f"同步下载目录到 pan-engine 失败：{e}")

    def _sync_tg_env_api(self) -> None:
        """若部署者在环境变量中提供了合法私有 UMD_TG_API_ID/UMD_TG_API_HASH，且引擎尚未配置，则自动写入。"""
        raw_id = os.environ.get("UMD_TG_API_ID", "").strip()
        raw_hash = os.environ.get("UMD_TG_API_HASH", "").strip()
        if not raw_id or not raw_hash:
            return
        try:
            api_id = int(raw_id)
        except ValueError:
            return
        if api_id <= 0 or api_id in (17349, 2040, 1234567):
            return
        try:
            st = self.pan.call("tgStatus", timeout=5)
            if isinstance(st, dict) and not st.get("hasApi"):
                self.pan.call("tgSetApi", {"apiId": api_id, "apiHash": raw_hash}, timeout=8)
                self.log("info", "已从部署环境变量加载 Telegram API 凭据（加密存盘）")
        except Exception as e:
            self.log("warning", f"加载环境变量 Telegram API 凭据失败：{e}")

    def get_settings(self) -> Settings:
        return self.settings

    def log(self, level: str, message: str) -> None:
        if "UMD download local=" in message and hasattr(self,"traffic"):
            self.traffic.last["Go HTTP"] = message.split("local=",1)[-1]
        clean = logsafe.redact(str(message))
        entry = {"ts": time.time(), "level": level, "message": clean}
        with self._log_lock:
            self.logs.append(entry)
        self.bus.publish("log", entry)

    def _on_pan_event(self, ev_type: str, data: Any) -> None:
        self.bus.publish(ev_type, data)
        self.integrations.external(ev_type, data)

    def _on_task_update(self, task: core.DownloadTask) -> None:
        if not hasattr(task, "_created_at"):
            task._created_at = time.time()
        # 完成时写入历史记录（防重复写入）
        if task.status in (core.DONE, core.EXISTS) and task.id not in self._task_recorded:
            self._task_recorded.add(task.id)
            try:
                hid = self.history.add(task)
                self.integrations.video(task, hid)
                self.bus.publish("history_update", {"reason": "download_done", "task_id": task.id})
            except Exception as e:
                self.log("warning", f"写入下载历史失败：{e}")
        # 后台持久化未完成任务快照
        try:
            if not self.traffic.stop.is_set():
                task_store.save_async(self.dl.tasks)
        except Exception:
            pass
        # 节流推送运行中进度（0.35s），状态跃迁立即推送
        now = time.time()
        prev_status = getattr(task, "_last_pushed_status", None)
        if task.status == core.FAILED and task.status != prev_status:
            self.integrations.video(task)
        if task.status != prev_status or now - self._last_task_emit.get(task.id, 0.0) >= 0.35:
            task._last_pushed_status = task.status
            self._last_task_emit[task.id] = now
            self.bus.publish("task_update", serialize_task(task))

    # ---------------- 统一智能解析（视频 / 网盘 / BT / Telegram 混排） ----------------

    def submit_input(self, raw_text: str) -> dict[str, Any]:
        text = (raw_text or "").strip()
        if not text:
            raise ValueError("请输入或粘贴链接")
        created_cards: list[dict[str, Any]] = []

        # 1. 检测网盘 / 磁力链接（交给 Go pan-engine detect）
        pan_links: list[dict[str, Any]] = []
        if has_pan_link(text) and self.pan.alive:
            try:
                detected = self.pan.call("detect", {"text": text}, timeout=10)
                if isinstance(detected, dict):
                    detected = detected.get("shares") or []
                if isinstance(detected, list):
                    pan_links = detected
            except Exception as e:
                self.log("warning", f"网盘链接检测失败：{e}")
        for lnk in pan_links:
            card_id = f"pan-{uuid.uuid4().hex[:10]}"
            card = {
                "id": card_id,
                "kind": "pan",
                "url": lnk.get("url") or "",
                "provider": lnk.get("provider") or "",
                "provider_name": PAN_PROVIDERS.get(lnk.get("provider") or "", lnk.get("provider") or "网盘"),
                "link": lnk,
                "status": "loading",
                "stage": "正在解析网盘分享…",
                "error": "",
                "share": None,
                "created_at": time.time(),
            }
            self._put_card(card)
            created_cards.append(self._public_card(card))
            threading.Thread(target=self.traffic.parse, args=(self._open_pan_card, card_id, lnk), daemon=True).start()

        # 2. 检测 Telegram 链接（交给 Go pan-engine tgDetect）
        tg_links: list[dict[str, Any]] = []
        if tg.has_tg_link(text) and self.pan.alive:
            try:
                detected = self.pan.call("tgDetect", {"text": text}, timeout=10)
                if isinstance(detected, list):
                    tg_links = detected
            except Exception as e:
                self.log("warning", f"Telegram 链接检测失败：{e}")
        for lnk in tg_links:
            card_id = f"tg-{uuid.uuid4().hex[:10]}"
            card = {
                "id": card_id,
                "kind": "telegram",
                "url": lnk.get("url") or "",
                "link": lnk,
                "status": "loading",
                "stage": "正在打开 Telegram 对话/消息…",
                "error": "",
                "tg_open": None,
                "created_at": time.time(),
            }
            self._put_card(card)
            created_cards.append(self._public_card(card))
            threading.Thread(target=self.traffic.parse, args=(self._open_tg_card, card_id, lnk), daemon=True).start()

        # 3. 提取视频/图文链接（排除网盘、磁力与 Telegram）
        cleaned = without_magnets(text)
        raw_urls = core.extract_urls(cleaned)
        video_urls = [u for u in raw_urls if not is_pan_url(u) and not tg.is_tg_url(u)]
        blocked_errors: list[str] = []
        for url in video_urls:
            eff_proxy = outbound.resolve_for_url(url, self.settings.proxy or "")["proxy"]
            try:
                ssrf.validate_url_sync(url, proxy=eff_proxy)
            except ssrf.UrlBlocked as e:
                blocked_errors.append(f"{url}: {e}")
                continue
            card_id = f"vid-{uuid.uuid4().hex[:10]}"
            card = {
                "id": card_id,
                "kind": "video",
                "url": url,
                "status": "loading",
                "stage": "正在解析视频信息…",
                "error": "",
                "why": None,
                "video": None,
                "_video_obj": None,
                "created_at": time.time(),
            }
            self._put_card(card)
            created_cards.append(self._public_card(card))
            self._start_video_parse(card_id, url)

        if not created_cards:
            if blocked_errors:
                raise ValueError(f"URL 安全检查未通过：{'；'.join(blocked_errors)}")
            reason = core.no_link_reason(text) or "未识别到可解析的视频、网盘、磁力或 Telegram 链接"
            raise ValueError(reason)
        return {"cards": created_cards, "blocked": blocked_errors}

    def _put_card(self, card: dict[str, Any]) -> None:
        with self._parse_lock:
            cid = card["id"]
            self.parse_cards[cid] = card
            if cid not in self._parse_order:
                self._parse_order.insert(0, cid)
            if len(self._parse_order) > 80:
                old = self._parse_order.pop()
                self.parse_cards.pop(old, None)
        self.bus.publish("parse_update", self._public_card(card))

    def _update_card(self, card_id: str, **fields: Any) -> None:
        with self._parse_lock:
            card = self.parse_cards.get(card_id)
            if not card:
                return
            card.update(fields)
            pub = self._public_card(card)
        self.bus.publish("parse_update", pub)

    @staticmethod
    def _public_card(card: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in card.items() if not k.startswith("_")}

    def list_cards(self) -> list[dict[str, Any]]:
        with self._parse_lock:
            return [self._public_card(self.parse_cards[cid]) for cid in self._parse_order if cid in self.parse_cards]

    def remove_card(self, card_id: str) -> None:
        with self._parse_lock:
            card = self.parse_cards.pop(card_id, None)
            if card_id in self._parse_order:
                self._parse_order.remove(card_id)
        if card and card.get("kind") == "pan" and isinstance(card.get("share"), dict):
            sid = card["share"].get("sessionId")
            if sid and self.pan.alive:
                threading.Thread(target=lambda: self._safe_pan_call("closeShare", {"sessionId": sid}), daemon=True).start()
        if card and card.get("kind") == "telegram" and isinstance(card.get("tg_open"), dict):
            sid = card["tg_open"].get("sessionId")
            if sid and self.pan.alive:
                threading.Thread(target=lambda: self._safe_pan_call("tgClose", {"sessionId": sid}), daemon=True).start()
        self.bus.publish("parse_removed", {"id": card_id})

    def _safe_pan_call(self, method: str, params: dict[str, Any]) -> None:
        try:
            self.pan.call(method, params, timeout=5)
        except Exception:
            pass

    def _start_video_parse(self, card_id: str, url: str) -> None:
        def wanted() -> bool:
            with self._parse_lock:
                return card_id in self.parse_cards

        def on_status(_u: str, stage: str) -> None:
            self._update_card(card_id, stage=stage or "正在解析视频信息…")

        def on_result(_u: str, video: core.ParsedVideo) -> None:
            vdict = serialize_video(video)
            prev = self.history.lookup(video.info)
            if prev:
                vdict["downloaded_before"] = True
            self._update_card(card_id, status="ready", stage="", error="", video=vdict, _video_obj=video)
            # 写入解析历史
            try:
                self.history.add_parse(
                    history.VIDEO,
                    history.video_key(video.info),
                    video.title,
                    video.platform,
                    video.uploader,
                    video.url,
                    info=core.short_summary(video.info, video.options),
                )
            except Exception:
                pass

        def on_error(_u: str, why: Any, raw: str) -> None:
            msg = getattr(why, "title", None) or getattr(why, "headline", None) or str(why)
            hint = getattr(why, "hint", None) or getattr(why, "detail", None) or ""
            action = getattr(why, "action", None) or ""
            self._update_card(
                card_id,
                status="error",
                stage="",
                error=msg,
                why={"title": msg, "hint": hint, "action": action, "raw": logsafe.redact(str(raw or ""))[:400]},
            )

        def on_expand(_u: str, col: Any) -> None:
            # 播放列表/合集展开：移除占位卡并为每条子链接创建卡片（上限 30 条防前端过载）
            title = (col.get("title") if isinstance(col, dict) else "") or "播放列表"
            entries = (col.get("entries") if isinstance(col, dict) else col) or []
            self.remove_card(card_id)
            for item in list(entries)[:30]:
                ref = item.get("url") if isinstance(item, dict) else str(item)
                if not ref:
                    continue
                cid = f"vid-{uuid.uuid4().hex[:10]}"
                c = {
                    "id": cid,
                    "kind": "video",
                    "url": ref,
                    "status": "loading",
                    "stage": f"合集「{title}」解析中…",
                    "error": "",
                    "why": None,
                    "video": None,
                    "_video_obj": None,
                    "created_at": time.time(),
                }
                self._put_card(c)
                self._start_video_parse(cid, ref)

        self.parser.submit(url, on_result, on_error, on_expand=on_expand, on_status=on_status, wanted=wanted)

    def _open_pan_card(self, card_id: str, link: dict[str, Any], passcode: str = "") -> None:
        lnk = dict(link)
        if passcode:
            lnk["pwd"] = passcode
        try:
            params: dict[str, Any] = {"link": lnk}
            if passcode:
                params["pwd"] = passcode
            res = self.pan.call("openShare", params, timeout=45)
            self._update_card(card_id, status="ready", stage="", error="", link=lnk, share=res)
            try:
                title = (res or {}).get("title") or lnk.get("url") or "网盘分享"
                prov = lnk.get("provider") or ""
                self.history.add_parse(
                    history.PAN,
                    f"{prov}:{lnk.get('id') or lnk.get('url')}",
                    title,
                    PAN_PROVIDERS.get(prov, prov),
                    "",
                    lnk.get("url") or "",
                    count=len((res or {}).get("entries") or []),
                )
            except Exception:
                pass
        except Exception as e:
            err = str(e)
            need_passcode = "提取码" in err or "密码" in err or "passcode" in err.lower()
            need_login = "登录" in err or "login" in err.lower() or "未登录" in err
            self._update_card(
                card_id,
                status="error",
                stage="",
                error=err,
                need_passcode=need_passcode,
                need_login=need_login,
            )

    def retry_pan_card(self, card_id: str, passcode: str = "") -> None:
        with self._parse_lock:
            card = self.parse_cards.get(card_id)
            if not card or card.get("kind") != "pan":
                raise ValueError("网盘解析卡片不存在")
            lnk = dict(card.get("link") or {})
        self._update_card(card_id, status="loading", stage="正在重新解析…", error="")
        threading.Thread(target=self.traffic.parse, args=(self._open_pan_card, card_id, lnk, passcode), daemon=True).start()

    def _open_tg_card(self, card_id: str, link: dict[str, Any]) -> None:
        try:
            tg_url = str(link.get("url") or "").strip()
            res = self.pan.call("tgOpen", {"url": tg_url}, timeout=45)
            self._update_card(card_id, status="ready", stage="", error="", tg_open=res)
        except Exception as e:
            err = str(e)
            need_login = "登录" in err or "authorized" in err.lower() or "未登录" in err
            self._update_card(card_id, status="error", stage="", error=err, need_login=need_login)

    def retry_card(self, card_id: str) -> None:
        with self._parse_lock:
            card = self.parse_cards.get(card_id)
            if not card:
                raise ValueError("卡片不存在")
            kind = card["kind"]
            url = card["url"]
            lnk = card.get("link")
        self._update_card(card_id, status="loading", stage="正在重试解析…", error="")
        if kind == "video":
            self._start_video_parse(card_id, url)
        elif kind == "pan" and lnk:
            threading.Thread(target=self.traffic.parse, args=(self._open_pan_card, card_id, lnk), daemon=True).start()
        elif kind == "telegram" and lnk:
            threading.Thread(target=self.traffic.parse, args=(self._open_tg_card, card_id, lnk), daemon=True).start()

    # ---------------- 启动视频下载 ----------------

    def start_video_download(
        self,
        card_id: str,
        option_index: int | None = None,
        save_cover: bool | None = None,
        save_subs: bool | None = None,
        save_danmaku: bool | None = None,
        pick: list[int] | None = None,
        section: list[float] | None = None,
        out_dir: str | None = None,
        integration: dict | None = None,
    ) -> dict[str, Any]:
        with self._parse_lock:
            card = self.parse_cards.get(card_id)
            if not card or card.get("kind") != "video" or card.get("_video_obj") is None:
                raise ValueError("视频尚未解析完成")
            video: core.ParsedVideo = card["_video_obj"]
        if not video.options:
            raise ValueError("该视频没有可用的清晰度选项")
        if option_index is None:
            cap = self.settings.default_quality
            choices = [(i, opt.res) for i, opt in enumerate(video.options) if opt.kind == 'video' and opt.res]
            below = [(i, h) for i, h in choices if h <= cap]
            option_index = 0
            if cap and choices:
                option_index = (max if below else min)(below or choices, key=lambda pair: pair[1])[0]
        idx = max(0, min(option_index, len(video.options) - 1))
        option = video.options[idx]
        s = self.settings
        base_dir = (out_dir or "").strip() or s.download_dir or DEFAULT_DOWNLOAD_DIR
        # 严格校验目标目录位于 Docker 已授权下载根内（app/core.py 会基于 out_dir 自动应用 subfolder 规则）
        resolved_out = str(storage.resolve_authorized_dir(base_dir, create=True))
        task = core.DownloadTask(
            video,
            option,
            resolved_out,
            save_cover=s.save_cover if save_cover is None else bool(save_cover),
        )
        task.stage_dir = self.traffic.cfg.stage
        task.save_subs = s.save_subs if save_subs is None else bool(save_subs)
        task.save_danmaku = s.save_danmaku if save_danmaku is None else bool(save_danmaku)
        if pick:
            task.pick = tuple(int(i) for i in pick)
        if section and len(section) == 2:
            task.section = (float(section[0]), float(section[1]))
        task._created_at = time.time()
        task._integration = integration or {}
        self.dl.add(task)
        return serialize_task(task)

    def get_video_task(self, task_id: int) -> core.DownloadTask | None:
        return next((t for t in self.dl.tasks if t.id == task_id), None)

    # ---------------- B 站扫码登录（服务端 login_id 会话 + 后台轮询 + SSE 推送） ----------------

    def bili_status(self) -> dict[str, Any]:
        logged = bilibili.is_logged_in()
        if not logged:
            return {"logged_in": False}
        meta = bilibili._load_meta() or {}
        login_type = meta.get("login_type") or ("web" if meta.get("refresh_token") else "unknown")
        has_refresh = bool(meta.get("refresh_token") or meta.get("tv_refresh_token"))
        try:
            info = bilibili.account_info(timeout=8)
            if not info:
                return {
                    "logged_in": False,
                    "expired": True,
                    "login_type": login_type,
                    "has_refresh_token": has_refresh,
                    "message": "B站登录已失效或过期，请重新扫码登录",
                }
            return {
                "logged_in": True,
                "login_type": login_type,
                "has_refresh_token": has_refresh,
                "login_time": meta.get("login_time"),
                **info,
            }
        except Exception:
            return {
                "logged_in": False,
                "saved": True,
                "login_type": login_type,
                "has_refresh_token": has_refresh,
                "error": "无法连接 B站核验账号，请检查网络后重试",
            }

    @staticmethod
    def _public_bili_session(sess: dict[str, Any]) -> dict[str, Any]:
        return {
            "login_id": sess["login_id"],
            "mode": sess["mode"],
            "url": sess["url"],
            "image": sess["image"],
            "svg": sess["svg"],
            "status": sess["status"],
            "message": sess["message"],
            "tip": sess["tip"],
            "account": sess.get("account"),
            "created_at": sess["created_at"],
            "updated_at": sess["updated_at"],
        }

    def bili_qr_start(self, mode: str = "tv") -> dict[str, Any]:
        norm_mode = "web" if (mode or "").strip().lower() == "web" else "tv"
        # 取消之前的活跃登录会话
        with self._bili_qr_lock:
            old = self._bili_sessions.get(self._bili_active_id)
            if old and not old["cancel"].is_set():
                old["cancel"].set()

        qr = bilibili.TvQrLogin() if norm_mode == "tv" else bilibili.QrLogin()
        url = qr.generate()
        login_id = f"bili-{uuid.uuid4().hex[:12]}"
        now = time.time()
        tip = (
            "手机扫码后将提示「登录云视听小电视」，此为上游电视端长效登录正常流程，请放心确认。"
            if norm_mode == "tv"
            else "请使用哔哩哔哩 App 扫码确认（网页端登录，支持自动续期）。"
        )
        sess: dict[str, Any] = {
            "login_id": login_id,
            "mode": norm_mode,
            "url": url,
            "image": qr_png_data_uri(url),
            "svg": qr_svg_data_uri(url),
            "status": bilibili.WAITING,
            "message": "等待扫码…",
            "tip": tip,
            "account": None,
            "created_at": now,
            "updated_at": now,
            "qr": qr,
            "cancel": threading.Event(),
        }
        with self._bili_qr_lock:
            self._bili_sessions[login_id] = sess
            self._bili_active_id = login_id
            # 只保留最近 8 条会话，防止内存增长
            if len(self._bili_sessions) > 8:
                oldest = sorted(self._bili_sessions.values(), key=lambda x: x["created_at"])[0]
                self._bili_sessions.pop(oldest["login_id"], None)

        pub = self._public_bili_session(sess)
        self.bus.publish("bili_qr_update", pub)
        threading.Thread(
            target=self._bili_poll_loop,
            args=(login_id,),
            daemon=True,
            name=f"bili-qr-{login_id}",
        ).start()
        return pub

    def _bili_poll_loop(self, login_id: str) -> None:
        deadline = time.time() + 210.0
        net_errors = 0
        while time.time() < deadline:
            with self._bili_qr_lock:
                sess = self._bili_sessions.get(login_id)
            if not sess:
                return
            cancel: threading.Event = sess["cancel"]
            if cancel.wait(2.0):
                with self._bili_qr_lock:
                    if sess["status"] in (bilibili.WAITING, bilibili.SCANNED):
                        sess["status"] = "canceled"
                        sess["message"] = "已取消登录"
                        sess["updated_at"] = time.time()
                        pub = self._public_bili_session(sess)
                    else:
                        pub = None
                if pub:
                    self.bus.publish("bili_qr_update", pub)
                return

            qr = sess["qr"]
            try:
                st, msg = qr.poll()
                net_errors = 0
            except Exception as e:
                net_errors += 1
                self.log("warning", f"B站扫码轮询网络异常（第 {net_errors} 次）：{e}")
                if net_errors >= 5:
                    with self._bili_qr_lock:
                        sess["status"] = bilibili.ERROR
                        sess["message"] = f"网络错误：{e}"
                        sess["updated_at"] = time.time()
                        pub = self._public_bili_session(sess)
                    self.bus.publish("bili_qr_update", pub)
                    return
                continue

            if st == bilibili.WAITING:
                continue
            if st == bilibili.SCANNED:
                changed = False
                with self._bili_qr_lock:
                    if sess["status"] != bilibili.SCANNED:
                        sess["status"] = bilibili.SCANNED
                        sess["message"] = msg or "已扫码，请在手机上点击确认登录"
                        sess["updated_at"] = time.time()
                        changed = True
                        pub = self._public_bili_session(sess)
                if changed:
                    self.bus.publish("bili_qr_update", pub)
                continue
            if st == bilibili.SUCCESS:
                account = self.bili_status()
                with self._bili_qr_lock:
                    sess["status"] = bilibili.SUCCESS
                    sess["account"] = account
                    uname = account.get("name") or ""
                    vip_tag = f"（{account.get('vip_label')}）" if account.get("vip") and account.get("vip_label") else ""
                    sess["message"] = f"登录成功：{uname}{vip_tag}" if uname else "登录成功"
                    sess["updated_at"] = time.time()
                    pub = self._public_bili_session(sess)
                self.log("info", f"B站扫码登录成功（mode={sess['mode']}，账号={uname or '已验证'}）")
                self.bus.publish("bili_qr_update", pub)
                return
            if st == bilibili.EXPIRED:
                with self._bili_qr_lock:
                    sess["status"] = bilibili.EXPIRED
                    sess["message"] = msg or "二维码已过期，请点击刷新"
                    sess["updated_at"] = time.time()
                    pub = self._public_bili_session(sess)
                self.bus.publish("bili_qr_update", pub)
                return
            # ERROR
            with self._bili_qr_lock:
                sess["status"] = bilibili.ERROR
                sess["message"] = msg or "B站登录失败，请重试"
                sess["updated_at"] = time.time()
                pub = self._public_bili_session(sess)
            self.bus.publish("bili_qr_update", pub)
            return

        # 超时
        with self._bili_qr_lock:
            sess = self._bili_sessions.get(login_id)
            if sess and sess["status"] in (bilibili.WAITING, bilibili.SCANNED):
                sess["status"] = bilibili.EXPIRED
                sess["message"] = "二维码已超时，请点击刷新"
                sess["updated_at"] = time.time()
                pub = self._public_bili_session(sess)
            else:
                pub = None
        if pub:
            self.bus.publish("bili_qr_update", pub)

    def bili_qr_poll(self, login_id: str | None = None) -> dict[str, Any]:
        with self._bili_qr_lock:
            lid = (login_id or "").strip() or self._bili_active_id
            sess = self._bili_sessions.get(lid)
            if not sess:
                return {"status": "expired", "message": "请先生成二维码"}
            return self._public_bili_session(sess)

    def bili_qr_cancel(self, login_id: str | None = None) -> dict[str, Any]:
        with self._bili_qr_lock:
            lid = (login_id or "").strip() or self._bili_active_id
            sess = self._bili_sessions.get(lid)
            if sess:
                sess["cancel"].set()
                if sess["status"] in (bilibili.WAITING, bilibili.SCANNED):
                    sess["status"] = "canceled"
                    sess["message"] = "已取消登录"
                    sess["updated_at"] = time.time()
                pub = self._public_bili_session(sess)
            else:
                pub = {"status": "canceled", "message": "已取消"}
        self.bus.publish("bili_qr_update", pub)
        return pub

    # ---------------- 网盘二维码登录（复用 Go pan-engine + 服务端会话轮询 + SSE + 自动刷新） ----------------

    @staticmethod
    def _public_pan_qr(sess: dict[str, Any]) -> dict[str, Any]:
        return {
            "login_id": sess["login_id"],
            "provider": sess["provider"],
            "provider_name": PAN_PROVIDERS.get(sess["provider"], sess["provider"]),
            "qr_id": sess["qr_id"],
            "image": sess["image"],
            "hint": sess["hint"],
            "link": sess["link"],
            "link2": sess["link2"],
            "state": sess["state"],
            "message": sess["message"],
            "error": sess["error"],
            "account": sess.get("account"),
            "refresh_count": sess["refresh_count"],
            "created_at": sess["created_at"],
            "updated_at": sess["updated_at"],
        }

    def _fetch_pan_qr(self, provider: str) -> dict[str, Any]:
        res = self.pan.call("startQR", {"provider": provider}, timeout=30)
        if not isinstance(res, dict):
            raise RuntimeError("网盘引擎未返回有效的二维码数据")
        image = str(res.get("image") or "").strip()
        link = str(res.get("link") or "").strip()
        link2 = str(res.get("link2") or "").strip()
        if not image and link:
            image = qr_png_data_uri(link)
        if not image and not link:
            raise RuntimeError(res.get("hint") or "平台未返回二维码图像或登录链接")
        return {
            "qr_id": str(res.get("id") or ""),
            "image": image,
            "hint": str(res.get("hint") or ""),
            "link": link,
            "link2": link2,
        }

    def pan_qr_start(self, provider: str) -> dict[str, Any]:
        prov = (provider or "").strip().lower()
        if not prov:
            raise ValueError("缺少网盘平台标识")
        if prov == "mega":
            raise ValueError("Mega 分享链接无需登录，可直接解析下载")
        if not self.pan.alive:
            raise RuntimeError(self.pan.error or "网盘引擎未运行")

        # 取消同平台之前的活跃会话
        with self._pan_qr_lock:
            for s in self._pan_qr_sessions.values():
                if s["provider"] == prov and not s["cancel"].is_set():
                    s["cancel"].set()

        qr_data = self._fetch_pan_qr(prov)
        login_id = f"panqr-{uuid.uuid4().hex[:12]}"
        now = time.time()
        sess: dict[str, Any] = {
            "login_id": login_id,
            "provider": prov,
            "qr_id": qr_data["qr_id"],
            "image": qr_data["image"],
            "hint": qr_data["hint"],
            "link": qr_data["link"],
            "link2": qr_data["link2"],
            "state": "waiting",
            "message": qr_data["hint"] or "请使用对应网盘 App 扫码登录",
            "error": "",
            "account": None,
            "refresh_count": 0,
            "created_at": now,
            "updated_at": now,
            "cancel": threading.Event(),
        }
        with self._pan_qr_lock:
            self._pan_qr_sessions[login_id] = sess
            if len(self._pan_qr_sessions) > 12:
                oldest = sorted(self._pan_qr_sessions.values(), key=lambda x: x["created_at"])[0]
                self._pan_qr_sessions.pop(oldest["login_id"], None)

        pub = self._public_pan_qr(sess)
        self.bus.publish("pan_qr_update", pub)
        threading.Thread(
            target=self._pan_qr_poll_loop,
            args=(login_id,),
            daemon=True,
            name=f"pan-qr-{login_id}",
        ).start()
        return pub

    def _pan_qr_poll_loop(self, login_id: str) -> None:
        deadline = time.time() + 420.0
        net_errors = 0
        while time.time() < deadline:
            with self._pan_qr_lock:
                sess = self._pan_qr_sessions.get(login_id)
            if not sess:
                return
            cancel: threading.Event = sess["cancel"]
            if cancel.wait(2.0):
                with self._pan_qr_lock:
                    if sess["state"] in ("waiting", "scanned"):
                        sess["state"] = "canceled"
                        sess["message"] = "已取消登录"
                        sess["updated_at"] = time.time()
                        pub = self._public_pan_qr(sess)
                    else:
                        pub = None
                if pub:
                    self.bus.publish("pan_qr_update", pub)
                return

            with self._pan_qr_lock:
                prov = sess["provider"]
                qr_id = sess["qr_id"]

            try:
                res = self.pan.call("pollQR", {"provider": prov, "qrId": qr_id}, timeout=20)
                net_errors = 0
            except Exception as e:
                net_errors += 1
                self.log("warning", f"{prov} 扫码轮询异常（第 {net_errors} 次）：{e}")
                if net_errors >= 4:
                    with self._pan_qr_lock:
                        sess["state"] = "error"
                        sess["error"] = str(e)
                        sess["message"] = f"轮询失败：{e}"
                        sess["updated_at"] = time.time()
                        pub = self._public_pan_qr(sess)
                    self.bus.publish("pan_qr_update", pub)
                    return
                continue

            if not isinstance(res, dict):
                continue
            st = str(res.get("state") or "waiting")
            msg = str(res.get("message") or "")
            acc = res.get("account")

            if st == "waiting":
                continue
            if st == "scanned":
                changed = False
                with self._pan_qr_lock:
                    if sess["state"] != "scanned":
                        sess["state"] = "scanned"
                        sess["message"] = msg or "已扫码，请在手机 App 上确认登录"
                        sess["updated_at"] = time.time()
                        changed = True
                        pub = self._public_pan_qr(sess)
                if changed:
                    self.bus.publish("pan_qr_update", pub)
                continue
            if st == "confirmed":
                with self._pan_qr_lock:
                    sess["state"] = "confirmed"
                    sess["account"] = acc
                    nick = (acc or {}).get("nickname") if isinstance(acc, dict) else ""
                    sess["message"] = f"登录成功：{nick}" if nick else "登录成功"
                    sess["error"] = ""
                    sess["updated_at"] = time.time()
                    pub = self._public_pan_qr(sess)
                self.log("info", f"网盘 {prov} 扫码登录成功（账号已加密保存）")
                self.bus.publish("pan_qr_update", pub)
                return
            if st == "expired":
                # 二维码过期自动刷新（最多自动刷新 3 次，避免高频请求触发平台风控）
                with self._pan_qr_lock:
                    can_auto = sess["refresh_count"] < 3
                if can_auto:
                    try:
                        new_qr = self._fetch_pan_qr(prov)
                        with self._pan_qr_lock:
                            sess["qr_id"] = new_qr["qr_id"]
                            sess["image"] = new_qr["image"]
                            sess["hint"] = new_qr["hint"]
                            sess["link"] = new_qr["link"]
                            sess["link2"] = new_qr["link2"]
                            sess["state"] = "waiting"
                            sess["refresh_count"] += 1
                            sess["message"] = f"二维码已自动刷新（第 {sess['refresh_count']} 次），请扫码"
                            sess["error"] = ""
                            sess["updated_at"] = time.time()
                            pub = self._public_pan_qr(sess)
                        self.bus.publish("pan_qr_update", pub)
                        continue
                    except Exception as e:
                        with self._pan_qr_lock:
                            sess["state"] = "expired"
                            sess["error"] = str(e)
                            sess["message"] = f"二维码已过期，自动刷新失败：{e}"
                            sess["updated_at"] = time.time()
                            pub = self._public_pan_qr(sess)
                        self.bus.publish("pan_qr_update", pub)
                        return
                with self._pan_qr_lock:
                    sess["state"] = "expired"
                    sess["message"] = msg or "二维码已过期，请点击手动刷新"
                    sess["updated_at"] = time.time()
                    pub = self._public_pan_qr(sess)
                self.bus.publish("pan_qr_update", pub)
                return
            if st == "rejected":
                with self._pan_qr_lock:
                    sess["state"] = "rejected"
                    sess["error"] = msg or "手机端拒绝了本次登录"
                    sess["message"] = sess["error"]
                    sess["updated_at"] = time.time()
                    pub = self._public_pan_qr(sess)
                self.bus.publish("pan_qr_update", pub)
                return

        with self._pan_qr_lock:
            sess = self._pan_qr_sessions.get(login_id)
            if sess and sess["state"] in ("waiting", "scanned"):
                sess["state"] = "expired"
                sess["message"] = "扫码超时，请点击刷新二维码"
                sess["updated_at"] = time.time()
                pub = self._public_pan_qr(sess)
            else:
                pub = None
        if pub:
            self.bus.publish("pan_qr_update", pub)

    def pan_qr_status(self, login_id: str) -> dict[str, Any]:
        with self._pan_qr_lock:
            sess = self._pan_qr_sessions.get(login_id)
            if not sess:
                return {"state": "expired", "message": "登录会话不存在或已过期"}
            return self._public_pan_qr(sess)

    def pan_qr_cancel(self, login_id: str) -> dict[str, Any]:
        with self._pan_qr_lock:
            sess = self._pan_qr_sessions.get(login_id)
            if sess:
                sess["cancel"].set()
                if sess["state"] in ("waiting", "scanned"):
                    sess["state"] = "canceled"
                    sess["message"] = "已取消登录"
                    sess["updated_at"] = time.time()
                pub = self._public_pan_qr(sess)
            else:
                pub = {"login_id": login_id, "state": "canceled", "message": "已取消"}
        self.bus.publish("pan_qr_update", pub)
        return pub

    # ---------------- 设置更新与默认下载目录 ----------------

    def set_default_download_dir(self, path: str) -> dict[str, Any]:
        resolved = storage.resolve_authorized_dir(path, create=True)
        wt = storage.test_writable(str(resolved))
        if not wt.get("writable"):
            raise ValueError(wt.get("error") or f"目录不可写：{resolved}")
        self.settings.download_dir = str(resolved)
        self.settings.save()
        if self.pan.alive:
            threading.Thread(target=self._sync_download_dir_to_pan, daemon=True).start()
        self.log("info", f"默认下载目录已修改为：{resolved}（历史文件与运行中任务不受影响）")
        return {
            "download_dir": self.settings.download_dir,
            "settings": asdict(self.settings),
            "roots": storage.list_roots(self.settings.download_dir),
        }

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        valid_fields = {f.name for f in dataclasses.fields(Settings)}
        proxy_changed = False
        dir_changed = False
        for k, v in patch.items():
            if k not in valid_fields:
                continue
            if k == "default_quality" and (type(v) is not int or v not in (0, 360, 480, 720, 1080, 1440, 2160, 4320)):
                raise ValueError("默认清晰度无效")
            if k == "download_dir":
                resolved = storage.resolve_authorized_dir(str(v or ""), create=True)
                v = str(resolved)
                if v != self.settings.download_dir:
                    dir_changed = True
            if k == "proxy" and v != self.settings.proxy:
                proxy_changed = True
            setattr(self.settings, k, v)
        self.settings.max_concurrent = min(max(int(self.settings.max_concurrent or 3), 1), 10)
        self.settings.fragment_threads = min(max(int(self.settings.fragment_threads or 8), 1), 16)
        self.settings.connections = min(max(int(self.settings.connections or 8), 1), 32)
        self.settings.save()
        self.traffic.refresh()
        self.dl._schedule()
        if proxy_changed and self.pan.alive:
            threading.Thread(target=self._sync_proxy_to_pan, daemon=True).start()
        if dir_changed and self.pan.alive:
            threading.Thread(target=self._sync_download_dir_to_pan, daemon=True).start()
        return asdict(self.settings)

    def settings_meta(self) -> dict[str, Any]:
        return {
            "filename_templates": {k: v[0] for k, v in FILENAME_TEMPLATES.items()},
            "codec_preferences": CODEC_PREFERENCES,
            "subfolder_modes": SUBFOLDER_MODES,
            "sub_lang_modes": SUB_LANG_MODES,
            "danmaku_areas": DANMAKU_AREAS,
            "cookie_modes": COOKIE_MODES,
            "data_dir": DATA,
            "allowed_download_roots": [str(r) for r in storage.get_allowed_roots()],
        }


_service: WebAppService | None = None


def get_service() -> WebAppService:
    global _service
    if _service is None:
        _service = WebAppService()
    return _service
