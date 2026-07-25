# -*- coding: utf-8 -*-
"""命令行入口。

  python3 -m ainews             # 正常跑一次（launchd 每天调用的就是这个）
  python3 -m ainews --dry-run   # 只抓取和总结，不发飞书
  python3 -m ainews --check     # 体检：配置、每个新闻源、大模型连通性
  python3 -m ainews --test      # 往飞书发一条测试消息
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import logging.handlers
import sys
import traceback

from . import feishu, llm, render
from .collect import collect
from .config import LOG_DIR, STATE_DIR, Config
from .fetch import build_opener, fetch_feed
from .sources import active_feeds
from .store import SeenStore, url_key

log = logging.getLogger("ainews")


def setup_logging(verbose: bool = False):
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")

    root = logging.getLogger("ainews")
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    root.handlers.clear()

    fh = logging.handlers.RotatingFileHandler(
        LOG_DIR / "ainews.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8"
    )
    fh.setFormatter(fmt)
    root.addHandler(fh)

    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    root.addHandler(sh)


# ----------------------------------------------------------------------
def cmd_check(config) -> int:
    print("== 配置 ==")
    problems = config.validate()
    print("  webhook   : %s" % (config.webhook[:52] + "…" if config.webhook else "（未配置）"))
    print("  加签      : %s" % ("已启用" if config.secret else "未启用"))
    print("  大模型    : %s" % ("关闭（纯标题模式）" if not config.llm_enabled else
                                "%s @ %s" % (config.llm_model, config.llm_base_url)))
    print("  API Key   : %s" % ("已配置" if config.llm_api_key else "（未配置）"))
    print("  时间窗    : 过去 %d 小时 · 最多推 %d 条" % (config.lookback_hours, config.max_items))
    print("  时区      : %s（当前 %s）" % (
        config.timezone, dt.datetime.now(config.tz()).strftime("%Y-%m-%d %H:%M")))
    if problems:
        for p in problems:
            print("  ⚠️  %s" % p)
    else:
        print("  ✅ 配置完整")

    print("\n== 新闻源连通性 ==")
    feeds = active_feeds(config)
    opener = build_opener(config.proxy)
    ok = 0
    for name, url, tier in feeds:
        _, items, err = fetch_feed(name, url, tier, config.fetch_timeout, opener)
        if err:
            print("  ❌ %-18s %s" % (name, err[:70]))
        else:
            newest = max((i.published for i in items if i.published), default=None)
            newest_s = newest.astimezone(config.tz()).strftime("%m-%d %H:%M") if newest else "无时间"
            print("  ✅ %-18s %3d 条，最新 %s" % (name, len(items), newest_s))
            ok += 1
    print("  ——  %d/%d 个源可用" % (ok, len(feeds)))

    if config.llm_enabled and config.llm_api_key:
        print("\n== 大模型连通性 ==")
        try:
            reply = llm.chat(config, [{"role": "user", "content": "只回复两个字：正常"}], timeout=60)
            print("  ✅ %s 返回：%s" % (config.llm_model, reply.strip()[:40]))
        except Exception as exc:  # noqa: BLE001
            print("  ❌ %s" % exc)
            problems.append("大模型调用失败")

    return 1 if problems or ok == 0 else 0


def cmd_test(config) -> int:
    now = dt.datetime.now(config.tz())
    feishu.send_card(config, {
        "config": {"wide_screen_mode": True},
        "header": {"template": "green",
                   "title": {"tag": "plain_text", "content": "✅ AI 日报 · 连通性测试"}},
        "elements": [
            {"tag": "div", "text": {"tag": "lark_md",
                                    "content": "如果你看到这条消息，说明 webhook 配置正确。\n"
                                               "正式日报会在每天 **09:30** 推送。"}},
            {"tag": "note", "elements": [{"tag": "plain_text",
                                          "content": "测试时间 %s" % now.strftime("%Y-%m-%d %H:%M:%S")}]},
        ],
    })
    print("✅ 测试消息已发送，去飞书群里看看")
    return 0


def preview(summary, collection, config):
    tz = config.tz()
    print("\n" + "=" * 66)
    if summary:
        print("【今日速览】%s\n" % summary.get("overview", ""))
        for i, e in enumerate(summary["items"], 1):
            it = e["item"]
            print("%2d. [%s|%s] %s" % (i, e["tag"], e.get("importance"), e["title_cn"]))
            print("    %s" % e["comment"])
            print("    %s · %s · %s" % (
                it.source, it.published.astimezone(tz).strftime("%m-%d %H:%M"), it.url))
    else:
        for i, it in enumerate(collection.items[:20], 1):
            print("%2d. [%s] %s\n    %s" % (i, it.source, it.title, it.url))
    print("=" * 66)


def cmd_run(config, args) -> int:
    now_local = dt.datetime.now(config.tz())
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    store = SeenStore(STATE_DIR / "seen.json", config.dedupe_days)

    collection = collect(config, seen_store=store, hours=args.hours)

    # ---- 一条都没有 ----
    if not collection.items:
        log.warning("时间窗内没有新闻")
        if args.dry_run:
            print("（时间窗内没有新闻）")
            return 0
        if config.notify_when_empty:
            feishu.send_card(config, render.build_empty_card(config, collection, now_local))
        return 0

    # ---- 大模型总结，失败则降级为纯标题 ----
    summary = None
    if config.llm_enabled and not args.no_llm:
        try:
            summary = llm.summarize(
                config, collection.items,
                args.hours or config.lookback_hours, config.tz())
            log.info("大模型筛出 %d 条", len(summary["items"]))
        except Exception as exc:  # noqa: BLE001
            log.error("大模型处理失败，降级为纯标题模式：%s", exc)

    if summary:
        card = render.build_card(config, summary, collection, now_local)
        pushed = [e["item"] for e in summary["items"]]
    else:
        card = render.build_plain_card(config, collection, now_local)
        pushed = collection.items[:20]

    if args.dry_run:
        preview(summary, collection, config)
        print("\n卡片 JSON（%d 字节）：" % len(json.dumps(card, ensure_ascii=False)))
        print(json.dumps(card, ensure_ascii=False, indent=2)[:2000])
        print("\n（--dry-run，未发送）")
        return 0

    feishu.send_card(config, card)
    for it in pushed:
        store.add(url_key(it.url))
    store.save()
    log.info("完成：推送 %d 条", len(pushed))
    return 0


# ----------------------------------------------------------------------
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="ainews", description="每天把前一天的全球 AI 新闻推送到飞书")
    parser.add_argument("--dry-run", action="store_true", help="只抓取和总结，不发飞书")
    parser.add_argument("--check", action="store_true", help="体检：配置 / 新闻源 / 大模型")
    parser.add_argument("--test", action="store_true", help="发一条飞书测试消息")
    parser.add_argument("--hours", type=int, default=None, help="回溯小时数（默认读配置）")
    parser.add_argument("--no-llm", action="store_true", help="跳过大模型，直接推标题")
    parser.add_argument("-v", "--verbose", action="store_true", help="输出调试日志")
    args = parser.parse_args(argv)

    setup_logging(args.verbose)
    config = Config()

    try:
        if args.check:
            return cmd_check(config)

        problems = config.validate(need_llm=not args.no_llm)
        if problems:
            for p in problems:
                log.error("配置问题：%s", p)
            print("\n先跑 `python3 -m ainews --check` 看看，或检查 .env 文件。")
            return 2

        if args.test:
            return cmd_test(config)

        return cmd_run(config, args)

    except Exception as exc:  # noqa: BLE001
        log.error("运行失败：%s\n%s", exc, traceback.format_exc())
        if config.notify_on_error and config.webhook and not args.dry_run:
            try:
                feishu.send_text(
                    config,
                    "⚠️ AI 日报生成失败\n%s: %s\n详见 logs/ainews.log" % (type(exc).__name__, exc),
                )
            except Exception:  # noqa: BLE001
                log.error("失败通知也没发出去")
        return 1
