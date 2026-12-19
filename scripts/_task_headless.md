# 任务：把 OmniOS 拆成「一份内核 + 三种外壳」，并且真的在无图形环境下跑起来

## 背景
现在 `workspace/omnios/` 只有一种形态：`desktop/`（浏览器里的图形桌面）+ `serve.py`（静态服务 + 代理）。
所有能力都长在 DOM 上。这意味着：**没有浏览器就没有 OmniOS**。
你现在要证明它不是这样。

## 目标（三件事，必须都有可运行的产物）

### 1. 内核层 `core/`（不依赖任何浏览器）
把「系统能做的事」从「界面长什么样」里剥出来。至少包含：
- 系统状态：版本、运行时长、已注册应用清单、当前模式
- 应用调用：给定应用名 + 参数，返回结果（不经过 DOM）
- 机器人控制：走 `robot/` 那套，能看状态 / 走 / 转关节
- 日志：最近 N 条系统事件

要求：`core/` 里 import 不出现 `flask`、`selenium`、`playwright`、`browser`、`dom` 之类。
纯标准库。能被 `python -c "from core import ..."` 直接用。

### 2. 无头模式 `--headless`
`serve.py --headless`（或 `headless.py`，你定）启动后：
- 不提供 `desktop/` 静态页，或提供但明确标注 `headless=1`
- 提供一套 HTTP API，让**任何**命令行都能完整操作系统（curl 就行）
- 同时提供交互式命令行（stdin 读指令，stdout 打结果），人在串口/SSH 里能用

硬要求：**不开浏览器、不装任何 GUI 依赖**，能完成一次完整操作序列：
`看状态 → 走去某处 → 转某个关节 → 再看状态`，四步都对。

### 3. 安卓 / 触屏外壳
不用真编译 APK（本机没 Android SDK），但必须做到「WebView 一加载就能用」：
- `index.html` 加正确的 viewport、安全区（刘海/手势条）、`touch-action`
- 触摸可用：`pointerdown/pointermove/pointerup` 或 touch 事件，**不能只靠 mouse 事件和 hover**
- 桌面图标、窗口拖动、窗口缩放，手指都能操作
- 提供 `manifest.webmanifest`（可「添加到主屏幕」）
- 给出加载方式：`WebView.loadUrl("http://<开发板IP>:8780/")`

### 4. 一份内核，三种外壳，行为一致
写一个自检脚本 `verify.py`，跑完输出一张对照表：

| 能力 | headless | desktop | touch |
|---|---|---|---|
| 系统状态 | ok/fail | ... | ... |
| 启动应用 | ... | ... | ... |
| 机器人控制 | ... | ... | ... |
| 事件日志 | ... | ... | ... |

`verify.py` 退出码：全 ok 才 0。

## 验收标准（我会照着这些自己复核）
1. `python verify.py` 退出码 0，表格里每一格都是 ok
2. `core/` 里 grep 不到浏览器相关 import
3. 无头模式下用 curl 走完「状态 → 走 → 转关节 → 状态」，每一步都有真实数值变化（不是回显我的输入）
4. 无头模式的机器人状态，和图形界面里看到的**是同一个身体**（同一份状态，不是两个假数据源）
5. 触屏外壳：`grep` 得到真实存在的 touch/pointer 处理，viewport 与安全区 meta 正确
6. 服务挂掉时，客户端要给「为什么 + 下一步」，不要只报一句冷冰冰的失败

## 约束
- 只改 `workspace/omnios/` 下的文件
- 不要动 `app/` 下的宿主程序
- 不要为了通过自检去改自检；断言是量尺，不是目标
- 端口别用 8765（宿主）、8770（机器人）、8780（现有桌面实例）
- 交付时按「改了什么文件 + 怎么验的 + 还剩什么没做」三段写

## 起点
先自己 `ls workspace/omnios/`、读 `serve.py` 和 `desktop/js/core.js`，搞清楚现有边界再动手。
