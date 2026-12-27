"""Shared handlers with separate administrator and scoped API key dependencies."""

from typing import Literal
from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, PositiveInt
from ..integrations.sinks import Failure
from . import media, nodes


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Inputs(Model):
    input_ids: list[PositiveInt] = Field(min_length=1, max_length=100)


class Video(Inputs):
    filename: str = Field("", max_length=180, pattern=r"^[^/\\\x00-\x1f]*$")
    partition_id: PositiveInt | None = None
    auto_archive: bool = True
    crf: int = Field(20, ge=0, le=51)
    preset: Literal[
        "ultrafast",
        "superfast",
        "veryfast",
        "faster",
        "fast",
        "medium",
        "slow",
        "slower",
        "veryslow",
    ] = "fast"


class Merge(Video):
    reencode: bool = False
    delete_sources: bool = False


class Trim(Video):
    start_sec: float = Field(0, ge=0)
    end_sec: float = Field(gt=0)
    precise: bool = False


class Process(Model):
    job_type: Literal["sidecar_nfo", "sidecar_cbz", "sidecar_text", "external_worker"]
    input_ids: list[PositiveInt] = Field(default_factory=list, max_length=500)
    processor_id: PositiveInt | None = None
    preset: str = Field("", max_length=160)
    comic_info: bool = True
    text_format: Literal["md", "txt"] = "md"
    auto_archive: bool = True


class Rule(Model):
    name: str = Field(min_length=1, max_length=100)
    priority: int = 100
    match_partition_id: PositiveInt | None = None
    match_site: str = ""
    match_ext: str = ""
    enable_nfo: bool = False
    enable_cbz: bool = False
    enable_text_export: bool = False
    processor_id: PositiveInt | None = None
    processor_preset: str = ""
    include_sidecars_in_archive: bool = False
    enabled: bool = True


class Job(Model):
    id: str
    job_type: str
    input_ids_json: str
    processor_id: int | None
    remote_job_id: str | None
    progress: int
    status: str
    output_task_ids_json: str
    output_files_json: str
    error_msg: str
    created_at: float
    updated_at: float
    finished_at: float | None


class Limits(Model):
    max_concurrency: int = Field(ge=1, le=4)


def install(admin, public, guard, hub):
    nodes.install(admin, public, guard, hub)

    @admin.get("/postprocess")
    def config():
        db = hub().db
        return dict(
            rules=db.rows("SELECT * FROM postprocess_rules ORDER BY priority,id"),
            **db.one("SELECT max_concurrency FROM media_limits"),
        )

    @admin.post("/postprocess/limits")
    def limits(p: Limits):
        return hub().db.save("media_limits", p.model_dump(), 1)

    @admin.post("/postprocess/rules")
    def rule(p: Rule, id: int | None = None):
        db = hub().db
        if p.processor_id and not db.one(
            "SELECT 1 FROM external_processors WHERE id=?", p.processor_id
        ):
            raise Failure("处理器不存在")
        return db.save("postprocess_rules", p.model_dump(), id)

    def check(p: Inputs) -> dict[str, bool]:
        paths, _ = hub().media.inputs(p.input_ids, "merge")
        try:
            return {"compatible": media.compatible(paths)}
        except (OSError, ValueError) as e:
            raise Failure("无法读取视频参数") from e

    def merge(p: Merge) -> dict[str, str]:
        return hub().media.submit("merge", p.input_ids, p.model_dump())

    def trim(p: Trim) -> dict[str, str]:
        if len(p.input_ids) != 1 or p.end_sec <= p.start_sec:
            raise Failure("请选择单个视频和有效时间段")
        return hub().media.submit("trim", p.input_ids, p.model_dump())

    def process(id: int, p: Process):
        ids = p.input_ids or [id]
        if id not in ids or (p.job_type == "external_worker" and not p.processor_id):
            raise Failure("请检查输入文件和处理器")
        if len(ids) > 1 and p.job_type in ("sidecar_nfo", "sidecar_text"):
            engine = hub().media
            engine.inputs(ids, p.job_type)
            jobs = [
                engine.submit(p.job_type, [hid], p.model_dump())["id"] for hid in ids
            ]
            return {"id": jobs[0], "ids": jobs}
        return hub().media.submit(p.job_type, ids, p.model_dump())

    def jobs(limit: int = 100) -> list[Job]:
        return hub().db.rows(
            "SELECT " + columns + " FROM media_jobs ORDER BY created_at DESC LIMIT ?",
            max(1, min(500, limit)),
        )

    def detail(id: str) -> Job:
        row = hub().db.one("SELECT " + columns + " FROM media_jobs WHERE id=?", id)
        if not row:
            raise HTTPException(404, "任务不存在")
        return row

    def cancel(id: str) -> Job:
        hub().media.cancel(id)
        return detail(id)

    columns = "id,job_type,input_ids_json,processor_id,remote_job_id,progress,status,output_task_ids_json,output_files_json,error_msg,created_at,updated_at,finished_at"
    for path, fn in [
        ("check", check),
        ("merge", merge),
        ("trim", trim),
        ("{id}/postprocess", process),
        ("jobs", jobs),
        ("jobs/{id}", detail),
        ("jobs/{id}/cancel", cancel),
    ]:
        read = fn in (jobs, detail)
        scope = "tasks:read" if read else "tasks:write"
        methods = ["GET" if read else "POST"]
        admin.add_api_route("/media/" + path, fn, methods=methods)
        public.add_api_route(
            "/media/" + path,
            fn,
            methods=methods,
            summary=scope,
            dependencies=[Depends(guard(scope))],
        )
