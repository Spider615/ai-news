# -*- coding: utf-8 -*-
"""多 webhook + 配置页面自测：python3 tests/test_webui.py

不联网、不需要 Key。起两个本地服务器：一个假装是飞书，一个是真的配置页面服务，
验证增删改查、去重、越权拦截，以及「一个群挂了不能拖累别的群」。
"""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ainews import config as config_mod  # noqa: E402
from ainews import feishu  # noqa: E402
from ainews import targets as targets_mod  # noqa: E402
from ainews import webui  # noqa: E402
from ainews.config import Config  # noqa: E402

config_mod.isolate_for_tests()  # 别让本机的 .env / 环境变量影响断言

HITS = []  # 假飞书收到的请求


class FakeFeishu(BaseHTTPRequestHandler):
    """/ok 返回成功，/bad 返回业务错误码。"""

    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b"{}"
        HITS.append({"path": self.path, "body": json.loads(body)})
        payload = ({"code": 0, "msg": "success"} if self.path.startswith("/ok")
                   else {"code": 19021, "msg": "sign match fail"})
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def start(handler_cls):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:%d" % srv.server_address[1]


class FakeConfig:
    """只提供 feishu.send 需要的那一个方法。"""

    def __init__(self, targets):
        self.targets = targets

    def enabled_targets(self):
        return [t for t in self.targets if t.get("enabled", True)]


# ----------------------------------------------------------------------
class TargetsFileTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "webhooks.json"

    def tearDown(self):
        self.dir.cleanup()

    def test_missing_file_is_empty(self):
        self.assertEqual(targets_mod.load(self.path), [])

    def test_roundtrip(self):
        targets_mod.save(self.path, [
            {"id": "a1", "name": "研发群", "url": "https://open.feishu.cn/open-apis/bot/v2/hook/x",
             "secret": "s", "enabled": True},
        ])
        got = targets_mod.load(self.path)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["name"], "研发群")
        self.assertEqual(got[0]["secret"], "s")

    def test_file_is_not_world_readable(self):
        """里面存着加签密钥。"""
        targets_mod.save(self.path, [{"url": "https://open.feishu.cn/open-apis/bot/v2/hook/x"}])
        self.assertEqual(self.path.stat().st_mode & 0o077, 0)

    def test_corrupt_file_degrades_to_empty(self):
        """配置文件写坏了应该退化，而不是让每天的定时任务整个挂掉。"""
        self.path.write_text("{ 这不是 json", encoding="utf-8")
        self.assertEqual(targets_mod.load(self.path), [])

    def test_entries_without_url_dropped(self):
        self.path.write_text(json.dumps({"targets": [
            {"name": "空的"}, {"name": "好的", "url": "https://open.feishu.cn/open-apis/bot/v2/hook/y"},
        ]}), encoding="utf-8")
        got = targets_mod.load(self.path)
        self.assertEqual([t["name"] for t in got], ["好的"])

    def test_duplicate_ids_get_reassigned(self):
        self.path.write_text(json.dumps({"targets": [
            {"id": "same", "url": "https://open.feishu.cn/open-apis/bot/v2/hook/a"},
            {"id": "same", "url": "https://open.feishu.cn/open-apis/bot/v2/hook/b"},
        ]}), encoding="utf-8")
        ids = [t["id"] for t in targets_mod.load(self.path)]
        self.assertEqual(len(set(ids)), 2)

    def test_migrate_from_env_once(self):
        self.assertTrue(targets_mod.migrate_from_env(
            self.path, "https://open.feishu.cn/open-apis/bot/v2/hook/z", "sec"))
        self.assertEqual(len(targets_mod.load(self.path)), 1)
        # 第二次不该再写，否则用户删掉的目标会被 .env 复活
        self.assertFalse(targets_mod.migrate_from_env(
            self.path, "https://open.feishu.cn/open-apis/bot/v2/hook/z", "sec"))

    def test_empty_list_means_nobody_not_fallback_to_env(self):
        """在页面上把群删光 = 谁都不推，绝不能让 .env 里那条复活。"""
        targets_mod.save(self.path, [])
        self.assertEqual(targets_mod.read(self.path)[0], targets_mod.OK)
        self.assertEqual(
            targets_mod.resolve(self.path, "https://open.feishu.cn/open-apis/bot/v2/hook/e"),
            [])

    def test_broken_file_still_falls_back_to_env(self):
        """文件坏了跟「删光了」不一样，得回落，不然当天连报错通知都发不出去。"""
        self.path.write_text("{ 坏的", encoding="utf-8")
        self.assertEqual(targets_mod.read(self.path)[0], targets_mod.BROKEN)
        got = targets_mod.resolve(self.path, "https://open.feishu.cn/open-apis/bot/v2/hook/e")
        self.assertEqual(len(got), 1)

    def test_duplicate_ids_are_stable_across_loads(self):
        """id 每次 load 都变的话，页面上那条永远编辑不了、删不掉。"""
        self.path.write_text(json.dumps({"targets": [
            {"id": "same", "url": "https://open.feishu.cn/open-apis/bot/v2/hook/a"},
            {"id": "same", "url": "https://open.feishu.cn/open-apis/bot/v2/hook/b"},
        ]}), encoding="utf-8")
        first = [t["id"] for t in targets_mod.load(self.path)]
        second = [t["id"] for t in targets_mod.load(self.path)]
        self.assertEqual(first, second)
        self.assertEqual(len(set(first)), 2)

    def test_placeholder_webhook_not_migrated(self):
        """install.sh 把 config.example.env 拷成 .env，别把示例地址当成真目标。"""
        ph = "https://open.feishu.cn/open-apis/bot/v2/hook/xxxxxxxx-xxxx-xxxx"
        self.assertTrue(targets_mod.is_placeholder(ph))
        self.assertFalse(targets_mod.migrate_from_env(self.path, ph))
        self.assertFalse(self.path.exists())
        self.assertEqual(targets_mod.env_target(ph), [])

    def test_real_webhook_not_mistaken_for_placeholder(self):
        self.assertFalse(targets_mod.is_placeholder(
            "https://open.feishu.cn/open-apis/bot/v2/hook/deadbeef-0000-1111-2222-333344445555"))

    def test_file_wins_over_env(self):
        targets_mod.save(self.path, [{"name": "文件里的",
                                      "url": "https://open.feishu.cn/open-apis/bot/v2/hook/f"}])
        got = targets_mod.resolve(self.path, "https://open.feishu.cn/open-apis/bot/v2/hook/e")
        self.assertEqual([t["name"] for t in got], ["文件里的"])

    def test_env_used_when_file_missing(self):
        got = targets_mod.resolve(self.path, "https://open.feishu.cn/open-apis/bot/v2/hook/e", "s")
        self.assertEqual(len(got), 1)
        self.assertTrue(got[0]["from_env"])


