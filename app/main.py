"""HTTP 层：路由、权益校验、限流。

跑起来：  python -m uvicorn app.main:app --port 8000
或者双击：run.bat
"""
from __future__ import annotations

import hashlib
import io
import logging
import mimetypes
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

from fastapi import FastAPI, Header, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from . import browser, config, insight, security, settings, ytdlp
from .jobs import JobError, jobs
from .store import store
from .utils import safe_filename

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("miaoqu")

STATIC_DIR = Path(__file__).resolve().parent / "static"
_PARSE_TTL = 900
_parse_cache: dict[str, tuple[float, dict[str, Any]]] = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    config.ensure_dirs()
    log.info("秒取启动 | ffmpeg=%s | cookies=%s | llm=%s",
             config.FFMPEG or "无", config.HAS_COOKIES, settings.enabled())
    yield


app = FastAPI(title="秒取 MIAOQU", version=config.VERSION, lifespan=lifespan, docs_url=None, redoc_url=None)


# --------------------------------------------------------------------------
# 中间件
# --------------------------------------------------------------------------
@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    # 只允许同源嵌套（防点击劫持），不允许第三方页面套壳
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    if request.url.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------
def _ip_key(request: Request) -> str:
    host = request.client.host if request.client else "anonymous"
    return hashlib.sha256(host.encode("utf-8")).hexdigest()[:12]


def _err(status: int, message: str, code: str = "error", **extra: Any) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": message, "code": code, **extra})


def _pro_info(token: str | None) -> dict[str, Any] | None:
    return store.pro_valid(token)


def _entitlements(pro: bool) -> dict[str, Any]:
    return {
        "pro": pro,
        "max_height": None if pro else config.FREE_MAX_HEIGHT,
        "max_duration": None if pro else config.FREE_MAX_DURATION,
        "max_filesize": None if pro else config.FREE_MAX_FILESIZE,
        "daily_limit": None if pro else config.FREE_DAILY_DOWNLOADS,
    }


def _cache_get(url: str) -> dict[str, Any] | None:
    item = _parse_cache.get(url)
    if not item:
        return None
    ts, info = item
    if time.time() - ts > _PARSE_TTL:
        _parse_cache.pop(url, None)
        return None
    return info


def _cache_put(url: str, info: dict[str, Any]) -> None:
    if len(_parse_cache) > 100:
        for key in sorted(_parse_cache, key=lambda k: _parse_cache[k][0])[:40]:
            _parse_cache.pop(key, None)
    _parse_cache[url] = (time.time(), info)


def _quality_height(quality: str) -> int | None:
    q = (quality or "").strip().lower()
    if q in {"", "best", "auto", "max"}:
        return None
    digits = "".join(ch for ch in q if ch.isdigit())
    return int(digits) if digits else None


def _usage_payload(ip_key: str, pro: bool) -> dict[str, Any]:
    used = store.free_used(ip_key)
    limit = None if pro else config.FREE_DAILY_DOWNLOADS
    return {
        "today_used": 0 if pro else used,
        "today_limit": limit,
        "left": None if pro else max(0, config.FREE_DAILY_DOWNLOADS - used),
    }


# --------------------------------------------------------------------------
# 模型
# --------------------------------------------------------------------------
class ParseIn(BaseModel):
    url: str = Field(..., max_length=2048)


class DownloadIn(BaseModel):
    url: str = Field(..., max_length=2048)
    quality: str = "best"
    kind: Literal["video", "audio"] = "video"
    title: str = ""
    thumb: str = ""
    duration: int = 0
    extractor: str = ""


class BatchIn(BaseModel):
    urls: list[str] = Field(default_factory=list)
    kind: Literal["video", "audio"] = "video"
    quality: str = "best"


class RedeemIn(BaseModel):
    code: str = Field(..., max_length=64)


class InsightIn(BaseModel):
    url: str = Field(..., max_length=2048)
    action: Literal["summary", "translate"] = "summary"
    target: str = "简体中文"
    lang: str | None = None


