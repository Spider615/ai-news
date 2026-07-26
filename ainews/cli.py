# -*- coding: utf-8 -*-
"""命令行入口。

  python3 -m ainews             # 正常跑一次（launchd 每天调用的就是这个）
  python3 -m ainews --dry-run   # 只抓取和总结，不发飞书
  python3 -m ainews --check     # 体检：配置、每个新闻源、大模型连通性
  python3 -m ainews --test      # 往飞书发一条测试消息
  python3 -m ainews --serve     # 打开配置页面，增删改 webhook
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
    if not config.targets:
        print("  推送目标  : （未配置，跑 ./run.sh --serve 加一个）")
    else:
        print("  推送目标  : %d 个，启用 %d 个" % (
            len(config.targets), len(config.enabled_targets())))
        for t in config.targets:
            # 中文名字宽度对不齐，就不硬凑列了
            print("    %s %s%s — %s" % (
                "·" if t.get("enabled", True) else "×",
                t["name"],
                "（加签）" if t.get("secret") else "",
                t["url"][:52] + ("…" if len(t["url"]) > 52 else "")))
    print("  大模型    : %s" % ("关闭（纯标题模式）" if not config.llm_enabled else
                                "%s @ %s" % (config.llm_model, config.llm_base_url)))
    print("  API Key   : %s" % ("已配置" if config.llm_api_key else "（未配置）"))
    print("  时间窗    : 过去 %d 小时 · 最多推 %d 条" % (config.lookback_hours, config.max_items))
    print("  时区      : %s（当前 %s）" % (
        config.timezone, dt.datetime.now(config.tz()).strftime("%Y-%m-%d %H:%M")))
    for w in config.target_warnings():
        if w not in problems:  # 还有别的群能用，这条只是警告
            print("  ⚠️  %s（这个群会发失败，其它群不受影响）" % w)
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
    """逐个目标发，一个失败不影响别的，最后汇总。"""
    now = dt.datetime.now(config.tz())
    targets = config.enabled_targets()
    failed = 0
    for t in targets:
        card = render.build_test_card(config, now, t["name"])
        try:
            feishu.send_one(t["url"], t.get("secret", ""),
                            {"msg_type": "interactive", "card": card}, retries=0)
            print("  ✅ %s" % t["name"])
        except Exception as exc:  # noqa: BLE001
            print("  ❌ %s → %s" % (t["name"], exc))
            failed += 1
    print("%d/%d 个群收到了测试消息" % (len(targets) - failed, len(targets)))
    return 1 if failed else 0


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

    results = feishu.send_card(config, card)

    # 已推送记录是全局的、不分目标，所以这里照记不误：不记的话时间窗重叠的那 2
    # 小时会在所有群里重复推一遍，为了照顾一个失败的群去骚扰其它群不划算。
    # 代价是失败的那个群这天补不回来，所以下面把它喊出来，退出码也给非零。
    for it in pushed:
        store.add(url_key(it.url))
    store.save()

    failed = [(t, e) for t, e in results if e is not None]
    if failed:
        for t, exc in failed:
            print("⚠️  「%s」没收到：%s" % (t["name"], exc))
        log.error("推送 %d 条，%d 个群没收到：%s", len(pushed), len(failed),
                  "、".join(t["name"] for t, _ in failed))
        return 1

    log.info("完成：推送 %d 条到 %d 个群", len(pushed), len(results))
    return 0


# ----------------------------------------------------------------------
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="ainews", description="每天把前一天的全球 AI 新闻推送到飞书")
    parser.add_argument("--dry-run", action="store_true", help="只抓取和总结，不发飞书")
    parser.add_argument("--check", action="store_true", help="体检：配置 / 新闻源 / 大模型")
    parser.add_argument("--test", action="store_true", help="发一条飞书测试消息")
    parser.add_argument("--serve", action="store_true", help="打开配置页面，增删改 webhook")
    parser.add_argument("--port", type=int, default=8765, help="配置页面端口（默认 8765）")
    parser.add_argument("--host", default="127.0.0.1",
                        help="配置页面监听地址（默认只监听本机；填 0.0.0.0 可从别的机器访问）")
    parser.add_argument("--no-open", action="store_true", help="启动配置页面时不自动开浏览器")
    parser.add_argument("--hours", type=int, default=None, help="回溯小时数（默认读配置）")
    parser.add_argument("--no-llm", action="store_true", help="跳过大模型，直接推标题")
    parser.add_argument("-v", "--verbose", action="store_true", help="输出调试日志")
    args = parser.parse_args(argv)

    setup_logging(args.verbose)
    config = Config()

    try:
        if args.serve:
            from .webui import serve

            return serve(host=args.host, port=args.port,
                         open_browser=not args.no_open, config=config)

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
        if config.notify_on_error and config.enabled_targets() and not args.dry_run:
            try:
                feishu.send_text(
                    config,
                    "⚠️ AI 日报生成失败\n%s: %s\n详见 logs/ainews.log" % (type(exc).__name__, exc),
                )
            except Exception:  # noqa: BLE001
                log.error("失败通知也没发出去")
        return 1
