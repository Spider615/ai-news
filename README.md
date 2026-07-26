# 全球 AI 日报 · 飞书推送

每天早上 9:30 往飞书群里推一条卡片消息，内容是前一天全球 AI 圈的重要新闻：
15 个源抓取 → 时间窗筛选 → 去重 → 大模型挑选排序 → 翻译成中文并加一句点评。

推送目标支持多个群，`./run.sh --serve` 开个本地页面随时增删改，改完下一次推送就生效。

```
🌍 全球 AI 日报 · 07-24 周五
─────────────────────────────
📌 今日速览
Anthropic 发布 Opus 5 是昨天的主线，主打 token 成本大幅下降……

1️⃣ 🔥 Anthropic 发布 Opus 5，价格砍半
   性能接近 Fable 5 但 token 单价只有一半，主打推理成本而非能力跃迁。
   `🚀 模型发布` · The Decoder · 07-24 21:15 · 阅读原文
─────────────────────────────
扫描 2206 条 · 候选 31 条 · 生成于 09:30
```

**零第三方依赖**，只用 Python 标准库，不需要 venv、不需要 pip，装完不会因为
依赖升级而失效。支持 Python 3.9+（macOS 自带的 `/usr/bin/python3` 就能跑）。

---

## 快速开始

> ⚠️ **别把项目放在 `~/Desktop`、`~/Documents`、`~/Downloads` 里面。**
> 这三个目录受 macOS TCC 隐私保护，launchd 拉起来的进程读不了，定时任务会以
> `Operation not permitted` 静默失败 —— 退出码 78/126、日志一行不写、连飞书报错
> 通知都发不出来（Python 压根没启动）。放 `~/ai-news` 这类位置就没事。
> 终端里手动跑不受影响，因为终端本身有授权，所以这个坑只在定时任务上暴露。

```bash
cd ~/ai-news
./install.sh              # 安装定时任务（默认 09:30；./install.sh 8 15 就是 08:15）
./run.sh --serve          # 打开配置页面，把飞书群加进去
vim .env                  # 填 LLM_API_KEY
./run.sh --check          # 体检：配置 / 15 个新闻源 / 大模型连通性
./run.sh --test           # 往所有群发一条测试消息
./run.sh --dry-run        # 完整跑一遍（含大模型总结），但不发送
```

### 1. 配置飞书群（可以配多个）

```bash
./run.sh --serve          # 自动打开 http://127.0.0.1:8765
```

页面上能加/改/删 webhook、单独停用某个群、逐个点「测试」发条消息验证。改完关掉
就行 —— 配置写在 `state/webhooks.json`，每天的定时任务启动时读同一份文件，
**不用重启、不用重装 launchd，下一次推送就是新配置**。

日报会同时发到所有**启用**的群；某个群的机器人被删了只会跳过那一个，不影响其它群。

webhook 地址在：飞书群 → 右上角 **设置** → **群机器人** → **添加机器人** →
**自定义机器人** → 复制地址。安全设置建议选「自定义关键词」填 `AI`，省事；
如果选了「签名校验」，把密钥填到页面上的「签名密钥」（每个群可以不一样）。

其它用法：

```bash
./run.sh --serve --port 9000     # 换端口
./run.sh --serve --no-open       # 不自动开浏览器
./run.sh --serve --host 0.0.0.0  # 从别的机器访问（会打印一个带 token 的地址）
```

> 默认只监听 `127.0.0.1`，只有本机能访问。填 `--host 0.0.0.0` 时会强制要求令牌
>（启动时连局域网地址一起打印出来），因为这个页面读得到你的加签密钥。

**不想开页面也行**：把 `.env` 里的 `FEISHU_WEBHOOK` / `FEISHU_SECRET` 取消注释填上就行。
第一次打开配置页面时，`.env` 里那条会自动迁移进 `state/webhooks.json`，不会丢。

两者的优先级：**只要 `state/webhooks.json` 读得动就以它为准**，`.env` 里那两行不再生效。
所以在页面上把群全删光 = 谁都不推，`.env` 里的旧地址不会偷偷复活。
只有这个文件不存在、或者内容坏了读不出来，才回落到 `.env`（这样配置文件写坏时
至少还能把报错通知发出来，不至于整天静默）。

### 2. 拿大模型 API Key

