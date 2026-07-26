# -*- coding: utf-8 -*-
"""飞书自定义机器人 webhook 发送。"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import time
import urllib.request

log = logging.getLogger("ainews.feishu")


def gen_sign(secret: str, timestamp: int) -> str:
    """飞书加签：以 "{timestamp}\\n{secret}" 为密钥，对空串做 HMAC-SHA256 再 base64。"""
    string_to_sign = "%s\n%s" % (timestamp, secret)
    digest = hmac.new(
        string_to_sign.encode("utf-8"), digestmod=hashlib.sha256
    ).digest()
    return base64.b64encode(digest).decode("utf-8")


class FeishuError(RuntimeError):
    pass


def _post(webhook: str, payload: dict, timeout: int = 20) -> dict:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        webhook,
        data=body,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def send_one(webhook: str, secret: str, payload: dict, retries: int = 2,
             timeout: int = 20) -> dict:
    """发给单个 webhook，带重试。失败抛 FeishuError。"""
    if not webhook:
        raise FeishuError("webhook 地址为空")
    if secret:
        ts = int(time.time())
        payload = dict(payload, timestamp=str(ts), sign=gen_sign(secret, ts))

    last = None
    for attempt in range(retries + 1):
        try:
            data = _post(webhook, payload, timeout)
            # 新版返回 {"code":0,...}，旧版返回 {"StatusCode":0,...}
            code = data.get("code", data.get("StatusCode", 0))
            if code in (0, None):
                return data
            raise FeishuError("飞书返回错误 code=%s msg=%s" % (code, data.get("msg") or data.get("StatusMessage")))
        except Exception as exc:  # noqa: BLE001
            last = exc
            log.warning("飞书推送第 %d 次失败：%s", attempt + 1, exc)
            if attempt < retries:
                time.sleep(2 * (attempt + 1))
    raise FeishuError("飞书推送失败：%s" % last)


def send_report(config, payload: dict, retries: int = 2) -> list:
    """发给所有启用的目标，返回 [(目标, 异常或 None), ...]。

    只要有一个成功就算这次推送成功 —— 三个群里有一个机器人被删了，不该让另外
    两个群也收不到日报。全挂了才抛异常，走 cli 里的报错通知那条路。
    """
    targets = config.enabled_targets()
    if not targets:
        raise FeishuError(
            "没有可用的飞书 webhook（跑 ./run.sh --serve 打开配置页面添加）")

    results = []
    for t in targets:
        try:
            send_one(t["url"], t.get("secret", ""), payload, retries)
            log.info("飞书推送成功：%s", t["name"])
            results.append((t, None))
        except Exception as exc:  # noqa: BLE001
            log.error("飞书推送失败：%s → %s", t["name"], exc)
            results.append((t, exc))

    failures = [(t, e) for t, e in results if e is not None]
    if len(failures) == len(results):
        raise FeishuError("%d 个 webhook 全部推送失败：%s" % (len(results), failures[0][1]))
    if failures:
        log.warning("%d/%d 个 webhook 推送失败：%s", len(failures), len(results),
                    "、".join(t["name"] for t, _ in failures))
    return results


def send(config, payload: dict, retries: int = 2) -> list:
    return send_report(config, payload, retries)


def send_card(config, card: dict) -> list:
    return send(config, {"msg_type": "interactive", "card": card})


def send_text(config, text: str) -> list:
    return send(config, {"msg_type": "text", "content": {"text": text}})
