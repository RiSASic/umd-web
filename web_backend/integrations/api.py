"""Public key-only control surface and separate session-only administration."""

import json
import re
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Security
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from .. import auth, storage
from ..service import get_service
from . import control
from .db import EVENTS, seal
from .service import folder, video_id
from .sinks import Failure, driver, path_join, validate

public = APIRouter(prefix="/api/v1")
admin = APIRouter(prefix="/api/integrations", dependencies=[Depends(auth.require_api)])


def hub():
    return get_service().integrations


def db():
    return hub().db


def guard(scope):
    def check(
        request: Request,
        bearer=Security(HTTPBearer(auto_error=False)),
        header=Security(APIKeyHeader(name="X-API-Key", auto_error=False)),
    ):
        if scope == "stats:read" and not any(
            k in request.headers for k in ("authorization", "x-api-key")
        ):
            auth.get_current_user(request)
            return
        scopes = db().authenticate(header or (bearer and bearer.credentials))
        if not scopes:
            raise HTTPException(401, "无效 API Key")
        if scope not in scopes:
            raise HTTPException(403, scope)
        return scopes

    return check


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Named(Model):
    name: str = Field(min_length=1, max_length=100)


class Key(Named):
    scopes: list[str]


class Limits(Model):
    concurrency: int = Field(2, ge=1, le=8)
    speed_limit_kbps: int = Field(0, ge=0, le=10000000)


class Target(Named):
    type: Literal["local", "webdav", "openlist"]
    base_url: str
    public_url: str = ""
    auth_mode: Literal["token", "password", "basic", "none"] = "none"
    credentials: dict[str, str] = Field(default_factory=dict)
    default_path: str = "/"
    max_concurrency: int = Field(1, ge=1, le=8)
    speed_limit_kbps: int = Field(0, ge=0, le=10000000)
    allow_lan: bool = False
    as_task: bool = True
    mode: Literal["copy", "hardlink", "move"] = "copy"


class Rule(Named):
    target_id: int
    priority: int = 100
    match_partition_id: int | None = None
    match_site: str = ""
    match_ext: str = ""
    path_template: str = "{partition}"
    local_policy: Literal["keep", "staging_only", "delete_after_verify"] = "keep"
    conflict_policy: Literal["skip", "rename_suffix", "overwrite"] = "skip"


class Action(Named):
    events: list[str]
    match_partition_id: int | None = None
    method: Literal["GET", "POST", "PUT"] = "POST"
    url: str
    headers: dict[str, str] = Field(default_factory=dict)
    body_template: dict | list | None = None
    timeout_sec: int = Field(10, ge=1, le=60)
    allow_lan: bool = False


class Link(Model):
    url: str = Field(max_length=8192)


class Archive(Model):
    target_id: int | None = Field(None, ge=1)
    rule_id: int | None = Field(None, ge=1)


class Task(Link, Archive):
    url: str = Field("", max_length=8192)
    delegate: bool | None = None
    downloader_id: int | None = Field(None, ge=1)
    category: str = ""
    tags: str = ""
    save_path: str = ""
    title: str = ""
    torrent_base64: str = Field("", max_length=14000000)
    quality: str = Field("default", pattern=r"^(default|best|audio|\d{2,4}p)$")
    audio_only: bool = False
    partition_id: int | None = Field(None, ge=1)


class Dir(Model):
    path: str = "/"


class Ids(Model):
    ids: list[int] = Field(max_length=1000)


class Toggle(Model):
    enabled: bool


def require(ok, msg="参数不正确"):
    if not ok:
        raise HTTPException(400, msg)


def target_row(tid):
    row = db().one("SELECT * FROM archive_targets WHERE id=?", tid)
    require(row, "目标不存在")
    return row


def choice(p):
    require(not (p.target_id and p.rule_id))
    if p.target_id:
        require(target_row(p.target_id)["enabled"])
    if p.rule_id:
        require(
            db().one(
                "SELECT 1 FROM archive_rules r JOIN archive_targets a ON a.id=r.target_id WHERE r.id=? AND r.enabled AND a.enabled",
                p.rule_id,
            )
        )


