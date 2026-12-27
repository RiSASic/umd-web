"""UMD Telegram Hub 核心适配器（Route A: tdata 导入 + Route B: 原生 Telethon MTProto 登录/浏览/大文件下载）。

安全与合规设计：
- 独立 AES-256-GCM 加密存储于 DATA/secrets/tg_hub_session.bin，不覆盖 Go pan-engine 的 telegram.dat。
- tdata ZIP 解压于受控隔离临时目录（带 Zip-Slip 与软链接拦截），导入或取消后立即彻底删除明文临时目录。
- 严禁将 Session、Auth Key、本地密码、验证码、2FA 密码写入任何日志。
- 默认优先创建独立新授权 Session（CreateNewSession），避免与桌面客户端共用 Auth Key；亦提供独占复用选项与明确提示。
- 复用 opentele2 (MIT) 提供的桌面客户端 Profile，仅用于原授权及连通性检测，新授权需自有凭据。
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import secrets
import shutil
import tempfile
import threading
import time
import uuid
from .tdata_io import extract
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import segno

from app import secure_store
from app.config import DATA

from . import outbound

SESSION_PATH = os.path.join(DATA, "secrets", "tg_hub_session.bin")
META_PATH = os.path.join(DATA, "secrets", "tg_hub_meta.bin")




def _qr_png_uri(text: str) -> str:
    qr = segno.make(text, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="png", scale=8, border=4, dark="#131313", light="#ffffff")
    import base64

    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _parse_proxy_for_telethon(proxy_url: str) -> tuple | None:
    """将 http:// / socks5:// 代理字符串转换为 Telethon/PySocks 兼容元组。"""
    raw = (proxy_url or "").strip()
    if not raw:
        return None
    if "://" not in raw:
        raw = "http://" + raw
    u = urlparse(raw)
    if not u.hostname or not u.port:
        return None
    scheme = (u.scheme or "http").lower()
    if scheme in ("socks5", "socks5h"):
        ptype = "socks5"
    elif scheme in ("socks4", "socks4a"):
        ptype = "socks4"
    else:
        ptype = "http"
    return (ptype, u.hostname, int(u.port), True, u.username, u.password)


def _find_tdata_dir(root: Path) -> Path | None:
    """在解压目录中自动定位包含 key_datas / key_data 的 tdata 目录。"""
    for dirpath, _dirs, files in os.walk(root):
        if "key_datas" in files or "key_data" in files:
            return Path(dirpath)
    # 兜底匹配名为 tdata 的子目录
    for dirpath, dirs, _files in os.walk(root):
        for d in dirs:
            if d.lower() == "tdata":
                return Path(dirpath) / d
    return None


def _user_dict(me: Any) -> dict[str, Any]:
    if me is None:
        return {}
    first = getattr(me, "first_name", "") or ""
    last = getattr(me, "last_name", "") or ""
    name = (f"{first} {last}").strip() or getattr(me, "username", "") or str(getattr(me, "id", ""))
    phone = getattr(me, "phone", "") or ""
    masked = ""
    if phone:
        digits = "".join(c for c in phone if c.isdigit())
        masked = f"+{digits[:2]} {digits[2:5]}****{digits[-4:]}" if len(digits) >= 8 else "****"
    return {
        "id": int(getattr(me, "id", 0) or 0),
        "name": name,
        "username": getattr(me, "username", "") or "",
        "phone": masked,
        "premium": bool(getattr(me, "premium", False)),
    }


