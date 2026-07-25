# -*- coding: utf-8 -*-
"""并发抓取所有源，按时间窗筛选、去重、排序。"""
from __future__ import annotations

import concurrent.futures
import datetime as dt
import logging

from . import sources as src
from .fetch import build_opener, fetch_feed
from .store import title_key, url_key

log = logging.getLogger("ainews.collect")


class Collection:
    def __init__(self):
        self.items = []        # 时间窗内、去重后的候选
        self.errors = {}       # {源名: 错误信息}
        self.total_seen = 0    # 所有源返回的条目总数
        self.window_start = None
        self.window_end = None


def collect(config, seen_store=None, hours: int = None) -> Collection:
    feeds = src.active_feeds(config)
    hours = hours if hours is not None else config.lookback_hours
    now = dt.datetime.now(dt.timezone.utc)
    start = now - dt.timedelta(hours=hours)

    result = Collection()
    result.window_start, result.window_end = start, now

    opener = build_opener(config.proxy)
    raw_items = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=config.fetch_workers) as pool:
        futures = [
            pool.submit(fetch_feed, name, url, tier, config.fetch_timeout, opener)
            for name, url, tier in feeds
        ]
        for fut in concurrent.futures.as_completed(futures):
            name, items, err = fut.result()
            if err:
                result.errors[name] = err
            raw_items.extend(items)
            result.total_seen += len(items)

    # ---- 时间窗 + 关键词粗筛 ----
    candidates = []
    for it in raw_items:
        if it.published is None:
            continue  # 没有时间的条目无法判断新旧，宁可漏也不要推陈年旧闻
        if not (start <= it.published <= now + dt.timedelta(hours=2)):
            continue
        if it.source in src.BROAD_SOURCES and not src.looks_like_ai(
            it.title + " " + it.summary
        ):
            continue
        candidates.append(it)

    # ---- 去重：先按 URL，再按标题；同一事件保留 tier 更小（更权威）的那条 ----
    candidates.sort(key=lambda i: (i.tier, -i.published.timestamp()))
    picked, seen_urls, seen_titles = [], set(), set()
    for it in candidates:
        uk, tk = url_key(it.url), title_key(it.title)
        if uk in seen_urls or (tk and tk in seen_titles):
            continue
        if seen_store is not None and seen_store.has(uk):
            continue  # 之前的推送已经发过
        seen_urls.add(uk)
        if tk:
            seen_titles.add(tk)
        picked.append(it)

    picked.sort(key=lambda i: i.published, reverse=True)
    result.items = picked[: config.max_candidates]
    log.info(
        "抓取完成：%d 源 / %d 条原始 / %d 条进入候选（失败 %d 源）",
        len(feeds), result.total_seen, len(result.items), len(result.errors),
    )
    return result