@admin.get("/config")
def config():
    return dict(
        keys=db().rows(
            "SELECT id,name,key_prefix,scopes_json,last_used_at,enabled,created_at FROM api_keys"
        ),
        targets=db().rows(
            "SELECT id,name,type,base_url,public_url,auth_mode,default_path,max_concurrency,speed_limit_kbps,options_json,enabled FROM archive_targets"
        ),
        rules=db().rows("SELECT * FROM archive_rules ORDER BY priority"),
        actions=db().rows(
            "SELECT id,name,events_json,method,match_partition_id,enabled,last_status,last_error,last_triggered_at FROM webhook_actions"
        ),
        limits=db().one("SELECT concurrency,speed_limit_kbps FROM integration_limits"),
        deliveries=db().rows(
            "SELECT id,action_id,event,status,attempts,error,created_at FROM action_deliveries ORDER BY id DESC LIMIT 50"
        ),
    )


@admin.post("/keys")
def issue(p: Key):
    try:
        return JSONResponse(
            db().issue(p.name, p.scopes), headers={"Cache-Control": "no-store"}
        )
    except ValueError:
        raise HTTPException(400, "权限无效")


@admin.delete("/keys/{kid}")
def revoke(kid: int):
    return {"revoked": db().run("UPDATE api_keys SET enabled=0 WHERE id=?", kid)}


@admin.post("/limits")
def limits(p: Limits):
    return db().save("integration_limits", p.model_dump(), 1)


@admin.post("/targets")
def target(p: Target, id: int | None = None):
    if p.public_url:
        require(not validate(p.public_url).query)
    if p.type == "local":
        require(p.auth_mode == "none")
        try:
            storage.resolve_authorized_path(p.base_url)
        except ValueError:
            raise Failure("请选择授权目录")
    else:
        require(not validate(p.base_url).query)
        require(
            p.auth_mode
            in (
                ("token", "password")
                if p.type == "openlist"
                else ("none", "basic", "token")
            )
        )
        for k in {
            "token": ["token"],
            "basic": ["username", "password"],
            "password": ["username", "password"],
            "none": [],
        }[p.auth_mode]:
            require(p.credentials.get(k), "请填写凭据")
    require(not any("\r" in v or "\n" in v for v in p.credentials.values()))
    path_join(p.default_path)
    now = time.time()
    row = p.model_dump(exclude={"credentials", "allow_lan", "as_task", "mode"})
    row.update(
        options_json=json.dumps(
            dict(allow_lan=p.allow_lan, as_task=p.as_task, mode=p.mode)
        ),
        credential_ref=seal(p.credentials),
        updated_at=now,
    )
    if id is None:
        row.update(created_at=now, enabled=1)
    else:
        old = target_row(id)
        require(
            old["type"] == p.type and old["base_url"] == p.base_url,
            "更换地址请新建节点",
        )
    return db().save("archive_targets", row, id)


@admin.post("/rules")
def rule(p: Rule, id: int | None = None):
    if id is not None:
        require(db().one("SELECT 1 FROM archive_rules WHERE id=?", id))
    a = target_row(p.target_id)
    if a["type"] == "local" and json.loads(a["options_json"])["mode"] == "move":
        require(p.local_policy == "delete_after_verify", "移动必须显式选择校验后删除")
    require(
        set(re.findall(r"{([^{}]+)}", p.path_template))
        <= {"site", "title", "artist", "album", "partition", "YYYY-MM"}
    )
    folder(p.path_template, {})
    return db().save("archive_rules", dict(p.model_dump(), enabled=1), id)


@admin.post("/actions")
def action(p: Action, id: int | None = None):
    if id is not None:
        require(db().one("SELECT 1 FROM webhook_actions WHERE id=?", id))
    validate(p.url)
    require(p.events and set(p.events) <= set(EVENTS))
    for k, v in p.headers.items():
        require(
            re.fullmatch("[A-Za-z0-9_-]+", k)
            and k.lower()
            not in (
                "host",
                "content-length",
                "transfer-encoding",
                "connection",
                "proxy-authorization",
            )
            and not re.search(r"[\x00-\x1f]", v)
        )
    secret = seal(dict(url=p.url, headers=p.headers, body=p.body_template))
    return db().save(
        "webhook_actions",
        dict(
            name=p.name,
            events_json=json.dumps(p.events),
            match_partition_id=p.match_partition_id,
            method=p.method,
            url="",
            headers_ref=secret,
            body_template="",
            timeout_sec=p.timeout_sec,
            allow_lan=p.allow_lan,
            enabled=1,
        ),
        id,
    )


