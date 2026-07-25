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


def send(config, payload: dict, retries: int = 2) -> dict:
    if not config.webhook:
        raise FeishuError("FEISHU_WEBHOOK 未配置")
    if config.secret:
        ts = int(time.time())
        payload = dict(payload, timestamp=str(ts), sign=gen_sign(config.secret, ts))

    last = None
    for attempt in range(retries + 1):
        try:
            data = _post(config.webhook, payload)
            # 新版返回 {"code":0,...}，旧版返回 {"StatusCode":0,...}
            code = data.get("code", data.get("StatusCode", 0))
            if code in (0, None):
                log.info("飞书推送成功")
                return data
            raise FeishuError("飞书返回错误 code=%s msg=%s" % (code, data.get("msg") or data.get("StatusMessage")))
        except Exception as exc:  # noqa: BLE001
            last = exc
            log.warning("飞书推送第 %d 次失败：%s", attempt + 1, exc)
            if attempt < retries:
                time.sleep(2 * (attempt + 1))
    raise FeishuError("飞书推送失败：%s" % last)


def send_card(config, card: dict) -> dict:
    return send(config, {"msg_type": "interactive", "card": card})


def send_text(config, text: str) -> dict:
    return send(config, {"msg_type": "text", "content": {"text": text}})
