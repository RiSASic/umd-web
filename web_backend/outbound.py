"""按平台独立代理、Linux 多网卡源 IP 绑定与多站点并发网络诊断。

设计要点（彻底根治旧版 UMD 缺陷）：
1. 凭据真加密：通过上游 app.secure_store (AES-256-GCM) 加密存盘至 /data/secrets/outbound_policy.bin，绝不落明文。
2. 防脱敏覆写：GET 返回脱敏代理（scheme://***:***@host:port），SAVE 时若检测到脱敏占位符则保留原有真实账密，
   彻底消除旧版 UMD 保存策略即破坏代理密码的 P0 Bug。
3. 动态网卡枚举：实时探测宿主机/容器内可绑定的非回环 IPv4 地址，绝不硬编码局域网 IP。
4. 并发诊断：使用 httpx.AsyncHTTPTransport(local_address=..., proxy=...) + asyncio.gather 并发探测 7 个站点，
   彻底修复旧版 httpx.AsyncClient(local_address=...) 100% 报错的 P0 Bug，并返回完整错误原因。
"""
from __future__ import annotations

import asyncio
import os
import re
import socket
import subprocess
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from app import secure_store
from app.config import DATA

PLATFORMS = [
    "YouTube",
    "Bilibili",
    "X",
    "Telegram",
    "Douyin",
    "TikTok",
    "Instagram",
    "Reddit",
    "Baidu",
    "Quark",
    "UC",
    "Xunlei",
    "Other",
]

_VALID_PROXY_SCHEMES = ("http://", "https://", "socks5://", "socks5h://", "socks4://")

_HOST_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("YouTube", re.compile(r"(?:^|\.)(?:youtube\.com|youtu\.be|youtube-nocookie\.com)$", re.I)),
    ("Bilibili", re.compile(r"(?:^|\.)(?:bilibili\.com|b23\.tv)$", re.I)),
    ("X", re.compile(r"(?:^|\.)(?:x\.com|twitter\.com|t\.co)$", re.I)),
    ("Telegram", re.compile(r"(?:^|\.)(?:t\.me|telegram\.me|telegram\.dog)$", re.I)),
    ("Douyin", re.compile(r"(?:^|\.)(?:douyin\.com|iesdouyin\.com)$", re.I)),
    ("TikTok", re.compile(r"(?:^|\.)tiktok\.com$", re.I)),
    ("Instagram", re.compile(r"(?:^|\.)instagram\.com$", re.I)),
    ("Reddit", re.compile(r"(?:^|\.)(?:reddit\.com|redd\.it)$", re.I)),
    ("Baidu", re.compile(r"(?:^|\.)(?:pan\.baidu\.com|yun\.baidu\.com)$", re.I)),
    ("UC", re.compile(r"^drive\.uc\.cn$", re.I)),
    ("Xunlei", re.compile(r"^pan\.xunlei\.com$", re.I)),
    ("Quark", re.compile(r"(?:^|\.)pan\.quark\.cn$", re.I)),
]


def _policy_file() -> str:
    d = Path(DATA) / "secrets"
    d.mkdir(parents=True, exist_ok=True)
    return str(d / "outbound_policy.bin")


def detect_platform(url: str) -> str:
    try:
        host = (urlsplit((url or "").strip()).hostname or "").lower()
    except ValueError:
        return "Other"
    if not host:
        return "Other"
    for plat, pat in _HOST_RULES:
        if pat.search(host):
            return plat
    return "Other"


def mask_proxy(proxy: str) -> str:
    """脱敏代理 URL 中的用户名与密码。"""
    p = (proxy or "").strip()
    if "@" in p and "://" in p:
        scheme, rest = p.split("://", 1)
        if "@" in rest:
            host = rest.split("@", 1)[1]
            return f"{scheme}://***:***@{host}"
    return p


def is_masked_placeholder(proxy: str) -> bool:
    return "://***:***@" in (proxy or "")


def is_bindable_ip(ip: str) -> bool:
    if not ip:
        return False
    try:
        sk = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sk.bind((ip, 0))
            return True
        finally:
            sk.close()
    except OSError:
        return False


def list_local_interfaces() -> list[dict[str, str]]:
    """动态枚举当前容器/宿主机可绑定的非回环 IPv4 地址（严禁硬编码）。"""
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    # 优先用 Linux ip 命令（若可用）
    try:
        res = subprocess.run(["ip", "-4", "-o", "addr", "show"], capture_output=True, text=True, timeout=3)
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                m = re.match(r"^\d+:\s+(\S+)\s+inet\s+(\d+\.\d+\.\d+\.\d+)/", line)
                if m:
                    iface, ip = m.group(1), m.group(2)
                    if not ip.startswith("127.") and ip not in seen and is_bindable_ip(ip):
                        seen.add(ip)
                        out.append({"iface": iface, "ip": ip})
    except Exception:
        pass
    # 回退：通过 socket 获取主出口 IP
    if not out:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect(("8.8.8.8", 80))
                ip = s.getsockname()[0]
                if ip and not ip.startswith("127.") and ip not in seen and is_bindable_ip(ip):
                    out.append({"iface": "default", "ip": ip})
            finally:
                s.close()
        except OSError:
            pass
    return out


def load_raw_policy() -> dict[str, dict[str, str]]:
    data = secure_store.read_json(_policy_file(), default={}) or {}
    out: dict[str, dict[str, str]] = {}
    for p in PLATFORMS:
        v = data.get(p) or {}
        if isinstance(v, str):
            v = {"proxy": v, "source_ip": ""}
        out[p] = {
            "proxy": str(v.get("proxy") or "").strip(),
            "source_ip": str(v.get("source_ip") or "").strip(),
        }
    return out


