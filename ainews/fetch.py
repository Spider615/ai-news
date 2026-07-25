# -*- coding: utf-8 -*-
"""HTTP 抓取 + RSS/Atom 解析（只用标准库）。"""
from __future__ import annotations

import datetime as dt
import email.utils
import gzip
import html
import io
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

log = logging.getLogger("ainews.fetch")

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_BARE_AMP_RE = re.compile(r"&(?!#\d+;|#x[0-9a-fA-F]+;|amp;|lt;|gt;|quot;|apos;)")


class _RedirectHandler(urllib.request.HTTPRedirectHandler):
    """Python 3.9 的 urllib 不认 308，这里补上。"""

    def http_error_308(self, req, fp, code, msg, headers):
        return self.http_error_301(req, fp, 301, msg, headers)


def build_opener(proxy: str = ""):
    handlers = [_RedirectHandler()]
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener(*handlers)


def http_get(url: str, timeout: int = 20, opener=None, retries: int = 2) -> bytes:
    opener = opener or build_opener()
    headers = {
        "User-Agent": UA,
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*",
        "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
    }
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=headers)
            with opener.open(req, timeout=timeout) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding", "").lower() == "gzip":
                    raw = gzip.GzipFile(fileobj=io.BytesIO(raw)).read()
                return raw
        except Exception as exc:  # noqa: BLE001 - 单个源失败不能拖垮整体
            last = exc
            if attempt < retries:
                continue
    raise last


# ----------------------------------------------------------------------
class Item:
    """一条候选新闻。"""

    __slots__ = ("source", "tier", "title", "url", "published", "summary")

    def __init__(self, source, tier, title, url, published, summary):
        self.source = source
        self.tier = tier
        self.title = title
        self.url = url
        self.published = published  # 带时区的 datetime，或 None
        self.summary = summary

    def __repr__(self):
        return "<Item %s | %s>" % (self.source, self.title[:40])


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1]


def _text(el) -> str:
    if el is None:
        return ""
    return "".join(el.itertext()).strip()


def clean_text(raw: str, limit: int = 300) -> str:
    if not raw:
        return ""
    txt = _TAG_RE.sub(" ", raw)
    txt = html.unescape(txt)
    txt = _WS_RE.sub(" ", txt).strip()
    if len(txt) > limit:
        txt = txt[:limit].rstrip() + "…"
    return txt


def parse_date(raw: str):
    """兼容 RFC822（RSS）与 ISO8601（Atom），统一返回带时区的 datetime。"""
    if not raw:
        return None
    raw = raw.strip()
    try:
        d = email.utils.parsedate_to_datetime(raw)
        if d is not None:
            return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)
    except Exception:
        pass
    iso = raw.replace("Z", "+00:00")
    # 3.9 的 fromisoformat 不吃超过 6 位的小数秒
    iso = re.sub(r"(\.\d{6})\d+", r"\1", iso)
    try:
        d = dt.datetime.fromisoformat(iso)
        return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)
    except Exception:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            return dt.datetime.strptime(raw[:19], fmt).replace(tzinfo=dt.timezone.utc)
        except Exception:
            continue
    return None


def _parse_xml(raw: bytes):
    try:
        return ET.fromstring(raw)
    except ET.ParseError:
        # 常见毛病：未声明的 HTML 实体（&nbsp;）、控制字符
        text = raw.decode("utf-8", errors="replace")
        text = _CTRL_RE.sub("", text)
        text = _BARE_AMP_RE.sub("&amp;", text)
        return ET.fromstring(text.encode("utf-8"))


def parse_feed(raw: bytes, source: str, tier: int) -> list:
    """解析 RSS 2.0 / Atom，返回 Item 列表。"""
    root = _parse_xml(raw)
    items = [el for el in root.iter() if _strip_ns(el.tag) in ("item", "entry")]
    out = []
    for it in items:
        kids = {}
        for child in it:
            kids.setdefault(_strip_ns(child.tag), child)

        title = clean_text(_text(kids.get("title")), 300)
        if not title:
            continue

        # 链接：RSS 用 <link>文本</link>，Atom 用 <link href=...>
        url = ""
        for child in it:
            if _strip_ns(child.tag) != "link":
                continue
            rel = child.get("rel")
            if child.get("href") and rel in (None, "alternate"):
                url = child.get("href")
                break
            if _text(child):
                url = _text(child)
                break
        if not url:
            url = _text(kids.get("guid")) or _text(kids.get("id"))
        url = (url or "").strip()
        if not url.startswith("http"):
            continue

        published = parse_date(
            _text(kids.get("pubDate"))
            or _text(kids.get("published"))
            or _text(kids.get("updated"))
            or _text(kids.get("date"))
        )

        summary = clean_text(
            _text(kids.get("description"))
            or _text(kids.get("summary"))
            or _text(kids.get("encoded"))
            or _text(kids.get("content")),
            300,
        )
        out.append(Item(source, tier, title, url, published, summary))
    return out


def fetch_feed(name: str, url: str, tier: int, timeout: int, opener) -> tuple:
    """返回 (name, items, error)。异常在这里被吞掉，交给调用方汇总。"""
    try:
        raw = http_get(url, timeout=timeout, opener=opener)
        items = parse_feed(raw, name, tier)
        log.debug("%s: %d 条", name, len(items))
        return name, items, None
    except Exception as exc:  # noqa: BLE001
        log.warning("抓取失败 %s (%s): %s", name, url, exc)
        return name, [], "%s: %s" % (type(exc).__name__, exc)
