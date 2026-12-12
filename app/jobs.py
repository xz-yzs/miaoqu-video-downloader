"""任务登记册 + 线程池执行器。

没有数据库、没有消息队列：一个字典 + 一个线程池就是全部。
任务状态变化都在这里收敛，HTTP 层只读快照。
"""
from __future__ import annotations

import json
import logging
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from . import config, ytdlp

log = logging.getLogger("miaoqu.jobs")

ACTIVE = {"queued", "parsing", "downloading", "processing"}


class JobError(Exception):
    pass


class Jobs:
    def __init__(self) -> None:
        self._jobs: dict[str, dict[str, Any]] = {}
        self._order: list[str] = []
        self._lock = threading.RLock()
        self._executor = ThreadPoolExecutor(
            max_workers=config.MAX_CONCURRENT, thread_name_prefix="miaoqu-dl"
        )

    # ---- 创建 / 查询 ---------------------------------------------------
    def create(self, **fields: Any) -> dict[str, Any]:
        with self._lock:
            active = sum(1 for j in self._jobs.values() if j["status"] in ACTIVE)
            if active >= config.MAX_QUEUE:
                raise JobError("下载队列满了，等前面的任务完成再试")

            job_id = uuid.uuid4().hex[:12]
            job_dir = config.DOWNLOAD_DIR / job_id
            job = {
                "id": job_id,
                "status": "queued",
                "progress": 0.0,
                "downloaded_bytes": 0,
                "total_bytes": 0,
                "speed": 0.0,
                "eta": None,
                "filename": "",
                "filesize": 0,
                "filesize_string": "",
                "error": None,
                "created_at": time.time(),
                "started_at": None,
                "finished_at": None,
                "cancelled": False,
                "dir": str(job_dir),
                **fields,
            }
            self._jobs[job_id] = job
            self._order.append(job_id)
            self._trim()
            self._executor.submit(self._run, job_id)
            return self.snapshot(job)

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._jobs.get(job_id)

    def list(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            ids = list(reversed(self._order))[:limit]
            return [self.snapshot(self._jobs[i]) for i in ids if i in self._jobs]

    def active_count(self) -> int:
        with self._lock:
            return sum(1 for j in self._jobs.values() if j["status"] in ACTIVE)

    def snapshot(self, job: dict[str, Any] | None) -> dict[str, Any] | None:
        if not job:
            return None
        public = {
            k: v for k, v in job.items()
            if k not in {"dir", "cancelled", "url"}
        }
        public["url"] = job.get("url")
        public["download_url"] = f"/api/file/{job['id']}" if job["status"] == "done" else None
        return public

    # ---- 状态更新 ------------------------------------------------------
    def update(self, job_id: str, **fields: Any) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            job.update(fields)

    def cancel(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job["status"] not in ACTIVE:
                return False
            job["cancelled"] = True
            if job["status"] == "queued":
                job.update(status="cancelled", error="已取消", finished_at=time.time())
            return True

    def _trim(self) -> None:
        if len(self._order) <= config.JOB_KEEP:
            return
        for job_id in self._order[: -config.JOB_KEEP]:
            job = self._jobs.get(job_id)
            if not job or job["status"] in ACTIVE:
                continue
            self._jobs.pop(job_id, None)
            self._order.remove(job_id)

    # ---- 执行 ----------------------------------------------------------
    def _run(self, job_id: str) -> None:
        job = self.get(job_id)
        if not job or job.get("cancelled"):
            return
        self.update(job_id, status="downloading", started_at=time.time())

        last_push = 0.0

        def on_progress(payload: dict[str, Any]) -> None:
            nonlocal last_push
            if job.get("cancelled"):
                raise ytdlp.Cancelled()
            if payload.get("status") == "downloading":
                now = time.time()
                if now - last_push < 0.3:
                    return
                last_push = now
                self.update(
                    job_id,
                    status="downloading",
                    progress=payload.get("percent", 0.0),
                    downloaded_bytes=payload.get("downloaded_bytes", 0),
                    total_bytes=payload.get("total_bytes", 0),
                    speed=payload.get("speed", 0.0),
                    eta=payload.get("eta"),
                    filename=payload.get("filename") or job.get("filename", ""),
                )
            elif payload.get("status") == "processing":
                self.update(job_id, status="processing", progress=99.9)

        def on_progress_safe(payload: dict[str, Any]) -> None:
            # 音视频分两条流下载，百分比会各算各的；对外只展示单调递增的进度
            merged = dict(payload)
            if merged.get("status") == "downloading":
                merged["percent"] = max(float(job.get("progress") or 0), float(merged.get("percent") or 0))
            on_progress(merged)

        try:
            result = ytdlp.download(job, on_progress_safe)
            self._finish(job_id, result)
        except ytdlp.Cancelled:
            self._fail(job_id, "已取消", cancelled=True)
        except Exception as exc:  # noqa: BLE001 - 所有下游异常都要落到任务状态上
            log.warning("job %s failed: %s", job_id, exc)
            self._fail(job_id, ytdlp.humanize_error(exc))

    def _finish(self, job_id: str, result: dict[str, Any]) -> None:
        job = self.get(job_id) or {}
        meta = {
            "id": job_id,
            "title": result.get("title") or job.get("title") or "未命名视频",
            "filename": result["filename"],
            "filesize": result["filesize"],
            "filesize_string": result.get("filesize_string", ""),
            "ext": result.get("ext", ""),
            "duration": result.get("duration", 0),
            "thumbnail": result.get("thumbnail") or job.get("thumb"),
            "source_url": job.get("url", ""),
            "extractor": job.get("extractor", ""),
            "kind": job.get("kind", "video"),
            "quality": job.get("quality", ""),
            "created_at": job.get("created_at", time.time()),
            "finished_at": time.time(),
            "elapsed": result.get("elapsed", 0),
        }
        try:
            path = Path(job["dir"]) / "meta.json"
            path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), "utf-8")
        except OSError as exc:  # 边车写失败不影响下载结果
            log.warning("write meta failed: %s", exc)

        self.update(
            job_id,
            status="done",
            progress=100.0,
            filename=meta["filename"],
            filesize=meta["filesize"],
            filesize_string=meta["filesize_string"],
            title=meta["title"],
            speed=0.0,
            eta=0,
            finished_at=time.time(),
        )

    def _fail(self, job_id: str, message: str, cancelled: bool = False) -> None:
        job = self.get(job_id)
        if job and cancelled:
            shutil.rmtree(job["dir"], ignore_errors=True)
        self.update(
            job_id,
            status="cancelled" if cancelled else "error",
            error=message,
            speed=0.0,
            eta=None,
            finished_at=time.time(),
        )

    # ---- 素材库 --------------------------------------------------------
    def library(self, limit: int = 100) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        if not config.DOWNLOAD_DIR.exists():
            return items
        for meta_path in config.DOWNLOAD_DIR.glob("*/meta.json"):
            try:
                meta = json.loads(meta_path.read_text("utf-8"))
            except (OSError, ValueError):
                continue
            file_path = meta_path.parent / meta.get("filename", "")
            if not file_path.exists():
                continue
            meta["download_url"] = f"/api/file/{meta.get('id')}"
            items.append(meta)
        items.sort(key=lambda m: m.get("finished_at", 0), reverse=True)
        return items[:limit]

    def get_or_meta(self, job_id: str) -> dict[str, Any] | None:
        """先查内存里的任务；进程重启后回退到磁盘上的 meta.json。

        素材库里的旧任务不在内存里，但摘要和字幕下载仍然要能用到它。
        """
        job = self.get(job_id)
        if job:
            return job
        meta_path = config.DOWNLOAD_DIR / job_id / "meta.json"
        if not meta_path.exists():
            return None
        try:
            meta = json.loads(meta_path.read_text("utf-8"))
        except (OSError, ValueError):
            return None
        return {
            "id": job_id,
            "status": "done",
            "url": meta.get("source_url") or "",
            "title": meta.get("title") or "",
            "dir": str(config.DOWNLOAD_DIR / job_id),
            "filename": meta.get("filename") or "",
            "filesize": meta.get("filesize") or 0,
            "filesize_string": meta.get("filesize_string") or "",
            "thumbnail": meta.get("thumbnail"),
            "quality_label": meta.get("quality") or "",
        }

    def find_ready_file(self, job_id: str) -> Path | None:
        job = self.get_or_meta(job_id)
        if not job or job["status"] != "done":
            return None
        job_dir = Path(job["dir"])
        name = job.get("filename")
        if name:
            candidate = job_dir / name
            if candidate.exists():
                return candidate
        try:
            files = [p for p in job_dir.iterdir() if p.is_file() and p.name != "meta.json"]
        except OSError:
            return None
        return max(files, key=lambda p: p.stat().st_size) if files else None


jobs = Jobs()
