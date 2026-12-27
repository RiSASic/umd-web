"""Expose format facts without exposing download URLs, cookies or request headers."""

from app.core.quality import codec_family


def details(option, formats):
    streams = option.streams or []
    source = formats.get(str(streams[0][0] if streams else option.format), {})
    codec = source.get("vcodec") or ""
    family = codec_family(codec)
    result = {
        "codec": {"h264": "H.264", "h265": "HEVC", "av1": "AV1", "vp9": "VP9",
                  "vp8": "VP8"}.get(family, "" if codec in ("none", "unknown") else codec),
        "width": source.get("width") or 0,
        "pixel_height": source.get("height") or 0,
        "vbr": source.get("vbr") or source.get("tbr") or 0,
        "stream_mode": "",
    }
    if option.kind == "video" and streams:
        result["stream_mode"] = "mux" if len(streams) > 1 else "single"
    if option.kind == "image":
        result["original"] = (False if option.convert or option.variant == "preview"
                              else True if option.variant == "source" else source.get("is_original"))
    return result