class CheckUrlTest(unittest.TestCase):
    def test_accepts_feishu_and_lark(self):
        self.assertEqual(targets_mod.check_url("https://open.feishu.cn/open-apis/bot/v2/hook/x"), "")
        self.assertEqual(targets_mod.check_url("https://open.larksuite.com/open-apis/bot/v2/hook/x"), "")

    def test_rejects_empty_and_foreign(self):
        self.assertIn("不能为空", targets_mod.check_url(""))
        self.assertIn("不像飞书", targets_mod.check_url("https://evil.example.com/hook"))
        self.assertIn("不像飞书", targets_mod.check_url("随便打的字"))

    def test_allows_loopback_for_mocks(self):
        self.assertEqual(targets_mod.check_url("http://127.0.0.1:9/hook"), "")


class ConfigTargetsTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "webhooks.json"
        self._saved = config_mod.WEBHOOKS_FILE
        config_mod.WEBHOOKS_FILE = self.path

    def tearDown(self):
        config_mod.WEBHOOKS_FILE = self._saved
        self.dir.cleanup()

    def test_reads_targets_from_file(self):
        targets_mod.save(self.path, [
            {"name": "A", "url": "https://open.feishu.cn/open-apis/bot/v2/hook/a"},
            {"name": "B", "url": "https://open.feishu.cn/open-apis/bot/v2/hook/b", "enabled": False},
        ])
        cfg = Config({"LLM_ENABLED": "false"})
        self.assertEqual(len(cfg.targets), 2)
        self.assertEqual([t["name"] for t in cfg.enabled_targets()], ["A"])
        self.assertEqual(cfg.validate(), [])

    def test_all_disabled_is_a_problem(self):
        targets_mod.save(self.path, [
            {"name": "A", "url": "https://open.feishu.cn/open-apis/bot/v2/hook/a", "enabled": False},
        ])
        problems = Config({"LLM_ENABLED": "false"}).validate()
        self.assertTrue(any("全都被停用" in p for p in problems))

    def test_one_bad_url_does_not_block_the_good_ones(self):
        """一个群地址写错了，不该让当天所有群都收不到日报。"""
        targets_mod.save(self.path, [
            {"name": "好的", "url": "https://open.feishu.cn/open-apis/bot/v2/hook/a"},
            {"name": "写错的", "url": "https://evil.example.com/hook"},
        ])
        cfg = Config({"LLM_ENABLED": "false"})
        self.assertEqual(cfg.validate(), [])          # 不阻断
        self.assertEqual(len(cfg.target_warnings()), 1)  # 但要提醒

    def test_all_urls_bad_is_a_problem(self):
        targets_mod.save(self.path, [
            {"name": "写错的", "url": "https://evil.example.com/hook"},
        ])
        problems = Config({"LLM_ENABLED": "false"}).validate()
        self.assertTrue(any("不像飞书机器人地址" in p for p in problems))

    def test_explicit_override_ignores_file(self):
        """测试里显式传 FEISHU_WEBHOOK 时不该被本机文件干扰。"""
        targets_mod.save(self.path, [{"name": "A", "url": "https://open.feishu.cn/open-apis/bot/v2/hook/a"}])
        cfg = Config({"FEISHU_WEBHOOK": "https://open.feishu.cn/open-apis/bot/v2/hook/zzz"})
        self.assertEqual(len(cfg.targets), 1)
        self.assertTrue(cfg.targets[0]["url"].endswith("zzz"))


