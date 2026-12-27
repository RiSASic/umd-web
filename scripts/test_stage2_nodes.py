"""Local-only processor and downloader contract checks."""

import base64
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.history import History
from web_backend import auth, crypto
from web_backend.integrations import api
from web_backend.integrations.db import Database, unseal
from web_backend.integrations.service import Hub
from web_backend.integrations.sinks import Failure
from web_backend.postprocess import nodes

MAGNET = "magnet:?xt=urn:btih:" + "a" * 40 + "&tr=private"
TORRENT = base64.b64encode(b"d4:infod4:name3:fooee").decode()


class Peer(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data, status=200, cookie=False):
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(status)
        if cookie:
            self.send_header("Set-Cookie", "SID=test; HttpOnly; path=/")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if (
            self.path == "/api/v2/torrents/categories"
            and self.headers.get("Cookie") == "SID=test"
        ):
            return self.reply({"films": {}})
        if self.headers.get("Authorization") != "Bearer worker-secret":
            return self.reply({}, 401)
        if self.path == "/health":
            return self.reply({"ok": True})
        if self.path == "/jobs/xyz":
            return self.reply(self.server.result)
        self.reply({}, 404)

    def do_POST(self):
        s = self.server
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if (
            self.path == "/jobs"
            and self.headers.get("Authorization") == "Bearer worker-secret"
        ):
            s.job = json.loads(body)
            root = Path(s.job["output_dir"])
            (root / "out.txt").write_text("result")
            s.result = {
                "status": "completed",
                "output_files": ["../escape.txt" if s.escape else "out.txt"],
            }
            if s.hook:
                s.hook(s)
            return self.reply({"remote_job_id": "xyz"}, 202)
        if self.path == "/api/v2/auth/login":
            if parse_qs(body.decode()) == {
                "username": ["test"],
                "password": ["qb-secret"],
            }:
                return self.reply(b"Ok.", cookie=True)
            return self.reply(b"Fails.")
        if (
            self.path == "/api/v2/torrents/add"
            and self.headers.get("Cookie") == "SID=test"
        ):
            s.payload = body
            return self.reply(b"Fails." if s.fail else b"Ok.")
        if self.path == "/jsonrpc":
            s.rpc = json.loads(body)
            if s.fail or s.rpc["params"][0] != "token:aria-secret":
                return self.reply({"error": {"message": "redacted"}})
            return self.reply({"result": "abcdef"})
        return self.reply({}, 403)


