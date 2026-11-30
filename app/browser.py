"""浏览器桥：启动本机的 Chromium / Edge，借用它去访问"必须有 JS 才给数据"的站点。

为什么需要它：抖音的 web 接口上了 Argus 签名（a_bogus / msToken），
纯 HTTP 请求一律 403；而页面自己是能拿到数据的 —— 只要有人真的用浏览器打开它。
所以服务端替用户当一次访客：新开一个干净的临时配置，打开页面，
再从 DevTools 协议里把页面自己请求到的响应读出来。

用户不需要提供任何 Cookie，也不需要安装任何东西（Windows 自带 Edge）。
"""
from __future__ import annotations

import glob
import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

log = logging.getLogger("miaoqu.browser")

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class BrowserError(RuntimeError):
    """浏览器不可用或启动失败。"""


# --------------------------------------------------------------------------
# 找浏览器
# --------------------------------------------------------------------------
def _candidates() -> list[str]:
    found: list[str] = []
    env = os.environ.get("MIAOQU_BROWSER", "").strip()
    if env:
        found.append(env)

    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        # Playwright 装过的 Chromium（开发机常见）
        found += glob.glob(os.path.join(local, "ms-playwright", "chromium-*", "chrome-win64", "chrome.exe"))
        found += glob.glob(os.path.join(local, "ms-playwright", "chromium-*", "chrome-win", "chrome.exe"))
        found.append(os.path.join(local, "Google", "Chrome", "Application", "chrome.exe"))

    if sys.platform == "win32":
        found += [
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ]
    else:
        found += ["/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser",
                  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]

    for name in ("chrome", "msedge", "chromium", "google-chrome"):
        which = shutil.which(name)
        if which:
            found.append(which)
    return found


def find_browser() -> str | None:
    for path in _candidates():
        if path and Path(path).exists():
            return path
    return None


def available() -> bool:
    return find_browser() is not None


# --------------------------------------------------------------------------
# 协议小工具
# --------------------------------------------------------------------------
def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _wait_devtools(port: int, timeout: float = 20.0) -> dict[str, Any]:
    deadline = time.time() + timeout
    last: Exception | None = None
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=2) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001 - 端口没起来就重试
            last = exc
            time.sleep(0.25)
    raise BrowserError(f"浏览器没有启动起来（{last}）")


class _Session:
    """一次浏览器会话：启动 → 打开页面 → 捕获指定接口 → 关掉。"""

    def __init__(self, browser: str, timeout: float = 30.0) -> None:
        self.browser = browser
        self.timeout = timeout
        self.proc: subprocess.Popen | None = None
        self.profile = ""
        self.ws = None
        self._msg_id = 0

    # -- 发送一条 CDP 命令 --
    def _send(self, method: str, params: dict | None = None) -> int:
        self._msg_id += 1
        self.ws.send(json.dumps({"id": self._msg_id, "method": method, "params": params or {}}))
        return self._msg_id

    def __enter__(self) -> "_Session":
        port = _free_port()
        self.profile = tempfile.mkdtemp(prefix="miaoqu-browser-")
        args = [
            self.browser,
            "--headless=new",
            f"--remote-debugging-port={port}",
            f"--user-data-dir={self.profile}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-gpu",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-background-networking",
            "--disable-blink-features=AutomationControlled",
            f"--user-agent={UA}",
            "--window-size=1280,900",
            "--lang=zh-CN",
            "about:blank",
        ]
        try:
            self.proc = subprocess.Popen(
                args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            raise BrowserError(f"浏览器启动失败：{exc}") from exc

        _wait_devtools(port, timeout=20)

        import websocket  # websocket-client，vendor 里带

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=5) as resp:
            targets = json.loads(resp.read().decode("utf-8"))
        page = next((t for t in targets if t.get("type") == "page"), None)
        if not page:
            raise BrowserError("浏览器没有可用的页面")

        self.ws = websocket.create_connection(
            page["webSocketDebuggerUrl"], timeout=self.timeout, max_size=64 * 1024 * 1024
        )
        self.ws.settimeout(1.0)
        self._send("Network.enable")
        self._send("Page.enable")
        self._send("Network.setExtraHTTPHeaders",
                   {"headers": {"Accept-Language": "zh-CN,zh;q=0.9"}})
        return self

    def __exit__(self, *exc_info) -> None:
        try:
            if self.ws:
                self.ws.close()
        except Exception:  # noqa: BLE001
            pass
        if self.proc:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=4)
            except Exception:  # noqa: BLE001
                try:
                    self.proc.kill()
                except Exception:  # noqa: BLE001
                    pass
        if self.profile:
            shutil.rmtree(self.profile, ignore_errors=True)

    # -- 核心：打开页面，等到某个接口的 JSON 响应 --
    def capture_json(self, url: str, match: str) -> dict[str, Any]:
        import websocket

        self._send("Page.navigate", {"url": url})
        deadline = time.time() + self.timeout
        seen: set[str] = set()
        bodies: list[str] = []

        while time.time() < deadline:
            try:
                raw = self.ws.recv()
            except websocket.WebSocketTimeoutException:
                continue
            except Exception:  # noqa: BLE001 - 连接断了就退出
                break
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except ValueError:
                continue

            method = msg.get("method")
            if method == "Network.responseReceived":
                resp = msg["params"]["response"]
                if match in resp.get("url", "") and resp.get("status", 0) == 200:
                    seen.add(msg["params"]["requestId"])
            elif method == "Network.loadingFinished":
                rid = msg["params"]["requestId"]
                if rid not in seen:
                    continue
                body = self._get_body(rid)
                if body:
                    bodies.append(body)
                    try:
                        data = json.loads(body)
                    except ValueError:
                        continue
                    if isinstance(data, dict) and data.get("aweme_detail"):
                        return data
                    if bodies and "aweme_detail" in body:
                        return data

        if bodies:
            raise BrowserError("接口有返回，但内容里没有视频信息（可能被风控或视频已失效）")
        raise BrowserError("没等到页面数据，可能被风控拦住了")

    def _get_body(self, request_id: str) -> str | None:
        msg_id = self._send("Network.getResponseBody", {"requestId": request_id})
        deadline = time.time() + 8
        while time.time() < deadline:
            try:
                raw = self.ws.recv()
            except Exception:  # noqa: BLE001
                continue
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if msg.get("id") == msg_id:
                result = msg.get("result") or {}
                body = result.get("body")
                if body and result.get("base64Encoded"):
                    import base64
                    body = base64.b64decode(body).decode("utf-8", "replace")
                return body
        return None


def capture_json(url: str, match: str, timeout: float = 30.0) -> dict[str, Any]:
    """打开 url，返回页面里第一个命中 match 的接口 JSON。"""
    browser = find_browser()
    if not browser:
        raise BrowserError(
            "没找到可用的浏览器。抖音需要本机有 Chrome 或 Edge（Windows 自带 Edge）。"
        )
    log.info("browser: %s -> %s", browser, url)
    with _Session(browser, timeout=timeout) as session:
        return session.capture_json(url, match)
