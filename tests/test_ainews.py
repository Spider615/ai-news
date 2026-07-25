# -*- coding: utf-8 -*-
"""自测：python3 tests/test_ainews.py

不联网、不需要 API Key，验证解析 / 过滤 / 去重 / 渲染这些容易悄悄出错的逻辑。
"""
from __future__ import annotations

import datetime as dt
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ainews import config as config_mod  # noqa: E402
from ainews import feishu, llm, render, sources  # noqa: E402
from ainews.config import Config  # noqa: E402
from ainews.fetch import Item, clean_text, parse_date, parse_feed  # noqa: E402
from ainews.store import normalize_url, title_key, url_key  # noqa: E402

config_mod.isolate_for_tests()  # 别让本机的 .env / 环境变量影响断言

UTC = dt.timezone.utc

RSS_FIXTURE = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
  <title>Demo</title>
  <item>
    <title>OpenAI ships GPT-6</title>
    <link>https://example.com/a?utm_source=rss&amp;utm_medium=feed</link>
    <pubDate>Fri, 24 Jul 2026 15:04:05 GMT</pubDate>
    <description>&lt;p&gt;Big &amp;nbsp; news about &lt;b&gt;models&lt;/b&gt;.&lt;/p&gt;</description>
  </item>
  <item>
    <title>No link item</title>
    <pubDate>Fri, 24 Jul 2026 10:00:00 GMT</pubDate>
  </item>
</channel></rss>"""

ATOM_FIXTURE = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <title>Anthropic releases Claude</title>
    <link rel="alternate" href="https://example.org/b"/>
    <published>2026-07-24T08:30:00Z</published>
    <summary>Summary text</summary>
  </entry>
</feed>"""

BROKEN_ENTITY_FIXTURE = b"""<?xml version="1.0"?>
<rss version="2.0"><channel><item>
  <title>Bare &nbsp; entity &amp; ampersand</title>
  <link>https://example.com/c</link>
  <pubDate>Fri, 24 Jul 2026 09:00:00 +0000</pubDate>
</item></channel></rss>"""


class TestKeywordFilter(unittest.TestCase):
    """这是之前真实踩过的坑：'ai' 子串匹配把 Spain / raises 也算成 AI 新闻。"""

    def test_substring_false_positives_rejected(self):
        for text in [
            "Wildfire forces evacuation of NASA complex in Spain",
            "Roku raises streaming stick prices by up to 60 percent",
            "Paramount merger delayed as states' lawsuit moves toward trial",
            "Chair repairs and maintenance guide",
        ]:
            self.assertFalse(sources.looks_like_ai(text), text)

    def test_real_ai_news_accepted(self):
        for text in [
            "OpenAI launches a new reasoning model",
            "The AI boom is reshaping data centers",
            "Google's Gemini gets an update",
            "An AI-powered coding assistant",
            "What is an LLM, anyway?",
            "Nvidia earnings beat expectations",
            "AI: the next decade",
            "国产大模型再进一步",
            "Agentic workflows in production",
        ]:
            self.assertTrue(sources.looks_like_ai(text), text)


class TestDates(unittest.TestCase):
    def test_rfc822(self):
        d = parse_date("Fri, 24 Jul 2026 15:04:05 GMT")
        self.assertEqual(d, dt.datetime(2026, 7, 24, 15, 4, 5, tzinfo=UTC))

    def test_iso_z(self):
        self.assertEqual(parse_date("2026-07-24T08:30:00Z"),
                         dt.datetime(2026, 7, 24, 8, 30, tzinfo=UTC))

    def test_iso_offset(self):
        d = parse_date("2026-07-24T15:06:58-04:00")
        self.assertEqual(d.astimezone(UTC).hour, 19)

    def test_oversized_fraction(self):
        # 3.9 的 fromisoformat 吃不下 9 位小数秒
        self.assertIsNotNone(parse_date("2026-07-24T08:30:00.123456789Z"))

    def test_garbage_returns_none(self):
        self.assertIsNone(parse_date("not a date"))
        self.assertIsNone(parse_date(""))

    def test_naive_treated_as_utc(self):
        self.assertIsNotNone(parse_date("2026-07-24 08:30:00").tzinfo)


class TestFeedParsing(unittest.TestCase):
    def test_rss(self):
        items = parse_feed(RSS_FIXTURE, "Demo", 2)
        self.assertEqual(len(items), 1)          # 没有链接的条目被丢掉
        it = items[0]
        self.assertEqual(it.title, "OpenAI ships GPT-6")
        self.assertEqual(it.published, dt.datetime(2026, 7, 24, 15, 4, 5, tzinfo=UTC))
        self.assertNotIn("<", it.summary)        # HTML 标签已剥离
        self.assertIn("news about models", it.summary)

    def test_atom(self):
        items = parse_feed(ATOM_FIXTURE, "Demo", 1)
        self.assertEqual(items[0].url, "https://example.org/b")
        self.assertEqual(items[0].published.hour, 8)

    def test_undeclared_entity_recovers(self):
        items = parse_feed(BROKEN_ENTITY_FIXTURE, "Demo", 2)
        self.assertEqual(len(items), 1)

    def test_clean_text_truncates(self):
        self.assertTrue(clean_text("x" * 500, 100).endswith("…"))
        self.assertLessEqual(len(clean_text("x" * 500, 100)), 101)


