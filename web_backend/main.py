"""UMD Docker Web FastAPI 应用入口：REST API + SSE 实时流 + HTTP Range 媒体播放 + 静态前端托管。"""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
import httpx
from pydantic import BaseModel, Field
import websockets

from app import bilibili, core, greetings, history, secure_store
from app.config import DATA, ROOT

from . import site_accounts, auth, backup, media_meta, outbound, storage, tg_public
from .integrations.api import install as install_integrations
from .traffic import Policy
from .service import get_service, qr_png_data_uri, qr_svg_data_uri, serialize_task
from .version import UMD_WEB_VERSION, UPSTREAM_VERSION

FRONTEND_DIST = Path(ROOT) / "web_frontend" / "dist"
FONTS_DIR = Path(ROOT) / "app" / "fonts"
RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")


@asynccontextmanager
async def lifespan(app: FastAPI):
    if os.getenv("TMPDIR") == "/work":
        import tempfile
        import shutil
        if tempfile.gettempdir() != "/work":
            raise RuntimeError("临时目录 /work 不可写，请检查挂载权限与 UID 1000 属主")
        # Single-worker service. Only remove abandoned extraction directories.
        for item in Path("/work").glob("umd_tdata_*"):
            if re.fullmatch(r"umd_tdata_[a-z0-9_]{8}", item.name) and item.is_dir() and not item.is_symlink():
                shutil.rmtree(item)
    auth.init_auth_db()
    svc = get_service()
    svc.start(asyncio.get_running_loop())
    app.state.svc = svc
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=False, trust_env=False) as client:
            app.state.remote_ui = client
            yield
    finally:
        svc.stop()


app = FastAPI(
    title="UMD-Web · link-downloader Docker Web Edition",
    version=UMD_WEB_VERSION,
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
    lifespan=lifespan,
)


install_integrations(app)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    if request.url.path.startswith(("/tg-desktop", "/x-browser/")):
        resp.headers["X-Frame-Options"] = "SAMEORIGIN"
    else:
        resp.headers.setdefault("X-Frame-Options", "DENY")
    if request.url.path.startswith(("/tg-desktop/", "/x-browser/")) and request.url.path.endswith((".js", ".css", ".svg", ".woff2")):
        resp.headers["Cache-Control"] = "private, max-age=3600"
    elif request.url.path.startswith(("/api/", "/tg-desktop", "/x-browser/")):
        resp.headers["Cache-Control"] = "no-store"
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    return resp


# ---------------- 健康检查 ----------------


@app.get("/api/health")
def health():
    svc = get_service()
    return {
        "status": "ok",
        "version": UMD_WEB_VERSION,
        "upstream_version": UPSTREAM_VERSION,
        "pan_alive": svc.pan.alive,
        "pan_version": svc.pan.version,
    }


# ---------------- 认证 ----------------


class SetupIn(BaseModel):
    username: str = Field(min_length=2, max_length=64)
    password: str = Field(min_length=8, max_length=128)


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class ChangePwIn(BaseModel):
    old_password: str
    new_password: str = Field(min_length=8, max_length=128)


@app.get("/api/auth/status")
def auth_status():
    disabled = os.environ.get("UMD_DISABLE_AUTH", "0").strip() == "1"
    cnt = auth.user_count()
    return {"needs_setup": (not disabled) and cnt == 0, "ready": disabled or cnt > 0, "auth_disabled": disabled}


@app.post("/api/auth/setup", dependencies=[Depends(auth.require_api_header)])
def auth_setup(payload: SetupIn):
    auth.setup_admin(payload.username, payload.password)
    return {"ok": True}


@app.post("/api/auth/login", dependencies=[Depends(auth.require_api_header)])
def auth_login(payload: LoginIn, request: Request, response: Response):
    ip = request.client.host if request.client else ""
    token = auth.login(payload.username, payload.password, client_ip=ip)
    auth.set_session_cookie(response, token)
    return {"ok": True}


@app.post("/api/auth/logout", dependencies=[Depends(auth.require_api)])
def auth_logout(request: Request):
    token = request.cookies.get(auth.SESSION_COOKIE, "")
    auth.logout(token)
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.SESSION_COOKIE, path="/")
    return resp


@app.get("/api/auth/me")
def auth_me(user: dict = Depends(auth.get_current_user)):
    return user


@app.post("/api/auth/change-password", dependencies=[Depends(auth.require_api)])
def auth_change_pw(payload: ChangePwIn, user: dict = Depends(auth.get_current_user)):
    auth.change_password(user["id"], payload.old_password, payload.new_password)
    return {"ok": True, "message": "密码已修改，请重新登录"}


# ---------------- 初始化引导数据 ----------------


@app.get("/api/bootstrap")
def bootstrap(user: dict = Depends(auth.get_current_user)):
    svc = get_service()
    s = svc.settings
    return {
        "version": UMD_WEB_VERSION,
        "upstream_version": UPSTREAM_VERSION,
        "user": user,
        "greeting": greetings.greeting(s.nickname or user.get("username") or ""),
        "settings": dataclasses.asdict(s),
        "settings_meta": svc.settings_meta(),
        "sections": svc.history.sections(),
        "cards": svc.list_cards(),
        "video_tasks": [serialize_task(t) for t in reversed(svc.dl.tasks)],
        "pan_tasks": svc.pan.list_tasks_snapshot(),
        "tg_hub_tasks": svc.tg_downloads.list_tasks(),
        "pan_status": {"alive": svc.pan.alive, "version": svc.pan.version, "error": svc.pan.error},
        "recent_downloads": svc.history.recent(limit=20),
        "cookies": core.cookie_file_names(),
    }


# ---------------- SSE 实时流 ----------------


@app.get("/api/events")
async def sse(request: Request, user: dict = Depends(auth.get_current_user)):
    svc = get_service()
    raw_id = request.headers.get("last-event-id") or request.query_params.get("last_id") or "0"
    try:
        last_id = int(raw_id)
    except ValueError:
        last_id = 0
    q, replay = svc.bus.subscribe(last_event_id=last_id)

    async def gen():
        yield ": connected\n\n"
        for seq, payload in replay:
            yield f"id: {seq}\ndata: {payload}\n\n"
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    seq, payload = await asyncio.wait_for(q.get(), timeout=15)
                    yield f"id: {seq}\ndata: {payload}\n\n"
                except asyncio.TimeoutError:
                    yield ": hb\n\n"
        finally:
            svc.bus.unsubscribe(q)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


