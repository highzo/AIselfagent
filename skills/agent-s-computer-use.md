---
name: 电脑操作
description: 像人一样看屏幕、动鼠标、敲键盘，操作微信/剪映/资源管理器/系统设置这类没有接口的软件。用 desktop 工具。
tags: computer-use, gui, os, desktop, mouse, keyboard
category: automation
triggers: 屏幕,鼠标,键盘,桌面软件,点开,界面操作,帮我点,打开软件,截屏,截图看看,操作电脑,自动化操作
priority: high
---

# 电脑操作（桌面 GUI）

网页有 CDP、文件有 API，但用户真正天天用的东西一半没有接口：微信、剪映、资源管理器、系统设置、各种只认鼠标的国产软件。`desktop` 工具就是干这个的。

## 循环（别跳步）

**看一眼 → 想一步 → 做一步 → 再看一眼**。四步缺一，就是在猜。

```
desktop {"action":"shot"}                       ← 先看，不要凭想象动手
desktop {"action":"click","target":"右上角写着导出的蓝色按钮"}
desktop {"action":"type","text":"要写的内容"}     ← 上一张图里你知道光标在哪
desktop {"action":"shot"}                       ← 做完必须再看：字真的进去了吗
```

每次动作之后工具都会自动附一张新截图（模型能看图时），你**必须**把它当验收依据：上一句话写的是什么，屏幕上是不是真的变了。

## 元素怎么指

两种都行，**优先用 target**：

- `target`：一句话描述，工具自己看图定位。写清楚位置和外形：「右下角蓝色的确定按钮」「左边竖排第三个图标」「标题栏右侧的最小化」。
  描述里带上**颜色/文字/相对位置**中的两样，准确率明显更高。
- `x` / `y`：直接给屏幕像素坐标，只在看截图自己能精确判断时用（例如「刚才那个弹窗的确定按钮在 960,540」）。

点了之后工具会回一句「「…」在 (x, y)」——那就是它真正点的地方，和你想的不一样就立刻停下重看。

## 动作清单

| action | 用途 | 关键参数 |
|---|---|---|
| shot | 截屏 + 返回前台窗口和窗口列表 | — |
| click / dclick / rclick | 左键 / 双击 / 右键 | target 或 x,y |
| move | 只移动不点（悬停出菜单时用） | target 或 x,y |
| drag | 拖拽（拖文件、拉进度条、选文字） | target + to_x/to_y 或 to_target |
| type | 输入文字，中文没问题 | text（target 可选，先点再打） |
| key | 组合键 | key: ctrl+s / alt+tab / win / enter / f5 |
| scroll | 滚轮 | amount 负数向下 |
| open | 打开程序或文件 | app: 见下面「按系统给程序名」 |
| activate | 切到某个窗口 | app：窗口标题或程序名的一部分 |
| windows | 列出所有可见窗口 | — |
| locate | 只定位不点，拿坐标 | target |
| wait | 等界面反应 | seconds |

## 按系统给程序名

同一件事三个系统三个名字，**给错了就是一句「打不开」白烧一轮**：

| 要打开 | Windows | Linux | macOS |
|---|---|---|---|
| 记事本 | `notepad` | `gedit` / `gnome-text-editor` / `kate` | `TextEdit` |
| 计算器 | `calc` | `gnome-calculator` / `kcalc` | `Calculator` |
| 文件管理器 | `explorer` | `nautilus` / `dolphin` / `thunar` | `Finder` |
| 终端 | `cmd` | `gnome-terminal` / `xterm` | `Terminal` |
| 浏览器 | `msedge` | `chromium` / `google-chrome` | `Safari` |

不确定就先 `windows` 看已经开着什么，或者 `run_shell "which gedit chromium nautilus"` 问一句。
Linux 上**中文程序名也能用**（`open {"app":"计算器"}` 会挨个试常见程序），但英文名更稳。

## 各平台的实际差异（都实测过）

- **Windows**：走 user32，中文用 SendInput 的 Unicode 模式，不碰剪贴板。最完整。
- **Linux**：走 `xdotool` + `wmctrl`。中文输入是**剪贴板 + Ctrl+V**（xdotool 打汉字会乱码），
  粘贴完会把你原来的剪贴板还回去。缺工具时工具结果里会直接写 `apt install` 哪几个包。
  纯 Wayland（没有 XWayland）支持有限，鼠标键盘可能不生效 —— 遇到就用 `run_shell` 或让用户切 X11。
- **macOS**：走 pyautogui，需要「辅助功能」权限，没授权会静默不生效。
- **没有图形界面**（机器人只接串口/SSH）：`desktop` 会直接告诉你用 `run_shell`，不要反复重试。

## 实测踩过的坑

1. **中文程序名打不开（Windows）**。`open {"app":"记事本"}` 会报 WinError 2 —— 中文名不是程序名。用 `notepad` / `calc` / `mspaint` / `explorer`，或者给完整路径。工具里已内置常见别名，报错时它会提示。
2. **切窗口不要用标题猜程序名**。窗口标题常常是「无标题 - 记事本」，`activate {"app":"notepad"}` 现在也能命中（会比对进程名），但更稳的是先 `windows` 看一眼真实标题。
3. **打字前必须确认焦点**。`type` 不带 target 就是往当前焦点里打。如果刚 `open` 完没确认，字可能进了别的窗口。稳的做法：`type` 时给 target（输入框），或先 `activate`。
4. **右键菜单、下拉框点完要等**。0.2 秒不够，用 `wait {"seconds":1}` 或者直接下一步 `shot` 看。
5. **别连点**。同一个坐标点两次常常变成双击，打开两个窗口。要点两次就分开两轮、中间截图。
6. **截图是 JPEG、宽 1600**。坐标一律按真实屏幕像素给（1920×1080），不要按截图尺寸换算 —— 工具内部会换算。

## 看不到图的时候

执行模型是纯文本（本地小模型）时，截图会存到 `workspace/_screen.jpg` 而不是发给你。这时候：

- 用 `desktop {"action":"locate","target":"…"}` 拿坐标，它会调专门的视觉模型看图；
- 或者用 `read_document` 读那张图，能拿到尺寸和文字（OCR 不一定准，别当唯一依据）；
- 说不准就老实讲「我看不到画面，只能按坐标操作」，别编。

## 验收标准

「点过了」不算完成。完成是指：截图里能看到你要的状态。

- 输入文字 → 截图里能看到那行字（或窗口标题前的 `*` 说明内容已变）
- 打开软件 → `windows` 里有那个窗口，且前台是它
- 点按钮 → 界面确实切换了 / 弹出了预期的东西 / 文件真的出现了（用 `read_file` 或 `list_dir` 再确认一次）

## 安全

- 删除、覆盖、发送、支付这类不可逆动作，动手前用一句话说清要做什么，做完立刻验证。
- 不碰和任务无关的窗口，不读不该看的内容，不上传截图里的隐私信息。
- `desktop` 需要「完全授权」权限，降级会被直接拒绝 —— 这是设计，不是 bug。