def get_masked_policy() -> dict[str, dict[str, Any]]:
    raw = load_raw_policy()
    out: dict[str, dict[str, Any]] = {}
    for p, rule in raw.items():
        px = rule["proxy"]
        out[p] = {
            "proxy": mask_proxy(px),
            "source_ip": rule["source_ip"],
            "has_auth": "@" in px and "://" in px,
        }
    return out


def save_policy(incoming: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """安全保存按平台出站策略：校验格式与网卡可绑定性，保留脱敏占位符对应的原有真实凭据，AES-256-GCM 加密存盘。"""
    existing = load_raw_policy()
    cleaned: dict[str, dict[str, str]] = {}
    for p in PLATFORMS:
        if p not in incoming:
            cleaned[p] = existing[p]
            continue
        item = incoming[p] or {}
        px = str(item.get("proxy") or "").strip()[:500]
        src_ip = str(item.get("source_ip") or "").strip()[:64]

        # 防脱敏覆写：如果前端回传的是 ***:*** 占位符，且 host 与旧值脱敏后一致，则保留原有真实账密
        if px and is_masked_placeholder(px):
            old_px = existing[p]["proxy"]
            if old_px and mask_proxy(old_px) == px:
                px = old_px
            else:
                raise ValueError(f"{p} 的代理包含无效占位符 ***:***，请重新填写完整代理地址")

        if px and not px.lower().startswith(_VALID_PROXY_SCHEMES):
            raise ValueError(f"{p} 的代理协议不受支持（仅支持 http/https/socks5/socks5h/socks4）")

        if src_ip and not is_bindable_ip(src_ip):
            raise ValueError(f"{p} 的源 IP {src_ip} 在当前容器网络中不可绑定（多网卡绑定需使用 host 网络模式）")

        cleaned[p] = {"proxy": px, "source_ip": src_ip}

    secure_store.write_json(_policy_file(), cleaned)
    return get_masked_policy()


def resolve_for_url(url: str, fallback_proxy: str = "") -> dict[str, str]:
    """根据目标 URL 计算最终生效的 {platform, proxy, source_ip}。"""
    plat = detect_platform(url)
    raw = load_raw_policy()
    rule = raw.get(plat) or raw.get("Other") or {"proxy": "", "source_ip": ""}
    px = rule["proxy"] or (fallback_proxy or "").strip()
    src_ip = rule["source_ip"]
    if src_ip and not is_bindable_ip(src_ip):
        src_ip = ""
    return {"platform": plat, "proxy": px, "source_ip": src_ip}


def resolve_for_platform(platform: str, fallback_proxy: str = "") -> dict[str, str]:
    raw = load_raw_policy()
    rule = raw.get(platform) or {"proxy": "", "source_ip": ""}
    px = rule["proxy"] or (fallback_proxy or "").strip()
    src_ip = rule["source_ip"]
    if src_ip and not is_bindable_ip(src_ip):
        src_ip = ""
    return {"platform": platform, "proxy": px, "source_ip": src_ip}


# ---------------- 多站点并发网络连通性诊断 ----------------

DIAG_TARGETS = [
    ("GitHub", "Other", "https://github.com"),
    ("YouTube", "YouTube", "https://www.youtube.com"),
    ("Bilibili", "Bilibili", "https://www.bilibili.com"),
    ("X / Twitter", "X", "https://x.com"),
    ("Telegram", "Telegram", "https://api.telegram.org"),
    ("百度网盘", "Baidu", "https://pan.baidu.com"),
    ("夸克网盘", "Quark", "https://pan.quark.cn"),
]


async def _probe_one(name: str, platform: str, url: str, fallback_proxy: str) -> dict[str, Any]:
    eff = resolve_for_platform(platform, fallback_proxy)
    px = eff["proxy"]
    src_ip = eff["source_ip"]
    policy_label = "DIRECT"
    if px and src_ip:
        policy_label = f"{mask_proxy(px)} (源 {src_ip})"
    elif px:
        policy_label = mask_proxy(px)
    elif src_ip:
        policy_label = f"绑定源 IP {src_ip}"

    t0 = time.perf_counter()
    try:
        transport_kw: dict[str, Any] = {}
        if src_ip:
            transport_kw["local_address"] = src_ip
        if px:
            transport_kw["proxy"] = px
        transport = httpx.AsyncHTTPTransport(**transport_kw)
        async with httpx.AsyncClient(
            transport=transport,
            timeout=httpx.Timeout(8.0),
            follow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"},
        ) as client:
            resp = await client.head(url)
            if resp.status_code == 405:
                resp = await client.get(url)
        ms = int((time.perf_counter() - t0) * 1000)
        return {
            "name": name,
            "platform": platform,
            "url": url,
            "ok": resp.status_code < 500,
            "status": resp.status_code,
            "ms": ms,
            "policy": policy_label,
            "error": "",
        }
    except Exception as e:
        ms = int((time.perf_counter() - t0) * 1000)
        return {
            "name": name,
            "platform": platform,
            "url": url,
            "ok": False,
            "status": 0,
            "ms": ms,
            "policy": policy_label,
            "error": str(e)[:180],
        }


async def diagnose_all(fallback_proxy: str = "") -> list[dict[str, Any]]:
    tasks = [_probe_one(name, plat, url, fallback_proxy) for name, plat, url in DIAG_TARGETS]
    return list(await asyncio.gather(*tasks))
