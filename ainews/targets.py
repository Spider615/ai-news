# -*- coding: utf-8 -*-
"""推送目标（可以有多个飞书 webhook）的读写。

存在 `state/webhooks.json`，配置页面（webui.py）和每天的定时任务读的是同一份
文件，所以页面上改完不用重启任何东西，下一次推送就用新配置。

`.env` 里原来的 `FEISHU_WEBHOOK` 仍然有效：文件不存在时它会被当成唯一一条目标，
第一次打开配置页面时自动迁移进文件（`migrate_from_env`）。
"""
from __future__ import annotations

import json
import logging
import os
import urllib.parse
import uuid

log = logging.getLogger("ainews.targets")

BOT_PREFIXES = (
    "https://open.feishu.cn/open-apis/bot/",
    "https://open.larksuite.com/open-apis/bot/",
)

# 本地地址放行，自测的 mock server 和自建中转要用
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

MAX_TARGETS = 50  # 纯粹防手滑，飞书那边一个机器人 100 条/分钟


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def check_url(url: str) -> str:
    """校验 webhook 地址，返回问题描述；空串表示可用。"""
    url = (url or "").strip()
    if not url:
        return "webhook 地址不能为空"
    if url.startswith(BOT_PREFIXES):
        return ""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return "webhook 地址解析不了：%s" % url[:60]
    if parts.scheme in ("http", "https") and (parts.hostname or "") in LOOPBACK_HOSTS:
        return ""
    return "看起来不像飞书机器人地址：%s" % url[:60]


def clean(raw: dict, index: int = 0) -> dict:
    """把任意来源的一条记录规整成标准形状，字段缺了就补默认值。"""
    return {
        "id": str(raw.get("id") or "").strip() or new_id(),
        "name": str(raw.get("name") or "").strip() or "群 %d" % (index + 1),
        "url": str(raw.get("url") or "").strip(),
        "secret": str(raw.get("secret") or "").strip(),
        "enabled": bool(raw.get("enabled", True)),
    }


# ----------------------------------------------------------------------
MISSING, BROKEN, OK = "missing", "broken", "ok"


def read(path):
    """读文件，返回 (状态, 目标列表)。

    这里绝不能抛异常：配置文件写坏了应该退化成 .env 那条，而不是让每天的定时
    任务整个挂掉。三种状态要分开，因为「文件根本没有」和「用户在页面上把目标
    全删了」是两码事 —— 后者必须表示「谁都不推」，否则删掉的群会被 .env 复活。
    """
    try:
        if not path.exists():
            return MISSING, []
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        log.warning("读取 %s 失败，回落到 .env：%s", path, exc)
        return BROKEN, []

    items = raw.get("targets") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        log.warning("%s 格式不对（targets 不是数组），回落到 .env", path)
        return BROKEN, []

    out, seen_ids = [], set()
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        t = clean(item, i)
        if not t["url"]:
            continue
        if t["id"] in seen_ids:
            # 手改文件时 id 撞了。这里必须给个稳定值：随机的话每次请求 load 出来
            # 的 id 都不一样，页面上这条就永远编辑不了、删不掉。
            t["id"] = "%s-%d" % (t["id"], i)
        seen_ids.add(t["id"])
        out.append(t)
    return OK, out


def load(path) -> list:
    """只要目标列表。文件不存在/坏了都返回 []。"""
    return read(path)[1]


def save(path, targets: list):
    """原子写。文件里有加签密钥，从创建那一刻就是 0600。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, "targets": [clean(t, i) for i, t in enumerate(targets)]}
    body = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    tmp = path.with_name("%s.%d.tmp" % (path.name, os.getpid()))
    # 先 write_text 再 chmod 会留一个 0644 的窗口，直接用 O_CREAT 带权限开
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(body)
    tmp.replace(path)


def resolve(path, env_webhook: str = "", env_secret: str = "") -> list:
    """定时任务用这个拿目标。

    文件读得动就以文件为准（哪怕是空的 —— 那是用户在页面上删光了，意思就是别推）；
    文件不存在或者读不动，才回落到 .env 里的那条。
    """
    status, found = read(path)
    if status == OK:
        return found
    return env_target(env_webhook, env_secret)


def env_target(env_webhook: str, env_secret: str = "") -> list:
    if not env_webhook or is_placeholder(env_webhook):
        return []
    return [{
        "id": "env",
        "name": "默认（来自 .env）",
        "url": env_webhook,
        "secret": env_secret or "",
        "enabled": True,
        "from_env": True,
    }]


def is_placeholder(url: str) -> bool:
    """config.example.env 里那条示例地址，install.sh 会原样拷进 .env。

    不认出来的话，第一次开配置页面就会把 xxxxxxxx 那条迁成一个「正常」目标，
    还会因此永久遮蔽 .env。
    """
    tail = (url or "").rstrip("/").rsplit("/", 1)[-1].lower()
    return bool(tail) and set(tail) <= set("x-")


def migrate_from_env(path, env_webhook: str, env_secret: str = "") -> bool:
    """文件还不存在但 .env 里有 webhook，就先落一份，免得打开页面是空的。"""
    if path.exists() or not env_webhook or is_placeholder(env_webhook):
        return False
    save(path, [{
        "id": new_id(),
        "name": "默认（原 .env 配置）",
        "url": env_webhook,
        "secret": env_secret or "",
        "enabled": True,
    }])
    log.info("已把 .env 里的 FEISHU_WEBHOOK 迁移到 %s", path)
    return True
