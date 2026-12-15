"""Web 账号安全：管理员初始化/登录/改密、PBKDF2-300k、会话 Cookie、CSRF 校验与非阻塞限流。"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
import sqlite3
import threading
import time
from pathlib import Path

from fastapi import Depends, HTTPException, Request, Response

from app.config import DATA

log = logging.getLogger(__name__)

ITERATIONS = 300_000
SESSION_COOKIE = "umd_web_session"
_LOCK = threading.Lock()
_FAIL_LOG: dict[str, list[float]] = {}  # ip -> timestamps of failed attempts
WEAK_PASSWORDS = frozenset({
    "password", "password1", "password123", "12345678", "123456789", "1234567890",
    "admin123", "admin1234", "root1234", "qwertyui", "changeme", "letmein1",
})


def _validate_password_strength(password: str) -> None:
    if len(password) < 8:
        raise HTTPException(400, "密码至少 8 位")
    if password.strip().lower() in WEAK_PASSWORDS:
        raise HTTPException(400, "密码过于简单，请使用更强的管理员密码")


def _auth_db_path() -> Path:
    d = Path(DATA) / "secrets"
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d / "web_auth.db"


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(_auth_db_path(), timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=30000")
    return c


def _session_digest(token: str) -> str:
    return "sha256:" + hashlib.sha256(token.encode()).hexdigest()


def init_auth_db() -> None:
    with _LOCK:
        c = _conn()
        try:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    token TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    expires_at REAL NOT NULL,
                    created_at REAL NOT NULL
                );
                """
            )
            # Existing browsers retain their cookies during this one-way migration.
            for row in c.execute("SELECT token FROM sessions WHERE token NOT LIKE 'sha256:%'").fetchall():
                c.execute("UPDATE sessions SET token=? WHERE token=?", (_session_digest(row[0]), row[0]))
            c.commit()
        finally:
            c.close()

    # 可选环境变量首次引导管理员账号（默认留空，强制首次通过 Web UI 安全初始化）
    boot_pw = os.environ.get("UMD_ADMIN_PASSWORD", "").strip()
    boot_user = os.environ.get("UMD_ADMIN_USERNAME", "admin").strip() or "admin"
    if boot_pw and user_count() == 0:
        if len(boot_pw) < 8 or boot_pw.lower() in WEAK_PASSWORDS:
            log.warning(
                "Ignoring weak UMD_ADMIN_PASSWORD from environment; "
                "complete administrator initialization securely via the Web UI."
            )
        else:
            setup_admin(boot_user, boot_pw)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ITERATIONS)
    return f"pbkdf2${ITERATIONS}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, iters, salt_hex, dk_hex = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iters))
        return hmac.compare_digest(dk.hex(), dk_hex)
    except (ValueError, TypeError):
        return False


def user_count() -> int:
    c = _conn()
    try:
        return int(c.execute("SELECT COUNT(*) c FROM users").fetchone()["c"])
    finally:
        c.close()


def setup_admin(username: str, password: str) -> None:
    username = (username or "").strip()[:64]
    if len(username) < 2:
        raise HTTPException(400, "用户名至少 2 个字符")
    _validate_password_strength(password)
    with _LOCK:
        c = _conn()
        try:
            if int(c.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]) > 0:
                raise HTTPException(400, "管理员账号已初始化")
            c.execute(
                "INSERT INTO users(username, password_hash, created_at) VALUES(?,?,?)",
                (username, hash_password(password), time.time()),
            )
            c.commit()
        finally:
            c.close()


def _check_rate_limit(client_ip: str) -> None:
    now = time.time()
    with _LOCK:
        recent = [t for t in _FAIL_LOG.get(client_ip, []) if now - t < 300]
        _FAIL_LOG[client_ip] = recent
        if len(recent) >= 10:
            raise HTTPException(429, "登录失败次数过多，请 5 分钟后再试")


def _record_fail(client_ip: str) -> None:
    with _LOCK:
        _FAIL_LOG.setdefault(client_ip, []).append(time.time())


def _session_ttl_seconds() -> int:
    try:
        hours = int(os.environ.get("UMD_SESSION_TTL_HOURS", "168"))
    except ValueError:
        hours = 168
    return max(1, min(hours, 24 * 90)) * 3600


def _cookie_secure() -> bool:
    return os.environ.get("UMD_COOKIE_SECURE", "0").strip() == "1"


def login(username: str, password: str, client_ip: str = "") -> str:
    _check_rate_limit(client_ip)
    c = _conn()
    try:
        row = c.execute("SELECT * FROM users WHERE username=?", (username.strip(),)).fetchone()
        if row is None or not verify_password(password, row["password_hash"]):
            _record_fail(client_ip)
            raise HTTPException(401, "用户名或密码错误")
        token = secrets.token_urlsafe(32)
        ttl = _session_ttl_seconds()
        now = time.time()
        c.execute(
            "INSERT INTO sessions(token, user_id, expires_at, created_at) VALUES(?,?,?,?)",
            (_session_digest(token), row["id"], now + ttl, now),
        )
        c.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
        c.commit()
        return token
    finally:
        c.close()


def logout(token: str) -> None:
    if not token:
        return
    c = _conn()
    try:
        c.execute("DELETE FROM sessions WHERE token=?", (_session_digest(token),))
        c.commit()
    finally:
        c.close()


def set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=_session_ttl_seconds(),
        httponly=True,
        samesite="lax",
        secure=_cookie_secure(),
        path="/",
    )


def verify_cookie_token(token: str) -> dict | None:
    if os.environ.get("UMD_DISABLE_AUTH", "0").strip() == "1":
        return {"id": 1, "username": "local"}
    if not token:
        return None
    c = _conn()
    try:
        row = c.execute(
            """SELECT s.user_id, s.expires_at, u.username
               FROM sessions s JOIN users u ON s.user_id = u.id
               WHERE s.token=?""",
            (_session_digest(token),),
        ).fetchone()
        if row is None or row["expires_at"] < time.time():
            return None
        return {"id": int(row["user_id"]), "username": str(row["username"])}
    finally:
        c.close()


def get_current_user(request: Request) -> dict:
    user = verify_cookie_token(request.cookies.get(SESSION_COOKIE, ""))
    if not user:
        raise HTTPException(401, "未登录或会话已过期")
    return user


def require_api(request: Request, user: dict = Depends(get_current_user)) -> dict:
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        if request.headers.get("X-UMD-API") != "1":
            raise HTTPException(403, "缺少 API 安全校验头")
    return user


def require_api_header(request: Request) -> None:
    if request.headers.get("X-UMD-API") != "1":
        raise HTTPException(403, "缺少 API 安全校验头")


def change_password(user_id: int, old_password: str, new_password: str) -> None:
    _validate_password_strength(new_password)
    c = _conn()
    try:
        row = c.execute("SELECT password_hash FROM users WHERE id=?", (user_id,)).fetchone()
        if row is None or not verify_password(old_password, row["password_hash"]):
            raise HTTPException(401, "原密码错误")
        c.execute("UPDATE users SET password_hash=? WHERE id=?", (hash_password(new_password), user_id))
        c.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        c.commit()
    finally:
        c.close()