class TestDedupeKeys(unittest.TestCase):
    def test_tracking_params_stripped(self):
        a = url_key("https://example.com/a?utm_source=rss&utm_medium=feed")
        b = url_key("http://www.example.com/a/")
        self.assertEqual(a, b)

    def test_real_query_preserved(self):
        self.assertNotEqual(url_key("https://x.com/p?id=1"), url_key("https://x.com/p?id=2"))

    def test_fragment_ignored(self):
        self.assertEqual(url_key("https://x.com/p#frag"), url_key("https://x.com/p"))

    def test_title_key_normalizes(self):
        self.assertEqual(title_key("OpenAI Ships GPT-6!"), title_key("openai ships gpt6"))
        self.assertEqual(title_key("!!!"), "")


class TestLLMParsing(unittest.TestCase):
    def test_extract_plain(self):
        self.assertEqual(llm._extract_json('{"a":1}')["a"], 1)

    def test_extract_fenced(self):
        self.assertEqual(llm._extract_json('```json\n{"a":2}\n```')["a"], 2)

    def test_extract_with_preamble(self):
        self.assertEqual(llm._extract_json('好的，结果如下：\n{"a":3}\n以上。')["a"], 3)

    def test_extract_invalid_raises(self):
        with self.assertRaises(llm.LLMError):
            llm._extract_json("完全不是 JSON")


def _fake_items(n=3):
    base = dt.datetime(2026, 7, 24, 12, 0, tzinfo=UTC)
    return [
        Item("TechCrunch AI", 2, "Headline %d" % i, "https://example.com/%d" % i,
             base - dt.timedelta(hours=i), "summary %d" % i)
        for i in range(1, n + 1)
    ]


class TestSummarizeMapping(unittest.TestCase):
    """模型只返回编号，链接必须来自本地抓取结果——防止模型编造 URL。"""

    def setUp(self):
        self.items = _fake_items(3)
        self.cfg = Config({"FEISHU_WEBHOOK": "x", "LLM_API_KEY": "k", "MAX_ITEMS": "10"})
        self._orig_chat = llm.chat

    def tearDown(self):
        llm.chat = self._orig_chat

    def _patch(self, payload):
        llm.chat = lambda *a, **k: json.dumps(payload, ensure_ascii=False)

    def test_maps_ids_to_local_items(self):
        self._patch({"overview": "概览", "items": [
            {"id": 2, "title_cn": "标题二", "comment": "点评", "tag": "模型发布", "importance": 5},
            {"id": 1, "title_cn": "标题一", "comment": "点评", "tag": "融资并购", "importance": 3},
        ]})
        out = llm.summarize(self.cfg, self.items, 26, UTC)
        self.assertEqual(out["overview"], "概览")
        self.assertEqual(out["items"][0]["title_cn"], "标题二")          # 按重要性排序
        self.assertEqual(out["items"][0]["item"].url, "https://example.com/2")

    def test_hallucinated_and_duplicate_ids_dropped(self):
        self._patch({"overview": "", "items": [
            {"id": 99, "title_cn": "越界", "comment": "", "tag": "", "importance": 5},
            {"id": 1, "title_cn": "正常", "comment": "", "tag": "", "importance": 4},
            {"id": 1, "title_cn": "重复", "comment": "", "tag": "", "importance": 4},
            {"id": "x", "title_cn": "非数字", "comment": "", "tag": "", "importance": 1},
        ]})
        out = llm.summarize(self.cfg, self.items, 26, UTC)
        self.assertEqual(len(out["items"]), 1)
        self.assertEqual(out["items"][0]["title_cn"], "正常")

    def test_empty_result_raises(self):
        self._patch({"overview": "", "items": []})
        with self.assertRaises(llm.LLMError):
            llm.summarize(self.cfg, self.items, 26, UTC)

    def test_respects_max_items(self):
        cfg = Config({"FEISHU_WEBHOOK": "x", "LLM_API_KEY": "k", "MAX_ITEMS": "2"})
        self._patch({"overview": "", "items": [
            {"id": i, "title_cn": "T%d" % i, "comment": "c", "tag": "行业观察", "importance": i}
            for i in (1, 2, 3)
        ]})
        self.assertEqual(len(llm.summarize(cfg, self.items, 26, UTC)["items"]), 2)