@admin.post("/toggle/{kind}/{ident}")
def toggle(kind: Literal["targets", "rules", "actions"], ident: int, p: Toggle):
    table = {
        "targets": "archive_targets",
        "rules": "archive_rules",
        "actions": "webhook_actions",
    }[kind]
    require(db().one(f"SELECT 1 FROM {table} WHERE id=?", ident))
    return db().save(table, dict(enabled=p.enabled), ident)


@admin.post("/targets/{tid}/{op}")
def directory(tid: int, op: Literal["test", "browse", "mkdir"], p: Dir):
    row = target_row(tid)
    require(row["enabled"])
    try:
        sink = driver(row)
        path = path_join(p.path)
        if op == "mkdir":
            sink.mkdir(path)
        return dict(path=path, folders=sink.browse(path))
    except Failure:
        raise
    except Exception:
        raise Failure("连接失败，请检查目录、网络与凭据")


JOB_SQL = """SELECT j.id,download_task_id,history_id,target_id,a.name target,a.type,remote_path,file_size,uploaded_bytes,status,retry_count,error_msg,j.public_url,j.updated_at
FROM archive_jobs j JOIN archive_targets a ON a.id=j.target_id """


@admin.get("/jobs")
def jobs():
    return db().rows(JOB_SQL + "ORDER BY j.id DESC LIMIT 500")


@admin.post("/history")
def history(p: Ids):
    return db().rows(
        JOB_SQL
        + "WHERE history_id IN ("
        + ",".join("?" for _ in p.ids)
        + ") ORDER BY j.id",
        *p.ids,
    )


@admin.post("/retry")
def retry(p: Ids):
    result = []
    for i in p.ids:
        try:
            result.append(hub().retry(i))
        except Failure:
            continue
    return result


@admin.post("/history/{hid}/archive")
def archive_history(hid: int, p: Archive):
    choice(p)
    return hub().archive(hub().task("h-" + str(hid)), p.target_id, p.rule_id)


@public.get("/openapi.json", include_in_schema=False)
def schema():
    return get_openapi(title="UMD-Web", version="0.2.0", routes=public.routes)


class Summary(Model):
    downloading: int
    queued: int
    completed_today: int
    failed: int
    speed_bps: int
    archive_pending: int
    archive_uploading: int
    archive_failed: int
    disk_free_bytes: int
    postprocess_running: int
    postprocess_failed: int


@public.get("/stats/summary", summary="stats:read or admin session")
def stats(_=Depends(guard("stats:read"))) -> Summary:
    return hub().summary()


class Parsed(Model):
    title: str | None
    platform: str | None
    uploader: str | None
    duration: float | None
    options: list[dict]


class Submitted(Model):
    id: str
    status: str


class Archived(Model):
    job_id: int


class Snapshot(Model):
    id: str
    title: str | None
    site: str | None
    status: str
    progress: float | None
    speed_bps: float | None
    history_id: int | None
    partition_id: int | None
    archives: list[dict]


class Page(Model):
    items: list[Snapshot]


@public.post("/parse", summary="tasks:write")
def parse(p: Link, _=Depends(guard("tasks:write"))) -> Parsed:
    _, v = control.resolve(get_service(), p.url)
    return {
        k: v.get(k) for k in ("title", "platform", "uploader", "duration", "options")
    }


