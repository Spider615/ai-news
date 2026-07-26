# -*- coding: utf-8 -*-
"""把新闻渲染成飞书消息卡片。"""
from __future__ import annotations

import datetime as dt

WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

TAG_EMOJI = {
    "模型发布": "🚀", "产品更新": "✨", "融资并购": "💰", "政策监管": "⚖️",
    "技术研究": "🔬", "开源生态": "🧩", "行业观察": "📊", "安全风险": "🛡️",
}

NUM_EMOJI = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]


def _md(tag_content: str) -> dict:
    return {"tag": "div", "text": {"tag": "lark_md", "content": tag_content}}


def _note(text: str) -> dict:
    return {"tag": "note", "elements": [{"tag": "plain_text", "content": text}]}


def _escape_md(text: str) -> str:
    """标题里的 markdown 控制字符会让飞书卡片错版。"""
    return (text or "").replace("*", "＊").replace("_", "＿").replace("[", "〔").replace("]", "〕")


def _header(config, subtitle: str) -> dict:
    return {
        "template": config.card_color,
        "title": {"tag": "plain_text", "content": subtitle},
    }


def _date_label(now_local: dt.datetime, window_start, tz) -> str:
    """标题上的日期用"新闻所属那天"，也就是时间窗起点那天。"""
    day = window_start.astimezone(tz) if window_start else now_local
    return "%s %s" % (day.strftime("%m-%d"), WEEKDAYS[day.weekday()])


def build_card(config, summary: dict, collection, now_local: dt.datetime) -> dict:
    """LLM 模式的卡片。"""
    tz = config.tz()
    elements = []

    overview = summary.get("overview")
    if overview:
        elements.append(_md("**📌 今日速览**\n%s" % overview))
    elements.append({"tag": "hr"})

    for i, entry in enumerate(summary["items"]):
        it = entry["item"]
        when = it.published.astimezone(tz).strftime("%m-%d %H:%M")
        num = NUM_EMOJI[i] if i < len(NUM_EMOJI) else "▪️"
        emoji = TAG_EMOJI.get(entry["tag"], "📰")
        star = "🔥 " if entry.get("importance", 3) >= 5 else ""

        block = "%s **%s%s**\n%s\n`%s %s` · %s · %s · [阅读原文](%s)" % (
            num,
            star,
            _escape_md(entry["title_cn"]),
            entry["comment"],
            emoji,
            entry["tag"],
            it.source,
            when,
            it.url,
        )
        elements.append(_md(block))
        if i != len(summary["items"]) - 1:
            elements.append({"tag": "hr"})

    elements.append({"tag": "hr"})
    elements.append(_note(_footer(collection, now_local)))

    return {
        "config": {"wide_screen_mode": True},
        "header": _header(
            config,
            "🌍 %s · %s" % (config.card_title,
                            _date_label(now_local, collection.window_start, tz)),
        ),
        "elements": elements,
    }


def build_plain_card(config, collection, now_local: dt.datetime, limit: int = 20) -> dict:
    """降级卡片：不调用大模型，直接按来源列出标题。

    大模型挂了的时候仍然要有推送，不能让一条 API 报错吃掉当天的日报。
    """
    tz = config.tz()
    elements = [_md("_（大模型摘要不可用，以下为原始标题）_"), {"tag": "hr"}]

    grouped = {}
    for it in collection.items[:limit]:
        grouped.setdefault(it.source, []).append(it)

    for source, items in sorted(grouped.items(), key=lambda kv: -len(kv[1])):
        lines = ["**%s**" % source]
        for it in items:
            when = it.published.astimezone(tz).strftime("%H:%M")
            lines.append("· [%s](%s)  `%s`" % (_escape_md(it.title), it.url, when))
        elements.append(_md("\n".join(lines)))

    elements.append({"tag": "hr"})
    elements.append(_note(_footer(collection, now_local)))
    return {
        "config": {"wide_screen_mode": True},
        "header": _header(
            config,
            "🌍 %s · %s" % (config.card_title,
                            _date_label(now_local, collection.window_start, config.tz())),
        ),
        "elements": elements,
    }


def build_empty_card(config, collection, now_local: dt.datetime) -> dict:
    tz = config.tz()
    hint = "过去 %d 小时没有抓到符合条件的新闻。" % config.lookback_hours
    if collection.errors:
        hint += "\n有 %d 个源抓取失败，可能是网络问题。" % len(collection.errors)
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "grey",
            "title": {"tag": "plain_text",
                      "content": "🌍 %s · %s" % (
                          config.card_title,
                          _date_label(now_local, collection.window_start, tz))},
        },
        "elements": [_md(hint), _note(_footer(collection, now_local))],
    }


def build_test_card(config, now_local: dt.datetime, target_name: str = "") -> dict:
    """`--test` 和配置页面上的「测试」按钮都用这张卡片。"""
    who = "（目标：%s）" % target_name if target_name else ""
    return {
        "config": {"wide_screen_mode": True},
        "header": {"template": "green",
                   "title": {"tag": "plain_text", "content": "✅ AI 日报 · 连通性测试"}},
        "elements": [
            _md("如果你看到这条消息，说明 webhook 配置正确。%s\n"
                "正式日报会在每天 **09:30** 推送。" % who),
            _note("测试时间 %s" % now_local.strftime("%Y-%m-%d %H:%M:%S")),
        ],
    }


def _footer(collection, now_local: dt.datetime) -> str:
    parts = ["扫描 %d 条 · 候选 %d 条" % (collection.total_seen, len(collection.items))]
    if collection.errors:
        parts.append("失败源：%s" % "、".join(sorted(collection.errors)[:4]))
    parts.append("生成于 %s" % now_local.strftime("%H:%M"))
    return " · ".join(parts)
