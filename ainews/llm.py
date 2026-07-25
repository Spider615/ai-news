# -*- coding: utf-8 -*-
"""调用大模型做去重、重要性排序、中文摘要。

走 OpenAI 兼容的 /chat/completions 接口，所以豆包(火山方舟)、DeepSeek、Kimi、
通义、以及任何自建网关都只要改 LLM_BASE_URL / LLM_MODEL / LLM_API_KEY 三项。

关键约定：模型只返回候选新闻的编号 id，不返回链接。标题、链接、来源、时间一律
用本地抓到的原始数据渲染，杜绝模型编造 URL。
"""
from __future__ import annotations

import json
import logging
import re
import urllib.request

log = logging.getLogger("ainews.llm")

SYSTEM_PROMPT = """你是一位资深 AI 行业分析师，为一位中国的 AI 产品从业者撰写每日简报。
你的读者时间紧张，只想知道"昨天全球 AI 圈真正值得关注的事"。
判断重要性的标准，从高到低：
1. 头部厂商的模型/产品发布与重大能力更新（OpenAI、Google、Anthropic、Meta、DeepSeek、阿里等）
2. 影响行业格局的资本与人事变动（大额融资、收购、核心团队变动）
3. 监管政策、安全事故、行业争议
4. 有实际工程价值的技术突破与开源项目
5. 落地案例、市场数据

要避免的：营销软文、内容空洞的观点评论、纯学术增量论文、与 AI 无关的科技新闻。"""

USER_TEMPLATE = """以下是过去 {hours} 小时抓取到的 {n} 条候选新闻（已按时间倒序）：

{items}

请完成：
1. 去重：同一件事被多家媒体报道时只保留一条，优先选信息最完整的那条。
2. 筛选排序：按上述重要性标准挑出最值得关注的 {k} 条（不足则少给，绝不凑数）。
3. 为每条写：
   - title_cn：中文标题，20-30 字，具体说清"谁做了什么"，禁止"某公司有新动作"这类空话
   - comment：一句话点评，40-70 字，讲清"发生了什么 + 为什么值得关注"，不要复述标题
   - tag：从这几个里选一个 —— 模型发布 / 产品更新 / 融资并购 / 政策监管 / 技术研究 / 开源生态 / 行业观察 / 安全风险
   - importance：1-5 的整数，5 表示"今天只看一条就看它"
4. overview：60-100 字的今日速览，概括当天最主要的一到两条主线。

严格只输出 JSON，不要 markdown 代码块，不要任何解释文字：
{{"overview": "...", "items": [{{"id": 3, "title_cn": "...", "comment": "...", "tag": "...", "importance": 5}}]}}

id 必须是上面候选列表中真实存在的编号。"""


class LLMError(RuntimeError):
    pass


def _post_json(url: str, payload: dict, headers: dict, timeout: int) -> dict:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _extract_json(text: str) -> dict:
    """模型有时会裹 ```json 或加前后缀，这里尽量抠出 JSON 对象。"""
    text = (text or "").strip()
    fence = re.search(r"```(?:json)?\s*(.+?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        return json.loads(text[start:end + 1])
    raise LLMError("模型返回的内容不是合法 JSON：%s" % text[:200])


def chat(config, messages: list, timeout: int = None) -> str:
    if not config.llm_api_key:
        raise LLMError("LLM_API_KEY 未配置")
    payload = {
        "model": config.llm_model,
        "messages": messages,
        "temperature": config.llm_temperature,
    }
    if config.llm_json_mode:
        payload["response_format"] = {"type": "json_object"}
    thinking = getattr(config, "llm_thinking", "")
    if thinking:
        payload["thinking"] = {"type": thinking}
    headers = {
        "Content-Type": "application/json",
        "Authorization": "Bearer %s" % config.llm_api_key,
    }
    url = "%s/chat/completions" % config.llm_base_url
    last = None
    for attempt in range(3):
        try:
            data = _post_json(url, payload, headers, timeout or config.llm_timeout)
            choices = data.get("choices") or []
            if not choices:
                raise LLMError("接口没有返回 choices：%s" % json.dumps(data)[:300])
            msg = choices[0].get("message") or {}
            content = msg.get("content")
            # 部分推理模型把正文放在 reasoning_content 之外的 content，空则回退
            if isinstance(content, list):  # 少数网关返回分段结构
                content = "".join(
                    p.get("text", "") for p in content if isinstance(p, dict)
                )
            if not content:
                raise LLMError("接口返回的 content 为空")
            return content
        except Exception as exc:  # noqa: BLE001
            last = exc
            detail = ""
            if hasattr(exc, "read"):
                try:
                    detail = exc.read().decode("utf-8", errors="replace")[:300]
                except Exception:
                    detail = ""
            log.warning("LLM 第 %d 次调用失败：%s %s", attempt + 1, exc, detail)
    raise LLMError("LLM 连续 3 次调用失败：%s" % last)


def summarize(config, items: list, hours: int, tz) -> dict:
    """返回 {"overview": str, "items": [{item, title_cn, comment, tag, importance}]}"""
    lines = []
    for idx, it in enumerate(items, 1):
        when = it.published.astimezone(tz).strftime("%m-%d %H:%M")
        line = "[%d] (%s, %s) %s" % (idx, it.source, when, it.title)
        if it.summary:
            line += "\n    摘要：%s" % it.summary[:220]
        lines.append(line)

    prompt = USER_TEMPLATE.format(
        hours=hours, n=len(items), k=config.max_items, items="\n".join(lines)
    )
    raw = chat(config, [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": prompt},
    ])
    data = _extract_json(raw)

    picked = []
    used = set()
    for entry in data.get("items", []):
        try:
            idx = int(entry.get("id"))
        except (TypeError, ValueError):
            continue
        if not (1 <= idx <= len(items)) or idx in used:
            continue
        used.add(idx)
        picked.append({
            "item": items[idx - 1],           # 链接/来源/时间以本地数据为准
            "title_cn": (entry.get("title_cn") or "").strip() or items[idx - 1].title,
            "comment": (entry.get("comment") or "").strip(),
            "tag": (entry.get("tag") or "行业观察").strip(),
            "importance": entry.get("importance") if isinstance(entry.get("importance"), int) else 3,
        })
    if not picked:
        raise LLMError("模型没有返回任何有效条目")

    picked.sort(key=lambda e: -e["importance"])
    return {
        "overview": (data.get("overview") or "").strip(),
        "items": picked[: config.max_items],
    }