@public.post(
    "/tasks",
    status_code=202,
    summary="tasks:write, explicit routing also requires archive:write",
)
def submit(p: Task, scopes=Depends(guard("tasks:write"))) -> Submitted:
    if (p.target_id or p.rule_id) and "archive:write" not in scopes:
        raise HTTPException(403, "archive:write")
    choice(p)
    if p.delegate is not False and (
        p.delegate
        or p.downloader_id
        or p.torrent_base64
        or p.url.lower().startswith("magnet:")
        or p.url.split("?")[0].lower().endswith(".torrent")
    ):
        from ..postprocess.nodes import delegate

        payload = p.model_dump(
            include={
                "url",
                "downloader_id",
                "title",
                "category",
                "save_path",
                "tags",
                "torrent_base64",
            }
        )
        result = delegate(hub(), payload, optional=not (p.delegate or p.downloader_id))
        if result:
            return dict(id=f"delegated-{result['id']}", status="submitted")
    require(p.url and not p.torrent_base64, "未选择可用下载器")
    if p.target_id:
        a = target_row(p.target_id)
        require(
            a["type"] != "local" or json.loads(a["options_json"])["mode"] != "move",
            "移动目标须指定规则",
        )
    if p.partition_id:
        require(
            db().one("SELECT 1 FROM sections WHERE id=?", p.partition_id), "分区不存在"
        )
    svc = get_service()
    ctx = p.model_dump(include={"partition_id", "target_id", "rule_id"})
    t = control.submit(svc, p.url, p.quality, p.audio_only, ctx)
    return dict(id=video_id(svc.get_video_task(t["id"])), status=t["status"])


def view(t):
    return dict(
        **{
            k: t.get(k)
            for k in (
                "id",
                "title",
                "site",
                "status",
                "progress",
                "speed_bps",
                "history_id",
                "partition_id",
            )
        },
        archives=db().rows(JOB_SQL + "WHERE download_task_id=?", t["id"]),
    )


@public.get("/tasks", summary="tasks:read")
def tasks(limit: int = 50, offset: int = 0, _=Depends(guard("tasks:read"))) -> Page:
    require(1 <= limit <= 200 and 0 <= offset <= 100000)
    live = {t["id"]: t for t in hub().live()}
    rows = db().rows(
        """SELECT id,title,site,status,history_id,partition_id,updated_at FROM integration_tasks
        UNION ALL SELECT 'h-'||d.id,d.title,d.platform,'done',d.id,d.section_id,d.ts FROM downloads d
        WHERE NOT EXISTS (SELECT 1 FROM integration_tasks i WHERE i.history_id=d.id)
        ORDER BY updated_at DESC LIMIT ?""",
        offset + limit,
    )
    for t in rows:
        if t["id"] not in live:
            live[t["id"]] = t
        else:
            live[t["id"]] = {**t, **live[t["id"]]}
    return {"items": [view(t) for t in list(live.values())[offset : offset + limit]]}


@public.get("/tasks/{id}", summary="tasks:read")
def task(id: str, _=Depends(guard("tasks:read"))) -> Snapshot:
    if id.startswith("delegated-") and id[10:].isdigit():
        row = db().one("SELECT title,status FROM delegated_tasks WHERE id=?", id[10:])
        if not row:
            raise HTTPException(404, "委托不存在")
        return view(dict(row, id=id, site="delegated"))
    item = hub().task(id) or {}
    item.update(next((t for t in hub().live() if t["id"] == id), {}))
    if not item:
        raise HTTPException(404, "任务不存在")
    return view(item)


@public.post("/tasks/{id}/archive", status_code=202, summary="archive:write")
def archive(
    id: str, p: Archive = Archive(), _=Depends(guard("archive:write"))
) -> Archived:
    choice(p)
    return {"job_id": hub().archive(hub().task(id), p.target_id, p.rule_id)}


def install(app):
    from fastapi.exception_handlers import request_validation_exception_handler
    from fastapi.exceptions import RequestValidationError

    @app.exception_handler(RequestValidationError)
    async def redacted_validation(request, exc):
        if request.url.path.startswith(("/api/integrations/", "/api/v1/")):
            return JSONResponse(
                {"detail": "请求参数格式错误，请核对字段和取值范围"}, status_code=422
            )
        return await request_validation_exception_handler(request, exc)

    @app.exception_handler(Failure)
    async def failure(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    if not any(r.path == "/api/v1/media/jobs" for r in public.routes):
        from ..postprocess.api import install as install_media

        install_media(admin, public, guard, hub)
    app.include_router(public)
    app.include_router(admin)
