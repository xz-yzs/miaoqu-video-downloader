"""小工具：体积、时长、文件名。"""
from __future__ import annotations

import re


class Cancelled(Exception):
    """用户在界面上点了取消。下载钩子里抛出它就能中断。"""


def fmt_size(num: float | int | None) -> str:
    num = float(num or 0)
    if num <= 0:
        return "—"
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024 or unit == "GB":
            return f"{num:.0f}{unit}" if unit == "B" else f"{num:.1f}{unit}"
        num /= 1024
    return f"{num:.1f}GB"


def fmt_duration(seconds: int | float | None) -> str:
    seconds = int(seconds or 0)
    if seconds <= 0:
        return "—"
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


_ILLEGAL = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_SPACES = re.compile(r"\s+")


def safe_filename(name: str, max_length: int = 90) -> str:
    """Windows 下能用的文件名：去掉非法字符、压缩空白、限长。"""
    name = _SPACES.sub(" ", (name or "").strip())
    name = _ILLEGAL.sub("", name)
    name = name.strip(" .")
    if len(name) > max_length:
        name = name[:max_length].rstrip(" .")
    return name or "video"


def lang_rank(lang: str) -> int:
    """字幕语言排序：中文在前，其次英文，其余按字母序。"""
    code = (lang or "").lower()
    if code.startswith("zh"):
        return 0
    if code.startswith("en"):
        return 1
    return 2
