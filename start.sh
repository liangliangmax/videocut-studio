#!/bin/bash
# 启动 VideoCut Studio（macOS/Linux）
#   ./start.sh              正常启动
#   ./start.sh --debug      诊断模式：输出存 ~/vcs-run.log，线程栈每 10 秒存 ~/vcs-debug.log
cd "$(dirname "$0")" || exit 1
args=()
debug=""
for a in "$@"; do
  if [ "$a" = "--debug" ]; then debug=1; else args+=("$a"); fi
done
if [ -n "$debug" ]; then
  export VCS_DEBUG=1
  echo "诊断模式：日志写 ~/vcs-run.log 与 ~/vcs-debug.log"
  .venv/bin/python -u -m vcs.ui.app "${args[@]}" 2>&1 | tee ~/vcs-run.log
else
  exec .venv/bin/python -u -m vcs.ui.app "${args[@]}"
fi