# ---------------- 统一解析（视频 / 网盘 / BT / Telegram） ----------------


class ParseIn(BaseModel):
    text: str = Field(min_length=1, max_length=20000)


class DownloadVideoIn(BaseModel):
    option_index: int | None = None
    save_cover: bool | None = None
    save_subs: bool | None = None
    save_danmaku: bool | None = None
    pick: list[int] | None = None
    section: list[float] | None = None
    out_dir: str | None = None


class PasscodeIn(BaseModel):
    passcode: str = Field(default="", max_length=32)


@app.post("/api/parse", dependencies=[Depends(auth.require_api)])
def parse_links(payload: ParseIn):
    svc = get_service()
    try:
        return svc.submit_input(payload.text)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/parse")
def list_parse_cards(user: dict = Depends(auth.get_current_user)):
    return {"cards": get_service().list_cards()}


@app.delete("/api/parse/{card_id}", dependencies=[Depends(auth.require_api)])
def delete_parse_card(card_id: str):
    get_service().remove_card(card_id)
    return {"ok": True}


@app.post("/api/parse/{card_id}/retry", dependencies=[Depends(auth.require_api)])
def retry_parse_card(card_id: str):
    try:
        get_service().retry_card(card_id)
        return {"ok": True}
    except ValueError as e:
        raise HTTPException(404, str(e))


@app.post("/api/parse/{card_id}/passcode", dependencies=[Depends(auth.require_api)])
def retry_pan_passcode(card_id: str, payload: PasscodeIn):
    try:
        get_service().retry_pan_card(card_id, passcode=payload.passcode.strip())
        return {"ok": True}
    except ValueError as e:
        raise HTTPException(404, str(e))


@app.post("/api/parse/{card_id}/download", dependencies=[Depends(auth.require_api)])
def download_video_card(card_id: str, payload: DownloadVideoIn):
    try:
        task = get_service().start_video_download(
            card_id,
            option_index=payload.option_index,
            save_cover=payload.save_cover,
            save_subs=payload.save_subs,
            save_danmaku=payload.save_danmaku,
            pick=payload.pick,
            section=payload.section,
            out_dir=payload.out_dir,
        )
        return {"task": task}
    except ValueError as e:
        raise HTTPException(400, str(e))


# ---------------- 视频任务队列控制 ----------------


@app.get("/api/traffic", dependencies=[Depends(auth.require_api)])
def traffic_settings():
    return get_service().traffic.refresh()


@app.post("/api/traffic", dependencies=[Depends(auth.require_api)])
def save_traffic(payload: Policy):
    try:
        return get_service().traffic.save(payload)
    except (ValueError,OSError) as exc:
        raise HTTPException(400,str(exc))


@app.post("/api/traffic/mode/{mode}", dependencies=[Depends(auth.require_api)])
def traffic_mode(mode: str):
    traffic = get_service().traffic
    if mode not in ("normal","alternate","auto"):
        raise HTTPException(400,"无效模式")
    with traffic.lock:
        return traffic.save(traffic.cfg.model_copy(update={"mode":mode}))


@app.post("/api/traffic/priority/{engine}/{key}", dependencies=[Depends(auth.require_api)])
def task_priority(engine: str,key: str,value: int=Query(ge=-100,le=100)):
    svc = get_service()
    if engine=="pan":
        svc.pan.call("webPriority",dict(id=key,amount=value))
    elif engine=="telegram":
        svc.tg_downloads.priority(key,value)
    elif engine=="video" and key.isdigit() and (task:=svc.get_video_task(int(key))):
        task.priority = value
        svc._on_task_update(task)
    else:
        raise HTTPException(404,"未找到任务")
    return {"ok":True}


@app.get("/api/tasks")
def list_video_tasks(user: dict = Depends(auth.get_current_user)):
    svc = get_service()
    return {"tasks": [serialize_task(t) for t in reversed(svc.dl.tasks)]}


@app.post("/api/tasks/{task_id}/{action}", dependencies=[Depends(auth.require_api)])
def control_video_task(task_id: int, action: str):
    svc = get_service()
    t = svc.get_video_task(task_id)
    if not t:
        raise HTTPException(404, "任务不存在")
    if action == "pause":
        svc.dl.pause(t)
    elif action == "resume":
        svc.dl.resume(t)
    elif action == "cancel":
        svc.dl.cancel(t)
    elif action == "remove":
        if not svc.dl.remove(t):
            raise HTTPException(409, "进行中的任务请先取消后再移除")
        svc.bus.publish("task_removed", {"id": task_id})
        return {"ok": True}
    else:
        raise HTTPException(400, f"不支持的操作：{action}")
    return {"task": serialize_task(t)}


# ---------------- 网盘 & BT 引擎代理（复用 Go pan-engine 全部 RPC） ----------------


class PanRpcIn(BaseModel):
    method: str = Field(min_length=1, max_length=64)
    params: dict[str, Any] = Field(default_factory=dict)


_ALLOWED_PAN_METHODS = {
    "stageNote",
    "downloadNote",
    "openShare",
    "listDir",
    "listTree",
    "addShareTasks",
    "closeShare",
    "accounts",
    "startQR",
    "pollQR",
    "loginToken",
    "refreshAccount",
    "logout",
    "listTasks",
    "pause",
    "resume",
    "pauseMany",
    "resumeMany",
    "removeMany",
    "pauseAll",
    "resumeAll",
    "clearCompleted",
    "retryFailed",
    "getSettings",
    "saveSettings",
    "pendingCaptchas",
    "submitCaptcha",
    "cancelCaptcha",
    "refreshCaptcha",
    "tgStatus",
    "tgConfig",
    "tgSetApi",
    "tgLoginQR",
    "tgLoginState",
    "tgSendCode",
    "tgResendCode",
    "tgSignIn",
    "tgPassword",
    "tgCancelLogin",
    "tgLogout",
    "tgDialogs",
    "tgOpen",
    "tgScan",
    "tgThumbs",
    "tgDownload",
    "tgClose",
}


