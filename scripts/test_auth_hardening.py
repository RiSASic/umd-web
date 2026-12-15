"""Unit tests for UMD-Web first-run admin setup & weak password rejection."""
from __future__ import annotations

import importlib
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class AuthHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_env = {
            k: os.environ.get(k)
            for k in ("UMD_DATA_DIR", "UMD_ADMIN_USERNAME", "UMD_ADMIN_PASSWORD")
        }
        os.environ["UMD_DATA_DIR"] = self._tmp.name
        os.environ.pop("UMD_ADMIN_USERNAME", None)
        os.environ.pop("UMD_ADMIN_PASSWORD", None)
        import app.config as cfg
        import web_backend.auth as auth
        importlib.reload(cfg)
        importlib.reload(auth)
        self.auth = auth

    def tearDown(self) -> None:
        for k, v in self._orig_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def test_first_run_requires_setup_and_ignores_weak_env_password(self) -> None:
        os.environ["UMD_ADMIN_USERNAME"] = "root"
        os.environ["UMD_ADMIN_PASSWORD"] = "password"
        self.auth.init_auth_db()
        self.assertEqual(self.auth.user_count(), 0)

    def test_weak_passwords_rejected_in_setup(self) -> None:
        from fastapi import HTTPException
        self.auth.init_auth_db()
        for bad in ("short", "password", "12345678", "admin123", "changeme"):
            with self.assertRaises(HTTPException) as ctx:
                self.auth.setup_admin("admin", bad)
            self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(self.auth.user_count(), 0)

    def test_strong_setup_login_and_change_password(self) -> None:
        self.auth.init_auth_db()
        self.auth.setup_admin("opsadmin", "S3cure!Pass#2026")
        self.assertEqual(self.auth.user_count(), 1)
        token = self.auth.login("opsadmin", "S3cure!Pass#2026", "127.0.0.1")
        user = self.auth.verify_cookie_token(token)
        self.assertIsNotNone(user)
        self.assertEqual(user["username"], "opsadmin")
        self.auth.change_password(user["id"], "S3cure!Pass#2026", "N3wStr0ng!Pass#2026")
        # Old session invalidated after password change
        self.assertIsNone(self.auth.verify_cookie_token(token))
        new_token = self.auth.login("opsadmin", "N3wStr0ng!Pass#2026", "127.0.0.1")
        self.assertIsNotNone(self.auth.verify_cookie_token(new_token))


if __name__ == "__main__":
    unittest.main()
