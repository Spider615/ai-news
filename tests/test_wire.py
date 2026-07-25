# -*- coding: utf-8 -*-
"""协议层自测：python3 tests/test_wire.py

起一个本地 HTTP 服务器，验证发给大模型和飞书的请求确实长对了样子，
以及 308 重定向、重试、错误码这些只有真发请求才能暴露的问题。
"""
from __future__ import annotations

import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ainews import config as config_mod  # noqa: E402
from ainews import feishu, llm  # noqa: E402
from ainews.config import Config  # noqa: E402
from ainews.fetch import build_opener, http_get  # noqa: E402

config_mod.isolate_for_tests()  # 别让本机的 .env / 环境变量影响断言

STATE = {"requests": [], "script": []}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # 别把测试输出刷屏
        pass

    def _record(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        STATE["requests"].append({
            "path": self.path,
            "headers": dict(self.headers),
            "body": json.loads(body) if body else None,
        })

    def _respond(self):
        if STATE["script"]:
            status, payload = STATE["script"].pop(0)
        else:
            status, payload = 200, {"ok": True}
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        self._record()
        self._respond()

    def do_GET(self):
        if self.path == "/redirect-308":
            self.send_response(308)
            self.send_header("Location", "/final")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path == "/final":
            body = b"<rss><channel><item><title>ok</title></item></channel></rss>"
            self.send_response(200)
            self.send_header("Content-Type", "application/xml")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()


class WireTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.base = "http://127.0.0.1:%d" % cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        STATE["requests"].clear()
        STATE["script"].clear()

    def _cfg(self, **kw):
        base = {
            "FEISHU_WEBHOOK": self.base + "/hook",
            "LLM_BASE_URL": self.base,
            "LLM_API_KEY": "test-key",
            "LLM_MODEL": "doubao-test",
        }
        base.update(kw)
        return Config(base)

    # ---------------- 大模型 ----------------
    def test_llm_request_shape(self):
        STATE["script"] = [(200, {"choices": [{"message": {"content": "你好"}}]})]
        out = llm.chat(self._cfg(), [{"role": "user", "content": "hi"}])
        self.assertEqual(out, "你好")
        req = STATE["requests"][0]
        self.assertEqual(req["path"], "/chat/completions")
        self.assertEqual(req["headers"]["Authorization"], "Bearer test-key")
        self.assertEqual(req["body"]["model"], "doubao-test")
        self.assertEqual(req["body"]["messages"][0]["content"], "hi")
        self.assertNotIn("response_format", req["body"])  # 默认不开 JSON mode
        self.assertNotIn("thinking", req["body"])  # 没配就别发，别家接口不认这个字段

    def test_llm_thinking_flag(self):
        STATE["script"] = [(200, {"choices": [{"message": {"content": "ok"}}]})]
        llm.chat(self._cfg(LLM_THINKING="disabled"), [{"role": "user", "content": "hi"}])
        self.assertEqual(STATE["requests"][0]["body"]["thinking"], {"type": "disabled"})

    def test_llm_json_mode_flag(self):
        STATE["script"] = [(200, {"choices": [{"message": {"content": "{}"}}]})]
        llm.chat(self._cfg(LLM_JSON_MODE="true"), [{"role": "user", "content": "hi"}])
        self.assertEqual(STATE["requests"][0]["body"]["response_format"],
                         {"type": "json_object"})

    def test_llm_retries_then_succeeds(self):
        STATE["script"] = [
            (500, {"error": "boom"}),
            (200, {"choices": [{"message": {"content": "第二次好了"}}]}),
        ]
        self.assertEqual(llm.chat(self._cfg(), [{"role": "user", "content": "hi"}]),
                         "第二次好了")
        self.assertEqual(len(STATE["requests"]), 2)

    def test_llm_gives_up_after_three(self):
        STATE["script"] = [(500, {"error": "boom"})] * 3
        with self.assertRaises(llm.LLMError):
            llm.chat(self._cfg(), [{"role": "user", "content": "hi"}])
        self.assertEqual(len(STATE["requests"]), 3)

    def test_llm_empty_choices_raises(self):
        STATE["script"] = [(200, {"choices": []})] * 3
        with self.assertRaises(llm.LLMError):
            llm.chat(self._cfg(), [{"role": "user", "content": "hi"}])

    def test_llm_segmented_content(self):
        """有些网关把 content 返回成分段数组。"""
        STATE["script"] = [(200, {"choices": [
            {"message": {"content": [{"text": "前半"}, {"text": "后半"}]}}]})]
        self.assertEqual(llm.chat(self._cfg(), [{"role": "user", "content": "hi"}]),
                         "前半后半")

    # ---------------- 飞书 ----------------
    def test_send_card_payload(self):
        STATE["script"] = [(200, {"code": 0, "msg": "success"})]
        feishu.send_card(self._cfg(), {"header": {}, "elements": []})
        body = STATE["requests"][0]["body"]
        self.assertEqual(body["msg_type"], "interactive")
        self.assertIn("card", body)
        self.assertNotIn("sign", body)  # 没配 secret 就不该带签名

    def test_sign_attached_when_secret_set(self):
        STATE["script"] = [(200, {"code": 0})]
        feishu.send_card(self._cfg(FEISHU_SECRET="s3cret"), {"elements": []})
        body = STATE["requests"][0]["body"]
        self.assertIn("sign", body)
        self.assertIn("timestamp", body)

    def test_legacy_statuscode_response_accepted(self):
        STATE["script"] = [(200, {"StatusCode": 0, "StatusMessage": "success"})]
        feishu.send_card(self._cfg(), {"elements": []})  # 不该抛异常

    def test_business_error_code_raises(self):
        STATE["script"] = [(200, {"code": 19021, "msg": "sign match fail"})]
        with self.assertRaises(feishu.FeishuError):
            feishu.send(self._cfg(), {"msg_type": "text"}, retries=0)

    def test_send_text_payload(self):
        STATE["script"] = [(200, {"code": 0})]
        feishu.send_text(self._cfg(), "报错了")
        self.assertEqual(STATE["requests"][0]["body"]["content"]["text"], "报错了")

    # ---------------- 抓取 ----------------
    def test_follows_308_redirect(self):
        """Python 3.9 的 urllib 原生不认 308，VentureBeat 的源正好是 308。"""
        raw = http_get(self.base + "/redirect-308", timeout=5, opener=build_opener())
        self.assertIn(b"<item>", raw)


if __name__ == "__main__":
    unittest.main(verbosity=2)