@app.post("/api/pan/rpc", dependencies=[Depends(auth.require_api)])
async def pan_rpc(payload: PanRpcIn):
    if payload.method not in _ALLOWED_PAN_METHODS:
        raise HTTPException(400, f"不允许的引擎方法：{payload.method}")
    svc = get_service()
    params = dict(payload.params or {})
    if payload.method == "tgSetApi" and str(params.get("apiId", "")).strip() in {"17349", "2040", "1234567"}:
        raise HTTPException(400, "请使用自有 Telegram API 凭据")
    try:
        # 统一目录安全校验与自动子目录（网盘 / Telegram 与视频核心共用同一套规则）
        if payload.method in ("addShareTasks", "tgDownload"):
            base_dir = str(params.get("saveDir") or "").strip() or svc.settings.download_dir
            plat = str(params.pop("platform", "") or ("Telegram" if payload.method == "tgDownload" else ""))
            owner = str(params.pop("owner", "") or "")
            params["saveDir"] = storage.resolve_task_dir(
                base_dir,
                platform=plat,
                uploader=owner,
                subfolder_mode=svc.settings.subfolder,
                create=True,
            )
        elif payload.method == "saveSettings" and isinstance(params.get("settings"), dict):
            dl = str(params["settings"].get("downloadDir") or "").strip()
            if dl:
                params["settings"]["downloadDir"] = str(storage.resolve_authorized_dir(dl, create=True))

        res = await asyncio.to_thread(svc.pan.call, payload.method, params, 45.0)
        # 规范化扫码登录返回：保留 Go 原生 PNG（image / qrImage），仅在缺失时兜底生成 PNG
        if payload.method == "startQR" and isinstance(res, dict):
            if not res.get("image"):
                qr_url = res.get("link") or res.get("url") or res.get("qrUrl") or ""
                if qr_url:
                    res["image"] = qr_png_data_uri(qr_url)
        elif payload.method in ("tgLoginQR", "tgLoginState") and isinstance(res, dict):
            if not res.get("qrImage") and res.get("qr"):
                res["qrImage"] = qr_png_data_uri(str(res["qr"]))
        return {"result": res}
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(400, str(e))


class XunleiLogin(BaseModel):
    key: str = Field(default="", max_length=32)
    cookie: str = Field(default="", max_length=16384)
    x: int | None = Field(default=None, ge=0, lt=1100)
    y: int | None = Field(default=None, ge=0, lt=760)
    cancel: bool = False


@app.post("/api/pan/xunlei", dependencies=[Depends(auth.require_api)])
async def xunlei_login(payload: XunleiLogin):
    from . import xunlei
    try:
        return await xunlei.login(get_service().pan, **payload.model_dump())
    except Exception:
        raise HTTPException(400, "迅雷官网登录失败或已超时，请重新扫码") from None


class PanQrStartIn(BaseModel):
    provider: str = Field(min_length=1, max_length=32)


@app.post("/api/pan/qr/start", dependencies=[Depends(auth.require_api)])
async def pan_qr_start(payload: PanQrStartIn):
    try:
        return await asyncio.to_thread(get_service().pan_qr_start, payload.provider)
    except Exception as e:
        raise HTTPException(400, str(e))


@app.get("/api/pan/qr/status/{login_id}")
def pan_qr_status(login_id: str, user: dict = Depends(auth.get_current_user)):
    return get_service().pan_qr_status(login_id)


@app.post("/api/pan/qr/cancel/{login_id}", dependencies=[Depends(auth.require_api)])
def pan_qr_cancel(login_id: str):
    return get_service().pan_qr_cancel(login_id)


@app.get("/api/pan/tasks")
def list_pan_tasks(user: dict = Depends(auth.get_current_user)):
    svc = get_service()
    return {"tasks": svc.pan.list_tasks_snapshot(), "total_speed": svc.pan.total_speed, "alive": svc.pan.alive}


# ---------------- B 站扫码登录 ----------------


@app.get("/api/bilibili/status")
async def bili_status(user: dict = Depends(auth.get_current_user)):
    return await asyncio.to_thread(get_service().bili_status)


@app.post("/api/bilibili/qr/start", dependencies=[Depends(auth.require_api)])
async def bili_qr_start(mode: str = Query(default="tv")):
    try:
        return await asyncio.to_thread(get_service().bili_qr_start, mode)
    except Exception as e:
        raise HTTPException(400, str(e))


@app.get("/api/bilibili/qr/poll")
def bili_qr_poll(login_id: str | None = Query(default=None), user: dict = Depends(auth.get_current_user)):
    return get_service().bili_qr_poll(login_id=login_id)


@app.post("/api/bilibili/qr/cancel", dependencies=[Depends(auth.require_api)])
def bili_qr_cancel(login_id: str | None = Query(default=None)):
    return get_service().bili_qr_cancel(login_id=login_id)


@app.post("/api/bilibili/logout", dependencies=[Depends(auth.require_api)])
async def bili_logout():
    await asyncio.to_thread(bilibili.logout)
    return {"ok": True}


# ---------------- 网站 Cookie 管理（加密存储于 secure_store） ----------------


@app.post("/api/accounts/x/authorize", dependencies=[Depends(auth.require_api)])
def authorize_x():
    return site_accounts.authorize_x(get_service().settings)


@app.post("/api/accounts/x/reset-browser", dependencies=[Depends(auth.require_api)])
def reset_x_browser():
    site_accounts.clear_browser(keep_method=True)
    return {"ok": True}


@app.get("/api/accounts/{site}")
def account_status(site: str, user: dict = Depends(auth.get_current_user)):
    return site_accounts.status(site, get_service().settings)


@app.get("/api/cookies")
def list_cookies(user: dict = Depends(auth.get_current_user)):
    return {"names": core.cookie_file_names()}


@app.post("/api/cookies/{name}", dependencies=[Depends(auth.require_api)])
async def upload_cookie(name: str, file: UploadFile):
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", (name or "").strip())[:64]
    if not safe:
        raise HTTPException(400, "名称无效")
    raw = await file.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise HTTPException(400, "Cookie 文件过大（上限 1 MB）")
    text = raw.decode("utf-8", errors="replace")
    cookies = secure_store.parse_cookies(text)
    if not cookies:
        raise HTTPException(400, "未解析到有效的 Netscape 格式 Cookie")
    verification = {}
    if safe in site_accounts.SITES:
        verification = await asyncio.to_thread(site_accounts.verify, safe, cookies, get_service().settings)
    cookie_dir = Path(DATA) / "cookies"
    cookie_dir.mkdir(parents=True, exist_ok=True)
    dest = cookie_dir / f"{safe}.bin"
    secure_store.write(str(dest), secure_store.dump_cookies(cookies).encode("utf-8"))
    if safe == "x":
        site_accounts.clear_browser()
    return {"ok": True, "name": safe, "count": len(cookies), **verification}