class SettingsIn(BaseModel):
    llm_base_url: str | None = Field(default=None, max_length=512)
    llm_model: str | None = Field(default=None, max_length=128)
    llm_api_key: str | None = Field(default=None, max_length=512)
    clear_key: bool = False


# --------------------------------------------------------------------------
# 页面
# --------------------------------------------------------------------------
@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html", media_type="text/html")


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# --------------------------------------------------------------------------
# 基础信息
# --------------------------------------------------------------------------
@app.get("/api/health")
async def health() -> dict[str, Any]:
    version = None
    if ytdlp.available():
        try:
            from yt_dlp.version import __version__ as _v
            version = _v
        except Exception:  # noqa: BLE001
            version = getattr(ytdlp.yt_dlp, "__version__", None)
    return {
        "ok": True,
        "name": config.APP_NAME,
        "version": config.VERSION,
        "ytdlp": version,
        "ffmpeg": bool(config.FFMPEG),
        "browser": browser.available(),
        "cookies": config.HAS_COOKIES,
        "llm": settings.enabled(),
        "concurrency": config.MAX_CONCURRENT,
        "active": jobs.active_count(),
    }


@app.get("/api/quota")
async def quota(request: Request, x_miaoqu_pro: str | None = Header(default=None)) -> dict[str, Any]:
    pro = _pro_info(x_miaoqu_pro) is not None
    ip_key = _ip_key(request)
    return {
        "pro": pro,
        "expires_at": (store.pro_valid(x_miaoqu_pro) or {}).get("exp"),
        **_usage_payload(ip_key, pro),
        "free_daily": config.FREE_DAILY_DOWNLOADS,
        "free_max_height": config.FREE_MAX_HEIGHT,
        **_entitlements(pro),
        "ai_enabled": insight.llm_enabled(),
        "ffmpeg": bool(config.FFMPEG),
        "cookies": config.HAS_COOKIES,
    }


# --------------------------------------------------------------------------
# 解析
# --------------------------------------------------------------------------
@app.post("/api/parse")
async def parse(payload: ParseIn, request: Request,
                x_miaoqu_pro: str | None = Header(default=None)) -> Any:
    ip_key = _ip_key(request)
    ok, retry = security.limiter.hit(f"parse:{ip_key}", *config.RATE_PARSE)
    if not ok:
        return _err(429, f"解析太频繁，{retry} 秒后再试", "rate_limited", retry_after=retry)

    try:
        url = security.validate_url(payload.url)
    except security.UrlError as exc:
        return _err(400, str(exc), "bad_url")

    try:
        info = ytdlp.parse(url)
    except Exception as exc:  # noqa: BLE001
        log.info("parse failed %s: %s", url, exc)
        return _err(422, ytdlp.humanize_error(exc), "parse_failed")

    pro = _pro_info(x_miaoqu_pro) is not None
    _cache_put(url, info)

    if info.get("kind") == "playlist":
        return {
            "kind": "playlist",
            "title": info.get("title"),
            "count": info.get("count"),
            "entries": info.get("entries", [])[:20],
            "pro": pro,
            **_entitlements(pro),
        }

    for fmt in info.get("formats", []):
        fmt["locked"] = (not pro) and fmt["height"] > config.FREE_MAX_HEIGHT
    info["duration_locked"] = (not pro) and info.get("duration", 0) > config.FREE_MAX_DURATION
    info["quality_options"] = _quality_options(info, pro)
    return {
        **info,
        **_entitlements(pro),
        "pro": pro,
        "usage": _usage_payload(ip_key, pro),
    }


