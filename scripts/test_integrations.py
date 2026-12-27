"""Run inside a disposable container with --network none. No external services."""

import hashlib
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import quote, unquote

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.history import History
from web_backend import auth, crypto
from web_backend.integrations import api
from web_backend.integrations.db import Database, unseal
from web_backend.integrations.service import Hub
from web_backend.integrations.sinks import Failure, path_join, request


class Mock(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, status=200, data=None, length=None):
        raw = json.dumps(data).encode() if data else b""
        self.send_response(status)
        self.send_header(
            "Content-Length", str(length if length is not None else len(raw))
        )
        self.end_headers()
        if raw:
            self.wfile.write(raw)

    def do_POST(self):
        s = self.server
        payload = json.loads(
            self.rfile.read(int(self.headers.get("Content-Length", 0))) or "{}"
        )
        code = 200
        data = {}
        if self.path == "/hook":
            s.hooks.append((self.headers.get("X-Emby-Token"), payload))
            return self.reply(503 if len(s.hooks) == 1 else 204)
        if self.path == "/api/auth/login/hash":
            s.passwords.append(payload["password"])
            data = {"token": str(len(s.passwords))}
        elif self.headers.get("Authorization") == "1":
            code = 401
        elif self.path == "/api/fs/mkdir":
            s.dirs.append(payload["path"])
        elif self.path == "/api/fs/get":
            if hasattr(s, "files"):
                s.length = s.files.get(payload["path"], 0)
            if not s.length:
                code = 404
            else:
                data = {"size": s.length + int(s.mismatch)}
        elif self.path == "/api/task/upload/info?tid=42":
            s.polls += 1
            data = {
                "state": 7 if getattr(s, "failed", False) else 1 if s.polls == 1 else 2
            }
        elif self.path == "/api/fs/list":
            data = {"content": [dict(name="test", is_dir=True)]}
        else:
            code = 403
        self.reply(data={"code": code, "data": data})

    def do_PUT(self):
        s = self.server
        s.puts.append(self.headers)
        s.length = len(self.rfile.read(int(self.headers["Content-Length"])))
        if hasattr(s, "files"):
            s.files[unquote(self.headers.get("File-Path", self.path))] = s.length
        self.reply(data={"code": 200, "data": {"task": {"id": "42"}}})

    def do_MKCOL(self):
        self.server.dirs.append(self.path)
        self.reply(201)

    def do_HEAD(self):
        if hasattr(self.server, "files"):
            self.server.length = self.server.files.get(unquote(self.path), 0)
        self.reply(200 if self.server.length else 404, length=self.server.length)


