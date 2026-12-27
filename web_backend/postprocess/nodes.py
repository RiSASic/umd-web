"""External processors and BT delegation over the integration HTTP transport."""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from http.client import HTTPException as HTTPError
from http.cookies import SimpleCookie
from typing import Literal
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from fastapi import Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..integrations.db import seal, unseal
from ..integrations.sinks import Failure, path_join, request, validate


class Node(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    base_url: str = Field(max_length=2048)
    allow_private_net: bool = False
    enabled: bool = True


class Processor(Node):
    auth_header: dict[str, str] = Field(default_factory=dict)
    callback_mode: Literal["webhook_callback", "polling"] = "polling"
    presets_json: list[str] = Field(default_factory=list)
    allowed_exts_json: list[str] = Field(default_factory=list)
    output_subdir: str = ""
    timeout_sec: int = Field(3600, ge=1, le=604800)


class Downloader(Node):
    type: Literal["qbittorrent", "aria2"]
    credentials: dict[str, str] = Field(default_factory=dict)
    default_category: str = ""
    default_save_path: str = ""
    default_tags: str = ""
    is_default_bt: bool = False


class Delegation(BaseModel):
    url: str = Field("", max_length=8192)
    torrent_base64: str = Field("", max_length=16 * 1024 * 1024)
    title: str = Field("", max_length=512)
    downloader_id: int | None = Field(None, ge=1)
    category: str = Field("", max_length=255)
    save_path: str = Field("", max_length=2048)
    tags: str = Field("", max_length=512)


class Report(BaseModel):
    status: Literal["queued", "running", "completed", "failed"]
    progress: int = Field(0, ge=0, le=100)
    output_files: list[str] = Field(default_factory=list, max_length=1000)
    callback_token: str = Field("", max_length=256)


TABLES = {"processors": "external_processors", "downloaders": "external_downloaders"}


def _node(db, kind, ident):
    row = db.one(f"SELECT * FROM {TABLES[kind]} WHERE id=?", ident)
    if not row:
        raise Failure("节点不存在")
    return row


def _save(db, payload, ident):
    data = payload.model_dump()
    worker = isinstance(payload, Processor)
    kind = "processors" if worker else "downloaders"
    table = TABLES[kind]
    url = data["base_url"] = data["base_url"].strip().rstrip("/")
    if validate(url).query:
        raise Failure("节点地址不允许查询参数")
    secret = data.pop("auth_header" if worker else "credentials")
    key = "auth_header_ref" if worker else "credential_ref"
    if worker:
        for k, v in secret.items():
            if (
                not re.fullmatch(r"[a-zA-Z0-9_-]+", k)
                or k.lower()
                in {
                    "host",
                    "content-length",
                    "transfer-encoding",
                    "connection",
                    "content-type",
                }
                or not re.fullmatch(r"[ -~]+", v)
            ):
                raise Failure("鉴权头无效")
        if data["output_subdir"]:
            data["output_subdir"] = path_join(data["output_subdir"]).lstrip("/")
        for name in ("presets_json", "allowed_exts_json"):
            data[name] = json.dumps([v.strip() for v in data[name] if v.strip()])
    data["updated_at"] = time.time()
    with db.tx() as conn:
        if ident is None:
            data["created_at"] = data["updated_at"]
        else:
            old = conn.execute(f"SELECT * FROM {table} WHERE id=?", (ident,)).fetchone()
            if not old:
                raise Failure("节点不存在")
            changed = old["base_url"] != url or (
                not worker and old["type"] != data["type"]
            )
            if changed and not secret and unseal(old[key]):
                raise Failure("变更地址或类型时需要重新输入鉴权信息")
            if not changed and not worker and secret:
                secret = {**unseal(old[key]), **secret}
        if ident is None or secret:
            data[key] = seal(secret)
        if data.get("is_default_bt"):
            if not data["enabled"]:
                raise Failure("默认下载器必须启用")
            conn.execute(
                "UPDATE external_downloaders SET is_default_bt=0 WHERE is_default_bt=1"
            )
        if ident is None:
            ident = conn.execute(
                f"INSERT INTO {table} ({','.join(data)}) VALUES ({','.join('?' for _ in data)})",
                tuple(data.values()),
            ).lastrowid
        else:
            conn.execute(
                f"UPDATE {table} SET {','.join(k + '=?' for k in data)} WHERE id=?",
                (*data.values(), ident),
            )
    return {"id": ident}


def _call(node, path, headers=None, body=None, timeout=30):
    try:
        status, response_headers, raw = request(
            "GET" if body is None else "POST",
            node["base_url"] + path,
            headers or {},
            body,
            lan=node["allow_private_net"],
            timeout=timeout,
        )
    except (OSError, HTTPError, ValueError):
        raise Failure("连接节点失败") from None
    if not 200 <= status < 300:
        raise Failure(f"节点返回 HTTP {status}")
    return response_headers, raw


def _json(raw):
    try:
        value = json.loads(raw)
        if isinstance(value, dict):
            return value
    except (ValueError, RecursionError):
        pass
    raise Failure("节点返回无效 JSON")


def _qb(node, fields=None, torrent=None):
    credentials = unseal(node["credential_ref"])
    origin = urlsplit(node["base_url"])
    headers = {
        "Origin": f"{origin.scheme}://{origin.netloc}",
        "Content-Type": "application/x-www-form-urlencoded",
    }
    body = urlencode(
        {k: credentials.get(k, "") for k in ("username", "password")}
    ).encode()
    response, raw = _call(node, "/api/v2/auth/login", headers, body)
    cookie = SimpleCookie()
    cookie.load(response.get("Set-Cookie", ""))
    if raw.strip() != b"Ok." or "SID" not in cookie:
        raise Failure("qBittorrent 登录失败")
    headers["Cookie"] = "SID=" + cookie["SID"].coded_value
    if fields is None:
        return sorted(_json(_call(node, "/api/v2/torrents/categories", headers)[1]))
    if torrent:
        # Only use httpx to encode multipart. All network traffic goes through _call.
        req = httpx.Request(
            "POST",
            node["base_url"],
            data=fields,
            files={"torrents": ("upload.torrent", torrent, "application/x-bittorrent")},
        )
        headers["Content-Type"] = req.headers["Content-Type"]
        body = req.read()
    else:
        body = urlencode(fields).encode()
    _, raw = _call(node, "/api/v2/torrents/add", headers, body)
    if raw.strip() != b"Ok.":
        raise Failure("qBittorrent 拒绝提交")
    return ""  # WebUI v2 does not provide a remote ID.


def _aria(node, method, *args):
    token = unseal(node["credential_ref"]).get("token", "")
    params = (["token:" + token] if token else []) + list(args)
    body = json.dumps(
        {"jsonrpc": "2.0", "id": "umd", "method": "aria2." + method, "params": params}
    ).encode()
    path = "" if node["base_url"].endswith("/jsonrpc") else "/jsonrpc"
    data = _json(_call(node, path, {"Content-Type": "application/json"}, body)[1])
    result = data.get("result")
    if data.get("error") or not result:
        raise Failure("Aria2 RPC 调用失败")
    if method == "getVersion":
        return []
    if not isinstance(result, str) or not re.fullmatch("[A-Za-z0-9_-]{1,128}", result):
        raise Failure("Aria2 未返回有效 GID")
    return result


def delegate(hub, payload, optional=True):
    """Return None only when the caller should continue through the local engine."""
    if optional and payload.get("delegate") is False:
        return None
    try:
        p = Delegation.model_validate(payload)
        url = p.url.strip()
        parsed = urlsplit(url)
    except ValueError:
        raise Failure("委托参数无效") from None
    magnet = parsed.scheme == "magnet"
    torrent_url = parsed.scheme in ("http", "https") and parsed.path.lower().endswith(
        ".torrent"
    )
    explicit = p.downloader_id or payload.get("delegate") or not optional
    if not (magnet or torrent_url or p.torrent_base64):
        if explicit:
            raise Failure("请提交磁力链接、种子 URL 或种子文件")
        return None
    if p.downloader_id:
        node = _node(hub.db, "downloaders", p.downloader_id)
    else:
        node = hub.db.one(
            "SELECT * FROM external_downloaders WHERE enabled AND is_default_bt"
        )
    if not node or not node["enabled"]:
        if optional and not explicit:
            return None
        raise Failure("没有可用的默认下载器或指定节点已禁用")
    torrent = None
    if p.torrent_base64:
        try:
            torrent = base64.b64decode(p.torrent_base64, validate=True)
        except ValueError:
            raise Failure("种子编码无效") from None
        if (
            url
            or not torrent.startswith(b"d")
            or not torrent.endswith(b"e")
            or b"4:info" not in torrent
        ):
            raise Failure("种子文件无效或重复指定来源")
        source = "file.torrent"
    elif magnet:
        xt = next(
            (
                s
                for s in parse_qs(parsed.query).get("xt", [])
                if re.fullmatch("urn:bt(?:ih|mh):[0-9a-z]{32,128}", s, re.IGNORECASE)
            ),
            None,
        )
        if not xt:
            raise Failure("磁力链接缺少有效哈希")
        source = "magnet:?xt=" + xt
    else:
        validate(url)
        source = parsed._replace(query="", fragment="").geturl()
    category = p.category or node["default_category"]
    path = p.save_path or node["default_save_path"]
    data = {
        "downloader_id": node["id"],
        "source_url": source,
        "title": p.title or source[:256],
        "category": category,
        "save_path": path,
        "remote_ref": "",
        "status": "submitting",
        "error_msg": "",
        "created_at": time.time(),
    }
    ident = hub.db.save("delegated_tasks", data)
    try:
        if node["type"] == "qbittorrent":
            fields = {
                "category": category,
                "tags": p.tags or node["default_tags"],
                "savepath": path,
            }
            if not torrent:
                fields["urls"] = url
            ref = _qb(node, {k: v for k, v in fields.items() if v}, torrent)
        else:
            options = {"dir": path} if path else {}
            ref = (
                _aria(node, "addTorrent", p.torrent_base64, [], options)
                if torrent
                else _aria(node, "addUri", [url], options)
            )
    except Exception as exc:  # noqa: BLE001 - persist failure without exposing credentials
        msg = str(exc) if isinstance(exc, Failure) else "下载器提交失败"
        hub.db.save("delegated_tasks", {"status": "failed", "error_msg": msg}, ident)
        raise Failure(msg) from None
    hub.db.save("delegated_tasks", {"status": "submitted", "remote_ref": ref}, ident)
    data.update(status="submitted", remote_ref=ref, id=ident)
    hub.emit("delegation.submitted", dict(task_id=f"delegated-{ident}", **data))
    return data


class _Mailbox:
    """Keep only the latest report. A final report makes the token single-use."""

    def __init__(self):
        self.event = threading.Event()
        self.report = None


_lock = threading.Lock()
_pending = {}


def _accept(db, job_id, report, authorization):
    token = authorization.removeprefix("Bearer ") or report.callback_token
    row = db.one(
        "SELECT callback_token_hash FROM media_jobs WHERE id=? AND status='running'",
        job_id,
    )
    digest = hashlib.sha256(token.encode()).hexdigest()
    if not row or not hmac.compare_digest(row["callback_token_hash"] or "", digest):
        raise HTTPException(401, "回调凭据无效")
    with _lock:
        box = _pending.get((db.path, job_id))
        if not box or (box.report and box.report.status in ("completed", "failed")):
            raise HTTPException(409, "任务不接受回调")
        report.callback_token = ""
        box.report = report
        box.event.set()
    return {"ok": True}


def _outputs(root, names):
    if not names:
        raise Failure("外部任务未返回产物")
    files = []
    for name in names:
        path = root / name
        try:
            resolved = path.resolve(strict=True)
            if (
                not resolved.is_relative_to(root)
                or path != resolved
                or not resolved.is_file()
                or resolved.stat().st_nlink != 1
                or not resolved.stat().st_size
                or resolved in files
            ):
                raise Failure("产物越界、重复或无效")
        except (OSError, ValueError, RuntimeError):
            raise Failure("无法校验产物路径") from None
        files.append(resolved)
    return files


def run(hub, job, paths, params, meta, temp, progress, cancelled):
    db = hub.db
    ident = job["id"]
    node = _node(db, "processors", params.get("processor_id") or job["processor_id"])
    preset = params.get("preset", "")
    allowed = {x.lower().lstrip(".") for x in json.loads(node["allowed_exts_json"])}
    presets = json.loads(node["presets_json"])
    if not node["enabled"] or (presets and preset not in presets):
        raise Failure("处理器禁用或预设无效")
    if allowed and any(p.suffix.lower().lstrip(".") not in allowed for p in paths):
        raise Failure("处理器不支持该扩展名")
    headers = unseal(node["auth_header_ref"])
    directory = temp / node["output_subdir"]
    directory.mkdir(parents=True, exist_ok=True)
    root = directory.resolve(strict=True)
    if not root.is_relative_to(temp.resolve(strict=True)):
        raise Failure("处理器目录越界")
    callback = os.getenv("UMD_CALLBACK_BASE_URL") or "http://127.0.0.1:" + os.getenv(
        "UMD_PORT", "8090"
    )
    callback = callback.rstrip("/") + "/api/v1/processors/callback/" + ident
    validate(callback)
    webhook = node["callback_mode"] == "webhook_callback"
    token = secrets.token_urlsafe(32)
    # Never forward raw history fields (e.g. signed source URLs or nested extractor data).
    files = []
    ids = json.loads(job.get("input_ids_json") or "[]")
    for index, path in enumerate(paths):
        row = (
            meta
            if not index
            else db.one("SELECT * FROM downloads WHERE id=?", ids[index])
        )
        fields = (
            "id",
            "title",
            "custom_title",
            "platform",
            "section_id",
            "ts",
            "duration",
            "author",
        )
        metadata = {k: row[k] for k in fields if row and k in row}
        files.append(
            {"path": str(path), "size": path.stat().st_size, "metadata": metadata}
        )
    body = json.dumps(
        {
            "job_id": ident,
            "preset": preset,
            "input_files": files,
            "output_dir": str(root),
            "callback_url": callback,
            "callback_token": token,
        }
    ).encode()
    key = (db.path, ident)
    box = _Mailbox()
    if webhook:
        db.save(
            "media_jobs",
            {"callback_token_hash": hashlib.sha256(token.encode()).hexdigest()},
            ident,
        )
        with _lock:
            _pending[key] = box
    deadline = time.monotonic() + node["timeout_sec"]

    def remaining():
        left = deadline - time.monotonic()
        if left <= 0:
            raise Failure("外部处理器超时")
        if cancelled():
            raise Failure("任务已取消")
        return min(30, left)

    try:
        response = _json(
            _call(
                node,
                "/jobs",
                {**headers, "Content-Type": "application/json"},
                body,
                remaining(),
            )[1]
        )
        remote = str(response.get("remote_job_id") or "")
        if not re.fullmatch(r"[\w-]{1,256}", remote, re.ASCII):
            raise Failure("外部处理器未返回有效任务 ID")
        db.save("media_jobs", {"remote_job_id": remote}, ident)
        while True:
            if webhook:
                if not box.event.wait(min(0.5, remaining())):
                    continue
                with _lock:
                    box.event.clear()
                    report = box.report
            else:
                raw = _call(node, "/jobs/" + remote, headers, timeout=remaining())[1]
                try:
                    report = Report.model_validate(_json(raw))
                except ValidationError:
                    raise Failure("无效的处理进度") from None
            remaining()
            if report.status == "failed":
                raise Failure("外部处理器报告失败")
            if report.status == "completed":
                return _outputs(root, report.output_files)
            progress(min(99, report.progress))
            if not webhook:
                for _ in range(8):
                    time.sleep(min(0.25, remaining()))
    finally:
        if webhook:
            with _lock:
                _pending.pop(key, None)
            db.save("media_jobs", {"callback_token_hash": None}, ident)


def install(admin, public, guard, hub):
    if any(r.path.endswith("/processors/callback/{job_id}") for r in public.routes):
        return

    @admin.get("/nodes")
    def list_nodes():
        db = hub().db
        processors = db.rows("SELECT * FROM external_processors ORDER BY id")
        downloaders = db.rows("SELECT * FROM external_downloaders ORDER BY id")
        for row in processors:
            del row["auth_header_ref"]
            for field in ("presets_json", "allowed_exts_json"):
                row[field] = json.loads(row[field])
        for row in downloaders:
            del row["credential_ref"]
        return {
            "processors": processors,
            "downloaders": downloaders,
            "delegated_tasks": db.rows(
                "SELECT * FROM delegated_tasks ORDER BY id DESC LIMIT 100"
            ),
        }

    @admin.post("/processors")
    def processor(p: Processor, id: int | None = None):
        return _save(hub().db, p, id)

    @admin.post("/downloaders")
    def downloader(p: Downloader, id: int | None = None):
        return _save(hub().db, p, id)

    @admin.post("/processors/{id}/test")
    def test_processor(id: int):
        node = _node(hub().db, "processors", id)
        _call(
            node,
            "/health",
            unseal(node["auth_header_ref"]),
            timeout=min(15, node["timeout_sec"]),
        )
        return {"ok": True, "categories": []}

    @admin.post("/downloaders/{id}/test")
    def test_downloader(id: int):
        node = _node(hub().db, "downloaders", id)
        categories = (
            _qb(node) if node["type"] == "qbittorrent" else _aria(node, "getVersion")
        )
        return {"ok": True, "categories": categories}

    @admin.delete("/processors/{id}")
    def delete_processor(id: int):
        db = hub().db
        if db.one("SELECT 1 FROM postprocess_rules WHERE processor_id=?", id):
            raise Failure("请先移除引用该处理器的规则")
        return {"deleted": db.run("DELETE FROM external_processors WHERE id=?", id)}

    @admin.delete("/downloaders/{id}")
    def delete_downloader(id: int):
        return {
            "deleted": hub().db.run("DELETE FROM external_downloaders WHERE id=?", id)
        }

    @public.post("/processors/callback/{job_id}", summary="Worker callback token")
    def callback(job_id: str, report: Report, authorization: str = Header("")):
        return _accept(hub().db, job_id, report, authorization)

    @public.post(
        "/delegate", dependencies=[Depends(guard("tasks:write"))], summary="tasks:write"
    )
    @admin.post("/delegate")
    def submit(p: Delegation):
        return delegate(hub(), p.model_dump(), optional=False)