def _quality_options(info: dict[str, Any], pro: bool) -> list[dict[str, Any]]:
    options: list[dict[str, Any]] = []
    heights: set[int] = set()
    for fmt in info.get("formats", []):
        if fmt["height"] in heights:
            continue
        heights.add(fmt["height"])
        options.append({
            "key": str(fmt["height"]),
            "label": fmt.get("label") or f"{fmt['height']}P",
            "kind": "video",
            "locked": (not pro) and fmt["height"] > config.FREE_MAX_HEIGHT,
            "filesize": fmt.get("filesize", 0),
            "filesize_string": fmt.get("filesize_string", ""),
            "ext": fmt.get("ext", "mp4"),
            "needs_merge": fmt.get("needs_merge", False),
        })
    unlocked = next((o for o in options if not o["locked"]), None)
    best_locked = bool(options) and unlocked is None
    # 拿不到分辨率信息（比如直链 mp4）时，"最佳画质"仍然可用
    options.insert(0, {
        "key": "best",
        "label": "最佳画质" + ("（需 Pro）" if best_locked else ""),
        "kind": "video",
        "locked": best_locked,
        "filesize": 0,
        "filesize_string": "",
        "ext": "mp4",
        "needs_merge": True,
    })
    if info.get("has_audio_only"):
        options.append({
            "key": "audio", "label": "仅音频 MP3", "kind": "audio",
            "locked": False, "filesize": 0, "filesize_string": "", "ext": "mp3", "needs_merge": False,
        })
    return options


# --------------------------------------------------------------------------
# 下载
# --------------------------------------------------------------------------
def _guard_download(url: str, kind: str, quality: str, request: Request,
                    pro: bool) -> tuple[int | None, JSONResponse | None]:
    """返回 (允许的高度, 错误响应)。所有权益判断只在服务端做。"""
    ip_key = _ip_key(request)
    height = _quality_height(quality)

    if not pro:
        used = store.free_used(ip_key)
        if used >= config.FREE_DAILY_DOWNLOADS:
            return None, _err(
                402, "今日免费次数已用完，升级 Pro 继续下载", "quota_exceeded",
                used=used, limit=config.FREE_DAILY_DOWNLOADS,
            )
        if height and height > config.FREE_MAX_HEIGHT:
            return None, _err(
                402, f"免费版最高 {config.FREE_MAX_HEIGHT}P，升级 Pro 解锁 4K", "height_locked",
                max_height=config.FREE_MAX_HEIGHT,
            )

    info = _cache_get(url)
    if info is None:
        try:
            info = ytdlp.parse(url)
            _cache_put(url, info)
        except Exception as exc:  # noqa: BLE001
            return None, _err(422, ytdlp.humanize_error(exc), "parse_failed")

    if info.get("kind") == "playlist":
        return None, _err(400, "这是合集链接，请先选择单个视频", "playlist")

    if not pro:
        duration = int(info.get("duration") or 0)
        if duration > config.FREE_MAX_DURATION:
            return None, _err(
                402, f"免费版单个视频最长 {config.FREE_MAX_DURATION // 60} 分钟", "duration_locked",
                max_duration=config.FREE_MAX_DURATION,
            )
        if height:
            available = [f["height"] for f in info.get("formats", [])]
            if available and height > max(available):
                height = None

    return height, None


@app.post("/api/download")
async def create_download(payload: DownloadIn, request: Request,
                          x_miaoqu_pro: str | None = Header(default=None)) -> Any:
    ip_key = _ip_key(request)
    ok, retry = security.limiter.hit(f"dl:{ip_key}", *config.RATE_DOWNLOAD)
    if not ok:
        return _err(429, f"提交太频繁，{retry} 秒后再试", "rate_limited", retry_after=retry)

    try:
        url = security.validate_url(payload.url)
    except security.UrlError as exc:
        return _err(400, str(exc), "bad_url")

    pro = _pro_info(x_miaoqu_pro) is not None
    height, error = _guard_download(url, payload.kind, payload.quality, request, pro)
    if error is not None:
        return error

    try:
        job = jobs.create(
            url=url,
            kind=payload.kind,
            height=height,
            quality=payload.quality,
            quality_label="仅音频" if payload.kind == "audio" else (f"{height}P" if height else "最佳画质"),
            title=payload.title,
            thumb=payload.thumb,
            duration=payload.duration,
            extractor=payload.extractor,
            pro=pro,
        )
    except JobError as exc:
        return _err(429, str(exc), "queue_full")

    if not pro:
        store.add_free_use(ip_key)
    return {"job": job, "usage": _usage_payload(ip_key, pro)}


