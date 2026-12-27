"""Web-only schema extension. One short SQLite transaction per unit of work."""

import hashlib
import json
import secrets
import sqlite3
import time
from contextlib import contextmanager

from app import secure_store
from ..postprocess.schema import SCHEMA as MEDIA_SCHEMA

SCOPES = ("stats:read", "tasks:read", "tasks:write", "archive:write")
EVENTS = (
    "download.completed",
    "download.failed",
    "archive.completed",
    "archive.failed",
    "postprocess.completed",
    "postprocess.failed",
    "delegation.submitted",
)
SCHEMA = """
CREATE TABLE IF NOT EXISTS api_keys(
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, key_prefix TEXT, key_hash TEXT UNIQUE,
 scopes_json TEXT, last_used_at REAL, enabled INTEGER DEFAULT 1, created_at REAL);
CREATE TABLE IF NOT EXISTS archive_targets(
 id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, type TEXT, base_url TEXT, public_url TEXT,
 auth_mode TEXT, credential_ref BLOB, default_path TEXT, max_concurrency INTEGER,
 speed_limit_kbps INTEGER, options_json TEXT, enabled INTEGER, created_at REAL, updated_at REAL);
CREATE TABLE IF NOT EXISTS archive_rules(
 id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, priority INTEGER, match_partition_id INTEGER,
 match_site TEXT, match_ext TEXT, target_id INTEGER REFERENCES archive_targets(id),
 path_template TEXT, local_policy TEXT, conflict_policy TEXT, enabled INTEGER);
CREATE TABLE IF NOT EXISTS integration_resume(signature TEXT PRIMARY KEY, id TEXT, context_json TEXT);
CREATE TABLE IF NOT EXISTS integration_tasks(
 id TEXT PRIMARY KEY, history_id INTEGER, title TEXT, site TEXT, partition_id INTEGER,
 file_path TEXT, status TEXT, size INTEGER, context_json TEXT, created_at REAL, updated_at REAL);
CREATE INDEX IF NOT EXISTS it_history ON integration_tasks(history_id);
CREATE TABLE IF NOT EXISTS archive_jobs(
 id INTEGER PRIMARY KEY AUTOINCREMENT, download_task_id TEXT, history_id INTEGER,
 target_id INTEGER REFERENCES archive_targets(id), local_path TEXT, remote_path TEXT,
 file_size INTEGER, uploaded_bytes INTEGER DEFAULT 0, remote_task_id TEXT, status TEXT,
 retry_count INTEGER DEFAULT 0, error_msg TEXT DEFAULT '', created_at REAL, updated_at REAL,
 finished_at REAL, local_policy TEXT, conflict_policy TEXT, fingerprint TEXT,
 context_json TEXT, public_url TEXT DEFAULT '', UNIQUE(download_task_id,target_id));
CREATE INDEX IF NOT EXISTS aj_status ON archive_jobs(status,id);
CREATE INDEX IF NOT EXISTS aj_history ON archive_jobs(history_id);
CREATE TABLE IF NOT EXISTS webhook_actions(
 id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, events_json TEXT, match_partition_id INTEGER,
 method TEXT, url TEXT, headers_ref BLOB, body_template TEXT, timeout_sec INTEGER,
 allow_lan INTEGER, enabled INTEGER, last_status TEXT, last_error TEXT, last_triggered_at REAL);
CREATE TABLE IF NOT EXISTS action_deliveries(
 id INTEGER PRIMARY KEY AUTOINCREMENT, action_id INTEGER, event TEXT, task_id TEXT,
 payload_json TEXT, attempts INTEGER DEFAULT 0, status TEXT, next_at REAL, error TEXT, created_at REAL);
CREATE INDEX IF NOT EXISTS delivery_due ON action_deliveries(status,next_at);
CREATE TABLE IF NOT EXISTS integration_limits(
 id INTEGER PRIMARY KEY, concurrency INTEGER, speed_limit_kbps INTEGER);
INSERT OR IGNORE INTO integration_limits VALUES(1,2,0);
"""


def seal(value):
    if not secure_store.available():
        raise RuntimeError("Encryption unavailable")
    return secure_store.protect(json.dumps(value, ensure_ascii=False).encode())


def unseal(data):
    return json.loads(secure_store.unprotect(data))


class Database:
    def __init__(self, path):
        self.path = str(path)
        with self.tx() as c:
            version = c.execute("PRAGMA user_version").fetchone()[0]
            if version not in (11, 12, 13):
                raise RuntimeError(f"Unexpected history schema {version}")
            for stmt in (SCHEMA + MEDIA_SCHEMA).split(";"):
                if stmt.strip():
                    c.execute(stmt)
            c.execute("PRAGMA user_version=13")

    @contextmanager
    def tx(self, write=True):
        c = sqlite3.connect(self.path, timeout=10)
        c.row_factory = sqlite3.Row
        try:
            with c:
                if write:
                    c.execute("BEGIN IMMEDIATE")
                yield c
        finally:
            c.close()

    def rows(self, sql, *args):
        with self.tx(False) as c:
            return [dict(r) for r in c.execute(sql, args)]

    def one(self, sql, *args):
        rows = self.rows(sql, *args)
        return rows[0] if rows else None

    def run(self, sql, *args):
        with self.tx() as c:
            return c.execute(sql, args).rowcount

    def issue(self, name, scopes):
        if not scopes or not set(scopes) <= set(SCOPES):
            raise ValueError("无效权限")
        key = "umd_" + secrets.token_urlsafe(36)
        with self.tx() as c:
            kid = c.execute(
                "INSERT INTO api_keys(name,key_prefix,key_hash,scopes_json,created_at) VALUES(?,?,?,?,?)",
                (
                    name,
                    key[:12],
                    hashlib.sha256(key.encode()).hexdigest(),
                    json.dumps(sorted(set(scopes))),
                    time.time(),
                ),
            ).lastrowid
        return {"id": kid, "key": key}

    def authenticate(self, key):
        if not key or len(key) > 128:
            return None
        with self.tx() as c:
            row = c.execute(
                "UPDATE api_keys SET last_used_at=? WHERE key_hash=? AND enabled=1 RETURNING scopes_json",
                (time.time(), hashlib.sha256(key.encode()).hexdigest()),
            ).fetchone()
        return set(json.loads(row[0])) if row else None

    def save(self, table, values, ident=None):
        # table and field names are selected by typed handlers only.
        with self.tx() as c:
            if ident is None:
                fields = ",".join(values)
                marks = ",".join("?" for _ in values)
                return c.execute(
                    f"INSERT INTO {table} ({fields}) VALUES ({marks})",
                    tuple(values.values()),
                ).lastrowid
            fields = ",".join(f"{k}=?" for k in values)
            if not c.execute(
                f"UPDATE {table} SET {fields} WHERE id=?", (*values.values(), ident)
            ).rowcount:
                raise ValueError("配置不存在")
            return ident
