# -*- coding: utf-8 -*-
"""已推送记录，防止同一条新闻在时间窗重叠时被推第二次。"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
import urllib.parse

log = logging.getLogger("ainews.store")

_TRACKING = re.compile(r"^(utm_|fbclid|gclid|ref|ref_src|source|mc_cid|mc_eid)", re.I)


def normalize_url(url: str) -> str:
    """去掉追踪参数和尾斜杠，让同一篇文章的不同链接形态收敛成一个 key。"""
    try:
        p = urllib.parse.urlsplit(url)
        query = [
            (k, v)
            for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True)
            if not _TRACKING.match(k)
        ]
        path = p.path.rstrip("/") or "/"
        return urllib.parse.urlunsplit(
            ("https", p.netloc.lower().replace("www.", ""), path,
             urllib.parse.urlencode(query), "")
        )
    except Exception:
        return url.strip()


def url_key(url: str) -> str:
    return hashlib.sha1(normalize_url(url).encode("utf-8")).hexdigest()[:16]


def title_key(title: str) -> str:
    norm = re.sub(r"[^a-z0-9一-鿿]+", "", (title or "").lower())
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:16] if norm else ""


class SeenStore:
    def __init__(self, path, keep_days: int = 7):
        self.path = path
        self.keep_days = keep_days
        self.data = {}
        self._load()

    def _load(self):
        try:
            if self.path.exists():
                self.data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001 - 记录损坏不该阻断推送
            log.warning("读取 %s 失败，按空记录处理：%s", self.path, exc)
            self.data = {}
        self._prune()

    def _prune(self):
        cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=self.keep_days)).isoformat()
        self.data = {k: v for k, v in self.data.items() if v >= cutoff}

    def has(self, key: str) -> bool:
        return key in self.data

    def add(self, key: str):
        self.data[key] = dt.datetime.now(dt.timezone.utc).isoformat()

    def save(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)
        except Exception as exc:  # noqa: BLE001
            log.warning("写入 %s 失败：%s", self.path, exc)
