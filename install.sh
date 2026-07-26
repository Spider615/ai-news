#!/bin/bash
# 安装 launchd 定时任务。用法：
#   ./install.sh          # 每天 09:30
#   ./install.sh 8 15     # 每天 08:15
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOUR="${1:-9}"
MINUTE="${2:-30}"
LABEL="com.ainews.daily"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

cd "$DIR"
mkdir -p logs state "$HOME/Library/LaunchAgents"
chmod +x run.sh uninstall.sh 2>/dev/null || true

# ---- .env ----
if [ ! -f .env ]; then
  cp config.example.env .env
  echo "✅ 已生成 .env（飞书群走 ./run.sh --serve 配，这里只需要填 LLM_API_KEY）"
fi

# ---- python 自检 ----
echo "== 检查 python =="
PY=""
for p in "${AINEWS_PYTHON:-}" /opt/homebrew/bin/python3 /usr/local/bin/python3 "$(command -v python3 || true)" /usr/bin/python3; do
  [ -n "$p" ] && [ -x "$p" ] || continue
  if "$p" -c "import sys,pyexpat,ssl,zoneinfo,xml.etree.ElementTree;sys.exit(0 if sys.version_info>=(3,9) else 1)" >/dev/null 2>&1; then
    PY="$p"; break
  else
    echo "   ⏭  跳过 $p（标准库不完整或版本过低）"
  fi
done
if [ -z "$PY" ]; then
  echo "❌ 没有找到可用的 python3（需要 3.9+ 且 pyexpat 正常）"
  echo
  echo "   常见原因和对策："
  echo "   1) 机器没装 Xcode 命令行工具 → /usr/bin/python3 只是个占位壳，跑不起来"
  echo "      修复：xcode-select --install"
  echo "   2) Homebrew 的 python 在 macOS 大版本升级后 pyexpat 链接失效"
  echo "      修复：brew reinstall python@3.14"
  echo "   3) 想指定解释器：AINEWS_PYTHON=/path/to/python3 ./install.sh"
  exit 1
fi
echo "   ✅ $PY ($("$PY" -V 2>&1))"

# ---- 写 plist ----
cat > "$PLIST" <<PLISTEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>/bin/bash</string>
        <string>$DIR/run.sh</string>
    </array>
    <key>WorkingDirectory</key>
    <string>$DIR</string>
    <key>StartCalendarInterval</key>
    <dict>
        <key>Hour</key><integer>$HOUR</integer>
        <key>Minute</key><integer>$MINUTE</integer>
    </dict>
    <key>StandardOutPath</key>
    <string>$DIR/logs/launchd.out.log</string>
    <key>StandardErrorPath</key>
    <string>$DIR/logs/launchd.err.log</string>
    <key>RunAtLoad</key>
    <false/>
    <key>ProcessType</key>
    <string>Background</string>
    <key>EnvironmentVariables</key>
    <dict>
        <key>LANG</key><string>en_US.UTF-8</string>
        <key>PYTHONIOENCODING</key><string>utf-8</string>
    </dict>
</dict>
</plist>
PLISTEOF

# ---- 加载 ----
launchctl bootout "gui/$UID/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$UID" "$PLIST"
launchctl enable "gui/$UID/$LABEL"

echo
echo "✅ 定时任务已安装：每天 $(printf '%02d:%02d' "$HOUR" "$MINUTE") 推送"
echo "   plist: $PLIST"
echo
echo "接下来："
echo "   1. ./run.sh --serve      # 打开配置页面，把飞书群加进去（可以加多个）"
echo "   2. 编辑 .env，填 LLM_API_KEY"
echo "   3. ./run.sh --check      # 体检"
echo "   4. ./run.sh --test       # 给每个群发条测试消息"
echo "   5. ./run.sh --dry-run    # 完整跑一遍但不发送"
echo
echo "想立刻触发一次真实推送： launchctl kickstart -p gui/$UID/$LABEL"
echo "查看任务状态：           launchctl print gui/$UID/$LABEL | head -20"
echo "卸载：                   ./uninstall.sh"