@app.post("/api/batch")
async def batch(payload: BatchIn, request: Request,
                x_miaoqu_pro: str | None = Header(default=None)) -> Any:
    pro = _pro_info(x_miaoqu_pro) is not None
    urls = [u for u in payload.urls if u and u.strip()]
    if not urls:
        return _err(400, "请至少粘贴一条链接", "empty")
    if len(urls) > 10:
        return _err(400, "一次最多 10 条", "too_many")
    if not pro and len(urls) > 1:
        return _err(402, "批量下载是 Pro 权益，升级后一次最多 10 条", "batch_locked")

    created, failed = [], []
    for raw in urls:
        try:
            url = security.validate_url(raw)
        except security.UrlError as exc:
            failed.append({"url": raw, "error": str(exc)})
            continue
        height, error = _guard_download(url, payload.kind, payload.quality, request, pro)
        if error is not None:
            body = error.body
            import json as _json
            failed.append({"url": raw, "error": _json.loads(body.decode("utf-8")).get("error", "无法下载")})
            continue
        try:
            job = jobs.create(
                url=url, kind=payload.kind, height=height, quality=payload.quality,
                quality_label="仅音频" if payload.kind == "audio" else (f"{height}P" if height else "最佳画质"),
                title="", thumb="", duration=0, extractor="", pro=pro,
            )
            created.append(job)
            if not pro:
                store.add_free_use(_ip_key(request))
        except JobError as exc:
            failed.append({"url": raw, "error": str(exc)})
    return {"jobs": created, "failed": failed}


@app.get("/api/jobs")
async def list_jobs(limit: int = 50) -> dict[str, Any]:
    return {"jobs": jobs.list(limit=max(1, min(limit, 200)))}


@app.get("/api/jobs/{job_id}")
async def get_job(job_id: str) -> Any:
    job = jobs.get(job_id)
    if not job:
        return _err(404, "任务不存在", "not_found")
    return {"job": jobs.snapshot(job)}


@app.delete("/api/jobs/{job_id}")
async def cancel_job(job_id: str) -> Any:
    if not jobs.cancel(job_id):
        return _err(404, "任务不存在或已结束", "not_found")
    return {"ok": True}


@app.get("/api/library")
async def library(limit: int = 100) -> dict[str, Any]:
    return {"items": jobs.library(limit=max(1, min(limit, 200)))}


@app.get("/api/file/{job_id}")
async def get_file(job_id: str) -> Any:
    path = jobs.find_ready_file(job_id)
    if not path:
        return _err(404, "文件不存在或尚未下载完成", "not_found")
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(path, media_type=media_type, filename=path.name)


# --------------------------------------------------------------------------
# 会员 / 增值
# --------------------------------------------------------------------------
@app.post("/api/redeem")
async def redeem(payload: RedeemIn) -> Any:
    code = payload.code.strip()
    if not code:
        return _err(400, "请输入兑换码", "empty")
    if code.upper() != config.PRO_CODE.upper():
        return _err(400, "兑换码无效", "invalid_code")
    token = store.grant_pro(config.PRO_DAYS)
    return {
        "token": token,
        "days": config.PRO_DAYS,
        "expires_at": time.time() + config.PRO_DAYS * 86400,
    }


@app.post("/api/insight")
async def insight_api(payload: InsightIn, request: Request,
                      x_miaoqu_pro: str | None = Header(default=None)) -> Any:
    pro = _pro_info(x_miaoqu_pro) is not None
    if not pro:
        return _err(402, "视频总结 / 字幕翻译是 Pro 权益", "pro_only")
    try:
        url = security.validate_url(payload.url)
    except security.UrlError as exc:
        return _err(400, str(exc), "bad_url")

    try:
        if payload.action == "summary":
            return await run_in_threadpool(insight.summarize, url, "", payload.lang)
        return await run_in_threadpool(insight.translate, url, payload.target, payload.lang)
    except insight.LlmRequired as exc:
        return _err(501, str(exc), "llm_required")
    except Exception as exc:  # noqa: BLE001
        log.warning("insight failed: %s", exc)
        return _err(422, ytdlp.humanize_error(exc), "insight_failed")


