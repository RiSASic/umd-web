"""Protocol adapters. No redirects, environment proxies or unbounded reads."""

import base64
import hashlib
import http.client
import ipaddress
import json
import os
import re
import socket
import tempfile
import time
from abc import ABC, abstractmethod
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit
from xml.etree import ElementTree

from .. import storage
from .db import unseal


class Failure(Exception):
    """Only fixed messages may reach the delivery log."""


def path_join(*parts):
    out = []
    for part in parts:
        for s in part.split("/"):
            if not s:
                continue
            if (
                s.strip() in ("", ".", "..")
                or re.search(r"[\x00-\x1f\\\x7f]", s)
                or unquote(s) != s
            ):
                raise Failure("不安全的路径")
            out.append(s)
    return "/" + "/".join(out)


def validate(url):
    try:
        u = urlsplit(url)
        _ = u.port
    except ValueError:
        raise Failure("地址格式错误") from None
    if (
        u.scheme not in ("https", "http")
        or not u.hostname
        or u.username is not None
        or u.fragment
        or "\\" in url
        or any(ord(c) <= 32 for c in url)
    ):
        raise Failure("仅允许 HTTP(S) 地址，不接受内嵌账号")
    return u


def request(method, url, headers, body=None, *, lan=False, timeout=30, progress=None):
    u = validate(url)
    port = u.port or (443 if u.scheme == "https" else 80)
    addr = socket.getaddrinfo(u.hostname, port, type=socket.SOCK_STREAM)
    for a in addr:
        ip = ipaddress.ip_address(a[4][0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if (
            ip.is_link_local
            or ip.is_multicast
            or ip.is_unspecified
            or (not lan and not ip.is_global)
        ):
            raise Failure("目标地址被安全策略拦截")
    cls = (
        http.client.HTTPSConnection
        if u.scheme == "https"
        else http.client.HTTPConnection
    )
    conn = cls(u.hostname, port, timeout=timeout)

    # Connect only to checked addresses while retaining original Host and TLS SNI.
    def connect(*args, **kw):
        for a in addr:
            try:
                return socket.create_connection((a[4][0], port), timeout)
            except OSError:
                continue
        raise Failure("连接失败")

    conn._create_connection = connect
    try:
        path = (u.path or "/") + ("?" + u.query if u.query else "")
        if isinstance(body, Path):
            with body.open("rb") as f:
                size = os.fstat(f.fileno()).st_size
                conn.putrequest(method, path)
                for k, v in headers.items():
                    conn.putheader(k, v)
                conn.putheader("Content-Length", str(size))
                conn.endheaders()
                try:
                    for chunk in chunks(f, size, progress):
                        conn.send(chunk)
                except BrokenPipeError:
                    # A gateway may answer 401 before consuming the upload.
                    # Only a complete error response is actionable in this case.
                    r = conn.getresponse()
                    if r.status < 400:
                        raise Failure("传输中断")
                    return r.status, r.headers, b""
        else:
            conn.request(method, path, body, headers)
        r = conn.getresponse()
        raw = r.read(4194305)
        if len(raw) > 4194304:
            raise Failure("响应过大")
        return r.status, r.headers, raw
    finally:
        conn.close()


def chunks(f, size, progress):
    n = 0
    while n < size:
        b = f.read(min(128 * 1024, size - n))
        if not b:
            raise Failure("源文件被截断")
        progress(n, len(b))
        yield b
        n += len(b)
    progress(n, 0)


class ArchiveTarget(ABC):
    def __init__(self, row):
        self.base = row["base_url"].rstrip("/")
        self.opts = json.loads(row["options_json"])
        self.auth = unseal(row["credential_ref"])
        self.mode = row["auth_mode"]

    def mkdir(self, path):
        current = "/"
        for p in path_join(path).strip("/").split("/"):
            if p:
                current = path_join(current, p)
                self.create(current)

    @abstractmethod
    def create(self, path): ...
    @abstractmethod
    def browse(self, path): ...
    @abstractmethod
    def size(self, path): ...
    @abstractmethod
    def upload(self, src, path, overwrite, progress): ...
    def verify(self, path, size):
        if self.size(path) != size:
            raise Failure("远端大小不匹配")


class Local(ArchiveTarget):
    def dest(self, path):
        root = storage.resolve_authorized_path(self.base or "/")
        p = root / path_join(path).lstrip("/")
        if p.resolve() != p:
            raise Failure("不允许符号链接")
        return p

    def create(self, path):
        self.dest(path).mkdir(parents=True, exist_ok=True)

    def browse(self, path):
        return sorted(
            p.name
            for p in self.dest(path).iterdir()
            if not p.is_symlink() and p.is_dir()
        )

    def size(self, path):
        p = self.dest(path)
        if p.is_dir():
            raise Failure("目标是目录")
        return p.stat().st_size if p.exists() else None

    def upload(self, src, path, overwrite, progress):
        dest = self.dest(path)
        if dest.exists() and dest.samefile(src):
            raise Failure("源和目标相同")
        with tempfile.TemporaryDirectory(dir=dest.parent) as d:
            tmp = Path(d) / "payload"
            if self.opts.get("mode") == "hardlink":
                os.link(src, tmp)
                progress(src.stat().st_size, 0)
            else:
                with src.open("rb") as f, tmp.open("xb") as out:
                    for chunk in chunks(f, src.stat().st_size, progress):
                        out.write(chunk)
                    out.flush()
                    os.fsync(out.fileno())
            (os.replace if overwrite else os.link)(tmp, dest)


class WebDAV(ArchiveTarget):
    def call(self, method, path, body=None, headers=None, progress=None):
        h = dict(headers or {})
        if self.mode == "basic":
            h["Authorization"] = (
                "Basic "
                + base64.b64encode(
                    (self.auth["username"] + ":" + self.auth["password"]).encode()
                ).decode()
            )
        if self.mode == "token":
            h["Authorization"] = "Bearer " + self.auth["token"]
        return request(
            method,
            self.base + quote(path_join(path)),
            h,
            body,
            lan=self.opts["allow_lan"],
            progress=progress,
        )

    def create(self, path):
        status, _, _ = self.call("MKCOL", path)
        if status not in (201, 405):
            raise Failure(f"MKCOL HTTP {status}")

    def browse(self, path):
        status, _, data = self.call("PROPFIND", path, headers={"Depth": "1"})
        if status != 207:
            raise Failure(f"PROPFIND HTTP {status}")
        root = ElementTree.fromstring(data)
        result = []
        for r in root.findall("{DAV:}response"):
            href = unquote(urlsplit(r.findtext("{DAV:}href", "")).path).rstrip("/")
            if (
                href
                != unquote(urlsplit(self.base + quote(path_join(path))).path).rstrip(
                    "/"
                )
                and r.find(".//{DAV:}collection") is not None
            ):
                result.append(href.split("/")[-1])
        return result

    def size(self, path):
        code, h, _ = self.call("HEAD", path)
        if code == 404:
            return None
        if code != 200 or "Content-Length" not in h:
            raise Failure(f"HEAD HTTP {code}，无法确认大小")
        return int(h["Content-Length"])

    def upload(self, src, path, overwrite, progress):
        h = {"Content-Type": "application/octet-stream"}
        if not overwrite:
            h["If-None-Match"] = "*"
        code, _, _ = self.call("PUT", path, src, h, progress)
        if code not in (200, 201, 204):
            raise Failure(f"PUT HTTP {code}")


class OpenList(ArchiveTarget):
    token = None

    def login(self):
        digest = hashlib.sha256(
            (self.auth["password"] + "-https://github.com/alist-org/alist").encode()
        ).hexdigest()
        self.token = self.call(
            "auth/login/hash", {"username": self.auth["username"], "password": digest}
        )["token"]
        if not self.token:
            raise Failure("登录失败")

    def call(self, op, data, headers=None, progress=None):
        login = op == "auth/login/hash"
        for attempt in range(2):
            h = dict(headers or {})
            if not login:
                if self.mode == "password" and not self.token:
                    self.login()
                h["Authorization"] = self.token or self.auth["token"]
            upload = isinstance(data, Path)
            if not upload:
                h["Content-Type"] = "application/json"
            code, _, raw = request(
                "PUT" if upload else "POST",
                self.base + "/api/" + op,
                h,
                data if upload else json.dumps(data).encode(),
                lan=self.opts["allow_lan"],
                progress=progress,
            )
            obj = json.loads(raw) if code == 200 else {}
            status = obj.get("code") if code == 200 else code
            if status == 401 and not login and self.mode == "password" and attempt == 0:
                self.token = None
                continue
            if (
                op == "fs/get"
                and code == 200
                and (
                    status == 404
                    or (
                        status == 500
                        and "not found" in str(obj.get("message", "")).lower()
                    )
                )
            ):
                return None
            if status != 200:
                raise Failure(
                    f"OpenList {op.split('?')[0]} 状态 {status if isinstance(status, int) else 0}"
                )
            return obj.get("data") or {}

    def create(self, path):
        try:
            self.call("fs/mkdir", {"path": path})
        except Failure:
            if not (self.call("fs/get", {"path": path}) or {}).get("is_dir"):
                raise

    def browse(self, path):
        data = self.call("fs/list", {"path": path_join(path), "refresh": True})
        return [i["name"] for i in data.get("content") or [] if i["is_dir"]]

    def size(self, path):
        item = self.call("fs/get", {"path": path, "refresh": True})
        if item is None:
            return None
        if item.get("is_dir"):
            raise Failure("目标是目录")
        return int(item["size"])

    def upload(self, src, path, overwrite, progress):
        async_mode = self.opts.get("as_task", True)
        h = {
            "File-Path": quote(path),
            "As-Task": str(async_mode).lower(),
            "Overwrite": str(overwrite).lower(),
            "Content-Type": "application/octet-stream",
        }
        data = self.call("fs/put", src, h, progress)
        if async_mode:
            tid = (data.get("task") or {}).get("id") or data.get("task_id")
            if not tid:
                raise Failure("未返回上传任务 ID")
            return str(tid)

    def verify(self, path, size):
        for delay in (0, 1, 2):
            if delay:
                time.sleep(delay)
            actual = self.size(path)
            if actual == size:
                return
            if actual is not None:
                break
        raise Failure("远端不存在或大小不匹配")

    def wait(self, tid):
        for i in range(900):
            task = self.call("task/upload/info?tid=" + quote(tid, safe=""), {})
            state = str(task.get("state", "")).lower()
            if state in ("2", "succeeded", "completed", "success"):
                return
            if state in ("4", "7", "failed", "canceled", "cancelled", "errored", ""):
                raise Failure("远端转存失败")
            time.sleep(2)
        raise Failure("远端转存超时")


def driver(row):
    return {"local": Local, "webdav": WebDAV, "openlist": OpenList}[row["type"]](row)
