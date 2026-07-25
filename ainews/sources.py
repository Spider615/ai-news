# -*- coding: utf-8 -*-
"""新闻源清单。

所有 URL 在 2026-07-25 实测可用（HTTP 200 且能解析出条目）。
tier 用于同一事件被多家转载时的取舍：1 = 一手/权威，2 = 主流科技媒体，3 = 聚合/长尾。
增删源只改这一处；也可以用 .env 里的 DISABLE_SOURCES / EXTRA_FEEDS 覆盖。
"""
from __future__ import annotations

import re

FEEDS = [
    # --- tier 1：厂商一手发布 ---
    ("OpenAI", "https://openai.com/news/rss.xml", 1),
    ("Google DeepMind", "https://deepmind.google/blog/rss.xml", 1),
    ("Google AI", "https://blog.google/technology/ai/rss/", 1),
    ("Hugging Face", "https://huggingface.co/blog/feed.xml", 1),
    ("NVIDIA", "https://blogs.nvidia.com/blog/category/generative-ai/feed/", 1),
    ("MIT News AI", "https://news.mit.edu/rss/topic/artificial-intelligence2", 1),

    # --- tier 2：主流科技媒体 ---
    ("TechCrunch AI", "https://techcrunch.com/category/artificial-intelligence/feed/", 2),
    ("The Verge AI", "https://www.theverge.com/rss/ai-artificial-intelligence/index.xml", 2),
    ("VentureBeat AI", "https://venturebeat.com/category/ai/feed/", 2),
    ("MIT Tech Review", "https://www.technologyreview.com/topic/artificial-intelligence/feed", 2),
    ("WIRED AI", "https://www.wired.com/feed/tag/ai/latest/rss", 2),
    ("Ars Technica AI", "https://arstechnica.com/ai/feed/", 2),
    ("The Decoder", "https://the-decoder.com/feed/", 2),

    # --- tier 3：社区与个人博客（信噪比较低，但常有独家） ---
    ("Hacker News", "https://hnrss.org/newest?q=AI+OR+LLM+OR+GPT&points=150", 3),
    ("Simon Willison", "https://simonwillison.net/atom/everything/", 3),
]

# 非 AI 专版的源（全站/社区聚合），条目要额外过一遍关键词
BROAD_SOURCES = {"Hacker News", "Simon Willison"}

# 短词必须按单词匹配：子串匹配会让 "Sp(ai)n"、"r(ai)ses" 这种词被误判成 AI 新闻
WORD_KEYWORDS = (
    "ai", "agi", "asi", "llm", "llms", "slm", "gpu", "gpus", "tpu", "nlp", "rag",
    "agent", "agents", "agentic", "chatbot", "chatbots", "model", "models",
)

# 足够长、不会误伤的词直接做子串匹配
SUBSTR_KEYWORDS = (
    "a.i.", "artificial intelligence", "machine learning", "deep learning",
    "large language model", "neural", "transformer", "generative", "genai",
    "chatgpt", "openai", "anthropic", "claude", "gemini", "deepmind", "llama",
    "mistral", "qwen", "deepseek", "copilot", "gpt", "sora", "midjourney",
    "diffusion", "hugging face", "nvidia", "inference", "fine-tun", "multimodal",
    "robot", "prompt", "embedding", "data center", "datacenter",
    "人工智能", "大模型", "智能体", "机器学习",
)

_WORD_RE = re.compile(
    r"(?<![a-z0-9])(?:%s)(?![a-z0-9])" % "|".join(WORD_KEYWORDS), re.IGNORECASE
)


def active_feeds(config) -> list:
    """按配置过滤/扩展新闻源，返回 [(name, url, tier), ...]。"""
    disabled = {d.lower() for d in config.disabled_sources}
    feeds = [f for f in FEEDS if f[0].lower() not in disabled]
    for raw in config.extra_feeds:
        # 支持 "名称|https://..." 或直接给 URL
        if "|" in raw:
            name, url = raw.split("|", 1)
        else:
            name, url = raw.split("//")[-1].split("/")[0], raw
        feeds.append((name.strip(), url.strip(), 2))
    return feeds


def looks_like_ai(text: str) -> bool:
    low = (text or "").lower()
    if any(k in low for k in SUBSTR_KEYWORDS):
        return True
    return bool(_WORD_RE.search(low))
