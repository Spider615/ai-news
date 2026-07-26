# -*- coding: utf-8 -*-
"""本地配置页面：增删改查飞书 webhook，随时生效。

    ./run.sh --serve                  # 打开 http://127.0.0.1:8765
    ./run.sh --serve --port 9000
    ./run.sh --serve --host 0.0.0.0   # 想从别的机器访问；会自动生成访问令牌

页面改的是 state/webhooks.json，每天的定时任务启动时读同一份文件，所以改完
不用重启、不用重装 launchd，下一次推送就是新配置。

跟项目其它部分一样只用标准库（http.server），不引第三方框架。
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import secrets
import threading
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import feishu, render
from . import targets as targets_mod
from .config import Config

log = logging.getLogger("ainews.webui")

_WRITE_LOCK = threading.Lock()
MAX_BODY = 256 * 1024


# ----------------------------------------------------------------------
class _Handler(BaseHTTPRequestHandler):
    server_version = "ainews"
    protocol_version = "HTTP/1.1"
    # socketserver 会拿它给连接 settimeout。不设的话，一个声明了 Content-Length
    # 却不发 body 的连接能把线程永久占住（ThreadingHTTPServer 每连接一线程）。
    timeout = 30

    def log_message(self, fmt, *args):  # 别把访问日志刷到 stdout
        log.debug("%s %s", self.address_string(), fmt % args)

    # -------------------------------------------------- 基础设施
    def _send(self, status: int, body: bytes, ctype: str):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        # 页面里全是自己的东西，顺手把外部请求也堵死。
        # frame-ancestors / form-action / base-uri 不从 default-src 兜底，得单列。
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'unsafe-inline'; "
                         "script-src 'unsafe-inline'; connect-src 'self'; "
                         "frame-ancestors 'none'; form-action 'none'; base-uri 'none'")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, payload: dict):
        self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _fail(self, status: int, message: str):
        self._json(status, {"ok": False, "error": message})

    def _read_body(self) -> bool:
        """先把请求体收干净再决定怎么回。

        keep-alive 下没读完的 body 会被当成下一个请求的开头，连接就串味了，
        所以早退（403/415/404）之前也得读，GET 带了 body 也一样要读掉。
        """
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            self.close_connection = True
            self._fail(413, "请求体不合法或太大")
            return False
        self._body = self.rfile.read(length) if length else b""
        return True

    def _read_json(self) -> dict:
        raw = getattr(self, "_body", b"")
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("请求体不是合法 JSON：%s" % exc)
        if not isinstance(data, dict):
            raise ValueError("请求体应该是一个 JSON 对象")
        return data

    # -------------------------------------------------- 访问控制
    def _guard(self, query: dict) -> str:
        """返回拒绝原因，空串表示放行。

        这个服务在浏览器能访问的端口上，且拿得到飞书密钥，所以：
        1) 校验 Host，挡 DNS rebinding（别的网站把域名解析到 127.0.0.1 来打本机服务）；
        2) 校验 Origin，挡跨站发过来的写请求；
        3) 绑到非本地地址时强制令牌。
        """
        srv = self.server
        if srv.token:
            given = self.headers.get("X-Ainews-Token") or (query.get("token") or [""])[0]
            if not secrets.compare_digest(str(given).encode("utf-8", "replace"),
                                          srv.token.encode("utf-8")):
                return "访问令牌不对，用启动时打印的那个带 ?token= 的地址打开"
        else:
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
            if host and host not in targets_mod.LOOPBACK_HOSTS:
                return "只接受来自本机的访问（Host: %s）" % host[:40]

        origin = self.headers.get("Origin")
        if origin:
            # 同源就是 Origin 的 host:port 等于 Host 头。不能拿「绑定地址」当白名单：
            # --host 0.0.0.0 时浏览器用的是局域网 IP，那样会把页面自己的写请求全挡掉。
            try:
                on = (urllib.parse.urlsplit(origin).netloc or "").lower()
            except ValueError:
                on = "?"
            if on != (self.headers.get("Host") or "").lower():
                return "跨站请求被拒绝（Origin: %s）" % origin[:60]
        return ""

    # -------------------------------------------------- 路由
    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")

    def do_PUT(self):
        self._route("PUT")

    def do_DELETE(self):
        self._route("DELETE")

    def _route(self, method: str):
        parts = urllib.parse.urlsplit(self.path)
        path = parts.path.rstrip("/") or "/"
        query = urllib.parse.parse_qs(parts.query)

        if not self._read_body():
            return

        denied = self._guard(query)
        if denied:
            log.warning("拒绝请求 %s %s：%s", method, path, denied)
            if path.startswith("/api/"):
                return self._fail(403, denied)
            return self._send(403, denied.encode("utf-8"), "text/plain; charset=utf-8")

        if method != "GET" and path.startswith("/api/"):
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip()
            if ctype != "application/json":
                # 顺带挡掉表单形式的跨站提交（那种发不出 application/json）
                return self._fail(415, "Content-Type 必须是 application/json")

        try:
            self._dispatch(method, path)
        except ValueError as exc:
            self._fail(400, str(exc))
        except Exception as exc:  # noqa: BLE001
            log.exception("处理 %s %s 出错", method, path)
            self._fail(500, "%s: %s" % (type(exc).__name__, exc))

    def _dispatch(self, method: str, path: str):
        if method == "GET" and path in ("/", "/index.html"):
            return self._send(200, PAGE.replace("__TOKEN__", self.server.token)
                              .encode("utf-8"), "text/html; charset=utf-8")
        if method == "GET" and path == "/api/state":
            return self._json(200, self._state())
        if method == "POST" and path == "/api/targets":
            return self._create()
        if path.startswith("/api/targets/"):
            rest = path[len("/api/targets/"):]
            if rest.endswith("/test"):
                if method != "POST":
                    return self._fail(405, "只支持 POST")
                return self._test(urllib.parse.unquote(rest[:-len("/test")]))
            tid = urllib.parse.unquote(rest)
            if method == "PUT":
                return self._update(tid)
            if method == "DELETE":
                return self._delete(tid)
            return self._fail(405, "不支持的方法 %s" % method)
        self._fail(404, "没有这个接口：%s" % path)

    # -------------------------------------------------- 业务
    def _state(self, extra: dict = None) -> dict:
        payload = {
            "ok": True,
            "targets": targets_mod.load(self.server.store_path),
            "file": str(self.server.store_path),
        }
        if extra:
            payload.update(extra)
        return payload

    def _clean_input(self, body: dict, base: dict = None) -> dict:
        base = dict(base or {})
        if "name" in body:
            base["name"] = str(body.get("name") or "").strip()[:40]
        if "url" in body:
            base["url"] = str(body.get("url") or "").strip()
        if "secret" in body:
            base["secret"] = str(body.get("secret") or "").strip()
        if "enabled" in body:
            base["enabled"] = bool(body.get("enabled"))
        return base

    def _create(self):
        body = self._read_json()
        item = self._clean_input(body, {"id": targets_mod.new_id(), "enabled": True})
        bad = targets_mod.check_url(item.get("url", ""))
        if bad:
            return self._fail(400, bad)
        with _WRITE_LOCK:
            items = targets_mod.load(self.server.store_path)
            if len(items) >= targets_mod.MAX_TARGETS:
                return self._fail(400, "最多 %d 个 webhook" % targets_mod.MAX_TARGETS)
            if any(t["url"] == item["url"] for t in items):
                return self._fail(400, "这个 webhook 已经加过了，会重复推送")
            if not item.get("name"):
                item["name"] = "群 %d" % (len(items) + 1)
            items.append(targets_mod.clean(item, len(items)))
            targets_mod.save(self.server.store_path, items)
        log.info("新增 webhook：%s", item["name"])
        self._json(200, self._state({"message": "已添加「%s」" % item["name"]}))

    def _update(self, tid: str):
        body = self._read_json()
        with _WRITE_LOCK:
            items = targets_mod.load(self.server.store_path)
            idx = next((i for i, t in enumerate(items) if t["id"] == tid), None)
            if idx is None:
                return self._fail(404, "这条配置不在了，刷新一下页面")
            merged = self._clean_input(body, items[idx])
            bad = targets_mod.check_url(merged.get("url", ""))
            if bad:
                return self._fail(400, bad)
            if any(t["url"] == merged["url"] for i, t in enumerate(items) if i != idx):
                return self._fail(400, "这个 webhook 已经加过了，会重复推送")
            items[idx] = targets_mod.clean(merged, idx)
            targets_mod.save(self.server.store_path, items)
        log.info("更新 webhook：%s", items[idx]["name"])
        self._json(200, self._state({"message": "已保存「%s」" % items[idx]["name"]}))

    def _delete(self, tid: str):
        with _WRITE_LOCK:
            items = targets_mod.load(self.server.store_path)
            keep = [t for t in items if t["id"] != tid]
            if len(keep) == len(items):
                return self._fail(404, "这条配置不在了，刷新一下页面")
            gone = next(t for t in items if t["id"] == tid)
            targets_mod.save(self.server.store_path, keep)
        log.info("删除 webhook：%s", gone["name"])
        self._json(200, self._state({"message": "已删除「%s」" % gone["name"]}))

    def _test(self, tid: str):
        target = next((t for t in targets_mod.load(self.server.store_path)
                       if t["id"] == tid), None)
        if target is None:
            return self._fail(404, "这条配置不在了，刷新一下页面")
        cfg = Config()
        card = render.build_test_card(cfg, dt.datetime.now(cfg.tz()), target["name"])
        try:
            # 页面上等结果，别重试三次让人干等
            feishu.send_one(target["url"], target.get("secret", ""),
                            {"msg_type": "interactive", "card": card}, retries=0)
        except Exception as exc:  # noqa: BLE001
            return self._json(200, {"ok": False,
                                    "error": "发送失败：%s" % exc})
        self._json(200, {"ok": True, "message": "已发到「%s」，去群里看看" % target["name"]})


# ----------------------------------------------------------------------
def _lan_ip() -> str:
    """绑 0.0.0.0 时顺手把局域网地址也打出来，省得用户自己去猜 IP。"""
    import socket

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))  # UDP，不会真的发包
        return sock.getsockname()[0]
    except OSError:
        return ""
    finally:
        sock.close()


def serve(host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True,
          store_path=None, config=None) -> int:
    from . import config as config_mod

    cfg = config or Config()
    store = store_path or config_mod.WEBHOOKS_FILE
    targets_mod.migrate_from_env(store, cfg.webhook, cfg.secret)

    is_local = host in targets_mod.LOOPBACK_HOSTS
    token = "" if is_local else secrets.token_urlsafe(16)

    try:
        httpd = ThreadingHTTPServer((host, port), _Handler)
    except OSError as exc:
        print("❌ 起不来：%s" % exc)
        print("   端口可能被占了，换一个：./run.sh --serve --port %d" % (port + 1))
        return 1

    httpd.store_path = store
    httpd.token = token
    httpd.daemon_threads = True

    port_no = httpd.server_address[1]
    suffix = ("?token=" + token) if token else ""
    hosts = [host] if host not in ("0.0.0.0", "::", "") else ["127.0.0.1", _lan_ip()]

    # stdout 被重定向时是块缓冲的，不 flush 的话地址要等退出才冒出来
    for h in [x for x in hosts if x]:
        print("配置页面已启动：http://%s:%d/%s" % (h, port_no, suffix), flush=True)
    print("配置文件：%s" % store, flush=True)
    if token:
        print("（绑定在 %s，从别的机器访问必须带上面的 token）" % host, flush=True)
    print("改完直接关掉就行，下一次定时推送会读新配置。Ctrl-C 退出。", flush=True)

    url = "http://%s:%d/%s" % (hosts[0], port_no, suffix)

    if open_browser and is_local:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已退出")
    finally:
        httpd.server_close()
    return 0


# ----------------------------------------------------------------------
PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>飞书推送目标 · AI 日报</title>
<style>
  :root {
    --bg:#f5f6f8; --card:#fff; --fg:#1b1d21; --dim:#6b7280; --line:#e3e6ea;
    --accent:#2563eb; --ok:#16a34a;
    --danger:#dc2626; --shadow:0 1px 2px rgba(16,24,40,.06),0 1px 3px rgba(16,24,40,.06);
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --bg:#16181d; --card:#1f2229; --fg:#e8eaed; --dim:#9aa3b2; --line:#2e323b;
      --accent:#60a5fa; --ok:#4ade80;
      --danger:#f87171; --shadow:none;
    }
  }
  * { box-sizing: border-box; }
  body {
    margin:0; padding:32px 16px 80px; background:var(--bg); color:var(--fg);
    font:15px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;
  }
  .wrap { max-width:760px; margin:0 auto; }
  h1 { font-size:22px; margin:0 0 4px; }
  .sub { color:var(--dim); font-size:13px; margin:0 0 20px; }
  .card {
    background:var(--card); border:1px solid var(--line); border-radius:12px;
    padding:14px 16px; margin-bottom:10px; box-shadow:var(--shadow);
  }
  .row { display:flex; align-items:center; gap:12px; }
  .grow { flex:1; min-width:0; }
  .name { font-weight:600; display:flex; align-items:center; gap:8px; }
  .dot { width:8px; height:8px; border-radius:50%; background:var(--ok); flex:none; }
  .dot.off { background:var(--dim); }
  .url {
    color:var(--dim); font-size:12.5px; font-family:ui-monospace,SFMono-Regular,Menlo,monospace;
    overflow:hidden; text-overflow:ellipsis; white-space:nowrap; margin-top:3px;
  }
  .tag {
    font-size:11px; padding:1px 7px; border-radius:999px; font-weight:400;
    border:1px solid var(--line); color:var(--dim);
  }
  button {
    font:inherit; font-size:13px; padding:6px 12px; border-radius:8px;
    border:1px solid var(--line); background:var(--card); color:var(--fg);
    cursor:pointer; white-space:nowrap;
  }
  button:hover:not(:disabled) { border-color:var(--accent); color:var(--accent); }
  button:disabled { opacity:.5; cursor:default; }
  button.primary { background:var(--accent); border-color:var(--accent); color:#fff; }
  button.primary:hover:not(:disabled) { opacity:.9; color:#fff; }
  button.link { border:none; background:none; color:var(--dim); padding:6px 4px; }
  button.link:hover { color:var(--danger); }
  button.add { width:100%; padding:12px; border-style:dashed; color:var(--dim); }
  form label { display:block; font-size:12.5px; color:var(--dim); margin:12px 0 4px; }
  form input[type=text] {
    width:100%; font:inherit; font-size:14px; padding:8px 10px; border-radius:8px;
    border:1px solid var(--line); background:var(--bg); color:var(--fg);
  }
  form input:focus { outline:2px solid var(--accent); outline-offset:-1px; }
  .hint { font-size:12px; color:var(--dim); margin-top:4px; }
  .check { display:flex; align-items:center; gap:7px; font-size:13.5px; margin-top:14px; }
  .actions { display:flex; gap:8px; margin-top:16px; align-items:center; }
  .switch { font-size:13px; color:var(--dim); display:flex; align-items:center; gap:6px; }
  #toast {
    position:fixed; left:50%; bottom:24px; transform:translateX(-50%);
    background:#1b1d21; color:#fff; padding:10px 18px; border-radius:10px;
    font-size:13.5px; opacity:0; transition:opacity .2s; pointer-events:none;
    max-width:88vw; box-shadow:0 6px 24px rgba(0,0,0,.25);
  }
  #toast.show { opacity:1; }
  #toast.bad { background:var(--danger); }
  .empty { color:var(--dim); text-align:center; padding:28px 0; font-size:14px; }
</style>
</head>
<body>
<div class="wrap">
  <h1>飞书推送目标</h1>
  <p class="sub">每天的日报会同时发到下面所有<b>启用</b>的群。</p>
  <div id="list"></div>
  <div id="formhost"></div>
  <button class="add" id="addbtn">＋ 添加 webhook</button>
</div>
<div id="toast"></div>
<script>
const TOKEN = new URLSearchParams(location.search).get('token') || '__TOKEN__';
let STATE = { targets: [] };
let editing = null;   // 目标 id，或 'new'，或 null

const $ = s => document.querySelector(s);
const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g,
  c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

function toast(msg, bad) {
  const el = $('#toast');
  el.textContent = msg;
  el.className = 'show' + (bad ? ' bad' : '');
  clearTimeout(el._t);
  el._t = setTimeout(() => { el.className = ''; }, bad ? 5200 : 2600);
}

async function api(method, path, body) {
  const headers = { 'Content-Type': 'application/json' };
  if (TOKEN) headers['X-Ainews-Token'] = TOKEN;
  let res, data;
  try {
    res = await fetch(path, { method, headers,
      body: body === undefined ? undefined : JSON.stringify(body) });
    data = await res.json();
  } catch (e) {
    throw new Error('连不上本地服务，是不是已经把 --serve 关掉了？');
  }
  if (!res.ok || data.ok === false) throw new Error(data.error || ('HTTP ' + res.status));
  return data;
}

function maskUrl(u) {
  const i = u.lastIndexOf('/');
  const tail = i < 0 ? u : u.slice(i + 1);
  if (tail.length < 12) return u;
  return (i < 0 ? '' : u.slice(0, i + 1)) + tail.slice(0, 5) + '……' + tail.slice(-4);
}

function apply(data) {
  STATE = data;
  render();
}

function render() {
  const list = $('#list');
  if (!STATE.targets.length && editing !== 'new') {
    list.innerHTML = '<div class="card empty">还没有配置任何 webhook，点下面加一个。</div>';
  } else {
    list.innerHTML = STATE.targets.map(rowHtml).join('');
  }
  $('#formhost').innerHTML = editing === 'new' ? formHtml(null) : '';
  $('#addbtn').style.display = editing ? 'none' : '';
  const f = $('#formhost form') || $('#list form');
  if (f) f.querySelector('input[name=url], input[name=name]').focus();
}

function rowHtml(t) {
  if (t.id === editing) return '<div class="card">' + formHtml(t) + '</div>';
  const tags = [];
  if (t.secret) tags.push('<span class="tag">已加签</span>');
  if (!t.enabled) tags.push('<span class="tag">已停用</span>');
  // 有表单开着的时候锁住其它行：这些按钮都会触发 render()，会把没保存的输入冲掉
  const lock = editing ? ' disabled' : '';
  return '<div class="card"><div class="row">' +
    '<div class="grow">' +
      '<div class="name"><span class="dot' + (t.enabled ? '' : ' off') + '"></span>' +
        esc(t.name) + tags.join('') + '</div>' +
      '<div class="url" title="' + esc(t.url) + '">' + esc(maskUrl(t.url)) + '</div>' +
    '</div>' +
    '<button data-act="test" data-id="' + esc(t.id) + '"' + lock + '>测试</button>' +
    '<button data-act="edit" data-id="' + esc(t.id) + '"' + lock + '>编辑</button>' +
    '<button data-act="toggle" data-id="' + esc(t.id) + '"' + lock + '>' +
      (t.enabled ? '停用' : '启用') + '</button>' +
    '<button class="link" data-act="del" data-id="' + esc(t.id) + '"' + lock + '>删除</button>' +
  '</div></div>';
}

function formHtml(t) {
  const isNew = !t;
  return '<form data-id="' + (isNew ? '' : esc(t.id)) + '">' +
    '<label>名称</label>' +
    '<input type="text" name="name" placeholder="研发群" value="' +
      esc(isNew ? '' : t.name) + '" maxlength="40">' +
    '<label>Webhook 地址</label>' +
    '<input type="text" name="url" spellcheck="false" ' +
      'placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/……" value="' +
      esc(isNew ? '' : t.url) + '">' +
    '<div class="hint">飞书群 → 设置 → 群机器人 → 添加机器人 → 自定义机器人 → 复制地址</div>' +
    '<label>签名密钥（可选）</label>' +
    '<input type="text" name="secret" spellcheck="false" ' +
      'placeholder="机器人安全设置选了「签名校验」才需要填" value="' +
      esc(isNew ? '' : t.secret) + '">' +
    '<label class="check"><input type="checkbox" name="enabled"' +
      (isNew || t.enabled ? ' checked' : '') + '> 启用（关掉就不给这个群发了）</label>' +
    '<div class="actions">' +
      '<button type="submit" class="primary">保存</button>' +
      '<button type="button" data-act="cancel">取消</button>' +
    '</div>' +
  '</form>';
}

document.addEventListener('click', async ev => {
  const btn = ev.target.closest('button');
  if (!btn) return;
  const id = btn.dataset.id;
  const act = btn.dataset.act;

  if (btn.id === 'addbtn') { editing = 'new'; return render(); }
  if (act === 'cancel') { editing = null; return render(); }
  if (act === 'edit') { editing = id; return render(); }

  if (act === 'test') {
    btn.disabled = true; btn.textContent = '发送中';
    try {
      const r = await api('POST', '/api/targets/' + id + '/test');
      toast(r.message);
    } catch (e) { toast(e.message, true); }
    btn.disabled = false; btn.textContent = '测试';
    return;
  }
  if (act === 'toggle') {
    const t = STATE.targets.find(x => x.id === id);
    try { apply(await api('PUT', '/api/targets/' + id, { enabled: !t.enabled })); }
    catch (e) { toast(e.message, true); }
    return;
  }
  if (act === 'del') {
    const t = STATE.targets.find(x => x.id === id);
    if (!confirm('删除「' + t.name + '」？以后不会再往这个群推送。')) return;
    try { editing = null; apply(await api('DELETE', '/api/targets/' + id)); toast('已删除'); }
    catch (e) { toast(e.message, true); }
  }
});

document.addEventListener('submit', async ev => {
  ev.preventDefault();
  const form = ev.target;
  // 走 form.elements：form.name 拿到的是 <form> 自己的 name 属性，不是那个输入框
  const el = form.elements;
  const body = {
    name: el.name.value.trim(),
    url: el.url.value.trim(),
    secret: el.secret.value.trim(),
    enabled: el.enabled.checked,
  };
  const btn = form.querySelector('button[type=submit]');
  btn.disabled = true;
  try {
    const id = form.dataset.id;
    const data = id ? await api('PUT', '/api/targets/' + id, body)
                    : await api('POST', '/api/targets', body);
    editing = null;
    apply(data);
    toast(data.message);
  } catch (e) {
    toast(e.message, true);
    btn.disabled = false;
  }
});

document.addEventListener('keydown', ev => {
  if (ev.key === 'Escape' && editing) { editing = null; render(); }
});

api('GET', '/api/state').then(apply).catch(e => toast(e.message, true));
</script>
</body>
</html>
"""
