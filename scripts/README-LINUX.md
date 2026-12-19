# AIselfagent · Linux / 开发板 / 机器人 部署说明

这份包是给 Linux 用的（Ubuntu / Debian / 银河麒麟 / 统信 / 树莓派 / RK3588 / Jetson 都算）。
Windows 用原项目的 `start.bat`，Mac 也能用这里的 `start.sh`。

---

## 一、最快上手

```bash
tar -xzf AIselfagent-linux.tar.gz
cd AIselfagent-linux
./linux-check.sh          # 先看这台机器能做什么（强烈建议先跑）
./start.sh                # 启动；有桌面会自动开一个应用窗口
```

浏览器访问 `http://127.0.0.1:8765`。没有桌面就按下面「三、无桌面」做。

> 应用本体零第三方依赖（纯标准库）。只有「截图 / 看图 / 桌面操作」才需要额外装东西，
> 缺什么 `./linux-check.sh` 会直接告诉你装哪条命令。

---

## 二、依赖分三档，按需装

| 用途 | 需要什么 | 安装命令（Debian/Ubuntu/麒麟/统信） |
|---|---|---|
| 跑起来（对话、文件、命令、联网、浏览器） | Python 3.9+ | `sudo apt install -y python3` |
| 截屏 / 看图（模型能「看见」屏幕） | Pillow | `sudo apt install -y python3-pil` |
| 桌面操作（点鼠标、打键盘、切窗口） | xdotool + wmctrl + scrot + xclip | `sudo apt install -y xdotool wmctrl scrot xclip` |
| 浏览器自动化（CDP） | chromium 或 chrome | `sudo apt install -y chromium` |
| 视频 / 音频处理 | ffmpeg | `sudo apt install -y ffmpeg` |
| 本机训练（可选，很重） | torch | `./install.sh --train` |

xdotool 那套一共不到 2MB，是这台机器上「能不能点按钮」的分水岭。装完跑：

```bash
./linux-check.sh
```

---

## 三、无桌面（机器人只接串口 / SSH）怎么用

```bash
AISELFAGENT_HOST=0.0.0.0 AISELFAGENT_NO_BROWSER=1 ./start.sh
```

启动横幅会打印局域网地址，手机或电脑浏览器打开就能用。
`AISELFAGENT_HOST=0.0.0.0` 会监听所有网卡 —— 只在可信内网这么开。

此时 `desktop` 工具会自动回一句「没有图形界面，用 run_shell」，
不会抛一堆异常，其余能力（读写文件、跑命令、联网、写代码、发邮件）全都正常。

---

## 四、桌面操作在 Linux 上是怎么实现的

- 鼠标键盘：`xdotool`（X11 与 XWayland 都能用）
- 窗口列表 / 切换：`wmctrl`，没装就用 `xdotool search` 兜底
- 截图：Pillow → scrot → ImageMagick `import` → grim(Wayland) → gnome-screenshot，挨个试
- 中文输入：ASCII 走 `xdotool type`；**中文走剪贴板 + Ctrl+V**（xdotool 打汉字会乱码），
  粘贴完会把你原来的剪贴板内容还回去
- 纯 Wayland（没有 XWayland）：鼠标键盘需要 `wtype` / `ydotool`，支持有限；
  X11 或 XWayland 下是最完整的

怎么用（让智能体自己点）：

```
desktop {"action":"shot"}                             先看一眼屏幕
desktop {"action":"click","target":"右上角写着导出的蓝色按钮"}   描述 → 自动定位 → 点
desktop {"action":"type","text":"中文直接打"}
desktop {"action":"key","key":"ctrl+s"}
desktop {"action":"open","app":"计算器"}
```

前提：输入框下方的**权限要设成「完全授权」**，降级会被直接拒绝（设计如此）。

「看着屏幕点」需要一个能看图的模型，在设置里配：

```json
"vision_provider": "你的提供商",
"vision_model": "能看图的模型名"
```

——没有视觉模型也能用，但只能给坐标，不能靠描述定位。

---

## 五、机器人上跑本地模型（ollama）

```bash
curl -fsSL https://ollama.com/install.sh | sh
ollama pull qwen3:4b          # 内存 16G 起步；8G 用 qwen3:1.7b
```

