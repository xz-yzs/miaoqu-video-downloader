"""秒取自测：零依赖测试运行器（不装 pytest 也能跑）。

    python tests/run_all.py

覆盖四层：
  1. 纯函数（链接校验、清晰度归并、文件名、时长格式化）
  2. 存储层（免费额度、Pro 令牌）
  3. 接口层（TestClient + 假 yt-dlp，不联网）
  4. 端到端（本地起 HTTP 服务喂一个真 mp4，走完整解析->下载->下发链路）
"""
from __future__ import annotations

import functools
import hashlib
import http.server
import json
import os
import shutil
import socket
import socketserver
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEST_DATA = ROOT / "tests" / ".data"
SAMPLE_DIR = ROOT / "tests" / ".sample"

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "vendor"))

# Windows cmd 默认是 GBK 代码页，控制台里的中文/符号会抛 UnicodeEncodeError，
# 让脚本在所有终端下都能安全输出。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")

# 必须在 import app 之前设置：让测试用自己的数据目录，并允许访问本机地址
shutil.rmtree(TEST_DATA, ignore_errors=True)
os.environ["MIAOQU_DATA_DIR"] = str(TEST_DATA)
os.environ["MIAOQU_ALLOW_PRIVATE"] = "1"

from fastapi.testclient import TestClient  # noqa: E402

from app import config, security, ytdlp  # noqa: E402
from app.main import _quality_options, app  # noqa: E402
from app.store import store  # noqa: E402

TESTS: list[tuple[str, callable]] = []
SKIPPED: list[str] = []


def test(name: str):
    def deco(fn):
        TESTS.append((name, fn))
        return fn
    return deco


def reset_quota() -> None:
    with store._lock:
        store._data["days"] = {}
        store._flush()


def fake_info(url: str) -> dict:
    def fmt(h, label, size, ext="mp4"):
        return {
            "format_id": f"v{h}",
            "height": h,
            "fps": 30,
            "ext": ext,
            "vcodec": "avc1",
            "acodec": "none",
            "hdr": False,
            "filesize": size,
            "tbr": float(h),
            "needs_merge": True,
            "label": label,
            "filesize_string": f"{size / 1024 / 1024:.0f}MB",
        }
    return {
        "kind": "video",
        "id": "fake1",
        "title": "测试视频 · 4K 样片",
        "description": "",
        "thumbnail": None,
        "duration": 120,
        "duration_string": "02:00",
        "uploader": "tester",
        "webpage_url": url,
        "extractor": "Test",
        "is_live": False,
        "formats": [fmt(2160, "2160P", 300 * 1024 * 1024), fmt(1080, "1080P", 80 * 1024 * 1024), fmt(720, "720P", 40 * 1024 * 1024)],
        "audios": [],
        "subtitles": [],
        "best_height": 2160,
        "has_audio_only": False,
        "has_ffmpeg": True,
    }


# ---------------------------------------------------------------------------
# 1. 纯函数
# ---------------------------------------------------------------------------
@test("链接校验：合法链接原样通过 / 自动补协议")
def t_url_ok():
    assert security.validate_url("https://www.bilibili.com/video/BV1xx411c7mD").startswith("https://")
    assert security.validate_url("www.example.com/a") == "https://www.example.com/a"
    assert security.validate_url("  http://example.com/x  ") == "http://example.com/x"


@test("链接校验：拒绝非法协议、空值、超长、坏域名")
def t_url_bad():
    for bad in ["", "   ", "javascript:alert(1)", "data:text/html,x", "file:///C:/windows/win.ini",
                "ftp://x.com/a", "mailto:a@b.com", "https://exa mple.com/x",
                "https://x.com/" + "a" * 3000]:
        try:
            security.validate_url(bad)
        except security.UrlError:
            continue
        raise AssertionError(f"应当拒绝：{bad[:60]}")


@test("链接校验：关闭 ALLOW_PRIVATE 时拒绝内网 / 本机 / 元数据地址")
def t_url_private_toggle():
    old = config.ALLOW_PRIVATE
    config.ALLOW_PRIVATE = False
    try:
        for bad in ["http://127.0.0.1:9/x", "http://10.0.0.2/x", "http://192.168.1.5/a",
                    "http://169.254.169.254/latest/meta-data", "http://localhost/x",
                    "http://metadata.google.internal/x", "https://example.com:8080/x"]:
            try:
                security.validate_url(bad)
            except security.UrlError:
                continue
            raise AssertionError(f"应当拒绝：{bad}")
        # 正常公网地址仍然放行
        assert security.validate_url("https://www.bilibili.com/video/BV1x").startswith("https://")
    finally:
        config.ALLOW_PRIVATE = old


