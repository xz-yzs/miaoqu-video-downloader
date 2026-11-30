"""抖音适配器。

为什么单独写一个：
抖音的 `www.douyin.com/aweme/v1/web/aweme/detail` 上了 Argus 签名（a_bogus / msToken），
纯 HTTP 一律 403 "Signature Not Found"；旧的分享页 SSR 也不再内联视频地址。
唯一稳定、且**不需要用户提供 Cookie** 的办法，是让本机浏览器替用户当一次访客，
再把页面自己请求到的详情 JSON 截下来（见 app/browser.py）。

拿到 detail 之后，播放地址就是普通 mp4 直链，下载用原生 HTTP 即可，不需要 yt-dlp。
"""
from __future__ import annotations

import logging
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

from . import browser
from .utils import Cancelled, fmt_duration, fmt_size, safe_filename

log = logging.getLogger("miaoqu.douyin")

UA = browser.UA
REFERER = "https://www.douyin.com/"

_SHORT_LINK = re.compile(r"https?://v\.douyin\.com/[A-Za-z0-9_\-]+")
_ID_IN_URL = re.compile(r"(?:/video/|/note/|modal_id=|aweme_id=)(\d{15,20})")
_BARE_ID = re.compile(r"^\d{15,20}$")

_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CACHE_TTL = 600


def is_douyin(url: str) -> bool:
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return host == "douyin.com" or host.endswith(".douyin.com")


# --------------------------------------------------------------------------
# 链接 -> 作品 ID
# --------------------------------------------------------------------------
def resolve_id(url: str) -> str:
    raw = (url or "").strip()
    if _BARE_ID.match(raw):
        return raw

    match = _ID_IN_URL.search(raw)
    if match:
        return match.group(1)

    if _SHORT_LINK.search(raw):
        # v.douyin.com 短链：跟一次跳转，从最终地址里取 ID
        req = urllib.request.Request(
            raw, headers={"User-Agent": UA, "Accept": "text/html,*/*"}
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                final = resp.geturl()
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"短链打不开：{exc}") from exc
        match = _ID_IN_URL.search(final)
        if match:
            return match.group(1)
        raise RuntimeError("短链跳转后没认出视频 ID")

    raise RuntimeError("没能从链接里认出抖音视频 ID，请粘贴完整分享链接")


# --------------------------------------------------------------------------
# 解析
# --------------------------------------------------------------------------
def parse(url: str) -> dict[str, Any]:
    aweme_id = resolve_id(url)
    cached = _CACHE.get(aweme_id)
    if cached and time.time() - cached[0] < _CACHE_TTL:
        return cached[1]

    data = browser.capture_json(f"https://www.douyin.com/video/{aweme_id}", "aweme/detail", timeout=35)
    detail = data.get("aweme_detail") or {}
    if not detail:
        raise RuntimeError("没拿到作品数据，可能视频已删除或触发了风控")

    info = normalize_detail(detail, aweme_id)
    _CACHE[aweme_id] = (time.time(), info)
    if len(_CACHE) > 60:
        for key in sorted(_CACHE, key=lambda k: _CACHE[k][0])[:20]:
            _CACHE.pop(key, None)
    return info


def normalize_detail(detail: dict[str, Any], aweme_id: str) -> dict[str, Any]:
    video = detail.get("video") or {}
    if detail.get("images") or not video:
        raise RuntimeError("这是图文作品，暂时只支持视频下载")

    title = (detail.get("desc") or "").strip() or f"抖音视频 {aweme_id}"
    cover = _first_url(video.get("cover")) or _first_url(video.get("origin_cover"))
    duration_ms = int(video.get("duration") or 0)
    duration = round(duration_ms / 1000) if duration_ms else 0

    formats = _extract_formats(video)
    if not formats:
        raise RuntimeError("这个作品没有可下载的视频流")

    return {
        "kind": "video",
        "id": aweme_id,
        "title": title,
        "description": title,
        "thumbnail": cover,
        "duration": duration,
        "duration_string": fmt_duration(duration),
        "uploader": (detail.get("author") or {}).get("nickname") or "",
        "webpage_url": f"https://www.douyin.com/video/{aweme_id}",
        "extractor": "Douyin",
        "is_live": False,
        "formats": formats,
        "audios": [],
        "subtitles": [],
        "best_height": formats[0]["height"],
        "has_audio_only": False,
        "has_ffmpeg": True,
        "source": "browser",
    }