@app.delete("/api/cookies/{name}", dependencies=[Depends(auth.require_api)])
def delete_cookie(name: str):
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", (name or "").strip())[:64]
    dest = Path(DATA) / "cookies" / f"{safe}.bin"
    secure_store.remove(str(dest))
    if safe == "x":
        site_accounts.clear_browser()
    return {"ok": True}


# ---------------- 历史记录、媒体库与分区 ----------------


@app.get("/api/history")
def get_history(
    tab: str = Query(default="downloads"),  # downloads | parses
    search: str = Query(default="", max_length=200),
    kind: str | None = Query(default=None),
    section: int | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=500),
    user: dict = Depends(auth.get_current_user),
):
    h = get_service().history
    if tab == "parses":
        return {"items": h.parses(search=search, limit=limit, kind=kind, section=section)}
    items = h.recent(search=search, limit=limit, section=section, kind=kind)
    for it in items:
        fp = it.get("filepath") or ""
        it["exists"] = bool(fp and os.path.isfile(fp))
    return {"items": items}


class HistoryBatch(BaseModel):
    tab: str = Field(pattern="^(downloads|parses)$")
    action: str = Field(pattern="^(delete|move)$")
    ids: list[int] = Field(min_length=1, max_length=500)
    section_id: int | None = None


@app.post("/api/history/batch", dependencies=[Depends(auth.require_api)])
def history_batch(payload: HistoryBatch):
    h = get_service().history
    table = "parses" if payload.tab == "parses" else "downloads"
    ids = list(set(payload.ids))
    marks = ",".join("?" for _ in ids)
    with h._lock, h.conn:
        if payload.action == "delete":
            # Never unlink media or expand a selection to other qualities.
            cur = h.conn.execute(f"DELETE FROM {table} WHERE id IN ({marks})", ids)
        else:
            sid = payload.section_id
            if sid is not None and not h.conn.execute("SELECT 1 FROM sections WHERE id=?", (sid,)).fetchone():
                raise HTTPException(400, "分区不存在")
            cur = h.conn.execute(f"UPDATE {table} SET section_id=? WHERE id IN ({marks})", [sid, *ids])
        return {"affected": cur.rowcount}


@app.delete("/api/history/{row_id}", dependencies=[Depends(auth.require_api)])
def delete_history(row_id: int, tab: str = Query(default="downloads"), with_file: int = Query(default=0)):
    svc = get_service()
    if tab == "parses":
        svc.history.delete_parse(row_id)
        return {"ok": True}
    rec = svc.history.record(row_id)
    if with_file and rec and rec.get("filepath"):
        p = Path(rec["filepath"]).resolve()
        if not storage.is_path_authorized(p):
            raise HTTPException(403, "文件路径超出已授权下载目录边界")
        if p.is_file():
            p.unlink()
    svc.history.delete(row_id)
    media_meta.delete_cached_artifacts(row_id)
    return {"ok": True}


class SectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    icon: str = "folder"
    kind: str = "video"


@app.get("/api/sections")
def list_sections(user: dict = Depends(auth.get_current_user)):
    return {"sections": get_service().history.sections()}


@app.post("/api/sections", dependencies=[Depends(auth.require_api)])
def create_section(payload: SectionIn):
    sid = get_service().history.create_section(payload.name.strip(), icon=payload.icon, kind=payload.kind)
    return {"id": sid, "sections": get_service().history.sections()}


@app.delete("/api/sections/{section_id}", dependencies=[Depends(auth.require_api)])
def delete_section(section_id: int):
    get_service().history.delete_section(section_id)
    return {"ok": True, "sections": get_service().history.sections()}


# ---------------- 媒体文件流式播放与本机下载（HTTP 206 Range） ----------------


@app.get("/api/files/{row_id}")
def stream_file(row_id: int, request: Request, download: int = Query(default=0), user: dict = Depends(auth.get_current_user)):
    svc = get_service()
    rec = svc.history.record(row_id)
    if not rec or not rec.get("filepath"):
        raise HTTPException(404, "记录不存在")
    p = Path(rec["filepath"]).resolve()
    if not storage.is_path_authorized(p):
        raise HTTPException(403, "非法文件路径")
    if not p.is_file():
        raise HTTPException(410, "文件已不存在")

    ctype = _guess_mime(p.suffix.lower())
    disp = "attachment" if download else "inline"
    fname = quote(p.name)
    size = p.stat().st_size
    range_header = request.headers.get("range", "")
    m = RANGE_RE.match(range_header)
    if m and not download:
        start = int(m.group(1)) if m.group(1) else 0
        end = min(int(m.group(2)) if m.group(2) else size - 1, size - 1)
        if start > end or start >= size:
            return Response(status_code=416)
        length = end - start + 1

        def gen():
            with open(p, "rb") as f:
                f.seek(start)
                rem = length
                while rem > 0:
                    chunk = f.read(min(256 * 1024, rem))
                    if not chunk:
                        break
                    rem -= len(chunk)
                    yield chunk

        return StreamingResponse(
            gen(),
            status_code=206,
            media_type=ctype,
            headers={
                "Content-Range": f"bytes {start}-{end}/{size}",
                "Accept-Ranges": "bytes",
                "Content-Length": str(length),
                "Content-Disposition": f"{disp}; filename*=UTF-8''{fname}",
            },
        )
    return FileResponse(
        p,
        media_type=ctype,
        headers={"Accept-Ranges": "bytes", "Content-Disposition": f"{disp}; filename*=UTF-8''{fname}"},
    )


def _guess_mime(ext: str) -> str:
    return {
        ".mp4": "video/mp4",
        ".mkv": "video/x-matroska",
        ".webm": "video/webm",
        ".mov": "video/quicktime",
        ".m4a": "audio/mp4",
        ".mp3": "audio/mpeg",
        ".opus": "audio/opus",
        ".ogg": "audio/ogg",
        ".flac": "audio/flac",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
        ".gif": "image/gif",
    }.get(ext, "application/octet-stream")