class Nodes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        with patch.object(crypto, "DATA", tmp.name):
            crypto.init_crypto()
        dbpath = self.root / "db"
        with sqlite3.connect(dbpath) as conn:
            conn.execute("pragma user_version=12")
        conn.close()
        self.db = Database(dbpath)
        self.hub = SimpleNamespace(db=self.db, emit=Mock())
        session = patch.object(auth, "verify_cookie_token", return_value={"id": 1})
        service = patch.object(
            api, "get_service", return_value=SimpleNamespace(integrations=self.hub)
        )
        for ctx in (service, session):
            ctx.start()
            self.addCleanup(ctx.stop)
        app = FastAPI()
        api.install(app)
        self.client = TestClient(app)
        self.client.headers["X-UMD-API"] = "1"
        self.key = {"X-API-Key": self.db.issue("worker", ["tasks:write"])["key"]}
        self.s = s = ThreadingHTTPServer(("127.0.0.1", 0), Peer)
        s.escape = s.fail = False
        s.hook = None
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self.addCleanup(s.server_close)
        self.addCleanup(s.shutdown)
        self.base = {
            "base_url": f"http://127.0.0.1:{s.server_port}",
            "name": "test",
            "allow_private_net": True,
        }

    def add(self, kind, **kw):
        r = self.client.post("/api/integrations/" + kind, json={**self.base, **kw})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["id"]

    def test_qb(self):
        self.assertEqual(
            self.client.post("/api/v1/delegate", json={"url": MAGNET}).status_code, 401
        )
        i = self.add(
            "downloaders",
            type="qbittorrent",
            credentials={"username": "test", "password": "qb-secret"},
            default_save_path="/data",
            default_tags="umd",
            is_default_bt=True,
        )
        self.assertEqual(
            self.client.post(f"/api/integrations/downloaders/{i}/test").json()[
                "categories"
            ],
            ["films"],
        )
        r = self.client.post(
            "/api/v1/tasks", headers=self.key, json={"url": MAGNET, "category": "films"}
        )
        self.assertEqual(r.status_code, 202, r.text)
        self.assertEqual(
            parse_qs(self.s.payload.decode()),
            {
                "urls": [MAGNET],
                "savepath": ["/data"],
                "tags": ["umd"],
                "category": ["films"],
            },
        )
        self.hub.emit.assert_called_once()
        self.assertEqual(self.hub.emit.call_args.args[0], "delegation.submitted")
        self.assertNotIn("tr=private", self.client.get("/api/integrations/nodes").text)
        self.assertNotIn("qb-secret", self.client.get("/api/integrations/nodes").text)
        self.assertNotIn(
            b"qb-secret",
            self.db.one("SELECT credential_ref FROM external_downloaders")[
                "credential_ref"
            ],
        )
        self.assertEqual(
            self.client.post(
                "/api/integrations/delegate", json={"torrent_base64": TORRENT}
            ).status_code,
            200,
        )
        self.assertIn(base64.b64decode(TORRENT), self.s.payload)
        self.s.fail = True
        self.assertEqual(
            self.client.post(
                "/api/v1/delegate", headers=self.key, json={"url": MAGNET}
            ).status_code,
            400,
        )
        self.assertEqual(
            self.db.one("SELECT status FROM delegated_tasks ORDER BY id DESC LIMIT 1")[
                "status"
            ],
            "failed",
        )

    def test_aria(self):
        self.assertIsNone(nodes.delegate(self.hub, {"url": MAGNET}))
        self.add("downloaders", type="qbittorrent", is_default_bt=True)
        i = self.add(
            "downloaders",
            type="aria2",
            credentials={"token": "aria-secret"},
            is_default_bt=True,
        )
        self.assertEqual(
            self.db.one(
                "SELECT count(*) AS n FROM external_downloaders WHERE is_default_bt"
            )["n"],
            1,
        )
        self.assertEqual(
            self.client.post(f"/api/integrations/downloaders/{i}/test").status_code, 200
        )
        for payload, method in [
            ({"url": MAGNET}, "addUri"),
            ({"torrent_base64": TORRENT}, "addTorrent"),
        ]:
            r = self.client.post(
                "/api/v1/delegate",
                headers=self.key,
                json=dict(**payload, save_path="/media"),
            )
            self.assertEqual(r.json()["remote_ref"], "abcdef")
            self.assertEqual(self.s.rpc["method"], "aria2." + method)
            self.assertEqual(self.s.rpc["params"][-1], {"dir": "/media"})
        self.s.fail = True
        self.assertEqual(
            self.client.post(
                "/api/v1/delegate", headers=self.key, json={"url": MAGNET}
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.delete(f"/api/integrations/downloaders/{i}").json()["deleted"],
            1,
        )

    def worker(self, callback=False):
        i = self.add(
            "processors",
            auth_header={"Authorization": "Bearer worker-secret"},
            allowed_exts_json=["mp4"],
            presets_json=["sub"],
            timeout_sec=4,
            callback_mode="webhook_callback" if callback else "polling",
        )
        self.assertEqual(
            self.client.post(f"/api/integrations/processors/{i}/test").status_code, 200
        )
        ciphertext = self.db.one("SELECT auth_header_ref FROM external_processors")[
            "auth_header_ref"
        ]
        self.assertNotIn(b"worker-secret", ciphertext)
        self.assertEqual(unseal(ciphertext)["Authorization"], "Bearer worker-secret")
        job = {"id": "local", "processor_id": i, "status": "running"}
        self.db.save("media_jobs", job)
        p = self.root / "in.mp4"
        p.write_bytes(b"input")
        return nodes.run(
            self.hub,
            job,
            [p],
            {"preset": "sub"},
            {"title": "test"},
            self.root / "out",
            lambda n: None,
            lambda: False,
        )

    def test_register_and_archive_worker_output(self):
        dbpath = self.root / "history.db"
        History(str(dbpath)).conn.close()
        service = SimpleNamespace(settings=SimpleNamespace(download_dir=str(self.root)))
        hub = service.integrations = Hub(service, dbpath)
        destination = self.root / "dest"
        with (
            patch.dict(os.environ, UMD_ALLOWED_DOWNLOAD_ROOTS=str(self.root)),
            patch.object(api, "get_service", return_value=service),
        ):
            processor = self.add(
                "processors",
                auth_header={"Authorization": "Bearer worker-secret"},
                output_subdir="processed",
            )
            tid = api.target(
                api.Target(name="out", type="local", base_url=str(destination))
            )
            api.rule(
                api.Rule(
                    name="txt", target_id=tid, match_ext="txt", path_template="{site}"
                )
            )
            hub.db.save(
                "webhook_actions",
                {
                    "enabled": 1,
                    "events_json": json.dumps(
                        ["postprocess.completed", "archive.completed"]
                    ),
                },
            )
            inputs = []
            for name in ("one", "two"):
                file = self.root / (name + ".mp4")
                file.write_bytes(b"input")
                inputs.append(
                    hub.db.save(
                        "downloads",
                        {
                            "vkey": name,
                            "title": name,
                            "platform": "site",
                            "filepath": str(file),
                            "size": 5,
                            "ts": 1,
                        },
                    )
                )
            key = hub.db.issue("write", ["tasks:write"])["key"]
            response = self.client.post(
                f"/api/v1/media/{inputs[0]}/postprocess",
                json={
                    "input_ids": inputs,
                    "job_type": "external_worker",
                    "processor_id": processor,
                },
                headers={"X-API-Key": key},
            )
            self.assertEqual(response.status_code, 200, response.text)
            jid = response.json()["id"]
            hub.media.execute(hub.db.one("SELECT * FROM media_jobs WHERE id=?", jid))
            done = hub.db.one("SELECT * FROM media_jobs WHERE id=?", jid)
            self.assertEqual(done["status"], "completed", done["error_msg"])
            self.assertEqual(
                [f["metadata"]["title"] for f in self.s.job["input_files"]],
                ["one", "two"],
            )
            (hid,) = json.loads(done["output_task_ids_json"])
            self.assertEqual(hub.history(hid)["file_path"], str(self.root / "out.txt"))
            job = hub.db.one("SELECT * FROM archive_jobs WHERE history_id=?", hid)
            hub.process(
                job, api.target_row(tid), hub.db.one("SELECT * FROM integration_limits")
            )
            self.assertEqual((destination / "site" / "out.txt").read_text(), "result")
            self.assertEqual(
                [
                    e["event"]
                    for e in hub.db.rows(
                        "SELECT event FROM action_deliveries ORDER BY id"
                    )
                ],
                ["postprocess.completed", "archive.completed"],
            )
            self.assertFalse(list(self.root.glob(".umd-*")))

    def test_poll(self):
        self.assertEqual(self.worker()[0].read_text(), "result")
        self.assertEqual(self.s.job["input_files"][0]["size"], 5)
        self.assertEqual(
            self.db.one("SELECT remote_job_id FROM media_jobs")["remote_job_id"], "xyz"
        )

    def test_callback(self):
        codes = []

        def send(s):
            path = "/api/v1/processors/callback/local"
            for token in ["invalid", s.job["callback_token"], s.job["callback_token"]]:
                codes.append(
                    self.client.post(
                        path,
                        headers={"Authorization": "Bearer " + token},
                        json=s.result,
                    ).status_code
                )

        self.s.hook = send
        self.assertEqual(self.worker(True)[0].read_text(), "result")
        self.assertEqual(codes, [401, 200, 409])
        self.assertNotIn(
            self.s.job["callback_token"], str(self.db.rows("SELECT * FROM media_jobs"))
        )

    def test_escape(self):
        outside = self.root / "escape.txt"
        self.s.escape = True
        outside.write_text("unchanged")
        with self.assertRaises(Failure):
            self.worker()
        link = self.root / "out" / "link"
        link.symlink_to(outside)
        with self.assertRaises(Failure):
            nodes._outputs(link.parent, ["link"])
        self.assertEqual(outside.read_text(), "unchanged")

    def test_lan_and_edit(self):
        i = self.add(
            "processors",
            allow_private_net=False,
            auth_header={"Authorization": "Bearer worker-secret"},
        )
        self.assertEqual(
            self.client.post(f"/api/integrations/processors/{i}/test").status_code, 400
        )
        self.assertEqual(self.add(f"processors?id={i}"), i)
        self.assertEqual(
            self.client.post(f"/api/integrations/processors/{i}/test").status_code, 200
        )
        self.assertEqual(
            self.client.post(
                f"/api/integrations/processors?id={i}",
                json={**self.base, "base_url": "https://example.org"},
            ).status_code,
            400,
        )


if __name__ == "__main__":
    unittest.main()