def _extract_formats(video: dict[str, Any]) -> list[dict[str, Any]]:
    """bit_rate 里是完整清晰度阶梯（1080/720/540…），比 play_addr 单条更全。

    注意：抖音的 play_addr.height 是**竖屏像素高**（1080x1920 的视频 height=1920），
    直接拿来当"1080P"会显示成 1920P。真正的档位在 gear_name 里（normal_1080_0）。
    """
    raw: list[dict[str, Any]] = []
    for item in video.get("bit_rate") or []:
        addr = item.get("play_addr") or {}
        url = _first_url(addr)
        if not url:
            continue
        width = int(addr.get("width") or 0)
        pixel_h = int(addr.get("height") or 0)
        raw.append({
            "url": url,
            "height": _gear_height(item.get("gear_name") or "") or min(width, pixel_h),
            "width": width,
            "pixel_height": pixel_h,
            "filesize": int(addr.get("data_size") or 0),
            "tbr": float(item.get("bit_rate") or 0) / 1000,
        })

    primary = video.get("play_addr") or {}
    primary_url = _first_url(primary)
    if primary_url:
        width = int(primary.get("width") or video.get("width") or 0)
        pixel_h = int(primary.get("height") or video.get("height") or 0)
        raw.append({
            "url": primary_url,
            "height": min(width, pixel_h),
            "width": width,
            "pixel_height": pixel_h,
            "filesize": int(primary.get("data_size") or 0),
            "tbr": 0.0,
        })

    # 同分辨率只留码率最高的一条
    best: dict[int, dict[str, Any]] = {}
    for item in raw:
        if item["height"] <= 0:
            continue
        cur = best.get(item["height"])
        if cur is None or (item["tbr"], item["filesize"]) > (cur["tbr"], cur["filesize"]):
            best[item["height"]] = item

    out: list[dict[str, Any]] = []
    for height, item in sorted(best.items(), reverse=True):
        out.append({
            "format_id": f"dy-{height}",
            "height": height,
            "fps": 30,
            "ext": "mp4",
            "vcodec": "h264",
            "acodec": "aac",
            "hdr": False,
            "filesize": item["filesize"],
            "tbr": item["tbr"],
            "needs_merge": False,
            "label": f"{height}P",
            "filesize_string": fmt_size(item["filesize"]),
            "url": item["url"],
            "width": item["width"],
        })
    return out


def _first_url(obj: Any) -> str:
    if not isinstance(obj, dict):
        return ""
    urls = obj.get("url_list") or []
    return urls[0] if urls else ""


def _gear_height(gear: str) -> int:
    """normal_1080_0 / comet_bvc1_r3_adapt_lowest_720_1 -> 1080 / 720"""
    match = re.search(r"(?:^|_)(\d{3,4})(?:_|$)", gear or "")
    return int(match.group(1)) if match else 0


# --------------------------------------------------------------------------
# 下载
# --------------------------------------------------------------------------
def download(job: dict[str, Any], on_progress: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    info = parse(job["url"])
    target = _pick_format(info["formats"], job.get("height"))

    target_dir = Path(job["dir"])
    target_dir.mkdir(parents=True, exist_ok=True)
    stem = safe_filename(info["title"], 70)
    filename = f"{stem} [{info['id']}].mp4"
    final_path = target_dir / filename
    part_path = target_dir / (filename + ".part")

    started = time.time()
    req = urllib.request.Request(
        target["url"],
        headers={
            "User-Agent": UA,
            "Referer": REFERER,
            "Accept": "*/*",
            "Accept-Encoding": "identity",
        },
    )

    downloaded = 0
    last_emit = 0.0
    with urllib.request.urlopen(req, timeout=30) as resp, part_path.open("wb") as fh:
        total = int(resp.headers.get("Content-Length") or target.get("filesize") or 0)
        while True:
            if job.get("cancelled"):
                raise Cancelled()
            chunk = resp.read(256 * 1024)
            if not chunk:
                break
            fh.write(chunk)
            downloaded += len(chunk)
            now = time.time()
            if now - last_emit >= 0.35:
                last_emit = now
                elapsed = max(now - started, 0.001)
                speed = downloaded / elapsed
                eta = int((total - downloaded) / speed) if (speed > 0 and total > downloaded) else None
                on_progress({
                    "status": "downloading",
                    "downloaded_bytes": downloaded,
                    "total_bytes": total,
                    "percent": round(min(downloaded / total * 100, 99.9), 1) if total else 0.0,
                    "speed": speed,
                    "eta": eta,
                    "filename": filename,
                })

    if downloaded <= 0:
        part_path.unlink(missing_ok=True)
        raise RuntimeError("下载下来是空文件，可能直链已过期，重试一次")

    part_path.replace(final_path)
    size = final_path.stat().st_size
    return {
        "filepath": str(final_path),
        "filename": filename,
        "filesize": size,
        "filesize_string": fmt_size(size),
        "title": info["title"],
        "thumbnail": info.get("thumbnail"),
        "duration": info.get("duration", 0),
        "ext": "mp4",
        "elapsed": round(time.time() - started, 1),
    }


def _pick_format(formats: list[dict[str, Any]], height: int | None) -> dict[str, Any]:
    if not formats:
        raise RuntimeError("没有可下载的格式")
    if not height:
        return formats[0]
    candidates = [f for f in formats if f["height"] <= int(height)]
    return candidates[0] if candidates else formats[-1]
