"""联网冒烟测试：对着一个真实的视频页跑完整链路。

    python scripts/smoke_live.py                          # 用默认的 B 站示例
    python scripts/smoke_live.py <url> [quality] [--pro]  # 指定链接 / 清晰度

它会真实联网、真实下载，用来验证"解析 -> 排队 -> 进度 -> 成品下发"。
网络不通或平台风控时，它会如实报错并退出码 1，绝不假装成功。
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8000"
DEFAULT_URL = "https://www.bilibili.com/video/BV1GJ411x7h7"


def post(path: str, body: dict, headers: dict | None = None):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", **(headers or {})},
        method="POST",
    )
    return json.loads(urllib.request.urlopen(req, timeout=180).read())


def get(path: str, headers: dict | None = None):
    req = urllib.request.Request(BASE + path, headers=headers or {})
    return req, json.loads(urllib.request.urlopen(req, timeout=60).read())


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    flags = {a for a in sys.argv[1:] if a.startswith("--")}
    url = args[0] if args else DEFAULT_URL
    quality = args[1] if len(args) > 1 else "1080"

    headers = {}
    if "--pro" in flags:
        token = post("/api/redeem", {"code": "MIAO-PRO-2026"})["token"]
        headers["X-Miaoqu-Pro"] = token
        print(f"[pro ] 已兑换 Pro 令牌 {token[:14]}…")

    print(f"[1/4] 解析 {url}")
    info = post("/api/parse", {"url": url}, headers)
    if info.get("kind") != "video":
        print(f"      解析到 {info.get('kind')}，脚本只演示单视频")
        return 1
    print(f"      标题：{info['title']}")
    print(f"      作者：{info['uploader']} | 时长：{info['duration_string']} | 最高：{info['best_height']}P")
    print(f"      可选：{[(o['key'], o['label'], '锁' if o['locked'] else '开') for o in info['quality_options']]}")

    print(f"[2/4] 提交下载 (quality={quality})")
    job = post("/api/download", {"url": url, "quality": quality, "kind": "video",
                                 "duration": info.get("duration", 0)}, headers)["job"]
    job_id = job["id"]
    print(f"      任务 {job_id} 已入队")

    print("[3/4] 跟踪进度")
    deadline, last, last_t = time.time() + 600, -1, 0.0
    status = job["status"]
    while time.time() < deadline:
        snap = get(f"/api/jobs/{job_id}")[1]["job"]
        status = snap["status"]
        now = time.time()
        if now - last_t > 2 or status != "downloading":
            speed = (snap.get("speed") or 0) / 1e6
            mb = snap.get("downloaded_bytes", 0) / 1e6
            print(f"      {status:11s} {snap['progress']:5.1f}%  {mb:7.1f}MB  {speed:5.2f}MB/s")
            last_t = now
        last = snap["progress"]
        if status in ("done", "error", "cancelled"):
            break
        time.sleep(1.0)

    snap = get(f"/api/jobs/{job_id}")[1]["job"]
    if snap["status"] != "done":
        print(f"[x] 下载失败：{snap.get('error')}")
        return 1

    print(f"      完成：{snap['filename']} ({snap['filesize_string']})")
    print("[4/4] 下载成品文件")
    req = urllib.request.Request(f"{BASE}/api/file/{job_id}")
    with urllib.request.urlopen(req, timeout=300) as resp:
        data = resp.read()
        disposition = resp.headers.get("Content-Disposition", "")
    print(f"      拿到 {len(data) / 1e6:.2f}MB | Content-Disposition: {disposition[:60]}")
    if len(data) < 10000:
        print("[x] 文件太小，疑似失败")
        return 1
    print("\n全部通过 ✅")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:300]
        print(f"[x] HTTP {exc.code}: {body}")
        raise SystemExit(1)
    except KeyboardInterrupt:
        raise SystemExit(130)