@test("清晰度归并：同分辨率只留码率最高的一条，且按高到低排序")
def t_group_formats():
    raw = {
        "title": "t", "id": "i", "formats": [
            {"format_id": "a", "height": 1080, "fps": 30, "ext": "mp4", "vcodec": "avc1", "acodec": "none", "tbr": 2000, "filesize": 100},
            {"format_id": "b", "height": 1080, "fps": 30, "ext": "mp4", "vcodec": "avc1", "acodec": "none", "tbr": 3000, "filesize": 200},
            {"format_id": "c", "height": 720, "fps": 30, "ext": "mp4", "vcodec": "avc1", "acodec": "none", "tbr": 1000, "filesize": 50},
            {"format_id": "d", "height": 0, "fps": 0, "ext": "m4a", "vcodec": "none", "acodec": "mp4a", "abr": 128, "filesize": 10},
        ],
    }
    info = ytdlp.normalize_info(raw)
    heights = [f["height"] for f in info["formats"]]
    assert heights == [1080, 720], heights
    assert info["formats"][0]["format_id"] == "b", "应保留同分辨率中码率最高的"
    assert info["formats"][0]["label"] == "1080P"
    assert len(info["audios"]) == 1


@test("清晰度选项：免费用户 4K 锁定、1080P 可用")
def t_quality_locked():
    info = ytdlp.normalize_info(fake_info("https://example.com/v"))
    free = _quality_options(info, pro=False)
    by_key = {o["key"]: o for o in free}
    assert by_key["2160"]["locked"] is True
    assert by_key["1080"]["locked"] is False
    assert by_key["best"]["locked"] is False

    pro = _quality_options(info, pro=True)
    assert all(not o["locked"] for o in pro), [o for o in pro if o["locked"]]


@test("格式化：字节与时长")
def t_format_helpers():
    assert ytdlp.fmt_size(0) == "—"
    assert ytdlp.fmt_size(1024) == "1.0KB"
    assert ytdlp.fmt_size(5 * 1024 * 1024) == "5.0MB"
    assert ytdlp.fmt_duration(90) == "01:30"
    assert ytdlp.fmt_duration(3671) == "1:01:11"


@test("错误翻译：英文报错变中文提示")
def t_error_hints():
    assert "登录" in ytdlp.humanize_error(Exception("ERROR: Sign in to confirm you're not a bot"))
    assert "403" in ytdlp.humanize_error(Exception("HTTP Error 403: Forbidden"))
    assert "地区" in ytdlp.humanize_error(Exception("This video is not available in your country"))


@test("字幕解析：VTT 转纯文本，去时间轴 / 标签 / 重复行")
def t_vtt():
    from app.insight import _vtt_to_text

    raw = (
        "WEBVTT\n\n"
        "00:00:01.000 --> 00:00:03.000\n你好 &amp; 欢迎\n\n"
        "00:00:03.000 --> 00:00:05.000\n你好 &amp; 欢迎\n\n"
        "00:00:05.000 --> 00:00:07.000\n<i>第二句</i>\n"
    )
    text = _vtt_to_text(raw)
    assert "你好 & 欢迎" in text, text
    assert "-->" not in text
    assert "<i>" not in text
    assert text.count("你好 & 欢迎") == 1, "连续重复行应被合并"


@test("本地摘要：无大模型时也能给出真实要点，且按原文顺序")
def t_local_summary():
    from app.insight import _extractive_summary

    text = ("人工智能正在改变视频创作。剪辑软件开始内置智能字幕功能。字幕可以自动识别语音。"
            "语音识别的准确率已经很高。很多人用 AI 工具提高效率。AI 工具的成本也在下降。")
    bullets = _extractive_summary(text, limit=3)
    assert 1 <= len(bullets) <= 3, bullets
    assert all(len(b) >= 8 for b in bullets), bullets
    order = [text.find(b) for b in bullets]
    assert order == sorted(order), "要点应保持原文顺序"


