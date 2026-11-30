"""极简持久化：一个 JSON 文件。

没有数据库。存的东西只有三类：签名密钥、按天计数、Pro 令牌。
写入用"临时文件 + 原子替换"，进程崩了也不会留下半个坏文件。
"""
from __future__ import annotations

import json
import os
import secrets
import threading
import time
from datetime import date, timedelta
from pathlib import Path

from . import config


class Store:
    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path or config.STORE_PATH)
        self._lock = threading.RLock()
        self._data: dict = {"secret": None, "days": {}, "tokens": {}}
        self.reload()

    # ---- 基础读写 -----------------------------------------------------
    def reload(self) -> None:
        with self._lock:
            if self.path.exists():
                try:
                    loaded = json.loads(self.path.read_text("utf-8"))
                    if isinstance(loaded, dict):
                        self._data.update(loaded)
                except (ValueError, OSError):
                    pass
            if not self._data.get("secret"):
                self._data["secret"] = secrets.token_hex(32)
                self._flush()

    def _flush(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), "utf-8")
        os.replace(tmp, self.path)

    # ---- 每日免费额度 ---------------------------------------------------
    def free_used(self, ip_key: str, today: str | None = None) -> int:
        today = today or date.today().isoformat()
        with self._lock:
            return int(self._data.get("days", {}).get(today, {}).get(ip_key, 0))

    def add_free_use(self, ip_key: str) -> int:
        today = date.today().isoformat()
        with self._lock:
            days = self._data.setdefault("days", {})
            bucket = days.setdefault(today, {})
            bucket[ip_key] = int(bucket.get(ip_key, 0)) + 1
            self._prune_days()
            self._flush()
            return bucket[ip_key]

    def _prune_days(self) -> None:
        cutoff = (date.today() - timedelta(days=7)).isoformat()
        for key in [k for k in self._data.get("days", {}) if k < cutoff]:
            self._data["days"].pop(key, None)

    # ---- Pro 令牌 ------------------------------------------------------
    def grant_pro(self, days: int = 30) -> str:
        token = "pro_" + secrets.token_urlsafe(18)
        expires = time.time() + days * 86400
        with self._lock:
            tokens = self._data.setdefault("tokens", {})
            tokens[token] = {"exp": expires, "created": time.time()}
            self._prune_tokens()
            self._flush()
        return token

    def pro_valid(self, token: str | None) -> dict | None:
        if not token:
            return None
        with self._lock:
            item = self._data.get("tokens", {}).get(token)
            if not item:
                return None
            if float(item.get("exp", 0)) < time.time():
                self._data["tokens"].pop(token, None)
                self._flush()
                return None
            return item

    def _prune_tokens(self) -> None:
        now = time.time()
        tokens = self._data.get("tokens", {})
        for key in [k for k, v in tokens.items() if float(v.get("exp", 0)) < now]:
            tokens.pop(key, None)


store = Store()