# ----------------------------------------------------------------------
class MultiSendTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv, cls.base = start(FakeFeishu)

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        HITS.clear()

    def _t(self, name, path, **kw):
        d = {"id": name, "name": name, "url": self.base + path, "secret": "", "enabled": True}
        d.update(kw)
        return d

    def test_sends_to_every_enabled_target(self):
        cfg = FakeConfig([self._t("一群", "/ok1"), self._t("二群", "/ok2")])
        feishu.send_card(cfg, {"elements": []})
        self.assertEqual(sorted(h["path"] for h in HITS), ["/ok1", "/ok2"])

    def test_disabled_target_skipped(self):
        cfg = FakeConfig([self._t("一群", "/ok1"), self._t("停用", "/ok2", enabled=False)])
        feishu.send_card(cfg, {"elements": []})
        self.assertEqual([h["path"] for h in HITS], ["/ok1"])

    def test_one_failure_does_not_block_the_others(self):
        cfg = FakeConfig([self._t("坏的", "/bad"), self._t("好的", "/ok")])
        feishu.send(cfg, {"msg_type": "text"}, retries=0)  # 不该抛
        self.assertIn("/ok", [h["path"] for h in HITS])

    def test_all_failed_raises(self):
        cfg = FakeConfig([self._t("坏的", "/bad"), self._t("也坏", "/bad2")])
        with self.assertRaises(feishu.FeishuError):
            feishu.send(cfg, {"msg_type": "text"}, retries=0)

    def test_no_target_raises(self):
        with self.assertRaises(feishu.FeishuError):
            feishu.send(FakeConfig([]), {"msg_type": "text"}, retries=0)

    def test_report_marks_which_target_failed(self):
        """cmd_run 靠这个返回值把「哪个群没收到」喊出来。"""
        cfg = FakeConfig([self._t("坏的", "/bad"), self._t("好的", "/ok")])
        results = feishu.send(cfg, {"msg_type": "text"}, retries=0)
        failed = [t["name"] for t, e in results if e is not None]
        self.assertEqual(failed, ["坏的"])

    def test_per_target_secret_used(self):
        cfg = FakeConfig([self._t("带签", "/ok1", secret="s3cret"), self._t("不带", "/ok2")])
        feishu.send_card(cfg, {"elements": []})
        signed = {h["path"]: ("sign" in h["body"]) for h in HITS}
        self.assertTrue(signed["/ok1"])
        self.assertFalse(signed["/ok2"])