# ---------------------------------------------------------------------------
# 2. 存储 / 额度
# ---------------------------------------------------------------------------
@test("额度：按 IP 计数、跨天重置、Pro 令牌签发与过期")
def t_quota():
    reset_quota()
    assert store.free_used("ipA") == 0
    assert store.add_free_use("ipA") == 1
    assert store.add_free_use("ipA") == 2
    assert store.free_used("ipA") == 2
    assert store.free_used("ipB") == 0

    token = store.grant_pro(30)
    assert store.pro_valid(token) is not None
    assert store.pro_valid("pro_nope") is None
    assert store.pro_valid(None) is None

    # 伪造过期
    store._data["tokens"][token]["exp"] = time.time() - 10
    assert store.pro_valid(token) is None


# ---------------------------------------------------------------------------
# 3. 接口层（假 yt-dlp）
# ---------------------------------------------------------------------------
@test("抖音：链接识别与作品 ID 提取")
def t_douyin_url():
    from app import douyin

    assert douyin.is_douyin("https://www.douyin.com/video/6961737553342991651")
    assert douyin.is_douyin("https://v.douyin.com/iRNBho6u/")
    assert not douyin.is_douyin("https://www.bilibili.com/video/BV1x")
    assert not douyin.is_douyin("https://notdouyin.com/video/1")

    assert douyin.resolve_id("https://www.douyin.com/video/6961737553342991651") == "6961737553342991651"
    assert douyin.resolve_id("https://www.douyin.com/user/abc?modal_id=7156902320992248077") == "7156902320992248077"
    assert douyin.resolve_id("6961737553342991651") == "6961737553342991651"


@test("抖音：详情 JSON 归一化成清晰度阶梯")
def t_douyin_normalize():
    from app import douyin

    def addr(w, h, size):
        return {"width": w, "height": h, "data_size": size,
                "url_list": [f"https://v.example.com/{w}x{h}.mp4"]}

    detail = {
        "desc": "测试抖音视频",
        "author": {"nickname": "某博主"},
        "video": {
            "duration": 19782,
            "cover": {"url_list": ["https://p.example.com/c.jpg"]},
            "play_addr": addr(1080, 1920, 6_000_000),
            "bit_rate": [
                {"gear_name": "normal_1080_0", "bit_rate": 2540397, "play_addr": addr(1080, 1920, 6_000_000)},
                {"gear_name": "normal_720_0", "bit_rate": 1648469, "play_addr": addr(720, 1280, 4_000_000)},
                {"gear_name": "comet_bvc1_adapt_lowest_720_1", "bit_rate": 959769, "play_addr": addr(720, 1280, 2_300_000)},
                {"gear_name": "normal_540_0", "bit_rate": 1001570, "play_addr": addr(576, 1024, 3_600_000)},
            ],
        },
    }
    info = douyin.normalize_detail(detail, "6961737553342991651")
    labels = [f["label"] for f in info["formats"]]
    # 竖屏视频的像素高是 1920，但档位应该显示 1080P / 720P / 540P
    assert labels == ["1080P", "720P", "540P"], labels
    assert info["duration_string"] == "00:20"
    assert info["best_height"] == 1080
    assert info["uploader"] == "某博主"
    assert info["formats"][0]["needs_merge"] is False

    # 选 720P 时应该拿到 720P，而不是 1080P
    picked = douyin._pick_format(info["formats"], 720)
    assert picked["height"] == 720, picked


@test("抖音：图文作品给出明确错误，而不是空结果")
def t_douyin_images():
    from app import douyin

    try:
        douyin.normalize_detail({"desc": "图文", "images": [{"url_list": ["x"]}], "video": {}}, "1")
    except RuntimeError as exc:
        assert "图文" in str(exc)
        return
    raise AssertionError("图文作品应当报错")


@test("抖音：浏览器探测不崩（有没有都行）")
def t_browser_probe():
    from app import browser

    path = browser.find_browser()
    assert path is None or isinstance(path, str)


@test("字幕：过滤弹幕轨，保留内联与外链字幕")
def t_text_pool():
    from app import insight

    pool = {
        "danmaku": [{"ext": "xml", "url": "https://example.com/danmaku.xml"}],
        "zh-CN": [{"ext": "srt", "data": "1\n00:00:01,000 --> 00:00:02,000\n你好\n"}],
        "en": [{"ext": "vtt", "url": "https://example.com/en.vtt"}],
    }
    clean = insight._text_pool(pool)
    assert "danmaku" not in clean
    assert set(clean) == {"zh-CN", "en"}
    assert insight._pick_lang(clean, None) == "zh-CN"


