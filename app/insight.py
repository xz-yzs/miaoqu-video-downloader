"""增值能力：字幕提取、视频摘要、字幕翻译。

诚实原则：没有配置大模型 Key 时，
  - 摘要走本地抽取式算法（真实可用的结果，界面标注"本地算法"）
  - 翻译直接告知不可用，绝不编造
"""
from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.request
from collections import Counter
from typing import Any

from . import config, settings, ytdlp
from .utils import lang_rank

log = logging.getLogger("miaoqu.insight")

CACHE_DIR = config.DATA_DIR / "insights"

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_CJK = re.compile(r"[\u4e00-\u9fa5]+")
_LATIN = re.compile(r"[A-Za-z][A-Za-z'-]{2,}")
_TAG = re.compile(r"<[^>]+>")
_MULTI_NL = re.compile(r"\n{2,}")
_TIMESTAMP = re.compile(r"\d{1,2}:\d{2}(?::\d{2})?[.,]\d{3}\s*-->")


class LlmRequired(RuntimeError):
    """需要配置大模型才能完成的操作。"""


def llm_enabled() -> bool:
    return settings.enabled()


# --------------------------------------------------------------------------
# 字幕
# --------------------------------------------------------------------------
def get_transcript(url: str, lang: str | None = None) -> dict[str, Any]:
    info = ytdlp.raw_info(url)
    # yt-dlp 会把弹幕（danmaku/xml）也放进 subtitles，这里只保留真正的文字字幕
    subs = _text_pool(info.get("subtitles") or {})
    autos = _text_pool(info.get("automatic_captions") or {})
    manual = bool(subs)
    pool = subs or autos
    title = info.get("title") or ""
    if not pool:
        return {
            "available": False,
            "text": "",
            "lang": None,
            "auto": False,
            "title": title,
            "characters": 0,
            "langs": [],
            "srt": "",
            "reason": "这个视频没有字幕轨。B 站的字幕需要登录态，把 cookies.txt 放到项目根目录再试。",
        }

    chosen = _pick_lang(pool, lang)
    track = pool[chosen][0]
    # B 站会把字幕内容内联在 data 里，普通站点给的是 url
    if track.get("data"):
        raw = track["data"]
    else:
        headers = {"User-Agent": _UA}
        headers.update(track.get("http_headers") or {})
        raw = _http_get(track["url"], headers)
    cues = _parse_cues(raw)
    text = _cues_to_text(cues) if cues else _vtt_to_text(raw)
    srt = _cues_to_srt(cues) if cues else ""
    return {
        "available": bool(text),
        "text": text,
        "lang": chosen,
        "auto": not manual,
        "title": title,
        "characters": len(text),
        "langs": _lang_list(subs, autos),
        "srt": srt,
        "reason": "" if text else "字幕内容为空",
    }


def _text_pool(pool: dict) -> dict:
    """只保留能转成文字的字幕轨：排除弹幕 XML 和不认识的扩展名。"""
    keep_ext = {"srt", "vtt", "json3", "ass", "ssa", "txt"}
    out: dict = {}
    for lang, tracks in (pool or {}).items():
        if lang == "danmaku":
            continue
        usable = [
            t for t in (tracks or [])
            if t.get("data") or (t.get("ext") or "").lower() in keep_ext
        ]
        if usable:
            out[lang] = usable
    return out


def _lang_list(subs: dict, autos: dict) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    for pool, auto in ((subs, False), (autos, True)):
        for code, tracks in pool.items():
            if code in seen:
                continue
            name = ""
            if tracks and isinstance(tracks[0], dict):
                name = tracks[0].get("name") or ""
            seen[code] = {"lang": code, "name": name or code, "auto": auto}
    return sorted(seen.values(), key=lambda item: (item["auto"], lang_rank(item["lang"]), item["lang"]))


