# -*- coding: utf-8 -*-
"""配置加载。

优先级：真实环境变量 > 项目根目录的 .env 文件 > 代码里的默认值。
"""
from __future__ import annotations

import os
from pathlib import Path

from . import targets as targets_mod

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"
STATE_DIR = ROOT / "state"
LOG_DIR = ROOT / "logs"
# 多个飞书 webhook 存这里，由配置页面（ainews/webui.py）维护
WEBHOOKS_FILE = STATE_DIR / "webhooks.json"


ENV_KEYS = (
    "FEISHU_WEBHOOK", "FEISHU_SECRET",
    "LLM_ENABLED", "LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL",
    "LLM_TIMEOUT", "LLM_JSON_MODE", "LLM_TEMPERATURE", "LLM_THINKING",
    "LOOKBACK_HOURS", "MAX_ITEMS", "MAX_CANDIDATES",
    "FETCH_TIMEOUT", "FETCH_WORKERS", "DISABLE_SOURCES", "EXTRA_FEEDS",
    "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY",
    "TIMEZONE", "CARD_TITLE", "CARD_COLOR",
    "NOTIFY_WHEN_EMPTY", "NOTIFY_ON_ERROR", "DEDUPE_DAYS",
)


def isolate_for_tests():
    """让 Config 只认测试里显式传的 overrides。

    自测断言的是「没配就不该出现在请求里」这类默认行为，本机的 .env 和导出的
    环境变量会把它们顶掉，跑出来的结果就跟机器有关了。测试文件 import 完调一下。
    """
    global ENV_FILE, WEBHOOKS_FILE
    ENV_FILE = ROOT / ".env.does-not-exist"
    WEBHOOKS_FILE = STATE_DIR / "webhooks.does-not-exist.json"
    for key in ENV_KEYS:
        os.environ.pop(key, None)


def _load_env_file(path: Path) -> dict:
    """极简 .env 解析器，避免引入 python-dotenv。"""
    data = {}
    if not path.exists():
        return data
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key, val = key.strip(), val.strip()
        # 去掉成对引号
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            data[key] = val
    return data


class Config:
    def __init__(self, overrides: dict = None):
        file_env = _load_env_file(ENV_FILE)

        def get(key, default=""):
            if overrides and key in overrides and overrides[key] is not None:
                return str(overrides[key])
            # 真实环境变量优先，但空字符串视为未设置
            v = os.environ.get(key)
            if v:
                return v
            return file_env.get(key, default)

        def get_bool(key, default):
            v = get(key, "").strip().lower()
            if not v:
                return default
            return v in ("1", "true", "yes", "on", "y")

        def get_int(key, default):
            v = get(key, "").strip()
            try:
                return int(v)
            except (TypeError, ValueError):
                return default

        # ---- 飞书 ----
        self.webhook = get("FEISHU_WEBHOOK").strip()
        self.secret = get("FEISHU_SECRET").strip()

        # 推送目标：state/webhooks.json（配置页面维护）优先，没有才回落到 .env。
        # 测试里显式传了 FEISHU_WEBHOOK 就只认这一条，免得本机的文件干扰断言。
        if overrides and overrides.get("FEISHU_WEBHOOK") is not None:
            self.targets = targets_mod.env_target(self.webhook, self.secret)
        else:
            self.targets = targets_mod.resolve(
                WEBHOOKS_FILE, self.webhook, self.secret)

        # ---- 大模型（OpenAI 兼容接口，默认豆包/火山方舟）----
        self.llm_enabled = get_bool("LLM_ENABLED", True)
        self.llm_base_url = get(
            "LLM_BASE_URL", "https://ark.cn-beijing.volces.com/api/v3"
        ).rstrip("/")
        self.llm_api_key = get("LLM_API_KEY").strip()
        self.llm_model = get("LLM_MODEL", "doubao-seed-1-6-250615").strip()
        self.llm_timeout = get_int("LLM_TIMEOUT", 180)
        self.llm_json_mode = get_bool("LLM_JSON_MODE", False)
        self.llm_temperature = float(get("LLM_TEMPERATURE", "0.3") or 0.3)
        # 豆包 seed 2.x 默认开思维链，这个任务上会烧掉一万多 token、跑五分钟，
        # 填 disabled 关掉。留空则完全不发这个字段，免得别家接口不认。
        self.llm_thinking = get("LLM_THINKING").strip().lower()

        # ---- 抓取 ----
        self.lookback_hours = get_int("LOOKBACK_HOURS", 26)
        self.max_items = get_int("MAX_ITEMS", 10)
        self.max_candidates = get_int("MAX_CANDIDATES", 90)
        self.fetch_timeout = get_int("FETCH_TIMEOUT", 20)
        self.fetch_workers = get_int("FETCH_WORKERS", 8)
        self.disabled_sources = [
            s.strip() for s in get("DISABLE_SOURCES").split(",") if s.strip()
        ]
        self.extra_feeds = [
            s.strip() for s in get("EXTRA_FEEDS").split(",") if s.strip()
        ]
        self.proxy = get("HTTPS_PROXY") or get("HTTP_PROXY") or get("ALL_PROXY")

        # ---- 行为 ----
        self.timezone = get("TIMEZONE", "Asia/Shanghai")
        self.card_title = get("CARD_TITLE", "全球 AI 日报")
        self.card_color = get("CARD_COLOR", "blue")
        self.notify_when_empty = get_bool("NOTIFY_WHEN_EMPTY", True)
        self.notify_on_error = get_bool("NOTIFY_ON_ERROR", True)
        self.dedupe_days = get_int("DEDUPE_DAYS", 7)

    # ------------------------------------------------------------------
    def enabled_targets(self) -> list:
        return [t for t in self.targets if t.get("enabled", True)]

    def target_warnings(self) -> list:
        """地址有问题的启用目标。只是警告，不阻断整次推送。"""
        out = []
        for t in self.enabled_targets():
            bad = targets_mod.check_url(t["url"])
            if bad:
                out.append("「%s」%s" % (t["name"], bad))
        return out

    def validate(self, need_llm: bool = True) -> list:
        """返回问题列表，空列表表示配置可用。

        单个目标地址写错了不算致命：那一个发不出去就算了，不能因此让其它群
        整天收不到日报 —— 这跟 feishu.send 里「全挂了才算失败」是同一条原则。
        """
        problems = []
        enabled = self.enabled_targets()
        bad = self.target_warnings()
        if not self.targets:
            problems.append(
                "FEISHU_WEBHOOK 未配置（跑 ./run.sh --serve 打开配置页面添加，"
                "或直接填 .env；地址在飞书群 → 设置 → 群机器人 → 添加自定义机器人）"
            )
        elif not enabled:
            problems.append("配置了 %d 个 webhook，但全都被停用了" % len(self.targets))
        elif len(bad) == len(enabled):
            problems.extend(bad)

        if need_llm and self.llm_enabled:
            if not self.llm_api_key:
                problems.append("LLM_API_KEY 未配置（或设 LLM_ENABLED=false 走纯标题模式）")
            if not self.llm_model:
                problems.append("LLM_MODEL 未配置")
        return problems

    def tz(self):
        try:
            from zoneinfo import ZoneInfo

            return ZoneInfo(self.timezone)
        except Exception:
            import datetime as _dt

            return _dt.timezone(_dt.timedelta(hours=8))