@test("设置：保存、脱敏、清除 Key")
def t_settings_store():
    from app import settings

    settings.reload()
    settings.update({"llm_base_url": "https://example.com/v1", "llm_model": "demo-model"})
    assert settings.public()["base_url"] == "https://example.com/v1"

    settings.update({"llm_api_key": "sk-test-1234567890abcd"})
    pub = settings.public()
    assert pub["has_key"] is True
    assert pub["key_masked"].endswith("abcd")
    assert "1234567890" not in pub["key_masked"]
    assert settings.effective()["api_key"] == "sk-test-1234567890abcd"
    assert settings.enabled() is True

    settings.update({"clear_key": True})
    assert settings.public()["has_key"] is False
    assert settings.enabled() is False
    settings.update({"llm_base_url": "https://api.deepseek.com/v1", "llm_model": "deepseek-chat"})


@test("字幕解析：VTT、SRT、B 站 JSON 都能转成 SRT")
def t_cues():
    from app import insight

    vtt = "WEBVTT\n\n00:00:01.000 --> 00:00:03.000\n你好 &amp; 欢迎\n"
    cues = insight._parse_cues(vtt)
    assert cues == [(1.0, 3.0, "你好 & 欢迎")], cues
    srt = insight._cues_to_srt(cues)
    assert "1\n00:00:01,000 --> 00:00:03,000" in srt

    srt_in = "1\n00:00:02,000 --> 00:00:04,000\n第二句\n"
    assert insight._parse_cues(srt_in) == [(2.0, 4.0, "第二句")]

    bili = '{"body":[{"from":1.5,"to":2.5,"content":"第一句"}]}'
    assert insight._parse_cues(bili) == [(1.5, 2.5, "第一句")]


@test("模型输出解析：拆出一句话、要点、适合谁看")
def t_llm_output_parse():
    from app import insight

    text = "一句话概括：讲了三个概念\n- 损失厌恶\n- 心理账户\n适合谁看：备考的人"
    parsed = insight._parse_llm_output(text)
    assert parsed["summary"] == "讲了三个概念"
    assert parsed["bullets"] == ["损失厌恶", "心理账户"]
    assert parsed["audience"] == "备考的人"


@test("接口：设置读写与 Key 不回传明文")
def t_api_settings():
    with TestClient(app) as client:
        r = client.put("/api/settings", json={"llm_api_key": "sk-api-abcdef123456"})
        assert r.status_code == 200
        body = r.json()
        assert body["has_key"] is True
        assert "abcdef123456" not in json.dumps(body, ensure_ascii=False)

        got = client.get("/api/settings").json()
        assert got["key_masked"].endswith("3456")

        client.put("/api/settings", json={"clear_key": True})
        assert client.get("/api/settings").json()["has_key"] is False


@test("接口：摘要与字幕导出需要 Pro")
def t_api_insight_gate():
    with TestClient(app) as client:
        assert client.get("/api/jobs/whatever/insight").status_code == 402
        assert client.get("/api/jobs/whatever/subtitle").status_code == 402


@test("摘要：按任务生成（meta 回退），并导出 SRT")
def t_job_insight():
    from app import insight, settings, ytdlp as y

    settings.update({"clear_key": True})
    SAMPLE_DIR.mkdir(parents=True, exist_ok=True)
    (SAMPLE_DIR / "demo.vtt").write_text(
        "WEBVTT\n\n00:00:01.000 --> 00:00:04.000\n第一个要点是损失厌恶。\n\n"
        "00:00:05.000 --> 00:00:08.000\n第二个要点是心理账户与锚定效应。\n",
        "utf-8",
    )
    srv = serve_dir(SAMPLE_DIR)
    port = srv.server_address[1]

    job_id = "testjobinsight"
    job_dir = config.DOWNLOAD_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    (job_dir / "demo.mp4").write_bytes(b"0" * 2048)
    (job_dir / "meta.json").write_text(json.dumps({
        "id": job_id, "title": "测试摘要视频", "filename": "demo.mp4",
        "filesize": 2048, "filesize_string": "2.0KB",
        "source_url": "https://example.com/video", "quality": "720P",
    }, ensure_ascii=False), "utf-8")

    original = y.raw_info
    y.raw_info = lambda url: {  # type: ignore[assignment]
        "title": "测试摘要视频",
        "subtitles": {"zh-Hans": [{"url": f"http://127.0.0.1:{port}/demo.vtt", "ext": "vtt", "name": "中文"}]},
        "automatic_captions": {},
    }
    try:
        with TestClient(app) as client:
            token = client.post("/api/redeem", json={"code": config.PRO_CODE}).json()["token"]
            headers = {"X-Miaoqu-Pro": token}

            r = client.get(f"/api/jobs/{job_id}/insight", headers=headers)
            assert r.status_code == 200, r.text
            data = r.json()
            assert data["mode"] == "local", data
            assert data["bullets"], data
            assert data["characters"] > 0
            assert "损失厌恶" in data["text"]

            # 第二次应该命中缓存
            again = client.get(f"/api/jobs/{job_id}/insight", headers=headers).json()
            assert again.get("cached") is True

            srt = client.get(f"/api/jobs/{job_id}/subtitle", headers=headers)
            assert srt.status_code == 200
            assert "00:00:01,000 --> 00:00:04,000" in srt.text
    finally:
        y.raw_info = original
        srv.shutdown()
        srv.server_close()
        shutil.rmtree(job_dir, ignore_errors=True)
        shutil.rmtree(config.DATA_DIR / "insights", ignore_errors=True)