def _media_info(msg: Any) -> dict[str, Any] | None:
    """提取 Telethon Message 的媒体元信息。"""
    if not getattr(msg, "media", None):
        return None
    if getattr(msg, "photo", None):
        size = 0
        try:
            sizes = msg.photo.sizes or []
            for sz in reversed(sizes):
                s = getattr(sz, "size", 0) or (max(getattr(sz, "sizes", [0])) if getattr(sz, "sizes", None) else 0)
                if s:
                    size = int(s)
                    break
        except Exception:
            pass
        return {
            "media_type": "photo",
            "filename": f"photo_{msg.id}.jpg",
            "size": size,
            "duration": 0,
            "mime_type": "image/jpeg",
        }
    doc = getattr(msg, "document", None)
    if doc:
        mime = getattr(doc, "mime_type", "") or ""
        size = int(getattr(doc, "size", 0) or 0)
        fname = ""
        duration = 0
        mtype = "document"
        for attr in getattr(doc, "attributes", []) or []:
            cname = type(attr).__name__
            if cname == "DocumentAttributeFilename" and getattr(attr, "file_name", None):
                fname = attr.file_name
            elif cname == "DocumentAttributeVideo":
                mtype = "video"
                duration = int(getattr(attr, "duration", 0) or 0)
            elif cname == "DocumentAttributeAudio":
                mtype = "audio"
                duration = int(getattr(attr, "duration", 0) or 0)
        if mtype == "document":
            if mime.startswith("video/"):
                mtype = "video"
            elif mime.startswith("audio/"):
                mtype = "audio"
            elif mime.startswith("image/"):
                mtype = "photo"
        if not fname:
            ext = {
                "video/mp4": ".mp4",
                "video/webm": ".webm",
                "video/x-matroska": ".mkv",
                "audio/mpeg": ".mp3",
                "audio/ogg": ".ogg",
                "image/jpeg": ".jpg",
                "image/png": ".png",
                "image/webp": ".webp",
            }.get(mime, "")
            fname = f"tg_{msg.id}{ext}"
        return {
            "media_type": mtype,
            "filename": fname,
            "size": size,
            "duration": duration,
            "mime_type": mime,
        }
    return None


