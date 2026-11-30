"""抖音免 Cookie 链路自测：浏览器桥解析 -> 原生 HTTP 下载 -> 校验文件。

    python scripts/smoke_douyin.py [url] [高度]

需要本机能启动 Chrome/Edge。注意：if 在受限沙箱里运行，浏览器会因命名管道被拒而启动失败。
"""
from __future__ import annotations

import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "vendor"))

from app import browser, douyin  # noqa: E402

DEFAULT_URL = "https://www.douyin.com/video/6961737553342991651"


def main() -> int:
    url = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_URL
    want = int(sys.argv[2]) if len(sys.argv) > 2 else 720

    print(f"浏览器：{browser.find_browser()}")
    if not browser.available():
        print("[x] 没找到浏览器，抖音链路不可用")
        return 1

    print(f"[1/3] 解析 {url}")
    t0 = time.time()
    try:
        info = douyin.parse(url)
    except Exception as exc:  # noqa: BLE001
        print(f"[x] 解析失败：{type(exc).__name__}: {exc}")
        return 1
    print(f"      {time.time() - t0:.1f}s | {info['title'][:40]}")
    print(f"      作者 {info['uploader']} | 时长 {info['duration_string']} | 最高 {info['best_height']}P")
    for f in info["formats"]:
        print(f"        {f['label']:<6} {f['filesize_string']:>7}  {f['url'][:60]}")

    job = {
        "url": url,
        "dir": tempfile.mkdtemp(prefix="dy-smoke-"),
        "height": want,
        "cancelled": False,
    }

    print(f"[2/3] 下载（目标 ≤{want}P）")
    last = 0.0

    def on_progress(p):
        nonlocal last
        now = time.time()
        if now - last > 1.5:
            last = now
            mb = p.get("downloaded_bytes", 0) / 1e6
            print(f"      {p.get('percent', 0):5.1f}%  {mb:5.2f}MB  "
                  f"{p.get('speed', 0) / 1e6:5.2f}MB/s  eta={p.get('eta')}")

    try:
        result = douyin.download(job, on_progress)
    except Exception as exc:  # noqa: BLE001
        print(f"[x] 下载失败：{type(exc).__name__}: {exc}")
        return 1

    print(f"[3/3] 校验 {result['filename']}")
    print(f"      大小 {result['filesize_string']} | 耗时 {result['elapsed']}s")
    ok = Path(result["filepath"]).exists() and result["filesize"] > 10000
    shutil.rmtree(job["dir"], ignore_errors=True)
    if not ok:
        print("[x] 文件不存在或过小")
        return 1
    print("\n抖音链路通过 ✅")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
