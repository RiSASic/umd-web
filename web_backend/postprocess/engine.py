"""Durable job queue. No processor runs on the download or HTTP request thread."""

import asyncio
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import uuid

from .. import media_meta, storage
from ..integrations.service import fingerprint
from ..integrations.sinks import Failure
from . import media, nodes

dump = json.dumps


class Engine:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self.active = {}

    def recover(self):
        interrupted = self.db.rows(
            "SELECT id,job_type FROM media_jobs WHERE status IN ('running','publishing','cancelling')"
        )
        self.db.run(
            """UPDATE media_jobs SET callback_token_hash=NULL,status='failed',error_msg='服务中断，请检查产物后重试',
                    finished_at=?,updated_at=? WHERE status IN ('running','publishing','cancelling')""",
            time.time(),
            time.time(),
        )

        for job in interrupted:
            self.hub.emit(
                "postprocess.failed",
                dict(
                    task_id=job["id"],
                    job_type=job["job_type"],
                    output_type=job["job_type"],
                    output_files=[],
                    error_msg="服务中断",
                ),
            )

    def schedule(self):
        self.active = {k: v for k, v in self.active.items() if v.is_alive()}
        available = self.db.one("SELECT max_concurrency FROM media_limits")[
            "max_concurrency"
        ] - len(self.active)
        if available <= 0:
            return
        for j in self.db.rows(
            "SELECT * FROM media_jobs WHERE status='queued' ORDER BY created_at LIMIT ?",
            available,
        ):
            thread = threading.Thread(target=self.execute, args=(j,), daemon=True)
            self.active[j["id"]] = thread
            thread.start()

    def inputs(self, ids, kind):
        if not ids or len(set(ids)) != len(ids) or (kind == "merge" and len(ids) < 2):
            raise Failure("请选择足够且不重复的媒体")
        paths = []
        rows = []
        for hid in ids:
            row = self.db.one("SELECT * FROM downloads WHERE id=?", hid)
            if not row:
                raise Failure("媒体记录不存在")
            try:
                p = storage.resolve_authorized_path(
                    row["filepath"], must_exist=True, allow_file=True
                )
                if Path(row["filepath"]).is_symlink() or (
                    not p.is_file() and not (kind == "sidecar_cbz" and p.is_dir())
                ):
                    raise Failure("不支持的媒体路径")
                if p.is_file() and row["size"] and row["size"] != p.stat().st_size:
                    raise Failure("媒体文件大小变化")
            except (OSError, ValueError, TypeError) as e:
                raise Failure("媒体路径不可用") from e
            paths.append(p)
            rows.append(row)
        if len(set(paths)) != len(paths):
            raise Failure("重复的媒体文件")
        return paths, rows[0]

    def rule(self, t):
        ext = Path(t["file_path"]).suffix.lower().lstrip(".")
        for r in self.db.rows(
            "SELECT * FROM postprocess_rules WHERE enabled ORDER BY priority,id"
        ):
            if r["match_partition_id"] and t["partition_id"] != r["match_partition_id"]:
                continue
            if r["match_site"] and r["match_site"].lower() != (t["site"] or "").lower():
                continue
            if r["match_ext"] and ext not in [
                e.strip().lower().lstrip(".") for e in r["match_ext"].split(",")
            ]:
                continue
            return r
        return {}

    def bind_images(self, tasks):
        # One Telegram submission is one batch. Never infer membership from
        # neighbouring filenames or timestamps in a shared download directory.
        members = {
            "tg-" + str(t["id"])
            for t in tasks
            if t.get("status") in ("queued", "running", "paused")
            and Path(t["filepath"]).suffix.lower() in media_meta.IMAGE_EXTS
        }
        if len(members) < 2 or not self.db.one(
            "SELECT 1 FROM postprocess_rules WHERE enabled AND enable_cbz"
        ):
            return
        batch = uuid.uuid4().hex
        with self.db.tx() as c:
            c.execute(
                "DELETE FROM image_batches WHERE created_at<?",
                (time.time() - 30 * 86400,),
            )
            c.executemany(
                "INSERT OR IGNORE INTO image_batches VALUES(?,?,?)",
                [(i, batch, time.time()) for i in members],
            )

    def automatic(self, t):
        if not t["history_id"]:
            return False
        r = self.rule(t)
        ids = [t["history_id"]]
        group = []
        directory = Path(t["file_path"]).is_dir()
        if r.get("enable_cbz") and not directory:
            if Path(t["file_path"]).suffix.lower() not in media_meta.IMAGE_EXTS:
                r["enable_cbz"] = False
            else:
                group = self.db.rows(
                    """SELECT i.* FROM image_batches b LEFT JOIN integration_tasks i ON i.id=b.task_id
                    WHERE batch_id=(SELECT batch_id FROM image_batches WHERE task_id=?) ORDER BY b.rowid""",
                    t["id"],
                )
                if any(g["status"] != "done" for g in group):
                    return True
                group = [g for g in group if self.rule(g).get("id") == r["id"]]
                if group:
                    ids = [g["history_id"] for g in group]
        if directory or group:
            r["enable_nfo"] = r["enable_text_export"] = False
        steps = [
            kind
            for key, kind in (
                ("enable_nfo", "sidecar_nfo"),
                ("enable_text_export", "sidecar_text"),
                ("enable_cbz", "sidecar_cbz"),
                ("processor_id", "external_worker"),
            )
            if r.get(key)
        ]
        if not steps:
            return False
        self.submit(
            steps[0],
            ids,
            dict(
                _next=steps[1:],
                _task=t["id"],
                _batch=[g["id"] for g in group],
                processor_id=r["processor_id"],
                preset=r["processor_preset"],
            ),
        )
        return True

    def submit(self, kind, ids, params):
        paths, _ = self.inputs(ids, kind)
        if params.get("partition_id") and not self.db.one(
            "SELECT 1 FROM sections WHERE id=?", params["partition_id"]
        ):
            raise Failure("目标分区不存在")
        ident = uuid.uuid4().hex
        now = time.time()
        params["_sources"] = [fingerprint(p) for p in paths]
        self.db.save(
            "media_jobs",
            dict(
                id=ident,
                job_type=kind,
                input_ids_json=dump(ids),
                params_json=dump(params),
                processor_id=params.get("processor_id"),
                status="queued",
                created_at=now,
                updated_at=now,
            ),
        )
        return {"id": ident}

    def cancel(self, jid):
        now = time.time()
        if not self.db.run(
            """UPDATE media_jobs SET status=CASE WHEN status='queued' THEN 'cancelled' ELSE 'cancelling' END,
            updated_at=?,finished_at=CASE WHEN status='queued' THEN ? END
            WHERE id=? AND status IN ('queued','running')""",
            now,
            now,
            jid,
        ):
            raise Failure("任务已结束或正在登记")

    def execute(self, j):
        jid = j["id"]
        if not self.db.run(
            "UPDATE media_jobs SET status='running',updated_at=? WHERE id=? AND status='queued'",
            time.time(),
            jid,
        ):
            return
        kind = j["job_type"]
        ids = json.loads(j["input_ids_json"])
        params = json.loads(j["params_json"])
        ctx = dict(task_id=jid, job_type=kind, output_files=[], output_type=kind)

        def cancelled():
            return (
                self.hub.stop.is_set()
                or self.db.one("SELECT status FROM media_jobs WHERE id=?", jid)[
                    "status"
                ]
                != "running"
            )

        def progress(n):
            self.db.run(
                "UPDATE media_jobs SET progress=?,updated_at=? WHERE id=?",
                max(0, min(int(n), 99)),
                time.time(),
                jid,
            )

        try:
            paths, row = self.inputs(ids, kind)
            ctx.update(
                title=row["title"],
                site=row["platform"],
                partition_id=params.get("partition_id") or row["section_id"],
                file_path=str(paths[0]),
            )

            def check():
                if cancelled():
                    raise InterruptedError
                if params["_sources"] != [fingerprint(p) for p in paths]:
                    raise Failure("源文件已变化")

            check()
            parent = paths[0].parent
            storage.resolve_authorized_dir(parent)
            with tempfile.TemporaryDirectory(
                prefix=".umd-" + jid + "-", dir=parent
            ) as d:
                temp = Path(d)
                if kind == "external_worker":
                    outputs = nodes.run(
                        self.hub, j, paths, params, row, temp, progress, cancelled
                    )
                else:
                    outputs = media.run(
                        kind, paths, params, row, temp, progress, cancelled
                    )
                if not outputs:
                    raise Failure("未返回产物")
                hashes = []
                for f in outputs:
                    if (
                        f.is_symlink()
                        or not f.resolve(strict=True).is_relative_to(temp)
                        or not f.is_file()
                        or not f.stat().st_size
                    ):
                        raise Failure("非法或空产物")
                    if f.suffix.lower() in media_meta.VIDEO_EXTS:
                        media.verify(f)
                    with f.open("rb") as stream:
                        hashes.append(hashlib.file_digest(stream, "sha256").hexdigest())
                check()
                if not self.db.run(
                    "UPDATE media_jobs SET status='publishing' WHERE id=? AND status='running'",
                    jid,
                ):
                    raise InterruptedError
                files, hids = self.publish(j, outputs, hashes, parent, row, ctx)
            ctx.update(output_files=list(map(str, files)), sha256=hashes)
            warning = ""
            for hid, f in zip(hids, files):
                if f.suffix.lower() in media_meta.VIDEO_EXTS | media_meta.IMAGE_EXTS:
                    if not asyncio.run(media_meta.ensure_thumbnail(hid, f)):
                        warning = "缩略图生成失败，保留源文件"
            if not warning and kind == "merge" and params.get("delete_sources"):
                for hid, f, fp in zip(ids, paths, params["_sources"]):
                    if (
                        f.is_symlink()
                        or not f.exists()
                        or fingerprint(f) != fp
                        or not self.db.one(
                            "SELECT 1 FROM downloads WHERE id=? AND filepath=?",
                            hid,
                            str(f),
                        )
                        or self.db.one(
                            """SELECT 1 FROM media_jobs j,json_each(j.input_ids_json) item
                            WHERE j.id<>? AND status IN ('queued','running','publishing') AND item.value=?""",
                            jid,
                            hid,
                        )
                        or self.db.one(
                            "SELECT 1 FROM archive_jobs WHERE local_path=? AND status!='COMPLETED'",
                            str(f),
                        )
                        or self.db.one(
                            "SELECT 1 FROM downloads WHERE filepath=? AND id!=?",
                            str(f),
                            hid,
                        )
                    ):
                        warning = "源文件变化或仍被引用，已保留"
                        continue
                    try:
                        f.unlink()
                        self.db.run(
                            "DELETE FROM downloads WHERE id=? AND filepath=?",
                            hid,
                            str(f),
                        )
                    except OSError:
                        warning = "源文件清理失败"
            now = time.time()
            self.db.save(
                "media_jobs",
                dict(
                    status="completed",
                    progress=100,
                    output_task_ids_json=dump(hids),
                    output_files_json=dump(ctx["output_files"]),
                    updated_at=now,
                    finished_at=now,
                    error_msg=warning,
                ),
                jid,
            )
        except Exception as exc:
            state = (
                "cancelled"
                if isinstance(exc, InterruptedError)
                or self.db.one("SELECT status FROM media_jobs WHERE id=?", jid)[
                    "status"
                ]
                == "cancelling"
                else "failed"
            )
            msg = (
                str(exc)[:300]
                if isinstance(exc, (Failure, ValueError))
                else type(exc).__name__
            )
            self.db.save(
                "media_jobs",
                dict(
                    status=state,
                    error_msg=msg,
                    updated_at=time.time(),
                    finished_at=time.time(),
                ),
                jid,
            )
            if state == "failed":
                self.hub.emit("postprocess.failed", dict(ctx, error_msg=msg))
            return
        self.hub.emit("postprocess.completed", ctx)
        if hasattr(self.hub.svc, "bus"):
            self.hub.svc.bus.publish("history_update", {"reason": "postprocess"})
        for hid in hids:
            self.hub.record(
                "h-" + str(hid),
                hid,
                ctx=dict(
                    derived=True,
                    auto_archive=params.get("auto_archive", True)
                    and not params.get("_next"),
                ),
            )
        if params.get("_next"):
            steps = params.pop("_next")
            # A directory can only be handed to a file worker after packaging.
            next_ids = hids if kind == "sidecar_cbz" else ids
            self.submit(steps[0], next_ids, dict(params, _next=steps[1:]))
        elif params.get("auto_archive", True) and (params.get("_task") or not hids):
            for task_id in params.get("_batch") or [
                params.get("_task") or "h-" + str(ids[0])
            ]:
                self.archive_source(task_id)

    def archive_source(self, task_id):
        t = self.hub.task(task_id)
        if not t:
            return
        route = json.loads(t["context_json"])
        if t["status"] == "done":
            try:
                self.hub.archive(
                    t, route.get("target_id"), route.get("rule_id"), auto=True
                )
            except (Failure, OSError, ValueError):
                self.hub.emit("archive.failed", self.hub.context(t))

    def publish(self, j, outputs, hashes, parent, row, ctx):
        # link() is atomic and refuses to replace an existing file.
        files = []
        created = []
        hids = []
        sidecar = j["job_type"] in ("sidecar_nfo", "sidecar_text")
        try:
            for f, sha in zip(outputs, hashes):
                dest = parent / f.name
                try:
                    os.link(f, dest, follow_symlinks=False)
                    created.append(dest)
                except FileExistsError:
                    if not sidecar or dest.is_symlink() or not dest.is_file():
                        raise Failure("文件已存在，请更换输出名") from None
                    with dest.open("rb") as stream:
                        if hashlib.file_digest(stream, "sha256").hexdigest() != sha:
                            raise Failure("同名 Sidecar 内容不同，已保留原文件")
                files.append(dest)
            if not sidecar:
                with self.db.tx() as c:
                    for i, (f, sha) in enumerate(zip(files, hashes)):
                        hid = c.execute(
                            """INSERT INTO downloads(vkey,title,platform,uploader,url,quality,
                            filepath,size,ts,section_id,kind,count,meta) VALUES(?,?,?,?,?,?,?,?,?,?,'video',0,?)""",
                            (
                                f"post:{j['id']}:{i}",
                                f.stem,
                                row["platform"],
                                row["uploader"],
                                row["url"],
                                j["job_type"],
                                str(f),
                                f.stat().st_size,
                                time.time(),
                                ctx["partition_id"],
                                dump({"sha256": sha}),
                            ),
                        ).lastrowid
                        hids.append(hid)
            return files, hids
        except Exception:
            for f in created:
                f.unlink(missing_ok=True)
            raise