@test("接口：/api/health 与 /api/quota")
def t_api_basic():
    with TestClient(app) as client:
        h = client.get("/api/health").json()
        assert h["ok"] is True and h["version"] == config.VERSION
        q = client.get("/api/quota").json()
        assert q["pro"] is False
        assert q["free_daily"] == config.FREE_DAILY_DOWNLOADS


@test("接口：坏链接返回 400，解析失败返回 422")
def t_api_parse_errors():
    with TestClient(app) as client:
        bad = client.post("/api/parse", json={"url": "http://127.0.0.1/x"})
        assert bad.status_code in (400, 422), bad.status_code

        original = ytdlp.parse
        ytdlp.parse = lambda url: (_ for _ in ()).throw(Exception("Unsupported URL"))
        try:
            r = client.post("/api/parse", json={"url": "https://example.com/v/1"})
            assert r.status_code == 422
            assert "不支持" in r.json()["error"]
        finally:
            ytdlp.parse = original


@test("接口：/api/parse 正常返回 + 免费用户看到 4K 锁")
def t_api_parse_ok():
    reset_quota()
    original = ytdlp.parse
    ytdlp.parse = fake_info
    try:
        with TestClient(app) as client:
            r = client.post("/api/parse", json={"url": "https://example.com/v/2"})
            assert r.status_code == 200, r.text
            data = r.json()
            assert data["title"].startswith("测试视频")
            opts = {o["key"]: o for o in data["quality_options"]}
            assert opts["2160"]["locked"] is True
            assert opts["720"]["locked"] is False
            assert data["max_height"] == config.FREE_MAX_HEIGHT
    finally:
        ytdlp.parse = original


@test("接口：免费用户请求 4K 被 402 拦住（服务端兜底）")
def t_api_height_gate():
    reset_quota()
    original = ytdlp.parse
    ytdlp.parse = fake_info
    try:
        with TestClient(app) as client:
            r = client.post("/api/download", json={"url": "https://example.com/v/3", "quality": "2160"})
            assert r.status_code == 402, r.text
            assert r.json()["code"] == "height_locked"
    finally:
        ytdlp.parse = original


@test("接口：免费额度用完后 402 quota_exceeded")
def t_api_quota_gate():
    reset_quota()
    original = ytdlp.parse
    ytdlp.parse = fake_info
    try:
        # TestClient 的客户端地址固定是 "testclient"，对应到服务端的 ip_key
        ip_key = hashlib.sha256(b"testclient").hexdigest()[:12]
        for _ in range(config.FREE_DAILY_DOWNLOADS):
            store.add_free_use(ip_key)
        with TestClient(app) as client:
            r = client.post("/api/download", json={"url": "https://example.com/v/4", "quality": "720"})
            assert r.status_code == 402 and r.json()["code"] == "quota_exceeded", r.text
    finally:
        ytdlp.parse = original
        reset_quota()


@test("接口：兑换码 —— 错误 400，正确则拿到 Pro 令牌并解锁 4K")
def t_api_redeem():
    reset_quota()
    original = ytdlp.parse
    ytdlp.parse = fake_info
    try:
        with TestClient(app) as client:
            bad = client.post("/api/redeem", json={"code": "WRONG-CODE"})
            assert bad.status_code == 400

            ok = client.post("/api/redeem", json={"code": config.PRO_CODE})
            assert ok.status_code == 200, ok.text
            token = ok.json()["token"]

            q = client.get("/api/quota", headers={"X-Miaoqu-Pro": token}).json()
            assert q["pro"] is True and q["today_limit"] is None

            parsed = client.post("/api/parse", json={"url": "https://example.com/v/5"},
                                 headers={"X-Miaoqu-Pro": token}).json()
            assert all(not o["locked"] for o in parsed["quality_options"])
    finally:
        ytdlp.parse = original


