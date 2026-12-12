"""运行时设置：模型配置存在 data/settings.json，环境变量只作为初始值。

优先级：界面里保存的值 > 环境变量 > 空（走本地算法）。
API Key 只存在本机文件里，接口返回时一律脱敏。
"""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from . import config

log = logging.getLogger("miaoqu.settings")

SETTINGS_PATH = config.DATA_DIR / "settings.json"

_DEFAULTS: dict[str, Any] = {
    "llm_base_url": config.LLM_BASE_URL,
    "llm_model": config.LLM_MODEL,
    "llm_api_key": "",
}

_lock = threading.RLock()
_cache: dict[str, Any] | None = None


# --------------------------------------------------------------------------
# 读写
# --------------------------------------------------------------------------
def _load() -> dict[str, Any]:
    global _cache
    with _lock:
        if _cache is not None:
            return _cache
        data = dict(_DEFAULTS)
        if SETTINGS_PATH.exists():
            try:
                stored = json.loads(SETTINGS_PATH.read_text("utf-8"))
                if isinstance(stored, dict):
                    data.update({k: v for k, v in stored.items() if k in _DEFAULTS})
            except (OSError, ValueError) as exc:
                log.warning("读取设置失败：%s", exc)
        _cache = data
        return data


def _save(data: dict[str, Any]) -> None:
    global _cache
    with _lock:
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = SETTINGS_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
        tmp.replace(SETTINGS_PATH)
        _cache = dict(data)


def reload() -> None:
    """清掉内存缓存，下一次读会重新读文件。"""
    global _cache
    with _lock:
        _cache = None


# --------------------------------------------------------------------------
# 有效配置
# --------------------------------------------------------------------------
def effective() -> dict[str, Any]:
    """合并后的配置：文件里的值优先，Key 为空则回落到环境变量。"""
    data = _load()
    key = (data.get("llm_api_key") or "").strip() or config.LLM_API_KEY
    if (data.get("llm_api_key") or "").strip():
        source = "file"
    elif config.LLM_API_KEY:
        source = "env"
    else:
        source = "none"
    return {
        "base_url": (data.get("llm_base_url") or config.LLM_BASE_URL).strip(),
        "model": (data.get("llm_model") or config.LLM_MODEL).strip(),
        "api_key": key,
        "source": source,
    }


def enabled() -> bool:
    return bool(effective()["api_key"])


def mask(key: str) -> str:
    key = (key or "").strip()
    if not key:
        return ""
    if len(key) <= 8:
        return "*" * len(key)
    return f"{key[:3]}****{key[-4:]}"


def public() -> dict[str, Any]:
    eff = effective()
    return {
        "base_url": eff["base_url"],
        "model": eff["model"],
        "key_masked": mask(eff["api_key"]),
        "has_key": bool(eff["api_key"]),
        "source": eff["source"],
        "cookies": bool(config.COOKIES_FILE and config.COOKIES_FILE.exists()),
        "cookies_path": str(config.COOKIES_FILE),
    }


def update(payload: dict[str, Any]) -> dict[str, Any]:
    """只更新传入的字段。api_key 传空字符串表示清除。"""
    data = dict(_load())
    if "llm_base_url" in payload and payload["llm_base_url"] is not None:
        data["llm_base_url"] = str(payload["llm_base_url"]).strip() or config.LLM_BASE_URL
    if "llm_model" in payload and payload["llm_model"] is not None:
        data["llm_model"] = str(payload["llm_model"]).strip() or config.LLM_MODEL
    if payload.get("clear_key"):
        data["llm_api_key"] = ""
    elif "llm_api_key" in payload and payload["llm_api_key"] is not None:
        data["llm_api_key"] = str(payload["llm_api_key"]).strip()
    _save(data)
    return public()


# --------------------------------------------------------------------------
# 连通性测试
# --------------------------------------------------------------------------
def test_connection(timeout: int = 20) -> dict[str, Any]:
    eff = effective()
    if not eff["api_key"]:
        return {"ok": False, "error": "还没有填写 API Key"}
    payload = {
        "model": eff["model"],
        "messages": [{"role": "user", "content": "回复两个字：可用"}],
        "max_tokens": 8,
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
    started = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:160]
        except Exception:  # noqa: BLE001
            pass
        return {"ok": False, "error": f"接口返回 {exc.code}：{detail}"}
    except urllib.error.URLError as exc:
        return {"ok": False, "error": f"连不上：{exc.reason}"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"请求失败：{exc}"}

    choice = (data.get("choices") or [{}])[0]
    content = (choice.get("message") or {}).get("content", "")
    return {
        "ok": True,
        "latency_ms": int((time.time() - started) * 1000),
        "model": data.get("model") or eff["model"],
        "reply": content.strip()[:40],
    }
