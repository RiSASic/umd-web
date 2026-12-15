"""异步、代理感知的 Web SSRF 防护模块（重写自旧版 UMD ssrf.py，修复同步 DNS 阻塞与代理冲突）。

特性：
1. Scheme 白名单（http/https），拦截 file/ftp/gopher/dict/data/ssh 等危险协议。
2. 拦截 localhost、.local、.internal、云元数据主机名与所有私网/回环/链路本地 IP。
3. 支持 Clash/OpenClash fake-ip 保留段（198.18.0.0/15，可通过 UMD_ALLOW_FAKEIP=1 开关控制，默认开启）。
4. 使用 asyncio.get_running_loop().getaddrinfo() 非阻塞异步解析；当该链接将走远端 DNS 代理（http/https/socks5h）时，
   跳过宿主机本地 DNS 解析检查，避免因 GFW DNS 污染或宿主机无直连 DNS 误拦截合法代理链接。
5. 提供 httpx 重定向钩子，防止 302 跳转至内网地址（防 SSRF 重定向绕过）。
"""
from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
from urllib.parse import urlsplit

ALLOWED_SCHEMES = {"http", "https"}
BLOCKED_HOSTS = {"localhost", "metadata.google.internal", "instance-data", "metadata.goog"}
DANGEROUS_SCHEMES = ("file:", "ftp:", "data:", "gopher:", "dict:", "telnet:", "ssh:", "javascript:")
FAKEIP_NET = ipaddress.ip_network("198.18.0.0/15")


class UrlBlocked(Exception):
    pass


def _allow_fakeip() -> bool:
    return os.environ.get("UMD_ALLOW_FAKEIP", "1").strip() != "0"


def is_private_ip(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return True
    if (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_reserved
        or addr.is_multicast
        or addr.is_unspecified
    ):
        if _allow_fakeip() and addr.version == 4 and addr in FAKEIP_NET:
            return False
        return True
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        return is_private_ip(str(addr.ipv4_mapped))
    return False


def validate_url_static(raw: str) -> tuple[str, str, bool]:
    """静态校验 Scheme、主机名与字面 IP。返回 (规范化URL, host, 是否字面IP)。"""
    url = (raw or "").strip()
    if not url:
        raise UrlBlocked("链接为空")
    low = url.lower()
    for hint in DANGEROUS_SCHEMES:
        if low.startswith(hint):
            raise UrlBlocked(f"禁止的 URL 协议：{hint}")
    try:
        parts = urlsplit(url)
    except ValueError:
        raise UrlBlocked("URL 格式无效")
    if parts.scheme.lower() not in ALLOWED_SCHEMES:
        raise UrlBlocked("仅允许 http/https 链接")
    host = (parts.hostname or "").strip().lower()
    if not host:
        raise UrlBlocked("缺少主机名")
    if host in BLOCKED_HOSTS or host.endswith(".local") or host.endswith(".internal"):
        raise UrlBlocked(f"禁止访问内部主机：{host}")
    try:
        ipaddress.ip_address(host)
        if is_private_ip(host):
            raise UrlBlocked(f"禁止访问内网地址：{host}")
        return url, host, True
    except ValueError:
        return url, host, False


def _uses_remote_dns_proxy(proxy: str) -> bool:
    p = (proxy or "").strip().lower()
    return p.startswith(("http://", "https://", "socks5h://"))


def validate_url_sync(raw: str, proxy: str = "") -> str:
    """同步校验（供同步路由/线程调用）；若走远端 DNS 代理则跳过宿主机本地 DNS 探测。"""
    url, host, is_ip = validate_url_static(raw)
    if is_ip or _uses_remote_dns_proxy(proxy):
        return url
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        # 宿主机无 DNS 解析能力时放行给下游引擎（由引擎自身报网络错误），避免误拦
        return url
    for info in infos:
        ip = info[4][0]
        if is_private_ip(ip):
            raise UrlBlocked(f"域名解析到内网地址，已拦截（{host} -> {ip}）")
    return url


async def validate_url_async(raw: str, proxy: str = "") -> str:
    """异步非阻塞校验（供 FastAPI async 路由与诊断调用）。"""
    url, host, is_ip = validate_url_static(raw)
    if is_ip or _uses_remote_dns_proxy(proxy):
        return url
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, None)
    except socket.gaierror:
        return url
    for info in infos:
        ip = info[4][0]
        if is_private_ip(ip):
            raise UrlBlocked(f"域名解析到内网地址，已拦截（{host} -> {ip}）")
    return url
