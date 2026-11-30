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

from . import config, ytdlp

log = logging.getLogger("miaoqu.insight")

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
    return config.LLM_ENABLED


# --------------------------------------------------------------------------
# 字幕
# --------------------------------------------------------------------------
def get_transcript(url: str, lang: str | None = None) -> dict[str, Any]:
    info = ytdlp.raw_info(url)
    subs: dict = info.get("subtitles") or {}
    autos: dict = info.get("automatic_captions") or {}
    manual = bool(subs)
    pool = subs or autos
    if not pool:
        return {
            "available": False,
            "text": "",
            "lang": None,
            "auto": False,
            "title": info.get("title") or "",
            "reason": "这个视频没有字幕轨，无法做字幕相关的处理",
        }

    chosen = _pick_lang(pool, lang)
    track = pool[chosen][0]
    headers = {"User-Agent": _UA}
    headers.update(track.get("http_headers") or {})
    raw = _http_get(track["url"], headers)
    text = _vtt_to_text(raw)
    return {
        "available": bool(text),
        "text": text,
        "lang": chosen,
        "auto": not manual,
        "title": info.get("title") or "",
        "characters": len(text),
        "reason": "" if text else "字幕内容为空",
    }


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


def summarize(url: str, title: str = "") -> dict[str, Any]:
    transcript = get_transcript(url)
    text = transcript.get("text", "")
    if not text:
        return {
            "mode": "unavailable",
            "summary": "",
            "bullets": [],
            "note": transcript.get("reason") or "没有字幕，无法总结",
        }

    if llm_enabled():
        try:
            content = _llm_chat(
                SUMMARY_PROMPT.format(title=title or transcript.get("title", ""), transcript=text[:12000])
            )
            return {
                "mode": "llm",
                "model": config.LLM_MODEL,
                "summary": content.strip(),
                "lang": transcript.get("lang"),
                "characters": len(text),
                "note": "",
            }
        except Exception as exc:  # noqa: BLE001 - 模型失败要降级而不是报错
            log.warning("llm summary failed, fallback: %s", exc)
            note = f"AI 调用失败（{exc}），已改用本地算法"
    else:
        note = "未配置大模型 Key，以下是本地抽取式摘要"

    bullets = _extractive_summary(text, limit=5)
    return {
        "mode": "local",
        "model": "local-extractive",
        "summary": bullets[0] if bullets else "",
        "bullets": bullets,
        "lang": transcript.get("lang"),
        "characters": len(text),
        "note": note,
    }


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
    top = sorted(scored, reverse=True)[:limit]
    top_by_order = sorted(top, key=lambda x: x[1])
    return [s for _, _, s in top_by_order]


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
        "model": config.LLM_MODEL,
        "note": "",
    }


# --------------------------------------------------------------------------
# 大模型调用（OpenAI 兼容）
# --------------------------------------------------------------------------
def _llm_chat(prompt: str, timeout: int = 90) -> str:
    if not config.LLM_API_KEY:
        raise LlmRequired("未配置大模型 Key")
    payload = {
        "model": config.LLM_MODEL,
        "messages": [
            {"role": "system", "content": "你是严谨、简洁的中文内容助手。"},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.3,
        "stream": False,
    }
    url = config.LLM_BASE_URL.rstrip("/") + "/chat/completions"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {config.LLM_API_KEY}",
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
