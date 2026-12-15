"""Route D：Telegram 公开频道免登录解析器（无需登录、无需 API 凭据）。

支持：
- https://t.me/<channel>
- https://t.me/s/<channel>
- https://t.me/<channel>/<post_id>
- https://t.me/s/<channel>/<post_id>
- 公开帖子分页（?before=<post_id>）

仅解析 Telegram 网页预览公开可访问的内容，不绕过私人频道权限、付费墙或受保护内容。
对网页预览无法直连获取的大文件/受限媒体给出明确原因及其他引擎建议。
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from . import outbound

_TG_LINK_RE = re.compile(
    r"^(?:https?://)?(?:t\.me|telegram\.me|telegram\.dog)/(?:(s)/)?([A-Za-z][A-Za-z0-9_]{3,})(?:/(\d+))?(?:[?#].*)?$",
    re.I,
)
_BG_URL_RE = re.compile(r"url\(['\"]?(https?://[^'\")]+)['\"]?\)")
_BEFORE_RE = re.compile(r"[?&]before=(\d+)")

_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def parse_public_url(raw: str) -> tuple[str, int | None]:
    """解析公开频道链接，返回 (username, post_id_or_None)。"""
    text = (raw or "").strip()
    if text.startswith("@") and re.match(r"^@[A-Za-z][A-Za-z0-9_]{3,}$", text):
        return text[1:], None
    if re.match(r"^[A-Za-z][A-Za-z0-9_]{3,}$", text):
        return text, None
    m = _TG_LINK_RE.match(text)
    if not m:
        raise ValueError("请输入有效的公开频道链接（如 https://t.me/channel、https://t.me/s/channel 或 @channel）")
    username = m.group(2)
    if username.lower() in ("joinchat", "addstickers", "addtheme", "proxy", "socks", "iv", "c"):
        raise ValueError("该链接为私有邀请或特殊链接，无法免登录解析；请改用「Session 导入」「原生 MTProto」或「官方 Desktop」")
    post_id = int(m.group(3)) if m.group(3) else None
    return username, post_id


def _build_client(fallback_proxy: str = "") -> httpx.AsyncClient:
    eff = outbound.resolve_for_platform("Telegram", fallback_proxy)
    px = eff.get("proxy") or None
    return httpx.AsyncClient(
        proxy=px,
        timeout=httpx.Timeout(20.0, connect=10.0),
        follow_redirects=True,
        headers={"User-Agent": _UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"},
    )


def _extract_post(msg_el: Any, username: str) -> dict[str, Any]:
    data_post = msg_el.get("data-post") or ""
    post_id = 0
    if "/" in data_post:
        try:
            post_id = int(data_post.rsplit("/", 1)[1])
        except ValueError:
            post_id = 0

    text_el = msg_el.select_one(".tgme_widget_message_text")
    text = text_el.get_text("\n", strip=True) if text_el else ""

    date_el = msg_el.select_one("time.time")
    date_str = (date_el.get("datetime") or date_el.get_text(strip=True)) if date_el else ""

    views_el = msg_el.select_one(".tgme_widget_message_views")
    views = views_el.get_text(strip=True) if views_el else ""

    media: list[dict[str, Any]] = []
    idx = 0

    # 1. 视频
    for vwrap in msg_el.select(".tgme_widget_message_video_player, .tgme_widget_message_roundvideo_player"):
        video_el = vwrap.select_one("video")
        src = (video_el.get("src") or "").strip() if video_el else ""
        if not src:
            src_el = vwrap.select_one("source")
            src = (src_el.get("src") or "").strip() if src_el else ""
        thumb = ""
        thumb_el = vwrap.select_one(".tgme_widget_message_video_thumb")
        if thumb_el and thumb_el.get("style"):
            m = _BG_URL_RE.search(thumb_el["style"])
            if m:
                thumb = m.group(1)
        dur_el = vwrap.select_one(".message_video_duration")
        duration = dur_el.get_text(strip=True) if dur_el else ""
        # 检查是否因文件过大被网页预览拦截
        not_supported = vwrap.select_one(".message_media_not_supported_label")
        if src:
            ext = ".mp4"
            path_ext = urlparse(src).path.rsplit(".", 1)[-1].lower() if "." in urlparse(src).path else ""
            if path_ext in ("mp4", "webm", "mov", "mkv"):
                ext = f".{path_ext}"
            media.append(
                {
                    "index": idx,
                    "kind": "video",
                    "url": src,
                    "thumb": thumb,
                    "filename": f"{username}_{post_id}_{idx}{ext}",
                    "duration": duration,
                    "accessible": True,
                    "reason": "",
                }
            )
        else:
            reason = not_supported.get_text(" ", strip=True) if not_supported else "网页预览未提供直链（可能超过 20MB 预览上限）"
            media.append(
                {
                    "index": idx,
                    "kind": "video",
                    "url": "",
                    "thumb": thumb,
                    "filename": f"{username}_{post_id}_{idx}.mp4",
                    "duration": duration,
                    "accessible": False,
                    "reason": f"{reason}。建议使用「Session 导入」「原生 MTProto」或「官方 Desktop」下载完整原文件。",
                }
            )
        idx += 1

    # 2. 图片
    for pwrap in msg_el.select("a.tgme_widget_message_photo_wrap"):
        style = pwrap.get("style") or ""
        m = _BG_URL_RE.search(style)
        if m:
            url = m.group(1)
            media.append(
                {
                    "index": idx,
                    "kind": "photo",
                    "url": url,
                    "thumb": url,
                    "filename": f"{username}_{post_id}_{idx}.jpg",
                    "duration": "",
                    "accessible": True,
                    "reason": "",
                }
            )
            idx += 1

    # 3. 音频 / 语音
    for awrap in msg_el.select("audio"):
        src = (awrap.get("src") or "").strip()
        if src:
            media.append(
                {
                    "index": idx,
                    "kind": "audio",
                    "url": src,
                    "thumb": "",
                    "filename": f"{username}_{post_id}_{idx}.ogg",
                    "duration": "",
                    "accessible": True,
                    "reason": "",
                }
            )
            idx += 1

    # 4. 文档附件（网页预览通常仅显示名称和大小，不提供直链）
    for dwrap in msg_el.select(".tgme_widget_message_document"):
        title_el = dwrap.select_one(".tgme_widget_message_document_title")
        extra_el = dwrap.select_one(".tgme_widget_message_document_extra")
        fname = title_el.get_text(strip=True) if title_el else f"{username}_{post_id}_{idx}"
        extra = extra_el.get_text(strip=True) if extra_el else ""
        media.append(
            {
                "index": idx,
                "kind": "document",
                "url": "",
                "thumb": "",
                "filename": fname,
                "duration": extra,
                "accessible": False,
                "reason": "Telegram 网页预览不提供文件附件直链，请使用「Session 导入」「原生 MTProto」或「官方 Desktop」下载。",
            }
        )
        idx += 1

    # 5. 受限/不支持提示（无具体媒体块时兜底）
    if not media:
        ns = msg_el.select_one(".message_media_not_supported_label")
        if ns:
            media.append(
                {
                    "index": 0,
                    "kind": "restricted",
                    "url": "",
                    "thumb": "",
                    "filename": f"{username}_{post_id}",
                    "duration": "",
                    "accessible": False,
                    "reason": f"{ns.get_text(' ', strip=True)}。请改用「Session 导入」「原生 MTProto」或「官方 Desktop」。",
                }
            )

    return {
        "post_id": post_id,
        "url": f"https://t.me/{username}/{post_id}" if post_id else f"https://t.me/s/{username}",
        "date": date_str,
        "views": views,
        "text": text,
        "media": media,
    }


async def fetch_public_channel(
    raw_url: str,
    *,
    before: int | None = None,
    fallback_proxy: str = "",
) -> dict[str, Any]:
    """免登录抓取公开频道帖子列表或单条帖子。"""
    username, post_id = parse_public_url(raw_url)
    if post_id and not before:
        # 先取带上下文的公开预览页，若未定位到则补抓单帖 embed
        target_url = f"https://t.me/s/{username}/{post_id}"
    elif before:
        target_url = f"https://t.me/s/{username}?before={int(before)}"
    else:
        target_url = f"https://t.me/s/{username}"

    async with _build_client(fallback_proxy) as client:
        resp = await client.get(target_url)
        if resp.status_code != 200:
            raise RuntimeError(f"无法访问公开频道页面（HTTP {resp.status_code}）")
        html = resp.text

    soup = BeautifulSoup(html, "html.parser")

    # 检查是否为非公开频道 / 不支持网页预览
    not_found = soup.select_one(".tgme_page_title")
    messages = soup.select(".tgme_widget_message_wrap .tgme_widget_message")
    if not messages:
        # 尝试单帖 embed 模式
        if post_id:
            async with _build_client(fallback_proxy) as client:
                resp2 = await client.get(f"https://t.me/{username}/{post_id}?embed=1&mode=tme")
                if resp2.status_code == 200:
                    soup2 = BeautifulSoup(resp2.text, "html.parser")
                    messages = soup2.select(".tgme_widget_message")
                    if messages:
                        soup = soup2
        if not messages:
            hint = not_found.get_text(strip=True) if not_found else ""
            raise RuntimeError(
                f"未能从公开网页预览获取到帖子（{hint or username} 可能是私密频道、群组或已关闭网页预览）。"
                "建议使用「Session 导入」「原生 MTProto」或「官方 Desktop」访问。"
            )

    title_el = soup.select_one(".tgme_channel_info_header_title")
    desc_el = soup.select_one(".tgme_channel_info_description")
    subs_el = soup.select_one(".tgme_channel_info_counter .counter_value")
    avatar_el = soup.select_one(".tgme_page_photo_image img")

    posts = [_extract_post(m, username) for m in messages]
    if post_id:
        exact = [p for p in posts if p["post_id"] == post_id]
        if exact:
            posts = exact
    posts.sort(key=lambda p: p["post_id"], reverse=True)

    # 提取更早一页的 before 游标
    next_before: int | None = None
    more_el = soup.select_one("a.tme_messages_more[href*='before=']")
    if more_el and more_el.get("href"):
        bm = _BEFORE_RE.search(more_el["href"])
        if bm:
            next_before = int(bm.group(1))
    elif posts and not post_id:
        min_id = min((p["post_id"] for p in posts if p["post_id"] > 0), default=0)
        if min_id > 1:
            next_before = min_id

    return {
        "channel": {
            "username": username,
            "title": title_el.get_text(strip=True) if title_el else f"@{username}",
            "description": desc_el.get_text("\n", strip=True) if desc_el else "",
            "subscribers": subs_el.get_text(strip=True) if subs_el else "",
            "avatar": avatar_el.get("src") if avatar_el else "",
            "url": f"https://t.me/s/{username}",
        },
        "posts": posts,
        "next_before": next_before,
        "single_post": bool(post_id),
    }
