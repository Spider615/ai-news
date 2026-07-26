#!/bin/bash
# launchd 每天调用的就是这个脚本。也可以手动执行：./run.sh --dry-run
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR" || exit 1
mkdir -p logs state

# ---------------------------------------------------------------------------
# 1. 挑一个标准库完好的 python3
#    （Homebrew 的 python 在 macOS 大版本升级后经常出现 pyexpat 链接失效，
#     一旦 XML 解析挂了 RSS 就全废，所以这里逐个试而不是写死路径）
# ---------------------------------------------------------------------------
pick_python() {
  local candidates=(
    "${AINEWS_PYTHON:-}"
    "/opt/homebrew/bin/python3"
    "/usr/local/bin/python3"
    "$(command -v python3 2>/dev/null || true)"
    "/usr/bin/python3"
  )
  local p
  for p in "${candidates[@]}"; do
    [ -n "$p" ] && [ -x "$p" ] || continue
    if "$p" -c "import sys,pyexpat,ssl,zoneinfo,xml.etree.ElementTree;sys.exit(0 if sys.version_info>=(3,9) else 1)" >/dev/null 2>&1; then
      echo "$p"
      return 0
    fi
  done
  return 1
}

PY="$(pick_python)"
if [ -z "$PY" ]; then
  echo "[$(date '+%F %T')] 找不到可用的 python3（需要 3.9+ 且 pyexpat 可用）" >&2
  exit 127
fi

# ---------------------------------------------------------------------------
# 2. 等网络就绪
#    Mac mini 从睡眠中被唤醒时，launchd 可能比 Wi-Fi/网线更早起来
#    （--serve 只是开本地配置页面，不联网也该能开，跳过这一步）
# ---------------------------------------------------------------------------
case " $* " in
  *" --serve "*) AINEWS_SKIP_NETWAIT=1 ;;
esac

if [ "${AINEWS_SKIP_NETWAIT:-0}" != "1" ]; then
  for _ in $(seq 1 30); do
    if /usr/bin/curl -sS --max-time 5 -o /dev/null "https://open.feishu.cn/" 2>/dev/null; then
      break
    fi
    sleep 10
  done
fi

# ---------------------------------------------------------------------------
# 3. 跑
# ---------------------------------------------------------------------------
echo "[$(date '+%F %T')] 使用 $PY ($("$PY" -V 2>&1))"
exec "$PY" -m ainews "$@"
