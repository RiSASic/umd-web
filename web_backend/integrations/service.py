"""Persistent download projections, archive workers and action outbox."""

import hashlib
import json
import logging
import queue
import re
import shutil
import threading
import time
from pathlib import Path
from urllib.parse import quote

from .. import storage
from .db import Database, unseal
from .sinks import Failure, driver, path_join, request

log = logging.getLogger(__name__)
DUMP = json.dumps
FIELDS = (
    "event",
    "output_type",
    "output_files",
    "job_type",
    "error_msg",
    "remote_ref",
    "task_id",
    "title",
    "site",
    "file_path",
    "remote_path",
    "public_url",
    "partition",
    "artist",
    "album",
    "YYYY-MM",
)


def render(body, ctx):
    if isinstance(body, dict):
        return {k: render(v, ctx) for k, v in body.items()}
    if isinstance(body, list):
        return [render(v, ctx) for v in body]
    if body == "{{output_files}}":
        return ctx.get("output_files", [])
    if isinstance(body, str):
        return re.sub(
            r"{{(\w[\w-]*)}}",
            lambda m: str(ctx.get(m[1]) or "") if m[1] in FIELDS else "",
            body,
        )
    return body


def folder(template, ctx):
    def part(m):
        if m[1] not in FIELDS[2:4] + FIELDS[7:]:
            raise Failure("未知路径变量")
        return (
            re.sub(r"[\x00-\x1f/\\%]", "_", str(ctx.get(m[1]) or "_")).strip(". ")
            or "_"
        )

    return path_join(re.sub(r"{([^{}]+)}", part, template))


def source(path):
    p = storage.resolve_authorized_path(path, must_exist=True, allow_file=True)
    if not p.is_file() or Path(path).is_symlink():
        raise Failure("仅支持普通文件")
    return p


def fingerprint(p):
    s = p.stat()
    return str((s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns))


def error(e):
    return str(e) if isinstance(e, Failure) else type(e).__name__


def video_id(t):
    return getattr(t, "_integration_id", "v-" + t.cloud_group.split(":")[-1])


