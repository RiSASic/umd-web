"""Queue and REST tests on disposable history, authenticated keys and real video."""

import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts import test_integrations as stage1
from scripts.test_stage2_media import clip
from web_backend import media_meta


class MediaQueue(unittest.TestCase):
    def setUp(self):
        stage1.Integration.setUp(self)
        for key in ("THUMBS_DIR", "META_CACHE_DIR"):
            change = patch.object(media_meta, key, self.root / key)
            change.start()
            self.addCleanup(change.stop)
        self.engine = self.h.media
        self.paths = [clip(self.root / f"{n}.mp4") for n in range(2)]
        self.ids = [
            self.db.save(
                "downloads",
                dict(
                    vkey=f"t:{i}",
                    title=f"video{i}",
                    platform="site",
                    filepath=str(p),
                    size=p.stat().st_size,
                    ts=1,
                ),
            )
            for i, p in enumerate(self.paths)
        ]
        self.pid = self.db.one("SELECT id FROM sections WHERE name='test'")["id"]
        self.db.save(
            "webhook_actions",
            dict(
                enabled=1,
                events_json=json.dumps(["postprocess.completed", "postprocess.failed"]),
            ),
        )
        self.reader = {"X-API-Key": self.db.issue("r", ["tasks:read"])["key"]}
        self.writer = {"X-API-Key": self.db.issue("w", ["tasks:write"])["key"]}

    def job(self, jid):
        return self.db.one("SELECT * FROM media_jobs WHERE id=?", jid)

    def submit(self, **params):
        data = dict(input_ids=self.ids, partition_id=self.pid, delete_sources=True)
        response = self.client.post(
            "/api/v1/media/merge", json={**data, **params}, headers=self.writer
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["id"]

    def execute(self, jid, status):
        self.engine.execute(self.job(jid))
        row = self.job(jid)
        self.assertEqual(row["status"], status, row["error_msg"])
        self.assertFalse(list(self.root.glob(".umd-*")))
        return row

    def event(self, jid):
        return json.loads(
            self.db.one(
                "SELECT payload_json FROM action_deliveries WHERE task_id=?", jid
            )["payload_json"]
        )

    def assert_originals(self):
        for hid, path in zip(self.ids, self.paths):
            self.assertTrue(path.is_file())
            self.assertEqual(self.h.history(hid)["file_path"], str(path))

    def test_merge_register_then_remove(self):
        jid = self.submit(filename="merged.mp4")
        row = self.execute(jid, "completed")
        self.assertEqual(row["progress"], 100)
        (hid,) = json.loads(row["output_task_ids_json"])
        item = self.db.one("SELECT * FROM downloads WHERE id=?", hid)
        path = Path(item["filepath"])
        self.assertEqual(path.name, "merged.mp4")
        self.assertEqual(item["section_id"], self.pid)
        self.assertEqual(item["size"], path.stat().st_size)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        self.assertEqual(json.loads(item["meta"])["sha256"], digest)
        self.assertGreater((media_meta.THUMBS_DIR / f"{hid}.jpg").stat().st_size, 0)
        self.assertFalse(any(p.exists() for p in self.paths))
        self.assertFalse(any(self.h.history(i) for i in self.ids))
        event = self.event(jid)
        self.assertEqual(event["event"], "postprocess.completed")
        self.assertEqual(event["output_files"], [str(path)])
        self.assertEqual(event["output_type"], "merge")

    def test_late_failure_preserves_sources_and_destination(self):
        dest = self.root / "existing.mp4"
        dest.write_bytes(b"do not replace")
        jid = self.submit(filename=dest.name)
        self.execute(jid, "failed")
        self.assert_originals()
        self.assertEqual(dest.read_bytes(), b"do not replace")
        self.assertEqual(self.event(jid)["event"], "postprocess.failed")
        self.assertEqual(len(self.db.rows("SELECT * FROM downloads")), 2)

    def test_missing_thumbnail_preserves_sources(self):
        jid = self.submit()
        with patch.object(media_meta, "ensure_thumbnail", return_value=None):
            row = self.execute(jid, "completed")
        self.assertTrue(row["error_msg"])
        self.assert_originals()

    def test_scopes_cancel_and_trim(self):
        base = "/api/v1/media/"
        trim = dict(input_ids=self.ids[:1], start_sec=0.4, end_sec=1.6, precise=True)
        for route, data in [
            ("merge", dict(input_ids=self.ids)),
            ("trim", trim),
            (f"{self.ids[0]}/postprocess", dict(job_type="sidecar_nfo")),
        ]:
            self.assertEqual(
                self.client.post(
                    base + route, json=data, headers=self.reader
                ).status_code,
                403,
            )
        jid = self.submit()
        for url in [base + "jobs", base + "jobs/" + jid]:
            self.assertEqual(self.client.get(url).status_code, 401)
            self.assertEqual(self.client.get(url, headers=self.writer).status_code, 403)
            self.assertEqual(self.client.get(url, headers=self.reader).status_code, 200)
        cancel = base + f"jobs/{jid}/cancel"
        self.assertEqual(self.client.post(cancel, headers=self.reader).status_code, 403)
        self.assertEqual(self.client.post(cancel, headers=self.writer).status_code, 200)
        self.execute(jid, "cancelled")
        self.assert_originals()
        jid = self.client.post(base + "trim", json=trim, headers=self.writer).json()[
            "id"
        ]
        row = self.execute(jid, "completed")
        self.assertEqual(len(json.loads(row["output_task_ids_json"])), 1)
        self.assert_originals()

    def test_sidecar_from_api(self):
        res = self.client.post(
            f"/api/v1/media/{self.ids[0]}/postprocess",
            json=dict(job_type="sidecar_nfo"),
            headers=self.writer,
        )
        self.execute(res.json()["id"], "completed")
        self.assertTrue(self.paths[0].with_suffix(".nfo").exists())
        self.assert_originals()

    def test_automatic_chain_before_archive(self):
        api = stage1.api
        tid = api.target(
            api.Target(
                name="sink",
                type="local",
                base_url=str(self.root / "sink"),
                auth_mode="none",
            )
        )
        api.rule(
            api.Rule(
                name="sink", target_id=tid, match_ext="mp4", path_template="{site}"
            )
        )
        self.db.save(
            "postprocess_rules",
            dict(
                enabled=1,
                enable_nfo=1,
                enable_text_export=1,
                match_ext="mp4",
                match_site="site",
                include_sidecars_in_archive=1,
            ),
        )
        self.h.record("v-test", hid=self.ids[0])
        for kind in ("sidecar_nfo", "sidecar_text"):
            self.assertIsNone(self.db.one("SELECT * FROM archive_jobs"))
            job = self.db.one("SELECT * FROM media_jobs WHERE status='queued'")
            self.assertEqual(job["job_type"], kind)
            self.execute(job["id"], "completed")
        row = stage1.Integration.process(self)
        self.assertEqual(row["status"], "COMPLETED", row["error_msg"])
        self.assertEqual(
            {p.suffix for p in (self.root / "sink").rglob("*") if p.is_file()},
            {".mp4", ".md", ".nfo"},
        )

    def test_grouped_telegram(self):
        import zipfile

        tasks = []
        self.db.save(
            "postprocess_rules",
            dict(enabled=1, match_site="telegram", enable_cbz=1, match_ext="jpg"),
        )
        for i in (10, 2):
            f = self.root / f"{i}.jpg"
            f.write_bytes(str(i).encode())
            tasks.append(dict(id=i, status="queued", filepath=str(f)))
        self.engine.bind_images(tasks)
        for t in tasks:
            self.assertIsNone(self.db.one("SELECT * FROM media_jobs"))
            hid = self.db.save(
                "downloads",
                dict(
                    vkey=str(t["id"]),
                    filepath=t["filepath"],
                    platform="Telegram",
                    title="album",
                    ts=1,
                ),
            )
            self.h.record("tg-" + str(t["id"]), hid=hid)
        j = self.db.one("SELECT * FROM media_jobs")
        row = self.execute(j["id"], "completed")
        with zipfile.ZipFile(json.loads(row["output_files_json"])[0]) as z:
            self.assertEqual(z.namelist(), ["2.jpg", "10.jpg", "ComicInfo.xml"])


if __name__ == "__main__":
    unittest.main()
