# 任务：给 OmniOS 桌面加一个「日志」应用

## 背景（直接采信，不用重查）

- 项目根：`C:\Users\Administrator\Desktop\AIselfagent`
- OmniOS 桌面在 `workspace/omnios/desktop/`，应用都注册在 `desktop/js/apps/` 下，现有 8 个：
  files / editor / settings / sysinfo / browser / terminal / agent / self。
- 内核有事件日志 `workspace/omnios/core/log.py`，`headless.py` 已经用它做过 `/api/log?n=50`。
  但桌面的 `workspace/omnios/serve.py` **还没有**这条路（我刚 curl 过，404）。

## 要做的事

1. **加接口**：在 `workspace/omnios/serve.py` 里加 `GET /api/log?n=50`，读 `core/log` 的最近事件，
   返回 `{"events": [...]}`。照现有 `/api/self` 那段的结构写（`_send_json`、try/except 包一层），
   别自己发明新的响应格式。n 默认 50，最大 200。

2. **加应用**：新建 `workspace/omnios/desktop/js/apps/log.js`，用 `OS.register('log', {...})`
   注册一个叫「日志」的应用（glyph 用 `▤` 之类）。窗口里请求 `/api/log?n=50`，按时间**倒序**列出事件。
   每行显示：时间（HH:MM:SS）、级别、内容摘要。级别 `info` / `running` / `error` 用不同颜色。
   照同目录 `self.js` 的写法来（照结构，别重写框架；`esc()` 防注入要留着）。

3. **注册**：在 `desktop/index.html` 里按现有顺序加 `<script src="js/apps/log.js"></script>`，
   放在 `self.js` 那一行后面。

4. **自测**：`node --check` 两个 js 文件；`python -m py_compile workspace/omnios/serve.py`。

## 注意

- **这是本机项目，代码全网搜不到**。不要 web_search，第一次动作就该是 `list_dir` / `read_file`。
- 改 `serve.py` 只加这一个路由，别动别的行。
- 应用里拿不到数据时显示「拿不到日志」，不要编假数据。
- 做完在回复里说清三件事：加了哪几个文件、`serve.py` 从第几行开始加的、怎么在桌面上打开这个应用。