# ----------------------------------------------------------------------
class WebApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.feishu_srv, cls.feishu_base = start(FakeFeishu)
        cls.srv, cls.base = start(webui._Handler)
        cls.srv.token = ""

    @classmethod
    def tearDownClass(cls):
        for s in (cls.srv, cls.feishu_srv):
            s.shutdown()
            s.server_close()

    def setUp(self):
        HITS.clear()
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.srv.store_path = Path(self.dir.name) / "webhooks.json"

    # -- 小工具 --
    def call(self, method, path, body=None, headers=None, ctype="application/json"):
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if method != "GET":
            req.add_header("Content-Type", ctype)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8")
            try:
                return exc.code, json.loads(raw)
            except json.JSONDecodeError:
                return exc.code, {"raw": raw}

    def add(self, name="研发群", path="/ok", **kw):
        body = {"name": name, "url": self.feishu_base + path, "enabled": True}
        body.update(kw)
        return self.call("POST", "/api/targets", body)

    # -- 页面 --
    def test_page_is_served(self):
        with urllib.request.urlopen(self.base + "/", timeout=10) as resp:
            html = resp.read().decode("utf-8")
        self.assertIn("飞书推送目标", html)
        self.assertNotIn("__TOKEN__", html)  # 占位符必须被替换掉

    # -- 增删改查 --
    def test_starts_empty(self):
        status, data = self.call("GET", "/api/state")
        self.assertEqual(status, 200)
        self.assertEqual(data["targets"], [])

    def test_create_then_list(self):
        status, data = self.add("研发群")
        self.assertEqual(status, 200)
        self.assertEqual([t["name"] for t in data["targets"]], ["研发群"])
        _, again = self.call("GET", "/api/state")
        self.assertEqual(len(again["targets"]), 1)

    def test_create_rejects_bad_url(self):
        status, data = self.call("POST", "/api/targets",
                                 {"name": "x", "url": "https://evil.example.com/h"})
        self.assertEqual(status, 400)
        self.assertIn("不像飞书", data["error"])

    def test_create_rejects_duplicate_url(self):
        self.add("一群")
        status, data = self.add("二群")  # 同一个 URL
        self.assertEqual(status, 400)
        self.assertIn("已经加过", data["error"])

    def test_multiple_targets_coexist(self):
        self.add("一群", "/ok1")
        _, data = self.add("二群", "/ok2")
        self.assertEqual(len(data["targets"]), 2)

    def test_update_name(self):
        _, data = self.add("旧名")
        tid = data["targets"][0]["id"]
        _, data = self.call("PUT", "/api/targets/" + tid, {"name": "新名"})
        self.assertEqual(data["targets"][0]["name"], "新名")

    def test_partial_update_keeps_secret(self):
        """页面上点「停用」只发 enabled，不该把密钥抹掉。"""
        _, data = self.add("群", secret="s3cret")
        tid = data["targets"][0]["id"]
        _, data = self.call("PUT", "/api/targets/" + tid, {"enabled": False})
        self.assertEqual(data["targets"][0]["secret"], "s3cret")
        self.assertFalse(data["targets"][0]["enabled"])

    def test_update_rejects_duplicate_url(self):
        self.add("一群", "/ok1")
        _, data = self.add("二群", "/ok2")
        tid = data["targets"][1]["id"]
        status, _ = self.call("PUT", "/api/targets/" + tid,
                              {"url": self.feishu_base + "/ok1"})
        self.assertEqual(status, 400)

    def test_update_unknown_id(self):
        status, _ = self.call("PUT", "/api/targets/nope", {"name": "x"})
        self.assertEqual(status, 404)

    def test_delete(self):
        _, data = self.add("要删的")
        tid = data["targets"][0]["id"]
        _, data = self.call("DELETE", "/api/targets/" + tid)
        self.assertEqual(data["targets"], [])

    def test_delete_unknown_id(self):
        status, _ = self.call("DELETE", "/api/targets/nope")
        self.assertEqual(status, 404)

    # -- 测试发送 --
    def test_test_button_sends_card(self):
        _, data = self.add("研发群", "/ok")
        tid = data["targets"][0]["id"]
        status, out = self.call("POST", "/api/targets/%s/test" % tid)
        self.assertEqual(status, 200)
        self.assertTrue(out["ok"], out)
        self.assertEqual(HITS[0]["body"]["msg_type"], "interactive")

    def test_test_button_reports_failure(self):
        _, data = self.add("坏的", "/bad")
        tid = data["targets"][0]["id"]
        _, out = self.call("POST", "/api/targets/%s/test" % tid)
        self.assertFalse(out["ok"])
        self.assertIn("19021", out["error"])

    # -- 拦截 --
    def test_rejects_form_content_type(self):
        """跨站表单只能发 form 类型；要求 application/json 就把它挡在门外。"""
        status, _ = self.call("POST", "/api/targets", {"url": "x"},
                              ctype="application/x-www-form-urlencoded")
        self.assertEqual(status, 415)

    def test_rejects_foreign_host_header(self):
        """DNS rebinding：别的域名解析到 127.0.0.1 来打本机服务。"""
        status, _ = self.call("GET", "/api/state", headers={"Host": "evil.example.com"})
        self.assertEqual(status, 403)

    def test_rejects_cross_site_origin(self):
        status, _ = self.call("POST", "/api/targets",
                              {"url": self.feishu_base + "/ok"},
                              headers={"Origin": "https://evil.example.com"})
        self.assertEqual(status, 403)

    def test_accepts_own_origin(self):
        status, _ = self.call("POST", "/api/targets",
                              {"name": "x", "url": self.feishu_base + "/ok"},
                              headers={"Origin": self.base})
        self.assertEqual(status, 200)

    def test_unknown_api_path(self):
        status, _ = self.call("GET", "/api/nope")
        self.assertEqual(status, 404)

    def test_security_headers_present(self):
        with urllib.request.urlopen(self.base + "/", timeout=10) as resp:
            headers = {k.lower(): v for k, v in resp.getheaders()}
        self.assertEqual(headers["x-frame-options"], "DENY")
        csp = headers["content-security-policy"]
        for directive in ("frame-ancestors 'none'", "form-action 'none'", "base-uri 'none'"):
            self.assertIn(directive, csp)  # 这三个不从 default-src 兜底

    def test_origin_with_wrong_port_rejected(self):
        """同一台机器上另一个端口的页面也算跨站。"""
        status, _ = self.call("POST", "/api/targets",
                              {"name": "x", "url": self.feishu_base + "/ok"},
                              headers={"Origin": "http://127.0.0.1:1"})
        self.assertEqual(status, 403)

    # -- 删光之后的语义 --
    def test_deleting_last_target_means_nobody(self):
        """页面上删光 ≠ 没配过：不能让 .env 里的旧群复活。"""
        _, data = self.add("唯一的群")
        tid = data["targets"][0]["id"]
        self.call("DELETE", "/api/targets/" + tid)
        self.assertEqual(
            targets_mod.resolve(self.srv.store_path,
                                "https://open.feishu.cn/open-apis/bot/v2/hook/env"),
            [])

    def test_empty_file_shows_empty_list(self):
        """删光之后页面就该是空的，而不是把 .env 那条显示出来。"""
        targets_mod.save(self.srv.store_path, [])
        _, data = self.call("GET", "/api/state")
        self.assertEqual(data["targets"], [])
        self.assertEqual(targets_mod.read(self.srv.store_path)[0], targets_mod.OK)

    def test_get_with_body_does_not_desync_keepalive(self):
        """GET 带 body 时那几个字节不读掉，会被当成下一个请求的开头。"""
        import http.client

        host, port = self.srv.server_address[0], self.srv.server_address[1]
        conn = http.client.HTTPConnection(host, port, timeout=10)
        conn.request("GET", "/api/state", body=b'{"junk":1}',
                     headers={"Content-Type": "application/json"})
        self.assertEqual(conn.getresponse().read() and 200, 200)
        conn.request("GET", "/api/state")   # 同一条连接上的第二个请求
        resp2 = conn.getresponse()
        self.assertEqual(resp2.status, 200)
        self.assertTrue(json.loads(resp2.read().decode("utf-8"))["ok"])
        conn.close()


