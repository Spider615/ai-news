#!/bin/bash
set -euo pipefail
LABEL="com.ainews.daily"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

launchctl bootout "gui/$UID/$LABEL" 2>/dev/null || true
rm -f "$PLIST"
echo "✅ 定时任务已卸载（代码、.env、日志都还在）"