class TgHubAdapter:
    """管理 Telegram Hub 的 Telethon + opentele2 生命周期、tdata 导入、原生登录与媒体浏览下载。"""

    def __init__(
        self,
        get_settings: Callable[[], Any],
        on_event: Callable[[str, Any], None],
        on_log: Callable[[str, str], None],
    ) -> None:
        self._get_settings = get_settings
        self._on_event = on_event
        self._on_log = on_log
        self._client: Any = None
        self._client_lock = asyncio.Lock()
        self._meta_lock = threading.Lock()
        self._pending_imports: dict[str, dict[str, Any]] = {}
        self._pending_lock = threading.Lock()
        # 原生登录会话（QR / 手机号 / 2FA）
        self._login_state: dict[str, Any] = {"stage": "idle"}
        self._login_client: Any = None
        self._login_phone: str = ""
        self._login_phone_hash: str = ""
        self._login_api_profile: dict[str, Any] | None = None
        self._login_task: asyncio.Task | None = None

    # ---------------- 元数据与风险确认 ----------------

    def _load_meta(self) -> dict[str, Any]:
        with self._meta_lock:
            return secure_store.read_json(META_PATH, {}) or {}

    def _save_meta(self, meta: dict[str, Any]) -> None:
        with self._meta_lock:
            secure_store.write_json(META_PATH, meta)

    def _load_session_blob(self) -> dict[str, Any] | None:
        data = secure_store.read_json(SESSION_PATH, None)
        return data if isinstance(data, dict) and data.get("session_string") else None

    def _save_session_blob(self, payload: dict[str, Any]) -> None:
        secure_store.write_json(SESSION_PATH, payload)

    def accept_risk(self) -> dict[str, Any]:
        meta = self._load_meta()
        meta["risk_accepted"] = True
        meta["accepted_at"] = time.time()
        self._save_meta(meta)
        return {"risk_accepted": True, "accepted_at": meta["accepted_at"]}

    def _proxy_tuple(self) -> tuple | None:
        s = self._get_settings()
        eff = outbound.resolve_for_platform("Telegram", getattr(s, "proxy", "") or "")
        return _parse_proxy_for_telethon(eff.get("proxy") or "")

    def _build_api_profile(self, saved: dict[str, Any] | None = None, custom_api_id: int = 0, custom_api_hash: str = "") -> tuple[Any, dict[str, Any]]:
        from opentele2.api import API

        if not saved and not (custom_api_id or custom_api_hash):
            custom_api_id = int(os.getenv("UMD_TG_API_ID") or 0)
            custom_api_hash = os.getenv("UMD_TG_API_HASH", "").strip()
        if int((saved or {}).get("api_id") or custom_api_id) in (17349, 1234567):
            raise ValueError("禁止使用测试或示例 API ID")
        if custom_api_id or custom_api_hash:
            if custom_api_id == 2040:
                raise ValueError("新授权请使用自有应用凭据")
            if custom_api_id <= 0 or len(custom_api_hash) != 32 or any(c not in "0123456789abcdefABCDEF" for c in custom_api_hash):
                raise ValueError("请填写完整的 Telegram API ID 和 32 位十六进制 Hash，或同时留空")
            prof = API.TelegramDesktop.Generate()
            prof.api_id = int(custom_api_id)
            prof.api_hash = custom_api_hash.strip()
            return prof, {
                "api_id": prof.api_id,
                "api_hash": prof.api_hash,
                "device_model": prof.device_model,
                "system_version": prof.system_version,
                "app_version": prof.app_version,
                "lang_code": prof.lang_code,
                "system_lang_code": prof.system_lang_code,
                "lang_pack": prof.lang_pack,
                "custom": True,
            }
        if saved and saved.get("api_id") and saved.get("api_hash"):
            prof = API.TelegramDesktop.Generate()
            prof.api_id = int(saved["api_id"])
            prof.api_hash = str(saved["api_hash"])
            if saved.get("device_model"):
                prof.device_model = str(saved["device_model"])
            if saved.get("system_version"):
                prof.system_version = str(saved["system_version"])
            if saved.get("app_version"):
                prof.app_version = str(saved["app_version"])
            if saved.get("lang_code"):
                prof.lang_code = str(saved["lang_code"])
            if saved.get("system_lang_code"):
                prof.system_lang_code = str(saved["system_lang_code"])
            if saved.get("lang_pack"):
                prof.lang_pack = str(saved["lang_pack"])
            return prof, dict(saved)
        raise ValueError("新授权需要自有 Telegram API ID / Hash，请在高级设置或部署环境中配置")

    def _desktop_profile(self):
        from opentele2.api import API
        prof = API.TelegramDesktop.Generate()
        if prof.api_id != 2040:
            raise ValueError("Desktop 客户端配置异常")
        return prof, {
            "api_id": prof.api_id,
            "api_hash": prof.api_hash,
            "device_model": prof.device_model,
            "system_version": prof.system_version,
            "app_version": prof.app_version,
            "lang_code": prof.lang_code,
            "system_lang_code": prof.system_lang_code,
            "lang_pack": prof.lang_pack,
            "custom": False,
        }

    # ---------------- 客户端连接与状态 ----------------

    async def ensure_client(self) -> Any:
        async with self._client_lock:
            if self._client is not None and self._client.is_connected():
                return self._client
            blob = self._load_session_blob()
            if not blob:
                raise RuntimeError("Telegram Hub 尚未导入或登录 Session")
            from telethon.sessions import StringSession
            from opentele2.tl import TelegramClient as OTClient

            prof, _ = self._build_api_profile(blob.get("api_profile"))
            client = OTClient(
                StringSession(blob["session_string"]),
                api=prof,
                proxy=self._proxy_tuple(),
                timeout=8,
                connection_retries=2,
                retry_delay=1,
            )
            try:
                await asyncio.wait_for(client.connect(), timeout=18.0)
            except (asyncio.TimeoutError, TimeoutError, OSError) as e:
                await client.disconnect()
                raise RuntimeError(
                    "连接 Telegram MTProto 服务器超时：请先在「设置 → 分流与诊断」中为 Telegram 配置可用代理（http/socks5）后重试"
                ) from e
            if not await client.is_user_authorized():
                await client.disconnect()
                raise RuntimeError("已保存的 Telegram Session 已失效或已被撤销，请重新导入或扫码登录")
            self._client = client
            return client

    async def disconnect(self) -> None:
        async with self._client_lock:
            if self._client is not None:
                try:
                    await self._client.disconnect()
                except Exception:
                    pass
                self._client = None

    async def status(self, *, verify: bool = False) -> dict[str, Any]:
        meta = self._load_meta()
        blob = self._load_session_blob()
        res: dict[str, Any] = {
            "logged_in": False,
            "session_exists": bool(blob),
            "risk_accepted": bool(meta.get("risk_accepted")),
            "mode": (blob or {}).get("mode", ""),
            "user": (blob or {}).get("user"),
            "imported_at": (blob or {}).get("imported_at"),
            "login_state": dict(self._login_state),
        }
        if not blob:
            return res
        if not verify:
            res["verified"] = False
            return res
        try:
            c = await self.ensure_client()
            me = await c.get_me()
            if not me:
                raise RuntimeError("Telegram 授权已失效，请重新登录")
            ud = _user_dict(me)
            res["logged_in"] = True
            res["user"] = ud
            if ud and ud != blob.get("user"):
                blob["user"] = ud
                self._save_session_blob(blob)
        except Exception as e:
            res["logged_in"] = False
            res["error"] = str(e)
        return res

    # ---------------- Route A: Telegram Desktop tdata 导入 ----------------

    def _cleanup_expired_imports(self) -> None:
        now = time.time()
        with self._pending_lock:
            expired = [k for k, v in self._pending_imports.items() if now - v["created_at"] > 300]
            for k in expired:
                item = self._pending_imports.pop(k, None)
                if item:
                    shutil.rmtree(item["tmp_dir"], ignore_errors=True)

    def inspect_tdata_zip(self, source, passcode="", progress=lambda _: None):
        self._cleanup_expired_imports()
        tmp_dir = Path(tempfile.mkdtemp(prefix="umd_tdata_", dir=os.getenv("TMPDIR")))
        try:
            extract(source, tmp_dir, progress)
            progress("账号检查 1/2 · 读取本地数据")
            tdata_dir = _find_tdata_dir(tmp_dir)
            if not tdata_dir:
                raise ValueError("ZIP 中未找到有效的 Telegram Desktop tdata 目录（缺少 key_datas / key_data）")

            from opentele2.td import TDesktop

            try:
                td = TDesktop(basePath=str(tdata_dir), passcode=passcode or None)
            except Exception as e:
                msg = str(e)
                if "passcode" in msg.lower() or "decrypt" in msg.lower() or "key" in msg.lower():
                    raise ValueError("tdata 解密失败：该 tdata 可能设置了本地锁屏密码，请填写正确的本地密码后重试") from e
                raise ValueError(f"tdata 解析失败（可能版本不兼容或文件不完整）：{msg}") from e

            if not td.isLoaded() or not td.accounts:
                raise ValueError("未能从 tdata 中读取到任何已登录账号，请确认已完整打包 tdata 目录")

            progress("账号检查 2/2 · 识别账号")
            accounts_view = []
            for idx, acc in enumerate(td.accounts):
                uid = int(getattr(acc, "UserId", 0) or 0)
                dc = int(getattr(acc, "mainDcId", 0) or 0)
                accounts_view.append(
                    {
                        "index": idx,
                        "user_id": uid,
                        "main_dc_id": dc,
                        "is_main": idx == 0,
                    }
                )

            import_id = f"td-{uuid.uuid4().hex[:12]}"
            with self._pending_lock:
                self._pending_imports[import_id] = {
                    "tmp_dir": str(tmp_dir),
                    "tdata_dir": str(tdata_dir),
                    "passcode": passcode or "",
                    "accounts_count": len(accounts_view),
                    "created_at": time.time(),
                }
            timer = threading.Timer(300, self.cancel_tdata_import, args=(import_id,))
            timer.daemon = True
            timer.start()
            return {
                "import_id": import_id,
                "accounts_count": len(accounts_view),
                "accounts": accounts_view,
                "has_passcode": bool(passcode),
                "version_compatible": True,
            }
        except Exception:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise

    def cancel_tdata_import(self, import_id: str) -> None:
        with self._pending_lock:
            item = self._pending_imports.pop(import_id, None)
        if item:
            shutil.rmtree(item["tmp_dir"], ignore_errors=True)

    async def confirm_tdata_import(
        self,
        import_id: str,
        *,
        account_index: int = 0,
        mode: str = "create_new",
        password_2fa: str = "",
        progress=lambda _: None,
    ) -> dict[str, Any]:
        """将选定账号的 tdata 转换为独立加密 Session，验证真实连接后立即删除明文临时目录。"""
        with self._pending_lock:
            item = self._pending_imports.pop(import_id, None)
        if not item:
            raise ValueError("导入会话已过期或不存在，请重新上传 tdata ZIP")

        tmp_dir = item["tmp_dir"]
        tdata_dir = item["tdata_dir"]
        passcode = item["passcode"] or None
        norm_mode = "use_current" if mode == "use_current" else "create_new"

        try:
            from opentele2.api import CreateNewSession, UseCurrentSession
            from opentele2.td import TDesktop
            from telethon.sessions import StringSession

            td = await asyncio.to_thread(TDesktop, basePath=tdata_dir, passcode=passcode)
            if not td.isLoaded() or not td.accounts:
                raise ValueError("tdata 加载失败，未发现可用账号")
            if account_index < 0 or account_index >= len(td.accounts):
                raise ValueError("所选账号索引超出范围")

            progress("账号检查 1/3 · 转换 Session")
            prof, prof_dict = self._desktop_profile() if norm_mode == "use_current" else self._build_api_profile()
            flag = UseCurrentSession if norm_mode == "use_current" else CreateNewSession
            kwargs: dict[str, Any] = {"proxy": self._proxy_tuple()}
            if norm_mode == "create_new" and password_2fa:
                kwargs["password"] = password_2fa

            client = await td.accounts[account_index].ToTelethon(
                session=StringSession(),
                flag=flag,
                api=prof,
                **kwargs,
            )
            try:
                progress("账号检查 2/3 · 验证授权")
                await client.connect()
                if not await client.is_user_authorized():
                    raise RuntimeError("转换后的 Session 未获得授权，请检查账号状态或尝试切换导入模式")
                me = await client.get_me()
                if not me:
                    raise ValueError("未读取到账号信息")
                progress("账号检查 3/3 · 读取信息")
                ud = _user_dict(me)
                sess_str = client.session.save()
            finally:
                try:
                    await client.disconnect()
                except Exception:
                    pass

            if os.path.isfile(SESSION_PATH):
                os.link(SESSION_PATH, SESSION_PATH + "." + uuid.uuid4().hex + ".bak")
            await self.disconnect()
            self._save_session_blob(
                {
                    "session_string": sess_str,
                    "api_profile": prof_dict,
                    "mode": f"tdata_{norm_mode}",
                    "user": ud,
                    "imported_at": time.time(),
                }
            )
            self._on_log("info", f"Telegram tdata 导入成功（模式={norm_mode}，账号={ud.get('name')}），临时明文目录已安全清除")
            return {
                "ok": True,
                "mode": f"tdata_{norm_mode}",
                "user": ud,
                "exclusive_warning": norm_mode == "use_current",
            }
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    # ---------------- Route B: 原生 MTProto 登录（QR / 手机号 / 2FA） ----------------

    def _set_login_state(self, **fields: Any) -> dict[str, Any]:
        self._login_state = dict(fields)
        self._on_event("tg_hub_login", dict(self._login_state))
        return dict(self._login_state)

    async def cancel_login(self) -> dict[str, Any]:
        if self._login_task and not self._login_task.done():
            self._login_task.cancel()
        self._login_task = None
        if self._login_client is not None:
            try:
                await self._login_client.disconnect()
            except Exception:
                pass
            self._login_client = None
        self._login_phone = ""
        self._login_phone_hash = ""
        return self._set_login_state(stage="idle")

    async def preflight(self):
        """Use the same network and runtime as login without requesting a code."""
        client = None
        try:
            from telethon.sessions import StringSession
            from opentele2.tl import TelegramClient
            profile, _ = self._desktop_profile()
            if not profile.api_id or not profile.api_hash:
                raise ValueError
            client = TelegramClient(StringSession(), api=profile, proxy=self._proxy_tuple(),
                                    timeout=5, connection_retries=0)
            await asyncio.wait_for(client.connect(), timeout=9)
            return {"ready": True, "message": "Telegram 网络已连接，新授权需自有 API 凭据"}
        except ImportError:
            msg = "登录服务缺少依赖，请检查服务端安装和代理组件"
        except ValueError:
            msg = "请检查 Telegram 应用凭据和代理地址"
        except (TimeoutError, OSError, ConnectionError):
            msg = "无法连接 Telegram 数据中心，请在分流与诊断中检查 Telegram 代理"
        except Exception as exc:
            msg = f"Telegram 服务初始化失败（{type(exc).__name__}），请检查服务版本与网络"
        finally:
            if client is not None:
                await client.disconnect()
        return {"ready": False, "message": msg}

    async def start_qr_login(self, *, custom_api_id: int = 0, custom_api_hash: str = "") -> dict[str, Any]:
        await self.cancel_login()
        from telethon.sessions import StringSession
        from opentele2.tl import TelegramClient as OTClient

        prof, prof_dict = self._build_api_profile(custom_api_id=custom_api_id, custom_api_hash=custom_api_hash)
        client = OTClient(
            StringSession(),
            api=prof,
            proxy=self._proxy_tuple(),
            timeout=8,
            connection_retries=2,
            retry_delay=1,
        )
        try:
            await asyncio.wait_for(client.connect(), timeout=18.0)
        except (asyncio.TimeoutError, TimeoutError, OSError) as e:
            await client.disconnect()
            raise RuntimeError(
                "连接 Telegram MTProto 服务器超时：当前网络直连无法访问 MTProto，请先在「设置 → 分流与诊断」中为 Telegram 配置可用代理后重试"
            ) from e
        qr_login = await client.qr_login()
        self._login_client = client
        self._login_api_profile = prof_dict
        st = self._set_login_state(
            stage="qr",
            qr_image=_qr_png_uri(qr_login.url),
            expires_in=30,
            message="打开手机 Telegram → 设置 → 设备 → 关联桌面设备 扫码",
        )
        self._login_task = asyncio.create_task(self._qr_wait_loop(client, qr_login, prof_dict))
        return st

    async def _qr_wait_loop(self, client: Any, qr_login: Any, prof_dict: dict[str, Any]) -> None:
        from telethon.errors import SessionPasswordNeededError

        try:
            for rotation in range(6):
                try:
                    await qr_login.wait(timeout=28)
                    me = await client.get_me()
                    ud = _user_dict(me)
                    sess_str = client.session.save()
                    await client.disconnect()
                    self._login_client = None
                    await self.disconnect()
                    self._save_session_blob(
                        {
                            "session_string": sess_str,
                            "api_profile": prof_dict,
                            "mode": "native_qr",
                            "user": ud,
                            "imported_at": time.time(),
                        }
                    )
                    self._on_log("info", f"Telegram Hub 原生 QR 扫码登录成功（账号={ud.get('name')}）")
                    self._set_login_state(stage="done", user=ud, message=f"登录成功：{ud.get('name')}")
                    return
                except asyncio.TimeoutError:
                    if rotation >= 5:
                        self._set_login_state(stage="expired", message="二维码已过期，请点击重新生成")
                        await client.disconnect()
                        self._login_client = None
                        return
                    await qr_login.recreate()
                    self._set_login_state(
                        stage="qr",
                        qr_image=_qr_png_uri(qr_login.url),
                        expires_in=30,
                        message=f"二维码已自动刷新（第 {rotation + 1} 次），请扫码",
                    )
                except SessionPasswordNeededError:
                    self._set_login_state(stage="password", message="账号已开启两步验证，请输入云密码")
                    return
        except asyncio.CancelledError:
            return
        except Exception as e:
            self._set_login_state(stage="error", error=str(e), message=f"扫码登录出错：{e}")
            try:
                await client.disconnect()
            except Exception:
                pass
            self._login_client = None

    async def send_phone_code(self, phone: str, *, custom_api_id: int = 0, custom_api_hash: str = "") -> dict[str, Any]:
        clean_phone = (phone or "").strip()
        if len(clean_phone) < 8:
            raise ValueError("请输入完整国际区号与手机号（如 +8613800138000）")
        await self.cancel_login()
        from telethon.sessions import StringSession
        from opentele2.tl import TelegramClient as OTClient

        prof, prof_dict = self._build_api_profile(custom_api_id=custom_api_id, custom_api_hash=custom_api_hash)
        client = OTClient(
            StringSession(),
            api=prof,
            proxy=self._proxy_tuple(),
            timeout=8,
            connection_retries=2,
            retry_delay=1,
        )
        try:
            await asyncio.wait_for(client.connect(), timeout=18.0)
        except (asyncio.TimeoutError, TimeoutError, OSError) as e:
            await client.disconnect()
            raise RuntimeError(
                "连接 Telegram MTProto 服务器超时：请先在「设置 → 分流与诊断」中为 Telegram 配置可用代理后重试"
            ) from e
        sent = await client.send_code_request(clean_phone)
        self._login_client = client
        self._login_phone = clean_phone
        self._login_phone_hash = sent.phone_code_hash
        self._login_api_profile = prof_dict
        return self._set_login_state(stage="code", message="验证码已发送至您的 Telegram App 或短信，请输入验证码")

    async def verify_phone_code(self, code: str) -> dict[str, Any]:
        if not self._login_client or not self._login_phone:
            raise ValueError("请先发送手机号验证码")
        from telethon.errors import SessionPasswordNeededError

        try:
            await self._login_client.sign_in(
                phone=self._login_phone,
                code=(code or "").strip(),
                phone_code_hash=self._login_phone_hash,
            )
            return await self._finish_login("native_phone")
        except SessionPasswordNeededError:
            return self._set_login_state(stage="password", message="账号已开启两步验证，请输入云密码")

    async def verify_2fa_password(self, password: str) -> dict[str, Any]:
        if not self._login_client:
            raise ValueError("当前没有进行中的登录会话")
        await self._login_client.sign_in(password=password)
        mode = "native_phone" if self._login_phone else "native_qr"
        return await self._finish_login(mode)

    async def _finish_login(self, mode: str) -> dict[str, Any]:
        client = self._login_client
        prof_dict = self._login_api_profile or {}
        me = await client.get_me()
        ud = _user_dict(me)
        sess_str = client.session.save()
        await client.disconnect()
        self._login_client = None
        self._login_phone = ""
        self._login_phone_hash = ""
        await self.disconnect()
        self._save_session_blob(
            {
                "session_string": sess_str,
                "api_profile": prof_dict,
                "mode": mode,
                "user": ud,
                "imported_at": time.time(),
            }
        )
        self._on_log("info", f"Telegram Hub 登录成功（模式={mode}，账号={ud.get('name')}）")
        return self._set_login_state(stage="done", user=ud, message=f"登录成功：{ud.get('name')}")

    # ---------------- 会话退出、撤销、备份与恢复 ----------------

    async def logout(self, *, revoke: bool = True) -> dict[str, Any]:
        revoked = False
        if revoke:
            try:
                c = await self.ensure_client()
                await c.log_out()
                revoked = True
            except Exception:
                pass
        await self.disconnect()
        secure_store.remove(SESSION_PATH)
        self._on_log("info", f"已退出 Telegram Hub（远端撤销={'是' if revoked else '仅清除本地'}）")
        return {"ok": True, "revoked": revoked}

    def export_encrypted_backup(self) -> bytes:
        if not os.path.isfile(SESSION_PATH):
            raise FileNotFoundError("当前没有已保存的 Telegram Hub Session")
        with open(SESSION_PATH, "rb") as f:
            return f.read()

    async def restore_encrypted_backup(self, raw_bytes: bytes) -> dict[str, Any]:
        try:
            plain = secure_store.unprotect(raw_bytes)
            obj = json.loads(plain.decode("utf-8"))
        except Exception as e:
            raise ValueError("无法解密该 Session 备份（可能不是本服务器加密主密钥生成的备份或文件已损坏）") from e
        if not isinstance(obj, dict) or not obj.get("session_string"):
            raise ValueError("备份文件内容无效")
        await self.disconnect()
        self._save_session_blob(obj)
        st = await self.status(verify=True)
        if not st.get("logged_in"):
            raise ValueError(st.get("error") or "备份已导入但连接校验失败")
        self._on_log("info", f"已恢复 Telegram Hub Session 备份（账号={st.get('user', {}).get('name')}）")
        return st

    # ---------------- 聊天 / 群组 / 频道与历史消息浏览 ----------------

    async def list_dialogs(self, limit: int = 100) -> list[dict[str, Any]]:
        c = await self.ensure_client()
        out: list[dict[str, Any]] = []
        async for d in c.iter_dialogs(limit=min(max(limit, 1), 200)):
            ent = d.entity
            if d.is_channel:
                kind = "group" if getattr(ent, "megagroup", False) else "channel"
            elif d.is_group:
                kind = "group"
            else:
                kind = "user"
            out.append(
                {
                    "id": int(d.id),
                    "title": d.name or getattr(ent, "title", "") or str(d.id),
                    "username": getattr(ent, "username", "") or "",
                    "kind": kind,
                    "unread_count": int(d.unread_count or 0),
                    "date": d.date.timestamp() if d.date else 0,
                }
            )
        return out

    async def list_messages(
        self,
        dialog_id: int,
        *,
        limit: int = 40,
        offset_id: int = 0,
        media_only: bool = True,
        media_type: str = "all",
    ) -> dict[str, Any]:
        c = await self.ensure_client()
        ent = await c.get_entity(int(dialog_id))
        title = getattr(ent, "title", None) or getattr(ent, "first_name", None) or str(dialog_id)
        items: list[dict[str, Any]] = []
        scanned = 0
        min_id = 0
        target_limit = min(max(limit, 1), 100)
        max_scan = target_limit * 4 if media_only else target_limit

        async for m in c.iter_messages(ent, limit=max_scan, offset_id=int(offset_id or 0)):
            scanned += 1
            min_id = m.id if min_id == 0 else min(min_id, m.id)
            mi = _media_info(m)
            if media_only and not mi:
                continue
            if media_type != "all" and (not mi or mi["media_type"] != media_type):
                continue
            items.append(
                {
                    "id": int(m.id),
                    "dialog_id": int(dialog_id),
                    "date": m.date.timestamp() if m.date else 0,
                    "text": (m.message or "")[:500],
                    "has_media": bool(mi),
                    **(mi or {"media_type": "text", "filename": "", "size": 0, "duration": 0, "mime_type": ""}),
                }
            )
            if len(items) >= target_limit:
                break

        return {
            "dialog_id": int(dialog_id),
            "title": title,
            "items": items,
            "next_offset_id": min_id if scanned >= max_scan or len(items) >= target_limit else 0,
        }

    # ---------------- 大文件真实下载（供统一下载队列调用） ----------------

    async def download_message_media(
        self,
        dialog_id: int,
        msg_id: int,
        task: dict[str, Any],
        cancel_ev: asyncio.Event,
        pause_ev: asyncio.Event,
        update_fn: Callable[..., None],
    ) -> str:
        c = await self.ensure_client()
        ent = await c.get_entity(int(dialog_id))
        msg = await c.get_messages(ent, ids=int(msg_id))
        if not msg or not getattr(msg, "media", None):
            raise RuntimeError(f"消息 #{msg_id} 不含可下载媒体")

        dest = Path(task["filepath"])
        stage = task.get("_stage")
        part = Path(stage)/(task["id"]+".part") if stage else Path(str(dest)+".part")
        dest.parent.mkdir(parents=True, exist_ok=True)

        last_emit = 0.0
        last_bytes = 0
        last_ts = time.time()

        charged = 0
        async def _progress(received: int, total: int) -> None:
            nonlocal charged
            if hasattr(self,"traffic"):
                await asyncio.to_thread(self.traffic.charge,task["id"],received-charged,lambda:cancel_ev.is_set() or pause_ev.is_set())
                charged = received
            nonlocal last_emit, last_bytes, last_ts
            if cancel_ev.is_set() or pause_ev.is_set():
                raise asyncio.CancelledError()
            now = time.time()
            if now - last_emit >= 0.35:
                dt = max(now - last_ts, 0.01)
                spd = (received - last_bytes) / dt
                pct = round(received * 100.0 / total, 1) if total > 0 else 0.0
                update_fn(
                    task["id"],
                    downloaded=int(received),
                    total=int(total),
                    progress=min(99.9, pct),
                    speed=max(0.0, spd),
                )
                last_emit = now
                last_bytes = received
                last_ts = now

        saved = await c.download_media(msg, file=str(part), progress_callback=_progress)
        if not saved or not os.path.isfile(saved):
            raise RuntimeError("Telegram 媒体下载未生成文件")
        os.link(saved, dest)
        os.unlink(saved)
        return str(dest)