class TokenTest(unittest.TestCase):
    """绑到非本机地址时必须带令牌。"""

    @classmethod
    def setUpClass(cls):
        cls.srv, cls.base = start(webui._Handler)
        cls.srv.token = "top-secret"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.srv.store_path = Path(self.dir.name) / "webhooks.json"

    def get(self, path, headers=None):
        req = urllib.request.Request(self.base + path, method="GET")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status
        except urllib.error.HTTPError as exc:
            exc.read()
            return exc.code

    def test_without_token_rejected(self):
        self.assertEqual(self.get("/api/state"), 403)

    def test_query_token_accepted(self):
        self.assertEqual(self.get("/api/state?token=top-secret"), 200)

    def test_header_token_accepted(self):
        self.assertEqual(self.get("/api/state", {"X-Ainews-Token": "top-secret"}), 200)

    def test_wrong_token_rejected(self):
        self.assertEqual(self.get("/api/state?token=guess"), 403)

    def test_lan_origin_can_write(self):
        """--host 0.0.0.0 时浏览器用局域网 IP 访问，写请求带的 Origin 就是那个 IP。

        以前拿「绑定地址」当白名单，这条会被自己的防跨站判成 403，页面只能读不能写。
        """
        import http.client

        fake_host = "192.168.1.5:%d" % self.srv.server_address[1]
        conn = http.client.HTTPConnection(*self.srv.server_address, timeout=10)
        conn.request("POST", "/api/targets",
                     body=json.dumps({"name": "局域网加的",
                                      "url": "https://open.feishu.cn/open-apis/bot/v2/hook/lan"}),
                     headers={"Host": fake_host,
                              "Origin": "http://" + fake_host,
                              "Content-Type": "application/json",
                              "X-Ainews-Token": "top-secret"})
        resp = conn.getresponse()
        body = json.loads(resp.read().decode("utf-8"))
        conn.close()
        self.assertEqual(resp.status, 200, body)
        self.assertEqual([t["name"] for t in body["targets"]], ["局域网加的"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