@app.get("/api/files/{row_id}/thumb")
async def file_thumb(row_id: int, user: dict = Depends(auth.get_current_user)):
    svc = get_service()
    rec = svc.history.record(row_id)
    if not rec or not rec.get("filepath"):
        raise HTTPException(404, "记录不存在")
    p = Path(rec["filepath"]).resolve()
    if not storage.is_path_authorized(p):
        raise HTTPException(403, "非法文件路径")
    if not p.is_file():
        raise HTTPException(410, "文件已不存在")
    thumb = await media_meta.ensure_thumbnail(row_id, p)
    if not thumb or not thumb.is_file():
        raise HTTPException(404, "无可用缩略图")
    return FileResponse(thumb, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@app.get("/api/files/{row_id}/meta")
async def file_meta(row_id: int, user: dict = Depends(auth.get_current_user)):
    svc = get_service()
    rec = svc.history.record(row_id)
    if not rec or not rec.get("filepath"):
        raise HTTPException(404, "记录不存在")
    p = Path(rec["filepath"]).resolve()
    if not storage.is_path_authorized(p):
        raise HTTPException(403, "非法文件路径")
    if not p.is_file():
        raise HTTPException(410, "文件已不存在")
    return await media_meta.get_or_build_meta(row_id, p)


# ---------------- 按平台出站策略、多网卡与并发网络诊断 ----------------


class OutboundPolicyIn(BaseModel):
    policy: dict[str, dict[str, Any]]


@app.get("/api/network/policy")
def get_network_policy(user: dict = Depends(auth.get_current_user)):
    return {
        "platforms": outbound.PLATFORMS,
        "policy": outbound.get_masked_policy(),
        "interfaces": outbound.list_local_interfaces(),
        "global_proxy": get_service().settings.proxy or "",
    }


@app.post("/api/network/policy", dependencies=[Depends(auth.require_api)])
def save_network_policy(payload: OutboundPolicyIn):
    try:
        saved = outbound.save_policy(payload.policy)
    except ValueError as e:
        raise HTTPException(400, str(e))
    svc = get_service()
    # 同步 Telegram 代理给 Go pan-engine
    import threading
    threading.Thread(target=svc._sync_proxy_to_pan, daemon=True).start()
    return {
        "platforms": outbound.PLATFORMS,
        "policy": saved,
        "interfaces": outbound.list_local_interfaces(),
    }


@app.post("/api/network/diagnose", dependencies=[Depends(auth.require_api)])
async def network_diagnose():
    svc = get_service()
    results = await outbound.diagnose_all(fallback_proxy=svc.settings.proxy or "")
    return {"results": results}


# ---------------- SQLite 在线备份管理 ----------------


class BackupCreateIn(BaseModel):
    with_media: bool = False


@app.get("/api/backups")
def api_list_backups(user: dict = Depends(auth.get_current_user)):
    return {"backups": backup.list_backups()}


@app.post("/api/backups", dependencies=[Depends(auth.require_api)])
async def api_create_backup(payload: BackupCreateIn):
    item = await asyncio.to_thread(backup.create_backup, payload.with_media)
    return {"backup": item, "backups": backup.list_backups()}


@app.get("/api/backups/{filename}")
def api_download_backup(filename: str, user: dict = Depends(auth.get_current_user)):
    try:
        p = backup.resolve_backup_file(filename)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    return FileResponse(p, media_type="application/gzip", filename=p.name)


@app.delete("/api/backups/{filename}", dependencies=[Depends(auth.require_api)])
def api_delete_backup(filename: str):
    try:
        backup.delete_backup(filename)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    return {"ok": True, "backups": backup.list_backups()}


# ---------------- 服务器下载目录管理（Docker 授权挂载） ----------------


class StoragePathIn(BaseModel):
    path: str = Field(min_length=1, max_length=512)


class StorageMkdirIn(BaseModel):
    parent: str = Field(min_length=1, max_length=512)
    name: str = Field(min_length=1, max_length=80)


@app.get("/api/storage/roots")
def storage_roots(user: dict = Depends(auth.get_current_user)):
    svc = get_service()
    return {
        "default_dir": svc.settings.download_dir,
        "roots": storage.list_roots(svc.settings.download_dir),
    }


@app.get("/api/storage/browse")
def storage_browse(path: str | None = Query(default=None), user: dict = Depends(auth.get_current_user)):
    svc = get_service()
    try:
        return storage.browse_dir(path, svc.settings.download_dir)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/storage/mkdir", dependencies=[Depends(auth.require_api)])
def storage_mkdir(payload: StorageMkdirIn):
    try:
        return storage.create_subdir(payload.parent, payload.name)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/storage/test", dependencies=[Depends(auth.require_api)])
def storage_test(payload: StoragePathIn):
    try:
        return storage.test_writable(payload.path)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/storage/default", dependencies=[Depends(auth.require_api)])
def storage_set_default(payload: StoragePathIn):
    try:
        return get_service().set_default_download_dir(payload.path)
    except ValueError as e:
        raise HTTPException(400, str(e))


# ---------------- 设置与日志 ----------------


@app.get("/api/settings")
def get_settings(user: dict = Depends(auth.get_current_user)):
    svc = get_service()
    return {"settings": dataclasses.asdict(svc.settings), "meta": svc.settings_meta()}


@app.patch("/api/settings", dependencies=[Depends(auth.require_api)])
def patch_settings(payload: dict[str, Any]):
    svc = get_service()
    try:
        updated = svc.update_settings(payload)
        return {"settings": updated}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/logs")
def get_logs(limit: int = Query(default=200, ge=1, le=600), user: dict = Depends(auth.get_current_user)):
    svc = get_service()
    with svc._log_lock:
        items = list(svc.logs)[-limit:]
    return {"logs": items}


# ---------------- Telegram Hub（Route A tdata / Route B MTProto / Route C Desktop 接力 / Route D 公开频道） ----------------


class TgTdataConfirmIn(BaseModel):
    import_id: str = Field(min_length=4, max_length=64)
    account_index: int = Field(default=0, ge=0, le=10)
    mode: str = Field(default="create_new")  # create_new | use_current
    password_2fa: str = Field(default="", max_length=128)


class TgHubQrStartIn(BaseModel):
    custom_api_id: int = 0
    custom_api_hash: str = ""


class TgHubPhoneSendIn(BaseModel):
    phone: str = Field(min_length=6, max_length=32)
    custom_api_id: int = 0
    custom_api_hash: str = ""


class TgHubCodeIn(BaseModel):
    code: str = Field(min_length=3, max_length=16)


class TgHub2faIn(BaseModel):
    password: str = Field(min_length=1, max_length=128)


class TgHubDownloadItem(BaseModel):
    dialog_id: int
    msg_id: int
    filename: str = ""
    title: str = ""
    size: int = 0


class TgHubDownloadIn(BaseModel):
    channel: str = ""
    out_dir: str | None = None
    items: list[TgHubDownloadItem] = Field(min_length=1, max_length=100)


class TgPublicParseIn(BaseModel):
    url: str = Field(min_length=2, max_length=500)
    before: int | None = None


class TgPublicDownloadItem(BaseModel):
    url: str = Field(min_length=8, max_length=2000)
    filename: str = ""
    title: str = ""
    post_id: int = 0


class TgPublicDownloadIn(BaseModel):
    channel: str = ""
    out_dir: str | None = None
    items: list[TgPublicDownloadItem] = Field(min_length=1, max_length=100)


@app.post("/api/tg/hub/preflight", dependencies=[Depends(auth.require_api)])
async def tg_preflight():
    return await get_service().tg_hub.preflight()


@app.get("/api/tg/hub/status")
async def tg_hub_status(verify: int = Query(default=0), user: dict = Depends(auth.get_current_user)):
    svc = get_service()
    st = await svc.tg_hub.status(verify=bool(verify))
    # 同步附带 Go pan-engine Telegram 状态，方便前端统一展示双引擎
    go_st = None
    if svc.pan.alive:
        with contextlib.suppress(Exception):
            go_st = await asyncio.to_thread(svc.pan.call, "tgStatus", {}, 5.0)
    st["go_engine"] = go_st
    return st


@app.post("/api/tg/hub/risk-accept", dependencies=[Depends(auth.require_api)])
def tg_hub_risk_accept():
    return get_service().tg_hub.accept_risk()


_imports = {}


class ImportProgress:
    def __init__(self):
        self.stage = ""
        self.cancelled = False
        self.task = None

    def __call__(self, stage):
        if self.cancelled:
            raise ValueError("已取消导入")
        self.stage = stage


@app.get("/api/tg/hub/tdata/progress/{key}", dependencies=[Depends(auth.require_api)])
async def import_progress(key: str):
    return {"stage": getattr(_imports.get(key), "stage", "")}


@app.post("/api/tg/hub/tdata/inspect", dependencies=[Depends(auth.require_api)])
async def tg_hub_tdata_inspect(request: Request, job: str = ""):
    from .tdata_io import MAX_UPLOAD, capacity
    import uuid
    import zipfile

    key = job or uuid.uuid4().hex
    if not re.fullmatch("[a-f0-9]{32}", key) or key in _imports:
        raise HTTPException(409, "上传标识无效或重复")
    length = int(request.headers.get("content-length") or 0)
    if not 0 < length <= MAX_UPLOAD + 65536:
        raise HTTPException(413, "请提供长度，ZIP 上限 150 MiB")
    progress = _imports[key] = ImportProgress()
    try:
        capacity(length)
        # Starlette streams multipart into a SpooledTemporaryFile under TMPDIR.
        async with request.form(max_files=1, max_fields=1, max_part_size=4096) as form:
            file = form.get("file")
            if not hasattr(file, "file"):
                raise ValueError("缺少 tdata ZIP 文件")
            progress("检查 ZIP 目录")
            hub = get_service().tg_hub
            result = await asyncio.to_thread(hub.inspect_tdata_zip, file.file, form.get("passcode", ""), progress)
            if progress.cancelled or await request.is_disconnected():
                hub.cancel_tdata_import(result["import_id"])
                raise ValueError("已取消导入")
            return result
    except (zipfile.BadZipFile, NotImplementedError):
        raise HTTPException(400, "ZIP 损坏或压缩格式不支持")
    except ValueError as e:
        raise HTTPException(400, str(e))
    except OSError as e:
        raise HTTPException(507, "临时盘空间或 inode 不足" if e.errno == 28 else "临时文件读写失败")
    finally:
        _imports.pop(key, None)


@app.post("/api/tg/hub/tdata/confirm", dependencies=[Depends(auth.require_api)])
async def tg_hub_tdata_confirm(payload: TgTdataConfirmIn):
    if payload.import_id in _imports:
        raise HTTPException(409, "正在导入")
    progress = _imports[payload.import_id] = ImportProgress()
    try:
        progress.task = asyncio.create_task(get_service().tg_hub.confirm_tdata_import(
            payload.import_id,
            account_index=payload.account_index,
            mode=payload.mode,
            password_2fa=payload.password_2fa, progress=progress,
        ))
        return await asyncio.wait_for(progress.task, 120)
    except asyncio.CancelledError:
        raise HTTPException(409, "已取消导入")
    except asyncio.TimeoutError:
        raise HTTPException(504, "Telegram 账号检查超时，请检查代理")
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(400, f"导入 tdata 失败：{type(e).__name__}，请检查网络、授权和两步验证密码")
    finally:
        _imports.pop(payload.import_id, None)


@app.post("/api/tg/hub/tdata/cancel/{import_id}", dependencies=[Depends(auth.require_api)])
async def tg_hub_tdata_cancel(import_id: str):
    active = _imports.get(import_id)
    if active:
        active.cancelled = True
        if active.task:
            active.task.cancel()
    get_service().tg_hub.cancel_tdata_import(import_id)
    return {"ok": True}


@app.post("/api/tg/hub/login/qr/start", dependencies=[Depends(auth.require_api)])
async def tg_hub_qr_start(payload: TgHubQrStartIn | None = None):
    p = payload or TgHubQrStartIn()
    try:
        return await get_service().tg_hub.start_qr_login(
            custom_api_id=p.custom_api_id,
            custom_api_hash=p.custom_api_hash,
        )
    except Exception as e:
        raise HTTPException(400, str(e))


@app.post("/api/tg/hub/login/phone/send", dependencies=[Depends(auth.require_api)])
async def tg_hub_phone_send(payload: TgHubPhoneSendIn):
    try:
        return await get_service().tg_hub.send_phone_code(
            payload.phone,
            custom_api_id=payload.custom_api_id,
            custom_api_hash=payload.custom_api_hash,
        )
    except Exception as e:
        raise HTTPException(400, str(e))


@app.post("/api/tg/hub/login/phone/verify", dependencies=[Depends(auth.require_api)])
async def tg_hub_phone_verify(payload: TgHubCodeIn):
    try:
        return await get_service().tg_hub.verify_phone_code(payload.code)
    except Exception as e:
        raise HTTPException(400, str(e))


@app.post("/api/tg/hub/login/2fa", dependencies=[Depends(auth.require_api)])
async def tg_hub_2fa(payload: TgHub2faIn):
    try:
        return await get_service().tg_hub.verify_2fa_password(payload.password)
    except Exception as e:
        raise HTTPException(400, str(e))


@app.post("/api/tg/hub/login/cancel", dependencies=[Depends(auth.require_api)])
async def tg_hub_login_cancel():
    return await get_service().tg_hub.cancel_login()


@app.post("/api/tg/hub/logout", dependencies=[Depends(auth.require_api)])
async def tg_hub_logout(revoke: int = Query(default=1)):
    return await get_service().tg_hub.logout(revoke=bool(revoke))


@app.get("/api/tg/hub/session/backup")
def tg_hub_session_backup(user: dict = Depends(auth.get_current_user)):
    try:
        raw = get_service().tg_hub.export_encrypted_backup()
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    return Response(
        content=raw,
        media_type="application/octet-stream",
        headers={"Content-Disposition": "attachment; filename=umd_tg_hub_session.bin"},
    )


@app.post("/api/tg/hub/session/restore", dependencies=[Depends(auth.require_api)])
async def tg_hub_session_restore(file: UploadFile = File(...)):
    raw = await file.read()
    try:
        return await get_service().tg_hub.restore_encrypted_backup(raw)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/tg/hub/dialogs")
async def tg_hub_dialogs(limit: int = Query(default=100, ge=1, le=200), user: dict = Depends(auth.get_current_user)):
    try:
        items = await get_service().tg_hub.list_dialogs(limit=limit)
        return {"dialogs": items}
    except Exception as e:
        raise HTTPException(400, str(e))


@app.get("/api/tg/hub/messages")
async def tg_hub_messages(
    dialog_id: int = Query(...),
    limit: int = Query(default=40, ge=1, le=100),
    offset_id: int = Query(default=0, ge=0),
    media_only: int = Query(default=1),
    media_type: str = Query(default="all"),
    user: dict = Depends(auth.get_current_user),
):
    try:
        return await get_service().tg_hub.list_messages(
            dialog_id,
            limit=limit,
            offset_id=offset_id,
            media_only=bool(media_only),
            media_type=media_type,
        )
    except Exception as e:
        raise HTTPException(400, str(e))


@app.post("/api/tg/hub/download", dependencies=[Depends(auth.require_api)])
async def tg_hub_download(payload: TgHubDownloadIn):
    svc = get_service()
    created: list[dict[str, Any]] = []
    dedup_count = 0
    for it in payload.items:
        did = int(it.dialog_id)
        mid = int(it.msg_id)

        async def _runner(task: dict[str, Any], ce: asyncio.Event, pe: asyncio.Event, _did=did, _mid=mid):
            return await svc.tg_hub.download_message_media(
                _did, _mid, task, ce, pe, svc.tg_downloads.update_task
            )

        try:
            task, is_dup = svc.tg_downloads.enqueue(
                source="telethon",
                title=it.title or it.filename or f"消息 #{mid}",
                filename=it.filename or f"tg_{did}_{mid}",
                channel=payload.channel or str(did),
                url=f"tg://dialog/{did}/{mid}",
                dedup_key=f"tg:{did}:{mid}",
                out_dir=payload.out_dir,
                total_size=it.size,
                runner=_runner,
            )
            if is_dup:
                dedup_count += 1
            created.append(task)
        except ValueError as e:
            raise HTTPException(400, str(e))
    svc.integrations.media.bind_images(created)
    return {"tasks": created, "dedup_count": dedup_count}


# ---------------- Route D：公开频道免登录解析与下载 ----------------


@app.post("/api/tg/public/parse", dependencies=[Depends(auth.require_api)])
async def tg_public_parse(payload: TgPublicParseIn):
    svc = get_service()
    try:
        return await tg_public.fetch_public_channel(
            payload.url,
            before=payload.before,
            fallback_proxy=svc.settings.proxy or "",
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(400, str(e))


@app.post("/api/tg/public/download", dependencies=[Depends(auth.require_api)])
async def tg_public_download(payload: TgPublicDownloadIn):
    svc = get_service()
    created: list[dict[str, Any]] = []
    dedup_count = 0
    for idx, it in enumerate(payload.items):
        async def _runner(task: dict[str, Any], ce: asyncio.Event, pe: asyncio.Event):
            return await svc.tg_downloads.download_public_media(
                task, ce, pe, fallback_proxy=svc.settings.proxy or ""
            )

        try:
            task, is_dup = svc.tg_downloads.enqueue(
                source="public",
                title=it.title or it.filename or f"公开频道媒体 #{it.post_id or idx}",
                filename=it.filename or f"tg_pub_{it.post_id}_{idx}.mp4",
                channel=payload.channel or "TelegramPublic",
                url=it.url,
                dedup_key=f"tgpub:{it.url}",
                out_dir=payload.out_dir,
                runner=_runner,
            )
            if is_dup:
                dedup_count += 1
            created.append(task)
        except ValueError as e:
            raise HTTPException(400, str(e))
    svc.integrations.media.bind_images(created)
    return {"tasks": created, "dedup_count": dedup_count}


@app.get("/api/tg/tasks")
def tg_hub_list_tasks(user: dict = Depends(auth.get_current_user)):
    return {"tasks": get_service().tg_downloads.list_tasks()}


@app.post("/api/tg/tasks/{task_id}/{action}", dependencies=[Depends(auth.require_api)])
def tg_hub_control_task(task_id: str, action: str):
    mgr = get_service().tg_downloads
    try:
        if action == "pause":
            return {"task": mgr.pause(task_id)}
        if action == "resume":
            return {"task": mgr.resume(task_id)}
        if action == "cancel":
            return {"task": mgr.cancel(task_id)}
        if action == "remove":
            mgr.remove(task_id)
            return {"ok": True}
    except ValueError as e:
        raise HTTPException(400, str(e))
    raise HTTPException(400, f"不支持的操作：{action}")


# ---------------- Route C：官方 Telegram Desktop 隔离容器状态、目录同步与已认证反代 ----------------

_X_BROWSER_BASE = os.environ.get("UMD_X_BROWSER_URL", "http://umd-x-browser:6081").rstrip("/")


@app.get("/api/accounts/x/browser")
async def x_browser_ready(user: dict = Depends(auth.get_current_user)):
    try:
        async with httpx.AsyncClient(timeout=4, trust_env=False) as client:
            response = await client.get(f"{_X_BROWSER_BASE}/vnc.html")
            if response.is_success:
                return {"ready": True}
    except httpx.HTTPError:
        pass
    raise HTTPException(503, "专用浏览器未就绪，请稍后重试或使用文件导入。")


_TG_DESKTOP_BASE = os.environ.get("UMD_TG_DESKTOP_URL", "http://umd-tg-desktop:6080").rstrip("/")


@app.get("/api/tg/desktop/status")
async def tg_desktop_status(user: dict = Depends(auth.get_current_user)):
    svc = get_service()
    reachable = False
    http_code = 0
    err = ""
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            r = await client.get(f"{_TG_DESKTOP_BASE}/")
            http_code = r.status_code
            reachable = r.is_success
    except Exception as e:
        err = str(e)
    return {
        "reachable": reachable,
        "http_code": http_code,
        "error": err,
        "proxy_url": "/tg-desktop/",
        "sync": svc.tg_desktop_sync.status(),
    }


@app.post("/api/tg/desktop/sync", dependencies=[Depends(auth.require_api)])
async def tg_desktop_sync_now():
    return await asyncio.to_thread(get_service().tg_desktop_sync.scan_once, require_stability=False)


@app.get("/tg-desktop")
def tg_desktop_redirect(user: dict = Depends(auth.get_current_user)):
    return RedirectResponse(url="/tg-desktop/", status_code=302)


@app.websocket("/x-browser/{path:path}")
@app.websocket("/tg-desktop/{path:path}")
async def tg_desktop_ws_proxy(websocket: WebSocket, path: str):
    user = auth.verify_cookie_token(websocket.cookies.get(auth.SESSION_COOKIE, ""))
    origin = websocket.headers.get("origin", "")
    if not user or origin not in ("https://" + websocket.headers.get("host", ""), "http://" + websocket.headers.get("host", "")) or path != "websockify":
        await websocket.close(code=4401)
        return
    subprotocols = []
    proto_hdr = websocket.headers.get("sec-websocket-protocol")
    if proto_hdr:
        subprotocols = [p.strip() for p in proto_hdr.split(",") if p.strip()]
    chosen_proto = "binary" if "binary" in subprotocols else (subprotocols[0] if subprotocols else None)
    await websocket.accept(subprotocol=chosen_proto)
    base = _X_BROWSER_BASE if websocket.url.path.startswith("/x-browser/") else _TG_DESKTOP_BASE
    ws_base = base.replace("http://", "ws://", 1).replace("https://", "wss://", 1)
    qs = websocket.url.query
    upstream_url = f"{ws_base}/{path}" + (f"?{qs}" if qs else "")
    try:
        async with websockets.connect(
            upstream_url,
            subprotocols=[chosen_proto] if chosen_proto else None,
            max_size=None,
            ping_interval=20,
            ping_timeout=20,
        ) as up_ws:
            async def c2u():
                try:
                    while True:
                        msg = await websocket.receive()
                        if msg.get("type") == "websocket.disconnect":
                            break
                        if msg.get("bytes") is not None:
                            await up_ws.send(msg["bytes"])
                        elif msg.get("text") is not None:
                            await up_ws.send(msg["text"])
                except WebSocketDisconnect:
                    pass

            async def u2c():
                try:
                    async for data in up_ws:
                        if isinstance(data, bytes):
                            await websocket.send_bytes(data)
                        else:
                            await websocket.send_text(data)
                except Exception:
                    pass

            t1 = asyncio.create_task(c2u())
            t2 = asyncio.create_task(u2c())
            done, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
            for p in pending:
                p.cancel()
    except Exception:
        with contextlib.suppress(Exception):
            await websocket.close(code=1011)


@app.get("/x-browser/{path:path}")
@app.api_route("/tg-desktop/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"])
async def tg_desktop_http_proxy(path: str, request: Request, user: dict = Depends(auth.get_current_user)):
    qs = request.url.query
    base = _X_BROWSER_BASE if request.url.path.startswith("/x-browser/") else _TG_DESKTOP_BASE
    upstream_url = f"{base}/{path}" + (f"?{qs}" if qs else "")
    skip_req = {"host", "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers", "transfer-encoding", "upgrade", "cookie"}
    headers = {k: v for k, v in request.headers.items() if k.lower() not in skip_req}
    body = await request.body()
    try:
        resp = await request.app.state.remote_ui.request(request.method, upstream_url, headers=headers, content=body)
    except Exception as e:
        raise HTTPException(502, "远程画面服务不可达，请稍后重试")
    skip_resp = {"content-encoding", "content-length", "transfer-encoding", "connection", "keep-alive"}
    out_headers = {k: v for k, v in resp.headers.items() if k.lower() not in skip_resp}
    return Response(content=resp.content, status_code=resp.status_code, headers=out_headers)


# ---------------- 字体与前端 SPA 托管 ----------------

if FONTS_DIR.is_dir():
    app.mount("/fonts", StaticFiles(directory=FONTS_DIR), name="fonts")

if FRONTEND_DIST.is_dir():
    assets_dir = FRONTEND_DIST / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

    @app.get("/{full_path:path}")
    def spa(full_path: str):
        if full_path.startswith("api/"):
            return JSONResponse({"detail": "not found"}, status_code=404)
        if full_path:
            cand = (FRONTEND_DIST / full_path).resolve()
            with contextlib.suppress(ValueError):
                cand.relative_to(FRONTEND_DIST.resolve())
                if cand.is_file():
                    return FileResponse(cand)
        return FileResponse(FRONTEND_DIST / "index.html")
