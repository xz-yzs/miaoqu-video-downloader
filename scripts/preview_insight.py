"""本地预览：用假字幕跑通摘要抽屉的成功态，不依赖任何真实平台。

    python scripts/preview_insight.py

会在 8001 端口起一份带假 yt-dlp 数据的服务，用浏览器打开 http://127.0.0.1:8001，
粘贴 https://example.com/demo-video 即可看到「解析 → 摘要」全流程。
只用于开发验收，不参与线上逻辑。
"""
from __future__ import annotations

import functools
import http.server
import socketserver
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "vendor"))

VTT = """WEBVTT

00:00:01.000 --> 00:00:06.000
这一讲我们讨论行为经济学的三个核心概念。

00:00:06.500 --> 00:00:12.000
第一个概念是损失厌恶，人们对损失的敏感度大约是收益的两倍。

00:00:13.000 --> 00:00:19.000
第二个是心理账户，同一笔钱放在不同账户里，决策方式会完全不同。

00:00:20.000 --> 00:00:26.000
第三个是锚定效应，第一眼看到的价格会长期影响你的判断。

00:00:27.000 --> 00:00:33.000
接下来看一个真实案例：某电商把原价标成 299，再打五折卖 149。

00:00:34.000 --> 00:00:40.000
用户觉得自己省了 150，其实锚点已经被商家提前设定好了。

00:00:41.000 --> 00:00:47.000
考试里最常考的是损失厌恶和期望效用的区别，注意判断题的措辞。

00:00:48.000 --> 00:00:54.000
期中复习时，把这三个概念各配一个生活例子，基本就能拿满分。

00:00:55.000 --> 00:01:01.000
作业部分是解释禀赋效应，它和损失厌恶是同一枚硬币的两面。
"""


def serve_vtt() -> tuple[socketserver.TCPServer, int]:
    tmp = ROOT / ".tools" / "preview"
    tmp.mkdir(parents=True, exist_ok=True)
    (tmp / "demo.vtt").write_text(VTT, "utf-8")

    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(tmp))
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
    server.allow_reuse_address = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


def main() -> None:
    from app import ytdlp

    server, port = serve_vtt()
    sub_url = f"http://127.0.0.1:{port}/demo.vtt"

    info = {
        "id": "demo",
        "title": "行为经济学 第 6 讲：损失厌恶与心理账户（演示数据）",
        "uploader": "演示频道",
        "duration": 61,
        "thumbnail": "",
        "webpage_url": "https://example.com/demo-video",
        "extractor": "Demo",
        "description": "本地演示视频",
        "formats": [],
        "subtitles": {"zh-Hans": [{"ext": "vtt", "name": "中文（人工）", "url": sub_url}]},
        "automatic_captions": {"en": [{"ext": "vtt", "name": "English (auto)", "url": sub_url}]},
    }

    ytdlp.raw_info = lambda url: info  # type: ignore[assignment]

    video_info = {
        "kind": "video",
        "id": "demo",
        "title": info["title"],
        "description": "",
        "thumbnail": "",
        "duration": 61,
        "duration_string": "01:01",
        "uploader": "演示频道",
        "webpage_url": "https://example.com/demo-video",
        "extractor": "Demo",
        "is_live": False,
        "formats": [{
            "format_id": "demo", "height": 720, "fps": 30, "ext": "mp4",
            "vcodec": "h264", "acodec": "aac", "hdr": False, "filesize": 0,
            "tbr": 0, "needs_merge": False, "label": "720P", "filesize_string": "—",
        }],
        "audios": [], "subtitles": [{"lang": "zh-Hans", "name": "中文（人工）", "auto": False}],
        "best_height": 720, "has_audio_only": False, "has_ffmpeg": True,
    }

    def fake_parse(url: str) -> dict:
        if "demo-playlist" in url:
            return {
                "kind": "playlist",
                "title": "演示合集：三讲速览",
                "count": 3,
                "entries": [
                    {"id": "p1", "title": "第一讲：损失厌恶", "url": "https://example.com/demo-video?p=1", "duration": 61},
                    {"id": "p2", "title": "第二讲：心理账户", "url": "https://example.com/demo-video?p=2", "duration": 48},
                    {"id": "p3", "title": "第三讲：锚定效应", "url": "https://example.com/demo-video?p=3", "duration": 55},
                ],
            }
        return video_info

    ytdlp.parse = fake_parse  # type: ignore[assignment]

    import uvicorn

    print(f"预览地址 http://127.0.0.1:8001   字幕源 {sub_url}")
    print("视频：https://example.com/demo-video   合集：https://example.com/demo-playlist")
    uvicorn.run("app.main:app", host="127.0.0.1", port=8001, log_level="warning")


if __name__ == "__main__":
    main()