_CUE_TIME = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[.,](\d{3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[.,](\d{3})"
)
_CUE_TIME_SHORT = re.compile(
    r"(\d{1,2}):(\d{2})[.,](\d{3})\s*-->\s*(\d{1,2}):(\d{2})[.,](\d{3})"
)


def _parse_cues(raw: str) -> list[tuple[float, float, str]]:
    """把 VTT / SRT / B 站 JSON 字幕统一成 (开始, 结束, 文本) 列表。"""
    raw = (raw or "").strip()
    if raw.startswith("{") and '"body"' in raw:
        try:
            data = json.loads(raw)
        except ValueError:
            data = {}
        cues: list[tuple[float, float, str]] = []
        for item in data.get("body") or []:
            content = _clean_text(item.get("content") or "")
            if content:
                cues.append((float(item.get("from") or 0), float(item.get("to") or 0), content))
        if cues:
            return cues

    cues = []
    for block in re.split(r"\n\s*\n", raw):
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        hit = next((i for i, line in enumerate(lines) if "-->" in line), None)
        if hit is None:
            continue
        start, end = 0.0, 0.0
        found = _CUE_TIME.search(lines[hit])
        if found:
            start = _secs(*found.groups()[:4])
            end = _secs(*found.groups()[4:])
        else:
            short = _CUE_TIME_SHORT.search(lines[hit])
            if short:
                start = int(short.group(1)) * 60 + int(short.group(2)) + int(short.group(3)) / 1000
                end = int(short.group(4)) * 60 + int(short.group(5)) + int(short.group(6)) / 1000
        text = " ".join(_clean_text(line) for line in lines[hit + 1:]).strip()
        if text:
            cues.append((start, end, text))
    return cues


def _secs(hours: str, minutes: str, seconds: str, millis: str) -> float:
    return int(hours) * 3600 + int(minutes) * 60 + int(seconds) + int(millis) / 1000


def _clean_text(text: str) -> str:
    text = _TAG.sub("", text)
    return (
        text.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
        .replace("&quot;", '"').replace("&#39;", "'").replace("&nbsp;", " ")
    ).strip()


def _cues_to_text(cues: list[tuple[float, float, str]]) -> str:
    lines: list[str] = []
    for _, _, text in cues:
        if text and (not lines or lines[-1] != text):
            lines.append(text)
    return "\n".join(lines).strip()


def _cues_to_srt(cues: list[tuple[float, float, str]]) -> str:
    out: list[str] = []
    for index, (start, end, text) in enumerate(cues, 1):
        out.append(str(index))
        out.append(f"{_srt_time(start)} --> {_srt_time(end)}")
        out.append(text)
        out.append("")
    return "\n".join(out).strip() + "\n" if out else ""


def _srt_time(seconds: float) -> str:
    millis = int(round(max(seconds, 0) * 1000))
    hours, millis = divmod(millis, 3_600_000)
    minutes, millis = divmod(millis, 60_000)
    secs, millis = divmod(millis, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def _pick_lang(pool: dict, wanted: str | None) -> str:
    if wanted and wanted in pool:
        return wanted
    for candidate in ("zh-Hans", "zh-CN", "zh", "zh-Hant", "en", "en-US"):
        if candidate in pool:
            return candidate
    return next(iter(pool))


def _http_get(url: str, headers: dict[str, str]) -> str:
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=25) as resp:
        data = resp.read()
    for encoding in ("utf-8", "utf-16", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _vtt_to_text(raw: str) -> str:
    lines: list[str] = []
    for line in raw.splitlines():
        s = line.strip()
        if not s or s == "WEBVTT" or s.startswith(("NOTE", "Kind:", "Language:")):
            continue
        if "-->" in s or s.isdigit():
            continue
        s = _TAG.sub("", s)
        s = (
            s.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
            .replace("&quot;", '"').replace("&#39;", "'").replace("&nbsp;", " ")
        ).strip()
        if not s or (lines and lines[-1] == s):
            continue
        lines.append(s)
    return _MULTI_NL.sub("\n", "\n".join(lines)).strip()


# --------------------------------------------------------------------------
# 摘要
# --------------------------------------------------------------------------
SUMMARY_PROMPT = (
    "你是一个视频内容总结助手。请用中文输出以下结构，不要寒暄：\n"
    "1) 一句话概括（不超过40字）\n"
    "2) 3-5 条要点，每条一行，以 - 开头\n"
    "3) 适合谁看（一句话）\n\n"
    "视频标题：{title}\n字幕内容：\n{transcript}"
)


def summarize(url: str, title: str = "", lang: str | None = None) -> dict[str, Any]:
    transcript = get_transcript(url, lang)
    text = transcript.get("text", "")
    base = {
        "lang": transcript.get("lang"),
        "langs": transcript.get("langs") or [],
        "characters": len(text),
        "title": transcript.get("title") or title,
    }
    if not text:
        return {
            **base,
            "mode": "unavailable",
            "summary": "",
            "bullets": [],
            "text": "",
            "note": transcript.get("reason") or "没有字幕，无法总结",
        }

    eff = settings.effective()
    if eff["api_key"]:
        try:
            content = _llm_chat(
                SUMMARY_PROMPT.format(title=base["title"], transcript=text[:12000])
            )
            parsed = _parse_llm_output(content)
            return {
                **base,
                "mode": "llm",
                "model": eff["model"],
                "summary": parsed["summary"],
                "bullets": parsed["bullets"],
                "audience": parsed["audience"],
                "text": text[:20000],
                "note": "",
            }
        except Exception as exc:  # noqa: BLE001 - 模型失败要降级而不是报错
            log.warning("llm summary failed, fallback: %s", exc)
            note = f"AI 调用失败（{exc}），已改用本地算法"
    else:
        note = "未配置大模型 Key，以下是本地抽取式摘要"

    bullets = _extractive_summary(text, limit=5)
    return {
        **base,
        "mode": "local",
        "model": "local-extractive",
        "summary": "",
        "bullets": bullets,
        "audience": "",
        "text": text[:20000],
        "note": note,
    }


def _parse_llm_output(text: str) -> dict[str, Any]:
    """把模型输出拆成一句话、要点、适合谁看；拆不出来就整段当摘要。"""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    bullets: list[str] = []
    summary = ""
    audience = ""
    for line in lines:
        numbered = re.match(r"^\d+[).、]\s*", line)
        bullet = re.match(r"^[-•·*]\s*", line)
        body = re.sub(r"^\d+[).、]\s*", "", re.sub(r"^[-•·*]\s*", "", line)).strip()
        if not body:
            continue
        if bullet:
            bullets.append(body)
        elif "适合谁看" in line or ("适合" in line and len(body) < 60):
            audience = re.sub(r"^适合谁看[:：]\s*", "", body)
        elif numbered and bullets:
            bullets.append(body)
        elif not summary:
            summary = re.sub(r"^一句话概括[:：]\s*", "", body)
    if not summary and bullets:
        summary = bullets[0]
    return {"summary": summary or (text or "").strip()[:200], "bullets": bullets[:6], "audience": audience}


def cached_summary(
    cache_key: str,
    url: str,
    title: str = "",
    lang: str | None = None,
    refresh: bool = False,
) -> dict[str, Any]:
    """按 job 缓存摘要，重复点不重复拉字幕和调模型。"""
    path = CACHE_DIR / f"{cache_key}.json"
    if not refresh and path.exists():
        try:
            data = json.loads(path.read_text("utf-8"))
            data["cached"] = True
            return data
        except (OSError, ValueError):
            pass

    result = summarize(url, title, lang)
    if result.get("mode") != "unavailable":
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(result, ensure_ascii=False), "utf-8")
        except OSError as exc:
            log.warning("写摘要缓存失败：%s", exc)
    result["cached"] = False
    return result


def _extractive_summary(text: str, limit: int = 5) -> list[str]:
    """按词频给句子打分，挑最有信息量的几句，保持原文顺序。"""
    sentences = [s.strip() for s in re.split(r"[。！？!?\n]+", text) if len(s.strip()) >= 8]
    if not sentences:
        return [text[:120]] if text else []
    tokens = _CJK.findall(text) + [w.lower() for w in _LATIN.findall(text)]
    tokens = [t for t in tokens if len(t) >= 2]
    freq = Counter(tokens)
    if not freq:
        return sentences[:limit]

    scored: list[tuple[float, int, str]] = []
    for idx, sent in enumerate(sentences):
        words = _CJK.findall(sent) + [w.lower() for w in _LATIN.findall(sent)]
        if not words:
            continue
        score = sum(freq[w] for w in words if w in freq) / (len(words) ** 0.5)
        scored.append((score, idx, sent))
    # 歌词、口播里常有重复句，先按规范化文本去重，再取前 N 条
    picked: list[tuple[float, int, str]] = []
    seen: set[str] = set()
    for score, idx, sent in sorted(scored, reverse=True):
        key = re.sub(r"[\s，。,.!！?？]+", "", sent)
        if key in seen:
            continue
        seen.add(key)
        picked.append((score, idx, sent))
        if len(picked) >= limit:
            break
    picked.sort(key=lambda x: x[1])
    return [s for _, _, s in picked]


# --------------------------------------------------------------------------
# 翻译
# --------------------------------------------------------------------------
TRANSLATE_PROMPT = (
    "把下面的字幕文本翻译成{target}，保持时间顺序与分段，不要添加解释，"
    "不要翻译专有名词的人名。只输出译文：\n\n{text}"
)


def translate(url: str, target: str = "简体中文", lang: str | None = None) -> dict[str, Any]:
    if not llm_enabled():
        raise LlmRequired("字幕翻译需要配置大模型 Key（MIAOQU_LLM_API_KEY）后才能使用")
    transcript = get_transcript(url, lang)
    text = transcript.get("text", "")
    if not text:
        return {"translated": "", "note": transcript.get("reason") or "没有字幕可翻译"}
    translated = _llm_chat(TRANSLATE_PROMPT.format(target=target, text=text[:9000]))
    return {
        "translated": translated.strip(),
        "source_lang": transcript.get("lang"),
        "characters": len(text),
        "model": settings.effective()["model"],
        "note": "",
    }


# --------------------------------------------------------------------------
# 大模型调用（OpenAI 兼容）
# --------------------------------------------------------------------------
def _llm_chat(prompt: str, timeout: int = 90) -> str:
    eff = settings.effective()
    if not eff["api_key"]:
        raise LlmRequired("未配置大模型 Key")
    payload = {
        "model": eff["model"],
        "messages": [
            {"role": "system", "content": "你是严谨、简洁的中文内容助手。"},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.3,
        "stream": False,
    }
    url = eff["base_url"].rstrip("/") + "/chat/completions"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {eff['api_key']}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"模型接口返回 {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError("模型接口连不上") from exc
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("模型没有返回内容")
    return choices[0].get("message", {}).get("content", "")
