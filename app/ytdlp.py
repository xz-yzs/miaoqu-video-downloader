"""yt-dlp 封装层 —— 全项目唯一和 yt-dlp 打交道的地方。

设计原则：不魔改上游，只用它公开的接口（extract_info / progress_hooks /
postprocessors），把"一个链接"变成"一个可下载的文件"。

对外只暴露 4 个函数：
    available()        yt-dlp 是否可用
    parse(url)         解析链接 -> 结构化元信息 + 清晰度列表
    download(job, cb)  真正下载 -> 返回文件路径
    humanize_error(e)  把 yt-dlp 的英文报错翻成人话
"""
from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from typing import Any, Callable

from . import config, douyin
from .utils import Cancelled, fmt_duration, fmt_size, lang_rank, safe_filename  # noqa: F401 - 对外保持旧名字

log = logging.getLogger("miaoqu.ytdlp")

try:
    import yt_dlp
    from yt_dlp.utils import DownloadError, ExtractorError
except Exception:  # noqa: BLE001 - 未安装时给出可读提示而不是崩在 import
    yt_dlp = None

    class DownloadError(Exception):  # type: ignore[no-redef]
        pass

    class ExtractorError(Exception):  # type: ignore[no-redef]
        pass


class _QuietLogger:
    """把 yt-dlp 的 stdout 噪音吞掉，错误仍然通过异常抛出。"""

    def debug(self, msg):
        pass

    def info(self, msg):
        pass

    def warning(self, msg):
        pass

    def error(self, msg):
        pass


# --------------------------------------------------------------------------
# 基础参数
# --------------------------------------------------------------------------
def available() -> bool:
    return yt_dlp is not None


def _base_opts() -> dict[str, Any]:
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "logger": _QuietLogger(),
        "noprogress": True,
        "noplaylist": True,
        "socket_timeout": 20,
        "retries": 3,
        "fragment_retries": 3,
        "concurrent_fragment_downloads": 4,
        "windowsfilenames": True,
        "trim_file_name": 120,
        "cachedir": str(config.CACHE_DIR),
        "js_runtimes": {"node": {}},
    }
    if config.FFMPEG:
        opts["ffmpeg_location"] = config.FFMPEG
    if config.COOKIES_FILE and Path(config.COOKIES_FILE).exists():
        opts["cookiefile"] = str(config.COOKIES_FILE)
    elif config.COOKIES_FROM_BROWSER:
        opts["cookiesfrombrowser"] = (config.COOKIES_FROM_BROWSER,)
    return opts


