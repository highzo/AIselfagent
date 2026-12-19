#!/usr/bin/env bash
# 这台机器能干什么 —— 装完 / 出问题先跑这个。
# 只读检查，不改任何东西。绿色 OK、黄色可选、红色不行。
set -u
cd "$(dirname "$0")" || exit 1

ok()   { printf '  \033[32mOK  \033[0m %s\n' "$*"; }
warn() { printf '  \033[33m可选\033[0m %s\n' "$*"; }
bad()  { printf '  \033[31m缺  \033[0m %s\n' "$*"; }
head() { printf '\n\033[1m%s\033[0m\n' "$*"; }

head "1. Python"
PY=""
for c in runtime/python/bin/python3 training/.venv/bin/python python3 python; do
  if command -v "$c" >/dev/null 2>&1; then PY=$(command -v "$c"); break; fi
done
if [ -z "$PY" ]; then
  bad "没找到 python3。装：sudo apt install -y python3"
  exit 1
fi
VER=$("$PY" -c 'import sys;print("%d.%d"%sys.version_info[:2])' 2>/dev/null)
if "$PY" -c 'import sys;raise SystemExit(0 if sys.version_info>=(3,9) else 1)' 2>/dev/null; then
  ok "$PY (Python $VER, $(uname -m))"
else
  bad "Python $VER 太老，需要 3.9+"
  exit 1
fi

head "2. 图形会话"
if [ -n "${DISPLAY:-}" ]; then
  ok "X11/XWayland DISPLAY=$DISPLAY"
elif [ -n "${WAYLAND_DISPLAY:-}" ]; then
  warn "纯 Wayland ($WAYLAND_DISPLAY)：鼠标键盘需要 wtype/ydotool，支持有限"
else
  warn "无图形界面（DISPLAY 未设）：只能用文件/命令类能力，desktop 工具会拒绝"
fi

head "3. 截图（模型能不能看见屏幕）"
if "$PY" -c "from PIL import ImageGrab" 2>/dev/null; then
  ok "Pillow 已装"
else
  warn "没装 Pillow：sudo apt install -y python3-pil"
fi

head "4. 桌面操作（点鼠标 / 打键盘）"
MISS=""
for t in xdotool wmctrl scrot; do
  if command -v "$t" >/dev/null 2>&1; then ok "$t $(command -v $t)"; else bad "$t 未安装"; MISS="$MISS $t"; fi
done
for t in xclip xsel wl-copy; do
  if command -v "$t" >/dev/null 2>&1; then ok "剪贴板工具 $t（中文输入要用）"; break; fi
done
[ -n "$MISS" ] && echo "     -> sudo apt install -y$MISS xclip"

head "5. 浏览器（浏览器自动化）"
FOUND=""
for b in chromium chromium-browser google-chrome google-chrome-stable microsoft-edge; do
  if command -v "$b" >/dev/null 2>&1; then ok "$b"; FOUND=1; break; fi
done
[ -z "$FOUND" ] && warn "没有 chromium 系浏览器：sudo apt install -y chromium（只影响浏览器自动化）"

head "6. 可选工具"
command -v ffmpeg >/dev/null 2>&1 && ok "ffmpeg（视频/音频处理）" || warn "ffmpeg 未装（做视频才需要）"
command -v ollama >/dev/null 2>&1 && ok "ollama（本地模型）" || warn "ollama 未装（想跑本地模型再装）"

head "7. 程序本体"
"$PY" - <<'EOF'
import os, sys
sys.path.insert(0, os.getcwd())
try:
    from app import screen
    print("  \033[32mOK  \033[0m 模块导入正常（screen/agent/providers 都在）")
    print("      桌面后端：", screen.describe().splitlines()[0][:110])
    if not screen.available():
        note = screen.why_unavailable()
        print("      \033[33m注意\033[0m 桌面操作当前不可用：", (note.splitlines()[0] if note else "未说明"))
except Exception as e:
    print("  \033[31m错  \033[0m 模块导入失败：", type(e).__name__, e)
    sys.exit(1)
EOF
RC=$?

head "8. 数据目录"
for d in data workspace logs; do
  if [ -d "$d" ]; then ok "$d/ 存在"; else warn "$d/ 不存在（首次启动会自动建）"; fi
done
if [ -f data/settings.json ]; then
  ok "已有配置 data/settings.json"
else
  warn "还没有配置：启动后到网页「设置」里填 API Key / 选模型"
fi

head "结论"
if [ "$RC" -eq 0 ]; then
  echo "  可以启动：./start.sh"
  echo "  无桌面/远程用：AISELFAGENT_HOST=0.0.0.0 AISELFAGENT_NO_BROWSER=1 ./start.sh"
else
  echo "  先把上面标「缺」的装上再启动。"
fi
echo
