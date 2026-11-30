"""链接安全校验与内存限流。

这是一个"把任意 URL 交给下载器"的服务，SSRF 是首要风险：
必须保证用户塞进来的链接不会打到内网、云元数据地址或本机端口。
"""
from __future__ import annotations

import ipaddress
import re
import socket
import threading
import time
from collections import defaultdict, deque
from urllib.parse import urlparse

from . import config


class UrlError(ValueError):
    """用户可读的链接错误。"""


_ALLOWED_SCHEMES = {"http", "https"}
_BLOCKED_HOSTNAMES = {"localhost", "localhost.localdomain", "metadata.google.internal"}
_SCHEME_PREFIX = re.compile(r"^([A-Za-z][A-Za-z0-9+.\-]*):")
_HOST_OK = re.compile(r"^[^\s/\\?@#%]+$")


def validate_url(raw: str) -> str:
    raw = (raw or "").strip()
    if not raw:
        raise UrlError("请先粘贴视频链接")
    if len(raw) > 2048:
        raise UrlError("链接太长了，请确认是否粘贴正确")

    # "javascript:alert(1)" / "data:..." / "file:..." 这类带协议头但没有 "://" 的
    # 字符串，不能靠补 "https://" 蒙混过关
    if "://" not in raw:
        prefix = _SCHEME_PREFIX.match(raw)
        if prefix:
            raise UrlError("只支持 http / https 链接")
        raw = "https://" + raw

    parsed = urlparse(raw)
    if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
        raise UrlError("只支持 http / https 链接")

    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise UrlError("链接格式不正确，缺少域名")
    if not _HOST_OK.match(host):
        raise UrlError("链接格式不正确，域名包含非法字符")

    try:
        port = parsed.port
    except ValueError as exc:  # 端口不是数字
        raise UrlError("链接端口不合法") from exc

    if not config.ALLOW_PRIVATE:
        if port and port not in (80, 443):
            raise UrlError("只支持 80 / 443 标准端口")
        _assert_public(host, port)
    return raw


def _assert_public(host: str, port: int | None) -> None:
    if host in _BLOCKED_HOSTNAMES or host.endswith(".local") or host.endswith(".internal"):
        raise UrlError("不允许访问内网或本机地址")
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise UrlError("域名解析失败，请检查链接是否可访问") from exc
    except UnicodeError as exc:
        raise UrlError("链接包含无法识别的字符") from exc

    for info in infos:
        ip = ipaddress.ip_address(str(info[4][0]).split("%")[0])
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            raise UrlError("不允许访问内网或本机地址")


class RateLimiter:
    """滑动窗口限流，按 key（通常是客户端 IP）计数，进程内即可。"""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, window: int) -> tuple[bool, int]:
        now = time.time()
        with self._lock:
            bucket = self._hits[key]
            while bucket and now - bucket[0] > window:
                bucket.popleft()
            if len(bucket) >= limit:
                retry_after = max(1, int(window - (now - bucket[0])) + 1)
                return False, retry_after
            bucket.append(now)
            return True, 0

    def reset(self, key: str | None = None) -> None:
        with self._lock:
            if key is None:
                self._hits.clear()
            else:
                self._hits.pop(key, None)


limiter = RateLimiter()