class Integration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, UMD_ALLOWED_DOWNLOAD_ROOTS=tmp.name)
        env.start()
        self.addCleanup(env.stop)
        with patch.object(crypto, "DATA", tmp.name):
            crypto.init_crypto()
        path = self.root / "history.db"
        h = History(str(path))
        h.conn.execute("INSERT INTO sections(name) VALUES('test')")
        h.conn.commit()
        self.assertEqual(h.conn.execute("pragma user_version").fetchone()[0], 11)
        h.conn.close()
        self.svc = SimpleNamespace(
            settings=SimpleNamespace(download_dir=tmp.name),
            dl=SimpleNamespace(tasks=[]),
            pan=SimpleNamespace(list_tasks_snapshot=list),
            tg_downloads=SimpleNamespace(list_tasks=list),
        )
        self.h = self.svc.integrations = Hub(self.svc, path)
        self.db = Database(path)
        self.assertEqual(self.db.one("pragma user_version")["user_version"], 13)
        self.assertTrue(self.db.one("SELECT 1 FROM sections WHERE name='test'"))
        p = patch.object(api, "get_service", return_value=self.svc)
        p.start()
        self.addCleanup(p.stop)
        app = FastAPI()
        api.install(app)
        self.client = TestClient(app)
        self.app = app
        self.s = s = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
        s.passwords = []
        s.polls = s.length = 0
        s.mismatch = False
        s.hooks = []
        s.puts = []
        s.dirs = []
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self.addCleanup(s.server_close)
        self.addCleanup(s.shutdown)
        self.url = "http://127.0.0.1:" + str(s.server_port)
        self.file = self.root / "中文 song.mp4"
        self.file.write_bytes(b"x" * 350000)

    def test_keys(self):
        c = self.client
        stats = "/api/v1/stats/summary"
        self.assertEqual(c.get(stats).status_code, 401)
        self.assertEqual(c.get("/api/integrations/config").status_code, 401)
        session = patch.object(auth, "verify_cookie_token", return_value={"id": 1})
        session.start()
        self.addCleanup(session.stop)
        self.assertEqual(
            c.post(
                "/api/integrations/keys", json={"name": "a", "scopes": ["stats:read"]}
            ).status_code,
            403,
        )
        c.headers["X-UMD-API"] = "1"
        data = c.post(
            "/api/integrations/keys", json=dict(name="a", scopes=["stats:read"])
        ).json()
        key = data["key"]
        c.headers.update({"Authorization": "Bearer " + key})
        self.assertEqual(set(c.get(stats).json()), set(api.Summary.model_fields))
        self.assertEqual(c.get("/api/v1/tasks").status_code, 403)
        self.assertEqual(
            c.post("/api/v1/parse", json={"url": self.url}).status_code, 403
        )
        self.assertNotIn(key, str(self.db.rows("select * from api_keys")))
        self.assertTrue(api.config()["keys"][0]["last_used_at"])
        del c.headers["authorization"]
        c.headers["X-API-Key"] = key
        self.assertEqual(c.get(stats).status_code, 200)
        c.delete("/api/integrations/keys/" + str(data["id"]))
        self.assertEqual(c.get(stats).status_code, 401)
        self.assertIn("/api/v1/tasks", c.get("/api/v1/openapi.json").json()["paths"])

    def test_task(self):
        c = self.client
        c.headers["X-API-Key"] = self.db.issue("k", ["tasks:read", "tasks:write"])[
            "key"
        ]
        self.svc.submit_input = lambda url: dict(cards=[dict(id="a", kind="video")])
        self.svc.list_cards = lambda: [
            dict(
                id="a",
                status="ready",
                video=dict(title="ok", options=[dict(audio_only=True, index=0)]),
            )
        ]
        self.svc.start_video_download = lambda cid, option_index, integration: dict(
            id=2, status="queued"
        )
        t = SimpleNamespace(
            cloud_group="task:2:x",
            video=SimpleNamespace(platform="site", title="ok"),
            status="queued",
            progress=0,
            speed=0,
        )
        self.svc.get_video_task = lambda i: t
        self.svc.dl.tasks = [t]
        self.assertEqual(
            c.post("/api/v1/parse", json={"url": self.url}).json()["title"], "ok"
        )
        p = dict(url=self.url, quality="audio")
        self.assertEqual(c.post("/api/v1/tasks", json=p).json()["id"], "v-x")
        self.assertEqual(
            c.post("/api/v1/tasks", json=dict(p, target_id=1)).status_code, 403
        )
        self.assertEqual(c.get("/api/v1/tasks/v-x").json()["status"], "queued")
        self.assertEqual(c.get("/api/v1/tasks").json()["items"][0]["id"], "v-x")

    def setup_sink(
        self, kind, policy="delete_after_verify", conflict="skip", mode="copy"
    ):
        local = kind == "local"
        self.dest = self.root / "dest"
        tid = api.target(
            api.Target(
                name=kind,
                type=kind,
                auth_mode="none"
                if local
                else "password"
                if kind == "openlist"
                else "basic",
                credentials=dict(username="alice", password="private-123"),
                base_url=str(self.dest) if local else self.url,
                allow_lan=True,
                default_path="/a",
                mode=mode,
                public_url="https://example.com",
            )
        )
        self.assertNotIn(b"private-123", api.target_row(tid)["credential_ref"])
        api.rule(
            api.Rule(
                name="r",
                target_id=tid,
                match_ext=".mp4",
                match_site="site",
                local_policy=policy,
                conflict_policy=conflict,
                path_template="{site}/{artist}",
            )
        )
        self.h.record(
            "v-1",
            path=str(self.file),
            site="site",
            title='x"\ny',
            ctx={"artist": "artist"},
        )
        return tid

    def process(self):
        job = self.db.one("SELECT * FROM archive_jobs WHERE status='PENDING'")
        self.h.process(
            job,
            api.target_row(job["target_id"]),
            self.db.one("SELECT * FROM integration_limits"),
        )
        return self.db.one("SELECT * FROM archive_jobs WHERE id=?", job["id"])

    def bundle(self, kind):
        self.s.files = {}
        self.db.save(
            "postprocess_rules",
            dict(enabled=1, match_ext="mp4", include_sidecars_in_archive=1),
        )
        for suffix in (".nfo", ".zh.srt", ".md"):
            self.file.with_suffix(suffix).write_text(suffix)
        self.setup_sink(kind, "keep")
        j = self.process()
        self.assertEqual(j["status"], "COMPLETED", j["error_msg"])
        if kind == "local":
            for suffix in (".nfo", ".zh.srt", ".md"):
                self.assertEqual(
                    (
                        self.dest / "a/site/artist" / self.file.with_suffix(suffix).name
                    ).read_text(),
                    suffix,
                )
        else:
            self.assertEqual(sorted(self.s.files.values()), [3, 4, 7, 350000])

    def test_bundle_openlist(self):
        self.bundle("openlist")

    def test_bundle_webdav(self):
        self.bundle("webdav")

    def test_bundle_local(self):
        self.bundle("local")

    def test_changed_bundle_blocks_deletion(self):
        self.db.save(
            "postprocess_rules", dict(enabled=1, include_sidecars_in_archive=1)
        )
        f = self.file.with_suffix(".nfo")
        f.write_bytes(b"old")
        self.setup_sink("local")
        f.write_bytes(b"new data")
        self.assertEqual(self.process()["status"], "ARCHIVE_FAILED")
        self.assertTrue(self.file.exists())

    def test_openlist(self):
        self.setup_sink("openlist")
        self.s.mismatch = True
        result = self.process()
        self.assertEqual(result["status"], "ARCHIVE_FAILED", result["error_msg"])
        self.assertTrue(self.file.exists())
        self.assertEqual(
            self.s.passwords[:2],
            [
                hashlib.sha256(
                    b"private-123-https://github.com/alist-org/alist"
                ).hexdigest()
            ]
            * 2,
        )
        self.assertEqual(self.s.dirs, ["/a", "/a/site", "/a/site/artist"])
        h = self.s.puts[0]
        self.assertEqual(h["File-Path"], quote("/a/site/artist/" + self.file.name))
        self.assertEqual(h["As-Task"], "true")
        self.assertEqual(h["Content-Length"], "350000")
        self.assertEqual(h["Content-Type"], "application/octet-stream")
        self.assertEqual(self.s.polls, 2)
        self.s.mismatch = False
        self.s.length = 0
        self.client.headers["X-API-Key"] = self.db.issue("a", ["archive:write"])["key"]
        self.assertEqual(
            self.client.post("/api/v1/tasks/v-1/archive", json={}).status_code, 202
        )
        job = self.process()
        self.assertEqual(job["retry_count"], 1)
        self.assertEqual(job["status"], "COMPLETED", job["error_msg"])
        self.assertEqual(job["uploaded_bytes"], 350000)
        self.assertFalse(self.file.exists())
        self.assertEqual(len(self.s.puts), 2)

    def test_webdav(self):
        self.setup_sink("webdav", "staging_only")
        self.assertEqual(self.process()["status"], "COMPLETED")
        self.assertEqual(self.s.length, 350000)
        self.assertTrue(self.file.exists())
        self.assertEqual(len(self.s.dirs), 3)

    def test_local(self):
        self.setup_sink("local", "keep", "rename_suffix", "hardlink")
        d = self.dest / "a/site/artist"
        d.mkdir(parents=True)
        (d / self.file.name).write_bytes(b"old")
        self.assertEqual(self.process()["status"], "COMPLETED")
        self.assertTrue(self.file.samefile(d / "中文 song (1).mp4"))
        self.assertEqual((d / self.file.name).read_bytes(), b"old")

    def test_skip(self):
        self.setup_sink("local")
        d = self.dest / "a/site/artist"
        d.mkdir(parents=True)
        (d / self.file.name).write_bytes(b"y" * 350000)
        self.assertEqual(self.process()["status"], "COMPLETED")
        self.assertTrue(self.file.exists())

    def test_changed(self):
        self.setup_sink("local")
        self.file.write_bytes(b"a")
        self.assertEqual(self.process()["status"], "ARCHIVE_FAILED")
        self.assertTrue(self.file.exists())

    def test_action(self):
        api.action(
            api.Action(
                name="a",
                url=self.url + "/hook",
                events=list(api.EVENTS),
                allow_lan=True,
                headers={"X-Emby-Token": "secret-token"},
                body_template={"title": "{{title}}", "event": "{{event}}"},
            )
        )
        blob = self.db.one("select headers_ref from webhook_actions")["headers_ref"]
        self.assertNotIn(b"secret-token", blob)
        self.assertEqual(unseal(blob)["headers"]["X-Emby-Token"], "secret-token")
        self.setup_sink("local", "keep")
        self.h.send_one()
        self.assertEqual(api.config()["deliveries"][0]["status"], "PENDING")
        self.assertFalse(self.h.send_one())
        self.db.run("UPDATE action_deliveries SET next_at=0")
        self.h.send_one()
        self.assertEqual(
            self.s.hooks[-1],
            ("secret-token", dict(event="download.completed", title='x"\ny')),
        )
        self.assertEqual(api.config()["deliveries"][0]["status"], "SENT")
        self.process()
        self.h.send_one()
        self.assertEqual(self.s.hooks[-1][1]["event"], "archive.completed")
        self.h.record("v-2", status="failed")
        self.h.send_one()
        self.assertEqual(self.s.hooks[-1][1]["event"], "download.failed")

    def test_remote_failure_and_event(self):
        api.action(
            api.Action(
                name="failed",
                events=["archive.failed"],
                url=self.url + "/hook",
                allow_lan=True,
                body_template={"event": "{{event}}"},
            )
        )
        self.s.failed = True
        self.setup_sink("openlist")
        job = self.process()
        self.assertEqual(job["status"], "ARCHIVE_FAILED")
        self.assertEqual(job["remote_task_id"], "42")
        self.assertTrue(self.file.exists())
        self.h.send_one()
        self.assertEqual(self.s.hooks[0][1]["event"], "archive.failed")

    def test_resume(self):
        from web_backend.integrations.service import video_id

        t = SimpleNamespace(
            video=SimpleNamespace(url="https://example.com/"),
            option=SimpleNamespace(format="m4a", kind="audio"),
            out_dir=str(self.root),
            cloud_group="task:3:uuid",
            live=False,
            status="paused",
            _integration={"rule_id": 4},
        )
        self.h.snapshot([t])
        t.cloud_group = "task:4:new"
        t._integration = {}
        self.h.restore([t])
        self.assertEqual(t._integration, {"rule_id": 4})
        self.assertEqual(video_id(t), "v-uuid")

    def test_streaming_and_move(self):
        from web_backend.integrations.sinks import chunks

        seen = []
        with self.file.open("rb") as f:
            parts = list(chunks(f, 350000, lambda n, length: seen.append(n)))
        self.assertGreater(len(parts), 2)
        self.assertEqual(seen[-1], 350000)
        self.setup_sink("local", mode="move")
        self.assertEqual(self.process()["status"], "COMPLETED")
        self.assertFalse(self.file.exists())
        self.assertEqual(
            (self.dest / "a/site/artist/中文 song.mp4").stat().st_size, 350000
        )

    def test_video_callback(self):
        from unittest.mock import Mock as Double

        from app import core
        from web_backend.service import WebAppService

        video = core.ParsedVideo(
            "https://example.org",
            {"id": "demo", "extractor_key": "test"},
            "demo",
            "site",
            1,
            "artist",
            [],
        )
        task = core.DownloadTask(
            video, core.QualityOption("HD", "hd", "best", "video"), str(self.root)
        )
        task.filepath = str(self.file)
        task.status = core.DONE
        task._integration = {"partition_id": 1}
        hist = History(self.db.path)
        self.addCleanup(hist.conn.close)
        self.svc.history = hist
        self.svc._task_recorded = set()
        self.svc._last_task_emit = {}
        self.svc.bus = Double()
        self.svc.traffic = Double()
        self.svc.log = Double()
        WebAppService._on_task_update(self.svc, task)
        WebAppService._on_task_update(self.svc, task)
        self.h.record(**self.h.events.get_nowait())
        self.assertTrue(self.h.events.empty())
        self.assertEqual(
            self.db.one("SELECT section_id FROM downloads")["section_id"], 1
        )
        self.assertEqual(
            self.db.one("SELECT status FROM integration_tasks")["status"], "done"
        )

    def test_guards(self):
        for url in ("file:///etc/passwd", self.url, "http://169.254.169.254"):
            with self.assertRaises(Failure):
                request("GET", url, {})
        for p in ("../x", "/%2e%2e", "..\\x"):
            with self.assertRaises(Failure):
                path_join(p)


if __name__ == "__main__":
    unittest.main()