默认用豆包（火山方舟）：[console.volcengine.com/ark](https://console.volcengine.com/ark)
→ API Key 管理里创建，再到「开通管理」确认模型已开通，把模型 ID 填进 `LLM_MODEL`
（也可以填推理接入点 `ep-xxxxxxxx`）。

**模型 ID 会随代次下线**，报 `InvalidEndpointOrModel.NotFound` 就是这个原因。
当前能用哪些，拿自己的 Key 问接口最准：

```bash
curl -s https://ark.cn-beijing.volces.com/api/v3/models \
  -H "Authorization: Bearer $LLM_API_KEY" | python3 -m json.tool | grep '"id"'
```

**豆包 seed 2.x 默认开思维链**，这个任务上会多烧一万多 token、跑满 5 分钟撞上
`LLM_TIMEOUT` 降级成纯标题。`.env` 里 `LLM_THINKING=disabled` 关掉，20 秒出结果，
实测摘要质量没有下降。非豆包接口留空这项，免得对方不认这个字段。

接口走的是 OpenAI 兼容格式，换别家只改三行：

| 厂商 | `LLM_BASE_URL` | `LLM_MODEL` 示例 |
|---|---|---|
| 豆包（默认） | `https://ark.cn-beijing.volces.com/api/v3` | `doubao-seed-2-1-pro-260628` |
| DeepSeek | `https://api.deepseek.com/v1` | `deepseek-chat` |
| Kimi | `https://api.moonshot.cn/v1` | `kimi-k2-0905-preview` |
| 通义千问 | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-plus` |

每天一次调用，输入约 1.5 万 token、输出约 1500 token，豆包大概**几分钱**。

不想用大模型也行：`LLM_ENABLED=false`，会退化成按来源分组的英文标题列表。

---

## 命令

| 命令 | 作用 |
|---|---|
| `./run.sh` | 正常跑一次并推送（launchd 每天调的就是这个） |
| `./run.sh --serve` | 打开配置页面，增删改飞书群 |
| `./run.sh --dry-run` | 抓取 + 总结，打印结果但不发送 |
| `./run.sh --check` | 体检：配置、逐个源的连通性和最新时间、大模型连通性 |
| `./run.sh --test` | 给每个启用的群发一条测试消息，逐个报结果 |
| `./run.sh --hours 48` | 临时改回溯窗口（补昨天漏掉的） |
| `./run.sh --no-llm` | 跳过大模型 |
| `./run.sh -v` | 调试日志 |
| `python3 tests/test_ainews.py` | 逻辑自测（37 项） |
| `python3 tests/test_wire.py` | 协议自测（13 项，起本地 mock server） |
| `python3 tests/test_webui.py` | 多 webhook + 配置页面自测（58 项） |

定时任务管理：

```bash
launchctl kickstart -p gui/$UID/com.ainews.daily   # 立刻触发一次真实推送
launchctl print gui/$UID/com.ainews.daily | head   # 看状态和上次退出码
tail -f logs/ainews.log                            # 看日志
./uninstall.sh                                     # 卸载定时任务
```

---

## 工作原理

```
15 个 RSS 源  ──并发抓取──▶  时间窗（默认过去 26h）
                                   │
                          关键词粗筛（只对社区源）
                                   │
                    去重：URL 归一化 + 标题归一化 + 历史推送记录
                                   │
                          按 tier 取权威源，最多 90 条候选
                                   │
                     大模型：去重 / 排序 / 挑 10 条 / 中文摘要
                                   │
                              飞书卡片
```

几个刻意的设计：

- **大模型只返回编号，不返回链接。** 标题、URL、来源、时间一律用本地抓到的原始
  数据渲染，模型编不出假链接。
- **回溯 26 小时而不是 24。** 给「昨天没跑成功」留 2 小时缓冲；重复的部分由
  `state/seen.json`（保留 7 天）挡掉，不会推第二次。
- **大模型挂了会降级**，推纯标题列表而不是整天不推。抓取失败的源会显示在卡片
  底部，不影响其它源。
- **多个群互不影响。** 逐个发，某个群的机器人被删了、密钥改了、地址填错了，只跳过
  那一个，日志和退出码（1）会写清楚是哪个；全都失败才算这次推送失败。
  代价是：`state/seen.json` 是全局的，失败的那个群补不回当天这批（不这么做的话，
  时间窗重叠的部分会在所有群里重复推一遍）。想补就临时加大 `--hours` 重跑。
- **运行报错会往飞书发一条报错消息**，不会静默失败。
- **自动挑 Python 解释器。** 逐个候选试，验证 `pyexpat` 能用才采用 —— Homebrew 的
  Python 在 macOS 大版本升级后经常出现 XML 模块链接失效。

### 新闻源

一手：OpenAI、Google DeepMind、Google AI、Hugging Face、NVIDIA、MIT News
主流媒体：TechCrunch、The Verge、VentureBeat、MIT Tech Review、WIRED、Ars Technica、The Decoder
社区：Hacker News（150+ 分且命中 AI 关键词）、Simon Willison

增删改都在 `ainews/sources.py`；也可以不改代码，用 `.env` 里的
`DISABLE_SOURCES` / `EXTRA_FEEDS`。

---

## Mac mini 上的注意事项

**9:30 必须是醒着的。** launchd 的 `StartCalendarInterval` 在睡眠时不会触发，
要等唤醒后才补跑。让 Mac mini 每天定时醒来：

```bash
sudo pmset repeat wakeorpoweron MTWRFSU 09:25:00
pmset -g sched                                    # 确认
```

顺便建议关掉自动睡眠：`sudo pmset -a sleep 0`（Mac mini 常插电，无所谓）。

**唤醒后网络可能没就绪**，`run.sh` 会先等飞书域名连通（最多 5 分钟）再开跑。

---

## 排错

**推送没来**

```bash
tail -50 logs/ainews.log
cat logs/launchd.err.log
launchctl print gui/$UID/com.ainews.daily | grep -E "state|last exit"
```

`last exit code = 78`（或 126）**且日志一个字都没有** —— 不是代码的问题，是 launchd
根本没能把脚本跑起来。八成是项目放在了 `~/Desktop`/`~/Documents`/`~/Downloads`
里，见文档开头那条警告，挪出来重跑 `./install.sh` 即可。手动 `./run.sh` 能跑通、
定时任务不行，就是这个特征。

**`ModuleNotFoundError: No module named 'expat'`**

Homebrew 的 Python 坏了（macOS 升级后 `pyexpat` 链接的系统 libexpat 不兼容）。
`run.sh` 会自动跳过它换用系统 Python，所以不影响运行。想修好的话：

```bash
brew reinstall python@3.14
```

**日报退化成了纯英文标题列表** — 大模型那一步失败了，`grep LLM logs/ainews.log` 看原因。
两个常见的：模型 ID 已下线（`InvalidEndpointOrModel.NotFound`，去控制台换新的）；
思维链太长超时（`read operation timed out`，设 `LLM_THINKING=disabled`）。

**飞书返回 19021 sign match fail** — 配了签名密钥但机器人没开签名校验，或者反过来。
两边保持一致（每个群的密钥是各自独立的，`./run.sh --serve` 里逐个核对）。

**只有某一个群没收到** — 其它群不受影响是设计如此。`grep 飞书推送失败 logs/ainews.log`
看是哪个群、什么原因，或者 `./run.sh --test` 逐个发一遍看谁红了。

**某个源一直失败** — `./run.sh --check` 看是哪个，长期挂掉就从
`ainews/sources.py` 删掉，或 `.env` 里 `DISABLE_SOURCES=源名`。

**新闻条数太少** — 加大 `LOOKBACK_HOURS`，或检查 `--check` 里失败的源。

---

## 目录结构

```
ai-news-feishu/
├── ainews/
│   ├── config.py     配置加载（.env + 环境变量 + webhooks.json）
│   ├── targets.py    多个飞书 webhook 的读写
│   ├── webui.py      本地配置页面（--serve，标准库 http.server）
│   ├── sources.py    新闻源清单 + AI 关键词过滤
│   ├── fetch.py      HTTP + RSS/Atom 解析（标准库实现）
│   ├── collect.py    并发抓取、时间窗、去重
│   ├── store.py      已推送记录，防重复
│   ├── llm.py        OpenAI 兼容接口调用
│   ├── render.py     飞书卡片渲染
│   ├── feishu.py     webhook 发送 + 加签（多目标）
│   └── cli.py        命令行入口
├── tests/            108 项自测，不联网、不需要 Key
├── run.sh            launchd 调用的入口（挑解释器 + 等网络）
├── install.sh        安装定时任务
├── uninstall.sh      卸载
├── config.example.env
├── .env                  你的配置（不要提交到 git）
├── state/webhooks.json   飞书群清单（配置页面维护，含密钥，权限 0600）
├── state/seen.json       已推送记录
└── logs/                 运行日志
```
