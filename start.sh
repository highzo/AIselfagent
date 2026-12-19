#!/usr/bin/env bash
# AIselfagent launcher for Linux / macOS.
# Windows 用 start.bat；这里是给 Ubuntu / Debian / 树莓派 / RK3588 这类板子用的。
set -u

cd "$(dirname "$0")" || exit 1
mkdir -p logs
LOG="logs/launcher.log"
echo "==== $(date '+%F %T') ====" >>"$LOG"

PY=""

# 1) 项目自带的便携 Python（有就用，跨机器最省事）
for c in runtime/python/bin/python3 runtime/python/bin/python runtime/python/python3; do
  if [ -x "$c" ]; then PY="$c"; break; fi
done

# 2) 训练环境里的 python（我们自己的 venv，一定装了 torch）
if [ -z "$PY" ] && [ -x training/.venv/bin/python ]; then PY="training/.venv/bin/python"; fi

# 3) 系统的 python3
if [ -z "$PY" ]; then
  for c in python3 python; do
    if command -v "$c" >/dev/null 2>&1; then PY="$(command -v "$c")"; break; fi
  done
fi

if [ -z "$PY" ]; then
  cat <<'EOF'

  ============================================================
   没找到 Python 3.9+。

   装一个就行（Debian / Ubuntu / 银河麒麟 / 统信 都一样）：
       sudo apt update && sudo apt install -y python3

   或者把便携版 Python 放到 runtime/python/bin/python3 再运行本脚本。
  ============================================================

EOF
  exit 1
fi

if ! "$PY" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
  echo "这个 Python 版本太老（需要 3.9+）：$PY"
  "$PY" -V || true
  exit 1
fi

ARCH="$("$PY" -c 'import platform;print(platform.machine())' 2>/dev/null)"
echo "Using Python: $PY ($ARCH)"
echo "Using Python: $PY ($ARCH)" >>"$LOG"

# 板子上没有桌面环境时不要试图开浏览器
if [ "${AISELFAGENT_NO_BROWSER:-0}" != "1" ] && [ -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
  export AISELFAGENT_NO_BROWSER=1
fi

"$PY" run.py
RC=$?
if [ "$RC" -ne 0 ] && [ "$RC" -ne 130 ]; then
  echo
  echo "AIselfagent 退出了，退出码 $RC。日志在 logs/launcher.log 和 logs/crash-*.log"
  exit "$RC"
fi
exit 0
