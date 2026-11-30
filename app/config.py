"""全局配置：全部可用环境变量覆盖，默认值面向"本机轻量运行"。"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("MIAOQU_DATA_DIR") or (BASE_DIR / "data")).resolve()
DOWNLOAD_DIR = DATA_DIR / "downloads"
CACHE_DIR = DATA_DIR / "cache"
STORE_PATH = DATA_DIR / "store.json"

APP_NAME = "秒取"
APP_EN = "MIAOQU"
VERSION = "1.0.0"

# ---- 权益 / 限额 ----------------------------------------------------------
FREE_DAILY_DOWNLOADS = int(os.environ.get("MIAOQU_FREE_DAILY", "3"))
FREE_MAX_HEIGHT = int(os.environ.get("MIAOQU_FREE_MAX_HEIGHT", "1080"))
FREE_MAX_DURATION = int(os.environ.get("MIAOQU_FREE_MAX_DURATION", "900"))
FREE_MAX_FILESIZE = int(os.environ.get("MIAOQU_FREE_MAX_FILESIZE", str(500 * 1024 * 1024)))

PRO_CODE = os.environ.get("MIAOQU_PRO_CODE", "MIAO-PRO-2026")
PRO_DAYS = int(os.environ.get("MIAOQU_PRO_DAYS", "30"))

# ---- 运行时 --------------------------------------------------------------
MAX_CONCURRENT = max(1, int(os.environ.get("MIAOQU_MAX_CONCURRENT", "2")))
MAX_QUEUE = max(1, int(os.environ.get("MIAOQU_MAX_QUEUE", "30")))
JOB_KEEP = 200

COOKIES_FILE = Path(os.environ.get("MIAOQU_COOKIES_FILE") or (BASE_DIR / "cookies.txt"))
COOKIES_FROM_BROWSER = os.environ.get("MIAOQU_COOKIES_BROWSER", "").strip()
ALLOW_PRIVATE = os.environ.get("MIAOQU_ALLOW_PRIVATE") == "1"

# ---- AI（可选，不配置则摘要走本地算法、翻译不可用） ----------------------
LLM_BASE_URL = os.environ.get("MIAOQU_LLM_BASE_URL", "https://api.deepseek.com/v1")
LLM_API_KEY = (
    os.environ.get("MIAOQU_LLM_API_KEY")
    or os.environ.get("DEEPSEEK_API_KEY")
    or os.environ.get("OPENAI_API_KEY")
    or ""
).strip()
LLM_MODEL = os.environ.get("MIAOQU_LLM_MODEL", "deepseek-chat")

# ---- 限流 (次数, 窗口秒) --------------------------------------------------
RATE_PARSE = (20, 60)
RATE_DOWNLOAD = (5, 60)


def ensure_dirs() -> None:
    for d in (DATA_DIR, DOWNLOAD_DIR, CACHE_DIR):
        d.mkdir(parents=True, exist_ok=True)


def find_ffmpeg() -> str | None:
    """按 显式配置 -> 系统 PATH -> imageio-ffmpeg 自带 的顺序找 ffmpeg。"""
    explicit = os.environ.get("MIAOQU_FFMPEG")
    if explicit and Path(explicit).exists():
        return explicit
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:  # imageio-ffmpeg 自带静态二进制，免安装
        import imageio_ffmpeg

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).exists():
            return exe
    except Exception:  # noqa: BLE001 - 没装就降级，不是错误
        pass
    return None


FFMPEG = find_ffmpeg()
HAS_COOKIES = bool((COOKIES_FILE and COOKIES_FILE.exists()) or COOKIES_FROM_BROWSER)
LLM_ENABLED = bool(LLM_API_KEY)