# --------------------------------------------------------------------------
# 解析
# --------------------------------------------------------------------------
def raw_info(url: str) -> dict[str, Any]:
    """原始 info dict（字幕 URL、http_headers 等都在里面）。

    yt-dlp 默认不取字幕信息。用 writesubtitles 而不是 listsubtitles 打开，
    原因是不下载时前者不会往 stdout 打一张字幕清单。
    """
    if not available():
        raise RuntimeError("yt-dlp 未安装，请先运行 python -m pip install -r requirements.txt")
    opts = _base_opts() | {"skip_download": True, "writesubtitles": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(url, download=False) or {}


def parse(url: str) -> dict[str, Any]:
    # 抖音走浏览器桥（签名墙），其它站点走 yt-dlp
    if douyin.is_douyin(url):
        return douyin.parse(url)

    info = raw_info(url)

    if not info:
        raise RuntimeError("解析失败：没有拿到视频信息")

    if info.get("_type") == "playlist":
        entries = [e for e in (info.get("entries") or []) if e]
        return {
            "kind": "playlist",
            "title": info.get("title") or "合集 / 列表",
            "count": len(entries),
            "entries": [
                {
                    "id": e.get("id"),
                    "title": e.get("title"),
                    "url": e.get("webpage_url") or e.get("url"),
                    "duration": e.get("duration") or 0,
                    "thumbnail": e.get("thumbnail"),
                }
                for e in entries
            ],
        }

    return normalize_info(info)


def normalize_info(info: dict[str, Any]) -> dict[str, Any]:
    videos: list[dict[str, Any]] = []
    audios: list[dict[str, Any]] = []

    for f in info.get("formats") or []:
        vcodec = f.get("vcodec") or "none"
        acodec = f.get("acodec") or "none"
        if vcodec == "none" and acodec == "none":
            continue
        size = f.get("filesize") or f.get("filesize_approx") or 0
        if f.get("height") and vcodec != "none":
            videos.append(
                {
                    "format_id": str(f.get("format_id")),
                    "height": int(f.get("height") or 0),
                    "fps": int(f.get("fps") or 0),
                    "ext": f.get("ext") or "mp4",
                    "vcodec": vcodec,
                    "acodec": acodec,
                    "hdr": (f.get("dynamic_range") or "SDR") not in ("SDR", "SDR10+"),
                    "filesize": int(size or 0),
                    "tbr": float(f.get("tbr") or 0),
                    "needs_merge": vcodec != "none" and acodec == "none",
                }
            )
        elif vcodec == "none" and acodec != "none":
            audios.append(
                {
                    "format_id": str(f.get("format_id")),
                    "ext": f.get("ext") or "m4a",
                    "abr": int(f.get("abr") or 0),
                    "filesize": int(size or 0),
                }
            )

    videos = _group_videos(videos)
    audios.sort(key=lambda x: (x["abr"], x["filesize"]), reverse=True)

    subs = _collect_subtitles(info)

    duration = int(info.get("duration") or 0)
    return {
        "kind": "video",
        "id": info.get("id"),
        "title": info.get("title") or "未命名视频",
        "description": (info.get("description") or "")[:4000],
        "thumbnail": info.get("thumbnail"),
        "duration": duration,
        "duration_string": fmt_duration(duration),
        "uploader": info.get("uploader") or info.get("channel") or info.get("creator") or "",
        "webpage_url": info.get("webpage_url") or "",
        "extractor": info.get("extractor_key") or info.get("extractor") or "",
        "is_live": bool(info.get("is_live")),
        "formats": videos,
        "audios": audios[:8],
        "subtitles": subs,
        "best_height": videos[0]["height"] if videos else 0,
        "has_audio_only": bool(audios),
        "has_ffmpeg": bool(config.FFMPEG),
    }


def _group_videos(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """同一分辨率/帧率/HDR 只保留一条，界面才不会被几十条糊住。

    同一清晰度常有 avc / hevc / av1 多个编码，优先 mp4（手机兼容最好），
    其次比码率。
    """
    def score(f: dict[str, Any]) -> tuple:
        return (1 if f["ext"] in ("mp4", "m4a") else 0, f["tbr"], f["filesize"])

    best: dict[tuple, dict[str, Any]] = {}
    for f in items:
        key = (f["height"], f["fps"], f["hdr"])
        cur = best.get(key)
        if cur is None or score(f) > score(cur):
            best[key] = f
    out = list(best.values())
    out.sort(key=lambda x: (x["height"], x["fps"], x["tbr"]), reverse=True)
    for f in out:
        parts = [f"{f['height']}P"]
        if f["fps"] and f["fps"] >= 50:
            parts.append(f"{f['fps']}fps")
        if f["hdr"]:
            parts.append("HDR")
        f["label"] = " · ".join(parts)
        f["filesize_string"] = fmt_size(f["filesize"])
    return out


def _collect_subtitles(info: dict[str, Any]) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    for source, auto in ((info.get("subtitles") or {}, False),
                         (info.get("automatic_captions") or {}, True)):
        for lang, tracks in source.items():
            if not tracks or lang == "danmaku":
                continue
            if (tracks[0].get("ext") or "").lower() == "xml":
                continue
            if lang in seen and not auto:
                seen[lang] = {"lang": lang, "name": _sub_name(tracks, lang),
                              "auto": False, "url": tracks[0].get("url"),
                              "ext": tracks[0].get("ext")}
            elif lang not in seen:
                seen[lang] = {"lang": lang, "name": _sub_name(tracks, lang),
                              "auto": auto, "url": tracks[0].get("url"),
                              "ext": tracks[0].get("ext")}
    items = list(seen.values())
    items.sort(key=lambda x: (x["auto"], lang_rank(x["lang"]), x["lang"]))
    return items[:20]


def _sub_name(tracks: list[dict[str, Any]], lang: str) -> str:
    for t in tracks:
        if t.get("name"):
            return str(t["name"])
    return lang


# --------------------------------------------------------------------------
# 下载
# --------------------------------------------------------------------------
def build_format(kind: str, height: int | None) -> str:
    """把界面的"清晰度"翻译成 yt-dlp 的格式选择器。"""
    if kind == "audio":
        return "bestaudio/best"
    if not height:
        return "bv*+ba/b"
    h = int(height)
    return f"bv*[height<={h}]+ba/b[height<={h}]/b[height<={h}]/b"


def download(job: dict[str, Any], on_progress: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    if douyin.is_douyin(job["url"]):
        return douyin.download(job, on_progress)

    if not available():
        raise RuntimeError("yt-dlp 未安装")

    target_dir = Path(job["dir"])
    target_dir.mkdir(parents=True, exist_ok=True)
    kind = job.get("kind") or "video"
    started = time.time()

    def _hook(d: dict[str, Any]) -> None:
        if job.get("cancelled"):
            raise Cancelled()
        on_progress(_progress_payload(d))

    def _pp_hook(d: dict[str, Any]) -> None:
        if job.get("cancelled"):
            raise Cancelled()
        if d.get("status") == "started":
            on_progress({"status": "processing", "postprocessor": d.get("postprocessor", "")})

    opts = _base_opts() | {
        "format": build_format(kind, job.get("height")),
        "outtmpl": str(target_dir / "%(title).80B [%(id)s].%(ext)s"),
        "paths": {"temp": str(target_dir / ".tmp")},
        "progress_hooks": [_hook],
        "postprocessor_hooks": [_pp_hook],
        "overwrites": True,
        "noplaylist": True,
    }

    if kind == "audio":
        if config.FFMPEG:
            opts["postprocessors"] = [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": "192",
                }
            ]
        else:
            # 没有 ffmpeg 就原样拿音频流（m4a/webm），能听就行
            opts["format"] = "bestaudio/best"

    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(job["url"], download=True) or {}

    filepath = _resolve_filepath(info, target_dir)
    if not filepath:
        raise RuntimeError("下载结束了，但没有找到成品文件")

    size = filepath.stat().st_size
    return {
        "filepath": str(filepath),
        "filename": filepath.name,
        "filesize": size,
        "filesize_string": fmt_size(size),
        "title": info.get("title") or job.get("title") or filepath.stem,
        "thumbnail": info.get("thumbnail") or job.get("thumb"),
        "duration": int(info.get("duration") or job.get("duration") or 0),
        "ext": filepath.suffix.lstrip("."),
        "elapsed": round(time.time() - started, 1),
    }


def _resolve_filepath(info: dict[str, Any], target_dir: Path) -> Path | None:
    for item in info.get("requested_downloads") or []:
        candidate = item.get("filepath")
        if candidate and Path(candidate).exists():
            return Path(candidate)
    files = [
        p for p in target_dir.rglob("*")
        if p.is_file() and not p.name.startswith(".") and p.suffix not in {".part", ".ytdl"}
    ]
    if not files:
        return None
    return max(files, key=lambda p: p.stat().st_size)


def _progress_payload(d: dict[str, Any]) -> dict[str, Any]:
    total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
    done = d.get("downloaded_bytes") or 0
    percent = (done / total * 100) if total else 0
    return {
        "status": "downloading" if d.get("status") == "downloading" else d.get("status"),
        "downloaded_bytes": int(done),
        "total_bytes": int(total),
        "percent": round(min(percent, 99.9), 1),
        "speed": float(d.get("speed") or 0),
        "eta": int(d["eta"]) if d.get("eta") is not None else None,
        "filename": Path(d.get("filename") or "").name,
    }


# --------------------------------------------------------------------------
# 工具
# --------------------------------------------------------------------------
_ERROR_HINTS: list[tuple[str, str]] = [
    ("unsupported url", "这个链接暂不支持解析，换个视频页面试试"),
    ("video unavailable", "视频不存在或已被删除"),
    ("private video", "这是私密视频，需要登录后才能访问"),
    ("sign in", "平台要求登录：把浏览器 Cookie 导出为 cookies.txt 放在项目根目录即可"),
    ("login", "平台要求登录：把浏览器 Cookie 导出为 cookies.txt 放在项目根目录即可"),
    ("confirm your age", "年龄限制视频，需要 Cookie"),
    ("http error 403", "平台拒绝访问（403），通常需要 Cookie，或稍后重试"),
    ("http error 404", "视频页面不存在（404）"),
    ("http error 429", "访问太频繁被平台限流了，等几分钟再试"),
    ("timed out", "网络超时，检查网络或代理"),
    ("connection", "网络连接失败，检查网络或代理"),
    ("not available in your country", "该视频有地区限制"),
    ("requested format is not available", "这个清晰度不可用，换一个清晰度试试"),
    ("drm", "视频有 DRM 保护，无法下载"),
    ("live", "直播流暂不支持"),
]


def humanize_error(exc: BaseException) -> str:
    raw = str(exc)
    low = raw.lower()
    for needle, hint in _ERROR_HINTS:
        if needle in low:
            return hint
    cleaned = re.sub(r"\x1b\[[0-9;]*m", "", raw).strip()
    first_line = cleaned.splitlines()[0] if cleaned else exc.__class__.__name__
    first_line = re.sub(r"^ERROR:\s*", "", first_line)
    return first_line[:180] or "下载失败，请换个链接试试"