class Hub:
    def __init__(self, svc, path):
        self.svc = svc
        self.db = Database(path)
        self.stop = threading.Event()
        self.events = queue.Queue()
        self.timers = {}
        self.lock = threading.Lock()
        self.enqueue_lock = threading.Lock()
        self.active = {}
        from ..postprocess.engine import Engine

        self.media = Engine(self)

    @staticmethod
    def signature(t):
        return hashlib.sha256(
            DUMP([t.video.url, t.option.format, t.option.kind, t.out_dir]).encode()
        ).hexdigest()

    def snapshot(self, tasks):
        # Keep the upstream snapshot format untouched. Ambiguous matches never
        # inherit an automatic delete or overwrite rule from a different task.
        from app.task_store import UNFINISHED

        rows = {}
        for t in tasks:
            if t.status in UNFINISHED and not t.live:
                sig = self.signature(t)
                rows[sig] = (
                    None
                    if sig in rows
                    else (video_id(t), DUMP(getattr(t, "_integration", {})))
                )
        with self.db.tx() as c:
            c.execute("DELETE FROM integration_resume")
            c.executemany(
                "INSERT INTO integration_resume VALUES(?,?,?)",
                [(k, *v) for k, v in rows.items() if v],
            )

    def restore(self, tasks):
        keys = [self.signature(t) for t in tasks]
        saved = {
            r["signature"]: r for r in self.db.rows("SELECT * FROM integration_resume")
        }
        for sig, t in zip(keys, tasks):
            if sig in saved and keys.count(sig) == 1:
                t._integration_id = saved[sig]["id"]
                t._integration = json.loads(saved[sig]["context_json"])
        self.db.run("DELETE FROM integration_resume")

    def start(self):
        self.media.recover()
        interrupted = self.db.rows(
            "SELECT context_json,remote_path FROM archive_jobs WHERE status IN ('UPLOADING','REMOTE_TRANSFERRING','VERIFYING')"
        )
        self.db.run(
            "UPDATE archive_jobs SET status='ARCHIVE_FAILED', error_msg='服务中断，请确认远端后重试' WHERE status IN ('UPLOADING','REMOTE_TRANSFERRING','VERIFYING')"
        )
        self.db.run(
            "UPDATE action_deliveries SET status='PENDING' WHERE status='SENDING'"
        )
        for job in interrupted:
            self.emit(
                "archive.failed",
                dict(json.loads(job["context_json"]), remote_path=job["remote_path"]),
            )
        for fn in (self.loop, self.deliver):
            worker = threading.Thread(target=fn, daemon=True)
            if fn == self.loop:
                self.writer = worker
            worker.start()

    def close(self):
        self.stop.set()
        if hasattr(self, "writer"):
            self.writer.join(timeout=3)
            for worker in list(self.media.active.values()):
                worker.join(timeout=2)

    def loop(self):
        while not self.stop.is_set() or not self.events.empty():
            try:
                try:
                    self.record(**self.events.get(timeout=0.5))
                except queue.Empty:
                    pass
                if not self.stop.is_set():
                    self.schedule()
                    self.media.schedule()
            except Exception as e:
                log.warning("integration event: %s", error(e))

    def deliver(self):
        while not self.stop.is_set():
            try:
                if not self.send_one():
                    self.stop.wait(0.5)
            except Exception as e:
                log.warning("delivery: %s", error(e))
                self.stop.wait(1)

    def video(self, t, hid=None):
        info = t.video.info or {}
        ctx = dict(
            getattr(t, "_integration", {}),
            artist=info.get("artist") or t.video.uploader,
            album=info.get("album"),
        )
        self.events.put(
            dict(
                tid=video_id(t),
                hid=hid,
                title=t.video.title,
                site=t.video.platform,
                path=t.filepath,
                status=t.status,
                ctx=ctx,
            )
        )

    def external(self, event, data):
        if event == "pan_tasks" and not data.get("full"):
            for t in data.get("tasks", []):
                if t.get("status") in ("completed", "failed"):
                    self.events.put(
                        dict(
                            tid="pan-" + str(t["id"]),
                            title=t.get("name"),
                            site=t.get("provider"),
                            path=t.get("filePath"),
                            status="done" if t["status"] == "completed" else "failed",
                            size=t.get("size"),
                        )
                    )
        if event == "tg_hub_task" and data.get("status") == "failed":
            self.events.put(
                dict(
                    tid="tg-" + str(data["id"]),
                    title=data.get("title"),
                    site="telegram",
                    status="failed",
                )
            )

    def history(self, hid):
        return self.db.one(
            "SELECT id history_id,title,platform site,section_id partition_id,filepath file_path,size,ts created_at FROM downloads WHERE id=?",
            hid,
        )

    def record(
        self, tid, hid=None, title="", site="", path="", status="done", size=0, ctx=None
    ):
        ctx = ctx or {}
        old = self.db.one("SELECT status FROM integration_tasks WHERE id=?", tid)
        if old and old["status"] == status:
            return
        pid = ctx.get("partition_id")
        if hid:
            if pid:
                self.db.run(
                    "UPDATE downloads SET section_id=? WHERE id=? AND EXISTS(SELECT 1 FROM sections WHERE id=?)",
                    pid,
                    hid,
                    pid,
                )
            item = self.history(hid)
            if not item:
                return
            title, site, path, size, pid = [
                item[k] for k in ("title", "site", "file_path", "size", "partition_id")
            ]
        if not pid:
            pid = (
                self.db.one(
                    "SELECT id FROM sections WHERE platform=? AND builtin=1", site
                )
                or {}
            ).get("id")
        now = time.time()
        if status == "done":
            try:
                p = source(path)
                if not p.stat().st_size or (size or 0) > 0 and p.stat().st_size != size:
                    raise Failure("大小不一致")
                size = p.stat().st_size
                ctx["source_fingerprint"] = fingerprint(p)
            except (OSError, ValueError, TypeError, Failure):
                status = "unsupported" if path and Path(path).is_dir() else "failed"
        self.db.run(
            "INSERT OR REPLACE INTO integration_tasks VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            tid,
            hid,
            title,
            site,
            pid,
            path,
            status,
            size or 0,
            DUMP(ctx),
            now,
            now,
        )
        task = self.task(tid)
        if status == "done":
            if not ctx.get("derived"):
                self.emit("download.completed", self.context(task))
            try:
                if not ctx.get("derived") and self.media.automatic(task):
                    return
                if not ctx.get("auto_archive", True):
                    return
                self.archive(task, ctx.get("target_id"), ctx.get("rule_id"), auto=True)
            except (Failure, OSError, ValueError) as exc:
                self.emit("archive.failed", self.context(task))
                log.warning("Archive planning failed: %s", error(exc))
        elif (
            status == "unsupported" and hid and self.media.rule(task).get("enable_cbz")
        ):
            self.media.automatic(task)
        elif status == "failed":
            self.emit("download.failed", self.context(task))

    def task(self, tid):
        if tid.startswith("h-") and tid[2:].isdigit():
            item = self.db.one(
                "SELECT * FROM integration_tasks WHERE history_id=?", tid[2:]
            )
            if h := self.history(tid[2:]):
                if item:
                    item.update(h)
                else:
                    item = dict(h, id=tid, status="done", context_json="{}")
            return item
        return self.db.one("SELECT * FROM integration_tasks WHERE id=?", tid)

    def context(self, t):
        section = self.db.one("SELECT name FROM sections WHERE id=?", t["partition_id"])
        return dict(
            json.loads(t["context_json"]),
            task_id=t["id"],
            partition_id=t["partition_id"],
            partition=section["name"] if section else "_",
            site=t["site"],
            title=t["title"],
            file_path=t["file_path"],
            remote_path="",
            public_url="",
            **{"YYYY-MM": time.strftime("%Y-%m", time.localtime(t["created_at"]))},
        )

    def archive(self, t, target=None, rule=None, auto=False):
        # A browser retry and an automatic route may refer to the same file.
        with self.enqueue_lock:
            return self._enqueue(t, target, rule, auto)

    def _enqueue(self, t, target, rule, auto):
        if not t or t["status"] != "done":
            raise Failure("下载尚未完成")
        tid = t["id"]
        if not auto and not rule:
            job = self.db.one(
                "SELECT * FROM archive_jobs WHERE download_task_id=? AND status='ARCHIVE_FAILED' AND (? IS NULL OR target_id=?) ORDER BY id DESC",
                tid,
                target,
                target,
            )
            if job:
                return self.retry(job["id"])
        ctx = self.context(t)
        r = {}
        if not target:
            rules = self.db.rows(
                "SELECT r.* FROM archive_rules r JOIN archive_targets a ON a.id=r.target_id WHERE r.enabled AND a.enabled ORDER BY priority,r.id"
            )
            for candidate in rules:
                if rule:
                    if candidate["id"] != rule:
                        continue
                elif any(
                    want and str(want).lower() != str(got).lower()
                    for want, got in [
                        (candidate["match_partition_id"], t["partition_id"]),
                        (candidate["match_site"], t["site"]),
                        (
                            candidate["match_ext"].lstrip("."),
                            Path(t["file_path"]).suffix.lstrip("."),
                        ),
                    ]
                ):
                    continue
                r = candidate
                target = r["target_id"]
                break
        if not target and auto and not rule:
            return
        a = self.db.one("SELECT * FROM archive_targets WHERE enabled AND id=?", target)
        if not a:
            raise Failure("无可用归档目标或规则")
        existing = self.db.one(
            "SELECT id,status FROM archive_jobs WHERE download_task_id=? AND target_id=?",
            tid,
            target,
        )
        if existing:
            return (
                self.retry(existing["id"])
                if existing["status"] == "ARCHIVE_FAILED" and not auto
                else existing["id"]
            )
        p = source(t["file_path"])
        if ctx.get("source_fingerprint") and ctx["source_fingerprint"] != fingerprint(
            p
        ):
            raise Failure("原文件已更换")
        if not t["size"] or t["size"] != p.stat().st_size:
            raise Failure("源文件大小不一致")
        if self.media.rule(t).get("include_sidecars_in_archive"):
            from ..postprocess.bundle import snapshot

            ctx["bundle"] = snapshot(p)
        dest = path_join(
            a["default_path"], folder(r.get("path_template", ""), ctx), p.name
        )
        now = time.time()
        if (
            not r
            and a["type"] == "local"
            and json.loads(a["options_json"])["mode"] == "move"
        ):
            raise Failure("移动目标须显式指定校验后删除规则")
        return self.db.save(
            "archive_jobs",
            dict(
                download_task_id=tid,
                history_id=t["history_id"],
                target_id=target,
                local_path=str(p),
                remote_path=dest,
                file_size=t["size"],
                status="PENDING",
                local_policy=r.get("local_policy", "keep"),
                conflict_policy=r.get("conflict_policy", "skip"),
                fingerprint=fingerprint(p),
                context_json=DUMP(ctx),
                created_at=now,
                updated_at=now,
            ),
        )

    def retry(self, jid):
        if not self.db.run(
            """UPDATE archive_jobs SET retry_count=retry_count+1,status='PENDING',updated_at=?,uploaded_bytes=0,error_msg='',remote_task_id=NULL,finished_at=NULL WHERE id=? AND status='ARCHIVE_FAILED' AND target_id IN (SELECT id FROM archive_targets WHERE enabled)""",
            time.time(),
            jid,
        ):
            raise Failure("仅可重试启用目标上的失败归档")
        return jid

    def schedule(self):
        limits = self.db.one("SELECT * FROM integration_limits")
        self.active = {k: v for k, v in self.active.items() if v[0].is_alive()}
        if len(self.active) >= limits["concurrency"]:
            return
        for job in self.db.rows(
            "SELECT * FROM archive_jobs WHERE status='PENDING' ORDER BY id"
        ):
            a = self.db.one(
                "SELECT * FROM archive_targets WHERE id=?", job["target_id"]
            )
            if (
                sum(v[1] == a["id"] for v in self.active.values())
                >= a["max_concurrency"]
            ):
                continue
            if any(
                v[2] == job["local_path"]
                or (v[1] == a["id"] and v[3] == job["remote_path"])
                for v in self.active.values()
            ):
                continue
            th = threading.Thread(
                target=self.process, args=(job, a, limits), daemon=True
            )
            self.active[job["id"]] = (
                th,
                a["id"],
                job["local_path"],
                job["remote_path"],
            )
            th.start()
            if len(self.active) >= limits["concurrency"]:
                break

    def process(self, j, a, limits):
        jid = j["id"]
        if not self.db.run(
            "UPDATE archive_jobs SET status='UPLOADING',updated_at=? WHERE id=? AND status='PENDING'",
            time.time(),
            jid,
        ):
            return

        def update(**kw):
            self.db.save("archive_jobs", dict(kw, updated_at=time.time()), jid)

        last = 0

        def progress(n, length):
            nonlocal last
            now = time.monotonic()
            if now - last > 0.4 or not length:
                update(uploaded_bytes=n)
                last = now
            with self.lock:
                until = now
                for k, rate in [
                    (0, limits["speed_limit_kbps"]),
                    (a["id"], a["speed_limit_kbps"]),
                ]:
                    if rate:
                        self.timers[k] = max(now, self.timers.get(k, 0)) + length / (
                            rate * 1024
                        )
                        until = max(until, self.timers[k])
            if self.stop.wait(max(0, until - time.monotonic())):
                raise Failure("服务停止")

        ctx = json.loads(j["context_json"])
        dest = j["remote_path"]
        try:
            if not a["enabled"]:
                raise Failure("目标已停用")
            sink = driver(a)
            src = source(j["local_path"])
            if fingerprint(src) != j["fingerprint"]:
                raise Failure("源文件已变化")
            sink.mkdir(str(Path(dest).parent))
            exists = sink.size(dest) is not None
            policy = j["conflict_policy"]
            if exists and policy == "rename_suffix":
                d = Path(dest)
                for i in range(1, 1001):
                    dest = str(d.with_name(f"{d.stem} ({i}){d.suffix}"))
                    if sink.size(dest) is None:
                        break
                else:
                    raise Failure("同名文件过多")
                update(remote_path=dest)
            skip = exists and policy == "skip"
            if not skip:
                remote = sink.upload(src, dest, policy == "overwrite", progress)
                if remote:
                    update(status="REMOTE_TRANSFERRING", remote_task_id=remote)
                    sink.wait(remote)
            update(status="VERIFYING")
            sink.verify(dest, j["file_size"])
            if ctx.get("bundle"):
                from ..postprocess.bundle import transfer

                transfer(ctx["bundle"], src, dest, sink, policy, progress)
            if fingerprint(src) != j["fingerprint"]:
                raise Failure("上传期间源文件变化")
            url = a["public_url"].rstrip("/") + quote(dest) if a["public_url"] else ""
            update(
                status="COMPLETED",
                public_url=url,
                finished_at=time.time(),
                error_msg="同名跳过，已保留本地" if skip else "",
            )
        except Exception as e:
            update(status="ARCHIVE_FAILED", error_msg=error(e), finished_at=time.time())
            self.emit("archive.failed", dict(ctx, remote_path=dest))
            return
        if not skip and j["local_policy"] == "delete_after_verify":
            try:
                if (
                    fingerprint(src) == j["fingerprint"]
                    and not src.is_symlink()
                    and self.db.one(
                        "SELECT 1 FROM archive_targets WHERE id=? AND enabled", a["id"]
                    )
                    and not self.db.one(
                        "SELECT 1 FROM archive_jobs WHERE local_path=? AND status!='COMPLETED'",
                        str(src),
                    )
                ):
                    src.unlink()
                else:
                    update(error_msg="源文件变化或仍被引用，已保留")
            except OSError:
                update(error_msg="本地清理失败")
        self.emit("archive.completed", dict(ctx, remote_path=dest, public_url=url))

    def emit(self, event, ctx):
        now = time.time()
        for a in self.db.rows(
            "SELECT * FROM webhook_actions WHERE enabled AND (match_partition_id IS NULL OR match_partition_id=?)",
            ctx.get("partition_id"),
        ):
            if event in json.loads(a["events_json"]):
                self.db.save(
                    "action_deliveries",
                    dict(
                        action_id=a["id"],
                        event=event,
                        task_id=ctx["task_id"],
                        payload_json=DUMP(dict(ctx, event=event)),
                        status="PENDING",
                        next_at=now,
                        created_at=now,
                    ),
                )

    def send_one(self):
        d = self.db.one(
            "SELECT * FROM action_deliveries WHERE status='PENDING' AND next_at<=? ORDER BY next_at,id LIMIT 1",
            time.time(),
        )
        if not d:
            return False
        a = self.db.one("SELECT * FROM webhook_actions WHERE id=?", d["action_id"])
        n = d["attempts"] + 1
        self.db.save("action_deliveries", dict(status="SENDING", attempts=n), d["id"])
        try:
            if not a["enabled"]:
                self.db.save("action_deliveries", dict(status="CANCELED"), d["id"])
                return True
            secret = unseal(a["headers_ref"])
            body = secret["body"]
            payload = (
                None
                if body is None or a["method"] == "GET"
                else DUMP(
                    render(body, json.loads(d["payload_json"])), ensure_ascii=False
                ).encode()
            )
            headers = {"Content-Type": "application/json", **secret["headers"]}
            status, _, _ = request(
                a["method"],
                secret["url"],
                headers,
                payload,
                timeout=a["timeout_sec"],
                lan=a["allow_lan"],
            )
            if not 200 <= status < 300:
                raise Failure(f"HTTP {status}")
            state, msg = "SENT", ""
        except Exception as e:
            state, msg = "FAILED" if n >= 4 else "PENDING", error(e)
        self.db.save(
            "action_deliveries",
            dict(status=state, error=msg, next_at=time.time() + 2**n),
            d["id"],
        )
        self.db.save(
            "webhook_actions",
            dict(last_status=state, last_error=msg, last_triggered_at=time.time()),
            a["id"],
        )
        return True

    def live(self):
        for t in list(self.svc.dl.tasks):
            yield dict(
                id=video_id(t),
                title=t.video.title,
                site=t.video.platform,
                status=t.status,
                progress=t.progress,
                speed_bps=t.speed or 0,
            )
        for prefix, items in [
            ("pan-", self.svc.pan.list_tasks_snapshot()),
            ("tg-", self.svc.tg_downloads.list_tasks()),
        ]:
            for t in items:
                yield dict(
                    id=prefix + str(t["id"]),
                    title=t.get("name") or t.get("title"),
                    site=t.get("provider") or "telegram",
                    status=t.get("status"),
                    progress=t.get(
                        "progress",
                        100 * t.get("downloaded", 0) / t["size"]
                        if (t.get("size") or 0) > 0
                        else 0,
                    ),
                    speed_bps=t.get("speed") or 0,
                )

    def summary(self):
        tasks = list(self.live())
        jobs = {
            r["status"]: r["n"]
            for r in self.db.rows(
                "SELECT status,count(*) n FROM archive_jobs GROUP BY status"
            )
        }
        active = [
            t for t in tasks if t["status"] in ("running", "merging", "downloading")
        ]
        today = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
        return dict(
            postprocess_running=self.db.one(
                "SELECT count(*) n FROM media_jobs WHERE status IN ('running','publishing','cancelling')"
            )["n"],
            postprocess_failed=self.db.one(
                "SELECT count(*) n FROM media_jobs WHERE status='failed'"
            )["n"],
            downloading=len(active),
            queued=sum(t["status"] == "queued" for t in tasks),
            completed_today=self.db.one(
                "SELECT (SELECT count(*) FROM downloads WHERE ts>=?1)+(SELECT count(*) FROM integration_tasks WHERE history_id IS NULL AND status='done' AND updated_at>=?1) n",
                today,
            )["n"],
            failed=sum(t["status"] == "failed" for t in tasks),
            speed_bps=int(sum(t["speed_bps"] for t in active)),
            archive_pending=jobs.get("PENDING", 0),
            archive_uploading=sum(
                jobs.get(s, 0)
                for s in ("UPLOADING", "REMOTE_TRANSFERRING", "VERIFYING")
            ),
            archive_failed=jobs.get("ARCHIVE_FAILED", 0),
            disk_free_bytes=shutil.disk_usage(self.svc.settings.download_dir).free,
        )