class _FakeCollection:
    def __init__(self, items):
        self.items = items
        self.errors = {}
        self.total_seen = 123
        self.window_start = dt.datetime(2026, 7, 24, 7, 30, tzinfo=UTC)
        self.window_end = dt.datetime(2026, 7, 25, 9, 30, tzinfo=UTC)


class TestRender(unittest.TestCase):
    def setUp(self):
        self.cfg = Config({"FEISHU_WEBHOOK": "x", "LLM_API_KEY": "k"})
        self.items = _fake_items(2)
        self.coll = _FakeCollection(self.items)
        self.now = dt.datetime(2026, 7, 25, 9, 30, tzinfo=self.cfg.tz())

    def _summary(self):
        return {"overview": "今天的主线是模型发布。", "items": [
            {"item": self.items[0], "title_cn": "标题*带*特殊字符",
             "comment": "点评内容", "tag": "模型发布", "importance": 5},
            {"item": self.items[1], "title_cn": "第二条",
             "comment": "点评内容", "tag": "融资并购", "importance": 3},
        ]}

    def test_card_shape(self):
        card = render.build_card(self.cfg, self._summary(), self.coll, self.now)
        self.assertIn("header", card)
        self.assertIn("elements", card)
        blob = json.dumps(card, ensure_ascii=False)
        self.assertIn("https://example.com/1", blob)     # 用的是本地链接
        self.assertIn("今日速览", blob)
        self.assertLess(len(blob.encode("utf-8")), 30000)  # 飞书卡片体积上限

    def test_markdown_chars_escaped(self):
        blob = json.dumps(render.build_card(self.cfg, self._summary(), self.coll, self.now),
                          ensure_ascii=False)
        self.assertIn("标题＊带＊特殊字符", blob)

    def test_date_label_is_yesterday(self):
        card = render.build_card(self.cfg, self._summary(), self.coll, self.now)
        # 窗口起点是 07-24，标题上就该写 07-24 而不是运行当天的 07-25
        self.assertIn("07-24", card["header"]["title"]["content"])

    def test_plain_fallback_card(self):
        card = render.build_plain_card(self.cfg, self.coll, self.now)
        blob = json.dumps(card, ensure_ascii=False)
        self.assertIn("Headline 1", blob)
        self.assertIn("原始标题", blob)

    def test_empty_card(self):
        card = render.build_empty_card(self.cfg, _FakeCollection([]), self.now)
        self.assertEqual(card["header"]["template"], "grey")

    def test_footer_lists_failed_sources(self):
        coll = _FakeCollection(self.items)
        coll.errors = {"WIRED AI": "timeout"}
        blob = json.dumps(render.build_card(self.cfg, self._summary(), coll, self.now),
                          ensure_ascii=False)
        self.assertIn("WIRED AI", blob)


class TestFeishuSign(unittest.TestCase):
    def test_sign_is_stable_base64(self):
        sig = feishu.gen_sign("secret", 1600000000)
        self.assertEqual(sig, feishu.gen_sign("secret", 1600000000))
        self.assertNotEqual(sig, feishu.gen_sign("secret", 1600000001))
        self.assertEqual(len(sig), 44)  # HMAC-SHA256 → 32 字节 → base64 44 字符


class TestConfig(unittest.TestCase):
    def test_overrides_and_defaults(self):
        cfg = Config({"MAX_ITEMS": "3", "LLM_ENABLED": "false"})
        self.assertEqual(cfg.max_items, 3)
        self.assertFalse(cfg.llm_enabled)
        self.assertEqual(cfg.lookback_hours, 26)

    def test_validate_reports_missing_webhook(self):
        problems = Config({"FEISHU_WEBHOOK": ""}).validate()
        self.assertTrue(any("FEISHU_WEBHOOK" in p for p in problems))

    def test_validate_rejects_wrong_host(self):
        problems = Config({"FEISHU_WEBHOOK": "https://evil.example.com/hook"}).validate()
        self.assertTrue(any("不像飞书机器人地址" in p for p in problems))

    def test_no_llm_needed_when_disabled(self):
        cfg = Config({
            "FEISHU_WEBHOOK": "https://open.feishu.cn/open-apis/bot/v2/hook/abc",
            "LLM_ENABLED": "false",
        })
        self.assertEqual(cfg.validate(), [])

    def test_disable_sources_filtering(self):
        cfg = Config({"DISABLE_SOURCES": "Hacker News, WIRED AI"})
        names = {f[0] for f in sources.active_feeds(cfg)}
        self.assertNotIn("Hacker News", names)
        self.assertNotIn("WIRED AI", names)
        self.assertIn("OpenAI", names)

    def test_extra_feeds_added(self):
        cfg = Config({"EXTRA_FEEDS": "机器之心|https://example.com/feed"})
        self.assertIn("机器之心", {f[0] for f in sources.active_feeds(cfg)})


if __name__ == "__main__":
    unittest.main(verbosity=2)
