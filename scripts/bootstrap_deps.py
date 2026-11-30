"""零 pip 依赖地准备 vendor/：直接从 PyPI 下 wheel 再解压。

为什么不用 pip：本机沙箱下 pip 的临时目录会被拒绝，而且没有进度反馈。
这个脚本只用标准库，能打印进度、能断点重跑，适合网络慢的环境。

用法：
    python scripts/bootstrap_deps.py            # 安装默认依赖
    python scripts/bootstrap_deps.py pytest     # 只装指定包
"""
from __future__ import annotations

import json
import shutil
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENDOR = ROOT / "vendor"
WHEEL_CACHE = ROOT / ".wheels"

DEFAULT_PACKAGES = ["yt-dlp", "imageio-ffmpeg", "qrcode"]

# 已经解压过就跳过，避免重复下载
PRESENT_MARKERS = {
    "yt-dlp": "yt_dlp",
    "imageio-ffmpeg": "imageio_ffmpeg",
    "qrcode": "qrcode",
}

UA = {"User-Agent": "miaoqu-bootstrap/1.0"}


def get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def pick_wheel(name: str) -> dict:
    meta = get_json(f"https://pypi.org/pypi/{name}/json")
    wheels = [u for u in meta.get("urls", []) if u.get("packagetype") == "bdist_wheel"]
    if not wheels:
        raise SystemExit(f"{name}: 找不到 wheel 包")
    for u in wheels:
        if "py3-none-any" in u["filename"]:
            return u
    for u in wheels:
        if "win_amd64" in u["filename"] and ("py3-none" in u["filename"] or "cp312" in u["filename"]):
            return u
    raise SystemExit(f"{name}: 没有适配当前 Python / 平台的 wheel：{[u['filename'] for u in wheels]}")


def download(url: str, dest: Path) -> None:
    tmp = dest.with_suffix(dest.suffix + ".part")
    started = time.time()
    last_report = 0.0
    downloaded = 0
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=120) as resp, tmp.open("wb") as fh:
        total = int(resp.headers.get("Content-Length") or 0)
        while True:
            chunk = resp.read(64 * 1024)
            if not chunk:
                break
            fh.write(chunk)
            downloaded += len(chunk)
            now = time.time()
            if now - last_report > 3:
                speed = downloaded / max(now - started, 0.001) / 1024
                pct = f"{downloaded / total * 100:5.1f}%" if total else "     "
                print(f"      {pct} {downloaded / 1e6:6.1f}MB/{total / 1e6:.1f}MB {speed:5.0f}KB/s", flush=True)
                last_report = now
    tmp.replace(dest)


def install(name: str) -> None:
    marker = VENDOR / PRESENT_MARKERS.get(name, name.replace("-", "_"))
    if marker.exists():
        print(f"[skip] {name} 已存在", flush=True)
        return
    wheel = pick_wheel(name)
    WHEEL_CACHE.mkdir(parents=True, exist_ok=True)
    dest = WHEEL_CACHE / wheel["filename"]
    print(f"[get ] {name} {wheel['filename']} ({wheel['size'] / 1e6:.1f}MB)", flush=True)
    if not dest.exists():
        download(wheel["url"], dest)
    print(f"[unz ] {name}", flush=True)
    with zipfile.ZipFile(dest) as zf:
        zf.extractall(VENDOR)
    dest.unlink(missing_ok=True)


def main() -> int:
    names = sys.argv[1:] or DEFAULT_PACKAGES
    VENDOR.mkdir(parents=True, exist_ok=True)
    for name in names:
        install(name)
    shutil.rmtree(WHEEL_CACHE, ignore_errors=True)
    total = sum(p.stat().st_size for p in VENDOR.rglob("*") if p.is_file())
    print(f"\n完成：{len(names)} 个包，vendor/ 共 {total / 1e6:.1f}MB", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
