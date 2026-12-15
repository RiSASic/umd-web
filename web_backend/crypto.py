"""Linux AES-256-GCM 凭据加密后端：接入上游 app.secure_store 与 Go pan-engine (PAN_ENGINE_KEY)。"""
from __future__ import annotations

import os
import secrets
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app import secure_store
from app.config import DATA

_MASTER_KEY_HEX: str = ""
_MASTER_KEY_BYTES: bytes = b""


def _key_path() -> Path:
    d = Path(DATA) / "secrets"
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d / "master.key"


def init_crypto() -> str:
    """初始化或加载 32 字节主密钥，并注册到 app.secure_store。返回 64 位十六进制密钥供 pan-engine 使用。"""
    global _MASTER_KEY_HEX, _MASTER_KEY_BYTES
    if _MASTER_KEY_HEX:
        return _MASTER_KEY_HEX

    env_key = os.environ.get("UMD_MASTER_KEY", "").strip()
    if env_key:
        raw = bytes.fromhex(env_key)
        if len(raw) != 32:
            raise ValueError("UMD_MASTER_KEY 必须是 64 位十六进制（32 字节）")
        _MASTER_KEY_BYTES = raw
        _MASTER_KEY_HEX = env_key.lower()
    else:
        kp = _key_path()
        if kp.exists():
            text = kp.read_text(encoding="utf-8").strip()
            raw = bytes.fromhex(text)
            if len(raw) != 32:
                raise ValueError(f"主密钥文件格式无效：{kp}")
            _MASTER_KEY_BYTES = raw
            _MASTER_KEY_HEX = text.lower()
        else:
            raw = secrets.token_bytes(32)
            _MASTER_KEY_BYTES = raw
            _MASTER_KEY_HEX = raw.hex()
            kp.write_text(_MASTER_KEY_HEX, encoding="utf-8")
            try:
                os.chmod(kp, 0o600)
            except OSError:
                pass

    aead = AESGCM(_MASTER_KEY_BYTES)

    def _protect(plain: bytes) -> bytes:
        nonce = secrets.token_bytes(12)
        return nonce + aead.encrypt(nonce, plain, None)

    def _unprotect(blob: bytes) -> bytes:
        if len(blob) < 12 + 16:
            raise ValueError("密文数据不完整")
        return aead.decrypt(blob[:12], blob[12:], None)

    secure_store.set_backend(_protect, _unprotect)
    return _MASTER_KEY_HEX


def master_key_hex() -> str:
    return _MASTER_KEY_HEX or init_crypto()
