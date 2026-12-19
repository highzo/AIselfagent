#!/usr/bin/env bash
# 可选的环境准备脚本（Linux / macOS / 开发板）。
#   ./install.sh            只检查跑应用需要的（Python 3.9+，零第三方依赖）
#   ./install.sh --train    额外建 training/.venv 并装训练依赖（torch 等，比较大）
#   ./install.sh --train --mirror    同上，改用清华源（国内网络快很多）
set -u
cd "$(dirname "$0")" || exit 1

MIRROR=0
TRAIN=0
for a in "$@"; do
  case "$a" in
    --train)  TRAIN=1 ;;
    --mirror) MIRROR=1 ;;
    -h|--help) sed -n '2,6p' "$0"; exit 0 ;;
    *) echo "不认识的参数：$a"; exit 1 ;;
  esac
done

PY="${PYTHON:-python3}"
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "没找到 $PY，先装：sudo apt install -y python3 python3-venv python3-pip"
  exit 1
fi

ARCH="$("$PY" -c 'import platform;print(platform.machine())' 2>/dev/null)"
echo "Python: $("$PY" -V 2>&1)  ($ARCH)"
"$PY" - <<'EOF'
import sys
if sys.version_info < (3, 9):
    raise SystemExit("需要 Python 3.9 或更高版本")
print("版本检查通过")
EOF

mkdir -p data workspace logs training/logs

if [ "$TRAIN" != "1" ]; then
  cat <<'EOF'

应用本身是零依赖的，直接运行即可：

    ./start.sh

想在本机训练模型（需要几分钟到几十分钟、会下载 torch）：

    ./install.sh --train

EOF
  exit 0
fi

# torch 解压后 1–2GB，先看看盘上还有没有地方
FREE_KB="$(df -Pk . 2>/dev/null | awk 'NR==2{print $4}')"
if [ -n "${FREE_KB:-}" ] && [ "$FREE_KB" -lt 3145728 ]; then
  echo "警告：当前分区只剩 $((FREE_KB/1024)) MB，装 torch 可能要 2GB 以上。"
  echo "      可以先用默认方式跑（云端模型），或者清理一下再来。"
fi

echo "创建 training/.venv …"
"$PY" -m venv training/.venv || {
  echo "建 venv 失败。Debian/Ubuntu 需要： sudo apt install -y python3-venv"
  exit 1
}

VPY="training/.venv/bin/python"
PIP_ARGS=""
if [ "$MIRROR" = "1" ]; then
  PIP_ARGS="-i https://pypi.tuna.tsinghua.edu.cn/simple"
  echo "使用清华镜像源"
fi

"$VPY" -m pip install --upgrade pip $PIP_ARGS

# ARM 板子只能 CPU；x86 没独显也走 CPU 源（默认源会拖一整套 CUDA 库，多下 2GB）
TORCH_INDEX="https://download.pytorch.org/whl/cpu"
if printf '%s' "$ARCH" | grep -qiE 'aarch64|arm64|armv7|armv8'; then
  echo "ARM 架构：安装 CPU 版 torch"
elif command -v nvidia-smi >/dev/null 2>&1; then
  echo "检测到 NVIDIA 显卡：安装默认（CUDA）版 torch"
  TORCH_INDEX=""
fi

if [ -n "$TORCH_INDEX" ]; then
  "$VPY" -m pip install torch --index-url "$TORCH_INDEX" $PIP_ARGS
else
  "$VPY" -m pip install torch $PIP_ARGS
fi

if [ -f requirements-training.txt ]; then
  "$VPY" -m pip install -r requirements-training.txt $PIP_ARGS
else
  "$VPY" -m pip install transformers datasets peft accelerate $PIP_ARGS
fi

echo "自检 …"
"$VPY" - <<'EOF'
import sys
try:
    import torch
    print(f"torch {torch.__version__}  device={'cuda' if torch.cuda.is_available() else 'cpu'}")
except Exception as e:
    print(f"torch 没装上：{e}")
    sys.exit(1)
EOF

echo
echo "装完了。训练环境在 training/.venv，直接 ./start.sh，"
echo "也可以在「训练与进化」面板里点「现在练一次」。"
echo "（板子上想开机自启，见 README 的 systemd 小节）"