程序里「提供商」选 ollama 即可。选 ollama / lmstudio 时会**自动进入精简模式**：

- 系统提示从 3.3 万字压到约 1100 字
- 只开放 14 个核心工具（读写文件、跑命令、搜索、验收），邮件/浏览器这类危险工具直接拒绝
- 工具结果自动截短，对话按上下文预算压缩
- 请求带 `num_ctx=8192`、`keep_alive`，Qwen3 自动关思考模式

内存紧张就把 `ollama_num_ctx` 降到 4096。想给本地小模型开桌面操作，
在设置里加 `"compact_extra_tools": ["desktop"]`（默认不开，小模型乱点代价太大）。

---

## 六、开机自启（systemd）

```ini
# /etc/systemd/system/aiselfagent.service
[Unit]
Description=AIselfagent
After=network-online.target

[Service]
Type=simple
User=pi
WorkingDirectory=/home/pi/AIselfagent-linux
Environment=AISELFAGENT_HOST=0.0.0.0
Environment=AISELFAGENT_NO_BROWSER=1
ExecStart=/home/pi/AIselfagent-linux/start.sh
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now aiselfagent
sudo systemctl status aiselfagent
```

桌面操作用 systemd 拉起时要注意：**它不在图形会话里，拿不到 DISPLAY**。
要么把服务装成用户级（`systemctl --user`，在桌面会话里），要么在服务里写
`Environment=DISPLAY=:0` 并确保 X 已经起来。

---

## 七、目录说明

```
run.py                启动入口（挑端口、防多开、开窗口）
start.sh              启动脚本（自动找 python、无桌面就不再开浏览器）
install.sh            环境准备（--train 才装 torch）
linux-check.sh        这台机器能干什么的自检
app/                  全部逻辑（providers / agent / screen / screen_linux / grounding …）
web/                  网页界面
skills/               技能手册（智能体自己会读）
data/                 运行时数据（配置、数据库、内存、浏览器 profile）—— 首次启动自动生成
workspace/            智能体的工作区（它写的文件都在这）
logs/                 日志与崩溃记录
training/             本机训练（可选）
```

`data/` 是空目录：**新机器上不会有你的 API Key、聊天记录、浏览器登录态**。
配置在网页「设置」里重新填，或者把旧的 `data/settings.json` 单独拷过来。

---

## 八、排错

| 现象 | 原因 / 处理 |
|---|---|
| `desktop` 说「没有图形界面」 | 没设 `DISPLAY`。要么进桌面跑，要么就只能用 run_shell |
| `desktop` 报缺 xdotool | `sudo apt install -y xdotool wmctrl scrot xclip` |
| 截图报 `ImageGrab` 错 | `sudo apt install -y python3-pil scrot`（Pillow 编译时没带 xcb 就只能靠 scrot） |
| 输入中文变成「涓枃」 | 缺 `xclip`，正在退回 xdotool 打字。装上 xclip 就正常 |
| 点不准 | 配一个能看图的 `vision_model`，用 `target` 描述而不是硬给坐标 |
| 打不开程序 | Linux 程序名和 Windows 不同（没有 notepad），用 `gedit` / `nautilus` / `计算器` 这类名字，或直接给命令 |
| 服务起来了但手机打不开 | 没设 `AISELFAGENT_HOST=0.0.0.0`，或防火墙没放行 |
| 双击启动发现没反应 | 已经有实例在跑（防多开）。想看日志：`logs/crash-*.log`、`logs/launcher.log` |
| 端口被占 | 自动往后找；也可 `AISELFAGENT_PORT=8800 ./start.sh` |

---

## 九、从 Windows 迁过来的注意事项

- 路径大小写敏感：`Data/` 和 `data/` 在 Linux 上是两个目录
- 换行符：`.sh` 要保持 LF（用 `sed -i 's/\r$//' *.sh` 修一下即可）
- 旧 `data/` 里的浏览器 profile、模型缓存不要带过来，体积大且架构不同
- 智能体知道自己在 Linux 上（提示词里会写 shell 方言），不会去敲 `dir` / `copy`