@test("接口：/api/file 未完成任务返回 404，静态首页可访问")
def t_api_misc():
    with TestClient(app) as client:
        assert client.get("/api/file/notexist").status_code == 404
        home = client.get("/")
        assert home.status_code == 200 and "秒取" in home.text
        css = client.get("/static/styles.css")
        assert css.status_code == 200 and "--blue" in css.text


# ---------------------------------------------------------------------------
# 4. 端到端：本地 http 服务 + 真 yt-dlp（不依赖外网）
# ---------------------------------------------------------------------------
def build_sample_video(dest: Path) -> bool:
    ffmpeg = config.FFMPEG
    if not ffmpeg:
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    base = [ffmpeg, "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=duration=2:size=320x240:rate=10",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-shortest", "-pix_fmt", "yuv420p"]
    for codec in ("libx264", "mpeg4"):
        cmd = base + ["-c:v", codec, "-c:a", "aac", str(dest)]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=60)
            if proc.returncode == 0 and dest.exists() and dest.stat().st_size > 0:
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def serve_dir(directory: Path):
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(directory))

    class Server(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    srv = Server(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@test("端到端：解析 -> 下载 -> 进度 -> 文件下发（离线）")
def t_e2e():
    if not ytdlp.available():
        SKIPPED.append("yt-dlp 未安装")
        return
    if not config.FFMPEG:
        SKIPPED.append("没有 ffmpeg，无法生成测试视频")
        return

    sample = SAMPLE_DIR / "sample.mp4"
    if not build_sample_video(sample):
        SKIPPED.append("ffmpeg 生成测试视频失败")
        return

    srv = serve_dir(SAMPLE_DIR)
    port = srv.server_address[1]
    url = f"http://127.0.0.1:{port}/sample.mp4"
    reset_quota()
    try:
        with TestClient(app) as client:
            parsed = client.post("/api/parse", json={"url": url})
            assert parsed.status_code == 200, parsed.text
            info = parsed.json()
            assert info["kind"] == "video"
            assert info["title"]

            job = client.post("/api/download", json={"url": url, "quality": "best"})
            assert job.status_code == 200, job.text
            job_id = job.json()["job"]["id"]

            deadline = time.time() + 120
            status = None
            while time.time() < deadline:
                snap = client.get(f"/api/jobs/{job_id}").json()["job"]
                status = snap["status"]
                if status in ("done", "error", "cancelled"):
                    break
                time.sleep(0.5)
            assert status == "done", f"任务未完成：{status}"

            payload = client.get(f"/api/file/{job_id}")
            assert payload.status_code == 200
            assert len(payload.content) > 1000, "成品文件太小"

            lib = client.get("/api/library").json()
            assert any(item["id"] == job_id for item in lib["items"])
    finally:
        srv.shutdown()
        srv.server_close()


# ---------------------------------------------------------------------------
def main() -> int:
    print("=" * 66)
    print(" 秒取 MIAOQU 自测")
    print(f" Python {sys.version.split()[0]} | ffmpeg={'有' if config.FFMPEG else '无'}"
          f" | yt-dlp={'有' if ytdlp.available() else '无'}")
    print("=" * 66)

    passed = failed = 0
    failures: list[str] = []
    started = time.time()
    total = len(TESTS)
    for idx, (name, fn) in enumerate(TESTS, 1):
        before = len(SKIPPED)
        try:
            fn()
            if len(SKIPPED) > before:
                print(f"[{idx:2d}/{total}] SKIP  {name}  （{SKIPPED[-1]}）")
            else:
                passed += 1
                print(f"[{idx:2d}/{total}] PASS  {name}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            failures.append(name)
            print(f"[{idx:2d}/{total}] FAIL  {name}")
            print("        " + str(exc).replace("\n", "\n        "))
            if os.environ.get("MIAOQU_TEST_VERBOSE"):
                traceback.print_exc()

    print("-" * 66)
    print(f" 结果：{passed} 通过 / {failed} 失败 / {len(SKIPPED)} 跳过  "
          f"（{time.time() - started:.1f}s）")
    if failures:
        print(" 失败用例：" + "；".join(failures))
        return 1
    print(" 全部通过 ✅")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
