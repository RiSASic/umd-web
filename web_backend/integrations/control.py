"""Transport-neutral media operations for the REST adapter and future MCP tools."""

import time
from pathlib import Path
from typing import Protocol

from .sinks import Failure, validate


class PostProcessor(Protocol):
    def prepare(self, source: Path, metadata: dict) -> list[Path]:
        """Stage 2. Return additional artifacts without mutating the input."""
        ...


class DownloadDelegate(Protocol):
    def enqueue(self, uri: str, partition_id: int | None) -> str:
        """Stage 2. Return an external task identifier."""
        ...


def resolve(svc, url):
    validate(url)
    try:
        cards = svc.submit_input(url)["cards"]
    except ValueError:
        raise Failure("链接不可用") from None
    if len(cards) != 1 or cards[0]["kind"] != "video":
        raise Failure("仅支持单个媒体链接")
    cid = cards[0]["id"]
    for _ in range(360):
        card = next((c for c in svc.list_cards() if c["id"] == cid), None)
        if not card or card["status"] == "error":
            raise Failure("无法解析媒体")
        if card["status"] == "ready":
            return cid, card["video"]
        time.sleep(0.25)
    raise Failure("解析超时")


def submit(svc, url, quality, audio_only, context):
    cid, v = resolve(svc, url)
    opts = v["options"]
    idx = None
    if audio_only or quality == "audio":
        idx = next((o["index"] for o in opts if o["audio_only"]), None)
        if idx is None:
            raise Failure("没有音频格式")
    elif quality != "default":
        limit = 10000 if quality == "best" else int(quality[:-1])
        choices = [
            o for o in opts if not o["audio_only"] and (o["height"] or 0) <= limit
        ]
        if not choices:
            raise Failure("无匹配画质")
        idx = max(choices, key=lambda o: o["height"] or 0)["index"]
    try:
        return svc.start_video_download(cid, option_index=idx, integration=context)
    except ValueError:
        raise Failure("创建失败") from None