# --------------------------------------------------------------------------
# 设置：模型配置
# --------------------------------------------------------------------------
@app.get("/api/settings")
async def get_settings() -> dict[str, Any]:
    return settings.public()


@app.put("/api/settings")
async def put_settings(payload: SettingsIn) -> Any:
    try:
        return settings.update(payload.model_dump(exclude_none=True))
    except OSError as exc:
        return _err(500, f"保存失败：{exc}", "settings_failed")


@app.post("/api/settings/test")
async def test_settings() -> Any:
    result = await run_in_threadpool(settings.test_connection)
    return result


# --------------------------------------------------------------------------
# 按任务生成摘要 / 下载字幕
# --------------------------------------------------------------------------
def _ready_job(job_id: str) -> dict[str, Any] | JSONResponse:
    job = jobs.get_or_meta(job_id)
    if not job:
        return _err(404, "任务不存在", "not_found")
    if job.get("status") != "done":
        return _err(400, "任务还没下载完成，完成后再生成摘要", "not_ready")
    return job


@app.get("/api/jobs/{job_id}/insight")
async def job_insight(job_id: str, lang: str | None = None, refresh: bool = False,
                      x_miaoqu_pro: str | None = Header(default=None)) -> Any:
    if _pro_info(x_miaoqu_pro) is None:
        return _err(402, "视频摘要是 Pro 权益", "pro_only")
    job = _ready_job(job_id)
    if isinstance(job, JSONResponse):
        return job
    try:
        result = await run_in_threadpool(
            insight.cached_summary,
            f"{job_id}-{lang or 'auto'}",
            job.get("url", ""),
            job.get("title", ""),
            lang,
            refresh,
        )
        return result
    except insight.LlmRequired as exc:
        return _err(501, str(exc), "llm_required")
    except Exception as exc:  # noqa: BLE001
        log.warning("job insight failed: %s", exc)
        return _err(422, ytdlp.humanize_error(exc), "insight_failed")


@app.get("/api/jobs/{job_id}/subtitle")
async def job_subtitle(job_id: str, lang: str | None = None,
                       x_miaoqu_pro: str | None = Header(default=None)) -> Any:
    if _pro_info(x_miaoqu_pro) is None:
        return _err(402, "字幕导出是 Pro 权益", "pro_only")
    job = _ready_job(job_id)
    if isinstance(job, JSONResponse):
        return job
    try:
        transcript = await run_in_threadpool(insight.get_transcript, job.get("url", ""), lang)
    except Exception as exc:  # noqa: BLE001
        return _err(422, ytdlp.humanize_error(exc), "subtitle_failed")
    if not transcript.get("available"):
        return _err(404, transcript.get("reason") or "没有字幕", "no_subtitle")

    body = transcript.get("srt") or transcript.get("text") or ""
    name = safe_filename(f"{job.get('title') or job_id} [{job_id}]", 70) + ".srt"
    return Response(
        body,
        media_type="application/x-subrip; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"},
    )


@app.get("/api/qr")
async def qr(data: str, request: Request) -> Response:
    data = (data or "").strip()
    if not data or len(data) > 512:
        return _err(400, "内容不合法", "bad_qr")
    try:
        import qrcode
        import qrcode.image.svg
    except ImportError:
        return _err(501, "二维码依赖未安装", "no_qrcode")
    img = qrcode.make(data, image_factory=qrcode.image.svg.SvgPathImage, border=1, box_size=10)
    buf = io.BytesIO()
    img.save(buf)
    return Response(buf.getvalue(), media_type="image/svg+xml",
                    headers={"Cache-Control": "public, max-age=86400"})
