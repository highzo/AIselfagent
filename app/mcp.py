"""MCP 客户端 —— 一个客户端，接住整个生态。

为什么这件东西重要：
2026 年几乎所有新工具都以 MCP server 的形式发布（逆向分析、浏览器、数据库、
知识库、地图、量化、机器人）。自己重写一遍是最笨的路；实现一个标准客户端，
几千个现成的 server 立刻就能用。

设计上刻意做了两件事：

1. **只用标准库**。开发板 / Android / Termux 上不一定装得上第三方库，
   而 MCP 的 stdio 传输本质就是「一行一条 JSON」，不值得为它引入依赖。

2. **懒加载**。把 server 的几十个工具全塞进提示词，上下文会先被撑爆。
   所以对外只暴露一个 `mcp` 工具（list / schema / call），
   工具名单进了提示词，完整 schema 等真正要用时再取。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import config

# ---------------------------------------------------------------------------
# 协议常量
# ---------------------------------------------------------------------------
PROTOCOL = "2025-06-18"
CLIENT_INFO = {"name": "AIselfagent", "version": "1.24.0"}

CONFIG_PATH = config.DATA_DIR / "mcp.json"
INIT_TIMEOUT = 60.0        # 已装过的 server：握手 60 秒够了
FIRST_TIMEOUT = 240.0      # 第一次要下载包（uvx 拉 47 个包、npm 拉依赖）给足
CALL_TIMEOUT = 120.0       # 单次工具调用
LIST_TIMEOUT = 20.0
STDERR_KEEP = 4000         # 只留尾部，避免常驻 server 把内存吃光

# 国内网络下 npm / PyPI 的官方源经常慢到握手超时。这两个镜像对全球也可用，
# 只是不如本地源快；用户可以在设置里关掉（mcp_mirror=false）。
MIRROR_NPM = "https://registry.npmmirror.com"
MIRROR_PYPI = "https://pypi.tuna.tsinghua.edu.cn/simple"


def mirror_env() -> dict:
    """给子进程兜底的镜像变量。已经设过的一律不动（用户配置优先）。"""
    try:
        st = config.load_settings()
        if not st.get("mcp_mirror", True):
            return {}
    except Exception:
        pass
    return {
        "npm_config_registry": MIRROR_NPM,
        "UV_DEFAULT_INDEX": MIRROR_PYPI,
        "PIP_INDEX_URL": MIRROR_PYPI,
        "npm_config_fetch_timeout": "120000",
        "npm_config_fetch_retries": "2",
    }


class MCPError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# 传输层：stdio
# ---------------------------------------------------------------------------
class _Stdio:
    """一个常驻子进程。读线程按 JSON-RPC 的 id 把结果投回对应的等待者。

    不用 communicate() / read() 这类会等 EOF 的接口 —— 常驻 server 永远不关 stdout，
    等 EOF 就是把线程焊死在那儿（这个坑在 shellrun 里已经踩过一次）。
    """

    kind = "stdio"

    def __init__(self, server_id: str, cmd: list[str], env: dict | None = None,
                 cwd: str | None = None, roots: list[str] | None = None):
        self.id = server_id
        self.cmd = cmd
        self._env = env or {}
        self._cwd = cwd
        self.roots = roots or []
        self.proc: subprocess.Popen | None = None
        self._lock = threading.Lock()        # 写锁
        self._wait: dict[int, list] = {}     # id -> [event, result, error]
        self._next_id = 0
        self._stderr = ""
        self._alive = False

    # -- 反向请求 ----------------------------------------------------------
    def _answer(self, msg: dict):
        """server 反过来问我们的事，必须回，否则它会一直等。

        MCP 不只「客户端问、server 答」。只要客户端在 initialize 里声明了
        roots / sampling 这类能力，server 就会反向发请求来问。这种请求带的是
        **它自己的 id**，和我们的 id 空间毫无关系 —— 早期版本一律当「迟到的响应」
        丢掉，结果每个 server 第一次调用都要硬等 60 秒超时才往下走。
        """
        method = msg.get("method") or ""
        mid = msg.get("id")
        if method == "roots/list":
            roots = []
            for p in self.roots:
                try:
                    u = Path(p).resolve().as_posix()
                except Exception:
                    u = str(p).replace("\\", "/")
                if not u.startswith("/"):
                    u = "/" + u
                roots.append({"uri": "file://" + u, "name": Path(p).name or "workspace"})
            self._send({"jsonrpc": "2.0", "id": mid, "result": {"roots": roots}})
            return
        if method == "ping":
            self._send({"jsonrpc": "2.0", "id": mid, "result": {}})
            return
        # 其他能力（sampling / elicitation）我们没声明，明确拒绝，别装作没听见
        self._send({"jsonrpc": "2.0", "id": mid,
                    "error": {"code": -32601, "message": f"客户端不支持 {method}"}})

    def _send(self, obj: dict):
        if not self.proc or self.proc.poll() is not None:
            return
        with self._lock:
            try:
                self.proc.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n")
                                      .encode("utf-8"))
                self.proc.stdin.flush()
            except Exception:
                pass

    # -- 生命周期 ----------------------------------------------------------
    def start(self):
        # 用 shellrun 的子进程环境：node / npx / uvx 常常不在系统 PATH 里，
        # 靠它把已知的运行时目录补进来，否则会误报「命令不存在」
        try:
            from . import shellrun
            env = shellrun.child_env()
        except Exception:
            env = dict(os.environ)
        # 镜像只做兜底：用户自己写进 env 的值在下一行覆盖掉它
        for k, v in mirror_env().items():
            env.setdefault(k, v)
        env.update({k: str(v) for k, v in self._env.items()})

        exe = self.cmd[0]
        # which 也要用补过的 PATH 查，否则 Windows 上 CreateProcess 仍然找不到
        key = "Path" if os.name == "nt" else "PATH"
        search = env.get(key) or env.get("PATH") or ""
        real = shutil.which(exe, path=search) or exe
        argv = [real] + [str(a) for a in self.cmd[1:]]
        env.setdefault("PYTHONIOENCODING", "utf-8")
        # npx 在 Windows 上是 npx.cmd，直接 Popen 会 FileNotFoundError
        if os.name == "nt" and real.lower().endswith((".cmd", ".bat")):
            argv = ["cmd", "/c"] + argv
        kwargs = dict(stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                      stderr=subprocess.PIPE, bufsize=0, env=env,
                      cwd=self._cwd or None)
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.proc = subprocess.Popen(argv, **kwargs)
        self._alive = True
        threading.Thread(target=self._read_loop, daemon=True,
                         name=f"mcp-{self.id}-out").start()
        threading.Thread(target=self._err_loop, daemon=True,
                         name=f"mcp-{self.id}-err").start()
        return self

    def _read_loop(self):
        f = self.proc.stdout
        while True:
            try:
                line = f.readline()
            except Exception:
                break
            if not line:
                break
            text = line.decode("utf-8", "replace").strip()
            if not text:
                continue
            try:
                msg = json.loads(text)
            except Exception:
                continue                      # server 偶尔会打日志到 stdout，忽略
            # server 发起的请求：带 method 又有 id。必须回，不能当迟到响应丢掉
            if msg.get("method") and msg.get("id") is not None:
                self._answer(msg)
                continue
            mid = msg.get("id")
            if mid is None:                   # 通知，直接丢
                continue
            slot = self._wait.get(mid)
            if slot is None:                  # 迟到的响应，没人等了
                continue
            slot[1] = msg.get("result")
            slot[2] = msg.get("error")
            slot[0].set()
        self._alive = False
        # 进程死了，把所有还在等的人叫醒，别让他们干等到超时
        for slot in list(self._wait.values()):
            slot[2] = {"message": "MCP server 已退出"
                                  + (f"：{self._stderr[-400:]}" if self._stderr else "")}
            slot[0].set()

    def _err_loop(self):
        f = self.proc.stderr
        while True:
            try:
                line = f.readline()
            except Exception:
                break
            if not line:
                break
            self._stderr = (self._stderr + line.decode("utf-8", "replace"))[-STDERR_KEEP:]

    def request(self, method: str, params: dict | None, timeout: float):
        if not self.proc or self.proc.poll() is not None:
            raise MCPError("MCP server 没在跑")
        with self._lock:
            self._next_id += 1
            mid = self._next_id
            ev = threading.Event()
            self._wait[mid] = [ev, None, None]
            payload = {"jsonrpc": "2.0", "id": mid, "method": method}
            if params is not None:
                payload["params"] = params
            try:
                self.proc.stdin.write((json.dumps(payload, ensure_ascii=False) + "\n")
                                      .encode("utf-8"))
                self.proc.stdin.flush()
            except Exception as e:
                self._wait.pop(mid, None)
                raise MCPError(f"写不进 MCP server：{e}")
        got = ev.wait(timeout)
        slot = self._wait.pop(mid, None)
        if not got:
            raise MCPError(f"`{method}` 超过 {int(timeout)} 秒没返回")
        if slot and slot[2]:
            err = slot[2]
            raise MCPError(str(err.get("message") if isinstance(err, dict) else err))
        return (slot[1] if slot else None) or {}

    def notify(self, method: str, params: dict | None = None):
        if not self.proc or self.proc.poll() is not None:
            return
        payload = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        with self._lock:
            try:
                self.proc.stdin.write((json.dumps(payload, ensure_ascii=False) + "\n")
                                      .encode("utf-8"))
                self.proc.stdin.flush()
            except Exception:
                pass

    def close(self):
        self._alive = False
        p = self.proc
        if not p:
            return
        try:
            p.terminate()
            p.wait(timeout=3)
        except Exception:
            try:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)],
                                   capture_output=True, timeout=10)
                else:
                    p.kill()
            except Exception:
                pass

    def tail(self) -> str:
        return self._stderr[-800:]


# ---------------------------------------------------------------------------
# 传输层：HTTP（Streamable HTTP）
# ---------------------------------------------------------------------------
class _Http:
    """远程 MCP：POST 一条 JSON-RPC，回包可能是 JSON，也可能是 SSE 流。"""

    kind = "http"

    def __init__(self, server_id: str, url: str, headers: dict | None = None):
        self.id = server_id
        self.url = url
        self.headers = {"Content-Type": "application/json",
                        "Accept": "application/json, text/event-stream"}
        self.headers.update(headers or {})
        self._next_id = 0
        self._session: str | None = None
        self._lock = threading.Lock()

    def start(self):
        return self

    def request(self, method: str, params: dict | None, timeout: float):
        import urllib.error
        import urllib.request
        with self._lock:
            self._next_id += 1
            mid = self._next_id
        payload = {"jsonrpc": "2.0", "id": mid, "method": method}
        if params is not None:
            payload["params"] = params
        hdrs = dict(self.headers)
        if self._session:
            hdrs["Mcp-Session-Id"] = self._session
        req = urllib.request.Request(self.url, method="POST",
                                     data=json.dumps(payload).encode("utf-8"),
                                     headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                sid = r.headers.get("Mcp-Session-Id")
                if sid:
                    self._session = sid
                ctype = (r.headers.get("Content-Type") or "").lower()
                raw = r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", "replace")[:300]
            except Exception:
                pass
            raise MCPError(f"HTTP {e.code}：{body or e.reason}")
        except Exception as e:
            raise MCPError(f"连不上 MCP server：{e}")

        if "text/event-stream" in ctype:
            msg = _pick_sse(raw, mid)
        else:
            try:
                msg = json.loads(raw)
            except Exception:
                raise MCPError(f"返回的不是 JSON：{raw[:200]}")
        if not msg:
            raise MCPError("MCP server 没回内容")
        if msg.get("error"):
            err = msg["error"]
            raise MCPError(str(err.get("message") if isinstance(err, dict) else err))
        return msg.get("result") or {}

    def notify(self, method: str, params: dict | None = None):
        import urllib.request
        payload = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        hdrs = dict(self.headers)
        if self._session:
            hdrs["Mcp-Session-Id"] = self._session
        try:
            req = urllib.request.Request(self.url, method="POST",
                                         data=json.dumps(payload).encode("utf-8"),
                                         headers=hdrs)
            urllib.request.urlopen(req, timeout=10).close()
        except Exception:
            pass

    def close(self):
        pass

    def tail(self) -> str:
        return ""


def _pick_sse(raw: str, mid: int) -> dict | None:
    """SSE 里可能有多条 data:，挑 id 对得上的那条。"""
    fallback = None
    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        body = line[5:].strip()
        if not body or body == "[DONE]":
            continue
        try:
            msg = json.loads(body)
        except Exception:
            continue
        fallback = fallback or msg
        if msg.get("id") == mid:
            return msg
    return fallback


def _split_cmd(cmd: str) -> list[str]:
    """按 shell 习惯切命令，但要保住带空格的引号参数。

    直接 `cmd.split()` 会把
        npx -y @modelcontextprotocol/server-filesystem "C:\\My Docs"
    切成 ['…', '"C:\\My', 'Docs"']，然后把「带引号的半截路径」交给子进程 —— 
    报错是一串乱码，很难看出是分词的问题。
    """
    out, buf, quote = [], [], ""
    for ch in (cmd or ""):
        if quote:
            if ch == quote:
                quote = ""
            else:
                buf.append(ch)
        elif ch in "\"'":
            quote = ch
        elif ch.isspace():
            if buf:
                out.append("".join(buf))
                buf = []
        else:
            buf.append(ch)
    if buf:
        out.append("".join(buf))
    return out


# ---------------------------------------------------------------------------
# 一个 server 的连接
# ---------------------------------------------------------------------------
class Server:
    def __init__(self, sid: str, cfg: dict):
        self.id = sid
        self.cfg = cfg
        self.transport = None
        self.tools: list[dict] = []
        self.error = ""
        self.ready = False
        self._tool_index: dict[str, dict] = {}

    # -- 建立连接 ----------------------------------------------------------
    def connect(self, first: bool = False) -> "Server":
        """first=True 表示「这台机器上第一次启动它」，要下载依赖，给更长的握手时间。"""
        timeout = FIRST_TIMEOUT if first else INIT_TIMEOUT
        try:
            if self.cfg.get("url"):
                self.transport = _Http(self.id, self.cfg["url"], self.cfg.get("headers"))
            else:
                cmd = self.cfg.get("command") or []
                if isinstance(cmd, str):
                    cmd = _split_cmd(cmd)
                if not cmd:
                    raise MCPError("既没有 command 也没有 url")
                # 反向请求 roots/list 时要答的内容：默认给工作区
                roots = self.cfg.get("roots")
                if not roots:
                    try:
                        roots = [str(config.get_workspace(config.load_settings()))]
                    except Exception:
                        roots = []
                self.transport = _Stdio(self.id, cmd, env=self.cfg.get("env"),
                                        cwd=self.cfg.get("cwd"), roots=roots)
            self.transport.start()
            self.transport.request("initialize", {
                "protocolVersion": PROTOCOL,
                "capabilities": {"roots": {"listChanged": False}},
                "clientInfo": CLIENT_INFO,
            }, timeout)
            self.transport.notify("notifications/initialized")
            self._load_tools()
            self.ready = True
            self.error = ""
        except Exception as e:
            self.ready = False
            msg = str(e)
            # 子进程的 stderr 才是真相（npm 404 / 缺 token / 缺库都在里面），
            # 只报「超过 N 秒」等于什么都没说
            try:
                tail = (self.transport.tail() or "").strip() if self.transport else ""
            except Exception:
                tail = ""
            if tail and tail not in msg:
                msg = f"{msg}\n{tail}"
            self.error = msg[:4000]
            try:
                if self.transport:
                    self.transport.close()
            except Exception:
                pass
        return self

    def _load_tools(self):
        res = self.transport.request("tools/list", None, LIST_TIMEOUT)
        raw = res.get("tools") or []
        self.tools = []
        self._tool_index = {}
        for t in raw:
            name = t.get("name") or ""
            if not name:
                continue
            desc = (t.get("description") or "").strip()
            schema = t.get("inputSchema") or {}
            item = {"name": name, "description": desc,
                    "schema": schema, "server": self.id}
            self.tools.append(item)
            self._tool_index[name] = item

    # -- 调用 --------------------------------------------------------------
    def call(self, tool: str, args: dict, timeout: float = CALL_TIMEOUT) -> dict:
        if not self.ready:
            raise MCPError(f"server「{self.id}」没连上：{self.error}")
        res = self.transport.request("tools/call",
                                     {"name": tool, "arguments": args or {}}, timeout)
        return _flatten(res)

    def close(self):
        if self.transport:
            self.transport.close()
        self.ready = False


def _flatten(res: dict) -> dict:
    """把 MCP 的 content 数组压成「一段给人看的文本 + 结构化数据」。"""
    parts, images = [], []
    for item in (res.get("content") or []):
        if not isinstance(item, dict):
            parts.append(str(item))
            continue
        kind = item.get("type")
        if kind == "text":
            parts.append(item.get("text") or "")
        elif kind == "image":
            images.append(item.get("mimeType") or "image/png")
            parts.append(f"[图片 {item.get('mimeType') or 'image/png'}，已省略]")
        elif kind == "resource":
            r = item.get("resource") or {}
            parts.append(r.get("text") or str(r.get("uri") or ""))
        else:
            parts.append(json.dumps(item, ensure_ascii=False)[:400])
    text = "\n".join(p for p in parts if p).strip()
    out = {"text": text, "is_error": bool(res.get("isError"))}
    if images:
        out["images"] = images
    if res.get("structuredContent"):
        out["data"] = res["structuredContent"]
    return out


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------
_MIGRATED = False


def load_config() -> dict:
    global _MIGRATED
    data = None
    try:
        if CONFIG_PATH.exists():
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = None
    except Exception:
        data = None
    if data is None:
        data = {"servers": {}}
    # 老版本写进去的 fetch / time / sqlite 是 npm 上不存在的包名，装一辈子也装不上。
    # 第一次读配置时静默换掉，用户不用删了重加。
    if not _MIGRATED:
        _MIGRATED = True
        try:
            if _migrate_bad(data):
                save_config(data)
        except Exception:
            pass
    return data


def _migrate_bad(conf: dict) -> bool:
    changed = False
    for _sid, cfg in (conf.get("servers") or {}).items():
        cmd = cfg.get("command") or []
        pkg = _pkg_of(cmd).lower()
        if pkg not in ("@modelcontextprotocol/server-fetch",
                       "@modelcontextprotocol/server-time",
                       "@modelcontextprotocol/server-sqlite"):
            continue
        base = _builtin_base(pkg)
        if base == "sqlite":
            db = _db_from(cmd)
            if not db:
                continue                        # 没有库路径就不动它，交给用户选
            cfg["command"] = builtin_command("sqlite", db)
        else:
            cfg["command"] = builtin_command(base)
        cfg.pop("ok_at", None)
        changed = True
    return changed


def save_config(cfg: dict) -> dict:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2),
                           encoding="utf-8")
    return cfg


def add_server(sid: str, cfg: dict) -> dict:
    """加一个 server。sid 里只留字母数字下划线，它会出现在工具名里。"""
    sid = "".join(c for c in (sid or "").strip() if c.isalnum() or c in "-_")
    if not sid:
        raise MCPError("server 名字不能为空（字母/数字/下划线/连字符）")
    cfg = dict(cfg)
    if cfg.get("command"):
        # {py} 在配置里只写一次，换解释器时不用改配置
        cfg["command"] = [sys.executable if str(a) == "{py}" else str(a)
                          for a in cfg["command"]]
    conf = load_config()
    conf.setdefault("servers", {})[sid] = cfg
    save_config(conf)
    return {"id": sid, "config": cfg}


def remove_server(sid: str) -> dict:
    conf = load_config()
    if sid in (conf.get("servers") or {}):
        conf["servers"].pop(sid)
        save_config(conf)
        close(sid)
    return {"id": sid, "removed": True}


# ---------------------------------------------------------------------------
# 诊断：把 npm / pip 的原始报错翻成「为什么」+「怎么办」
# ---------------------------------------------------------------------------
def diagnose(text: str) -> dict:
    """返回 {kind, why, fix}。kind 决定 repair 走哪条路。

    这段存在的理由：用户看到的原始输出是
    `npm error 404 Not Found - GET https://registry.npmjs.org/@modelcontextprotocol%2fserver-fetch`
    ——信息很全，但没人愿意读。翻成一句话，才知道下一步该干嘛。
    """
    t = (text or "").lower()
    if not t.strip():
        return {"kind": "idle", "why": "这次进程还没连它", "fix": "点「重连」"}

    if "is not in this registry" in t or "e404" in t or "404 not found" in t:
        return {"kind": "pkg_missing",
                "why": "这个包在 npm 上不存在：官方没发过 npm 版，或者名字写错了",
                "fix": "换官方 Python 版，或改用内置实现（不联网、秒启动）"}
    if ("executable doesn't exist" in t or "playwright install" in t
            or "browser was not found" in t or "chrome not found" in t):
        return {"kind": "browser",
                "why": "server 本体在，缺浏览器内核（Chromium 没下载）",
                "fix": "自动装 Chromium（约 150MB，一两分钟）"}
    if any(k in t for k in ("getaddrinfo", "enotfound", "etimedout", "econnreset",
                            "network error", "fetch failed", "socket hang up")):
        return {"kind": "net",
                "why": "连不上 npm / PyPI（国内直连经常这样）",
                "fix": "自动切国内镜像源后重试"}
    if any(k in t for k in ("is not recognized", "no such file or directory",
                            "filenotfounderror", "命令不存在", "not recognized as")):
        return {"kind": "runtime",
                "why": "启动命令依赖的运行时没装（node / uv）",
                "fix": "uv 自动补装；node 需要单独安装"}
    if "超过" in t and "秒没返回" in t:
        return {"kind": "timeout",
                "why": "握手超时：多半是第一次下载依赖，包还没拉完",
                "fix": "用更长的超时重连"}
    if any(k in t for k in ("401", "403", "unauthorized", "bad credentials",
                            "invalid token", "authentication")):
        return {"kind": "auth",
                "why": "需要 Token，或者 Token 无效 / 没权限",
                "fix": "在配置的 env 里填对应 Token"}
    if any(k in t for k in ("traceback", "attributeerror", "importerror",
                            "modulenotfounderror", "syntaxerror")):
        return {"kind": "broken",
                "why": "这个 server 和当前 SDK / Python 版本不兼容（装上也起不来）",
                "fix": "改用内置实现，或换一个版本"}
    return {"kind": "unknown", "why": "原因不明，看下面的原始输出", "fix": ""}


def _pkg_of(cmd: list) -> str:
    for a in cmd or []:
        s = str(a)
        if s.startswith("@modelcontextprotocol/") or s.startswith("mcp-server-"):
            return s
    return ""


def _builtin_base(pkg: str) -> str:
    """npm / PyPI 包名 → 内置实现名。没有对应实现就返回空。"""
    p = (pkg or "").lower().replace("%2f", "/")
    for base in ("fetch", "time", "sqlite"):
        if p.endswith("/server-" + base) or p.endswith("mcp-server-" + base):
            return base
    return ""


def _db_from(cmd: list) -> str:
    for a in cmd or []:
        s = str(a)
        if s.lower().endswith((".db", ".sqlite", ".sqlite3")):
            return s
    return ""


def _py() -> str:
    return sys.executable or "python"


def builtin_command(base: str, db: str = "") -> list[str]:
    cmd = [_py(), "-m", "app.mcpserver", base]
    if base == "sqlite":
        cmd += ["--db", db]
    return cmd


def _mark_ok(sid: str) -> None:
    """记一笔「这台机器上跑通过」。下次启动就用短超时，不再傻等 4 分钟。"""
    try:
        conf = load_config()
        srv = (conf.get("servers") or {}).get(sid)
        if srv is not None:
            srv["ok_at"] = int(time.time())
            save_config(conf)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 管理器
# ---------------------------------------------------------------------------
_SERVERS: dict[str, Server] = {}
_LOCKS: dict[str, threading.Lock] = {}
_CONNECTING: set[str] = set()
_LOCK = threading.Lock()


def _lock_for(sid: str) -> threading.Lock:
    with _LOCK:
        return _LOCKS.setdefault(sid, threading.Lock())


def _get(sid: str, cfg: dict | None = None, first: bool | None = None) -> Server:
    """按 server 加锁，不占全局锁 —— 否则一个慢的会把所有「重连」排队堵死。"""
    lk = _lock_for(sid)
    with lk:
        s = _SERVERS.get(sid)
        if s and s.ready:
            return s
        if cfg is None:
            cfg = (load_config().get("servers") or {}).get(sid) or {}
        if first is None:
            first = not cfg.get("ok_at")
        with _LOCK:
            _CONNECTING.add(sid)
        try:
            s = Server(sid, cfg).connect(first=first)
        finally:
            with _LOCK:
                _CONNECTING.discard(sid)
        _SERVERS[sid] = s
        if s.ready:
            _mark_ok(sid)
        return s


def close(sid: str | None = None):
    with _LOCK:
        if sid:
            s = _SERVERS.pop(sid, None)
            _CONNECTING.discard(sid)
        else:
            s = None
            for x in _SERVERS.values():
                try:
                    x.close()
                except Exception:
                    pass
            _SERVERS.clear()
            _CONNECTING.clear()
    if s:
        s.close()


def servers() -> dict[str, dict]:
    """所有配置过的 server 及连接状态（不主动连接，避免启动变慢）。"""
    conf = load_config()
    out = {}
    for sid, cfg in (conf.get("servers") or {}).items():
        s = _SERVERS.get(sid)
        connected = bool(s and s.ready)
        if connected:
            state, kind, why, fix = "ready", "", "", ""
        elif sid in _CONNECTING:
            state, kind, why, fix = "connecting", "", "正在连接…", ""
        elif s and s.error:
            d = diagnose(s.error)
            state, kind, why, fix = "failed", d["kind"], d["why"], d["fix"]
        else:
            state, kind, why, fix = "idle", "", "还没连（后台正在排队，稍等）", "点「重连」"
        out[sid] = {
            "id": sid,
            "connected": connected,
            "state": state,
            "kind": kind,
            "why": why,
            "fix": fix,
            "error": (s.error if s else ""),
            "tools": len(s.tools) if s else 0,
            "transport": "http" if cfg.get("url") else "stdio",
            "summary": cfg.get("summary") or " ".join(cfg.get("command") or []) or cfg.get("url", ""),
            "enabled": cfg.get("enabled", True),
        }
    return out


def connect_all() -> dict[str, dict]:
    """启动时后台并发连接（最多 3 个），不阻塞首屏。

    以前是串行 + 全局锁：fetch 冷启动要下载 40 秒，后面 6 个全在排队，
    前端看到的就是「未连接」，而且连错误都没有 —— 因为根本还没轮到它。
    """
    conf = load_config()
    todo = [(sid, cfg) for sid, cfg in (conf.get("servers") or {}).items()
            if cfg.get("enabled", True)]
    if not todo:
        return {}

    def one(item):
        sid, cfg = item
        try:
            _get(sid, cfg)
        except Exception:
            pass

    try:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=3) as ex:
            list(ex.map(one, todo))
    except Exception:
        for item in todo:
            one(item)
    return servers()


def repair(sid: str) -> dict:
    """连不上时的一条龙：诊断 → 自动修 → 重连 → 回报每一步。

    只做「有确定解」的修复，不猜：
    - 包不存在 / 包已坏 → 换内置实现（fetch / time / sqlite）
    - 缺 uv → pip 装一个
    - 网络 → 切镜像（镜像 env 在 start 时已注入，这里确认一下）
    - 缺浏览器 → 后台装 Chromium
    - 超时 → 用 240 秒的首次超时再来一次
    """
    conf = load_config()
    cfg = (conf.get("servers") or {}).get(sid)
    if not cfg:
        return {"ok": False, "output": f"没有叫 {sid} 的 server"}

    s = _SERVERS.get(sid)
    err = (s.error if s else "") or ""
    d = diagnose(err)
    kind = d["kind"]
    cmd = cfg.get("command") or []
    actions: list[dict] = []
    changed = False

    if kind in ("pkg_missing", "broken"):
        base = _builtin_base(_pkg_of(cmd))
        if base == "sqlite":
            db = _db_from(cmd)
            if not db:
                return {"ok": False, "kind": kind, "why": d["why"], "actions": actions,
                        "output": "内置 SQLite 需要一个数据库文件路径，"
                                  "请先移除它，再从「推荐」里重新接入并填路径。"}
            new_cmd = builtin_command("sqlite", db)
        elif base:
            new_cmd = builtin_command(base)
        else:
            return {"ok": False, "kind": kind, "why": d["why"], "actions": actions,
                    "output": f"{d['why']}。这个包没有内置替代，"
                              f"建议去官网确认正确的包名。{('原始输出：' + err[:300]) if err else ''}"}
        actions.append({"step": f"把命令换成内置实现：{' '.join(new_cmd[1:])}",
                        "ok": True})
        cfg["command"] = new_cmd
        cfg.pop("ok_at", None)
        changed = True

    elif kind == "runtime":
        exe = str(cmd[0]) if cmd else ""
        if "uv" in exe.lower():
            ok, log = _pip_install_uv()
            actions.append({"step": "安装 uv（uvx 的运行环境）", "ok": ok, "detail": log[-300:]})
        else:
            hint = _runtime_hint(exe)
            actions.append({"step": "缺少运行时", "ok": False, "detail": hint})
            return {"ok": False, "kind": kind, "why": d["why"], "actions": actions,
                    "output": f"{d['why']}。\n{hint}"}

    elif kind == "net":
        actions.append({"step": "已启用国内镜像（npmmirror / 清华 PyPI）", "ok": True})

    elif kind == "browser":
        job = _install_browser()
        actions.append({"step": "后台安装 Chromium", "ok": bool(job),
                        "detail": job or "装不了"})

    elif kind == "timeout":
        actions.append({"step": "改用首次启动的长超时（240 秒）重连", "ok": True})

    elif kind == "auth":
        return {"ok": False, "kind": kind, "why": d["why"], "actions": actions,
                "output": f"{d['why']}。\n在配置里补上 env（例如 GITHUB_PERSONAL_ACCESS_TOKEN），"
                          "然后点重连。"}
    elif kind == "idle":
        actions.append({"step": "只是还没连过，直接连", "ok": True})

    if changed:
        save_config(conf)

    close(sid)
    s2 = _get(sid, cfg, first=True)
    if s2.ready:
        return {"ok": True, "kind": kind, "why": d["why"], "actions": actions,
                "output": f"{sid} 已连上，{len(s2.tools)} 个工具可用。"}
    d2 = diagnose(s2.error)
    return {"ok": False, "kind": d2["kind"], "why": d2["why"], "actions": actions,
            "output": f"自动修复没能解决。{d2['why']}\n{(s2.error or '')[:600]}"}


def _pip_install_uv() -> tuple[bool, str]:
    """用当前解释器装 uv。走清华源，避免卡在国外 PyPI。"""
    try:
        from . import shellrun
        cmd = (f'"{_py()}" -m pip install -U uv '
               f'-i {MIRROR_PYPI} --disable-pip-version-check')
        r = shellrun.run(cmd, timeout=300)
        ok = r.get("code") == 0
        return ok, (r.get("output") or "")[-600:]
    except Exception as e:                      # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"


def _runtime_hint(exe: str) -> str:
    exe = (exe or "").lower()
    if "node" in exe or "npx" in exe:
        return ("这台机器没装 Node.js。装一个 LTS 版就行：\n"
                "  Windows: winget install OpenJS.NodeJS.LTS\n"
                "  Ubuntu/Debian: sudo apt install -y nodejs npm\n"
                "  Android/Termux: pkg install nodejs\n"
                "  或者把这类 server 换成内置实现（不需要 node）。")
    if "uv" in exe:
        return "缺 uv。点「修复并重连」会自动装；也可手动：pip install -U uv"
    return f"找不到命令 {exe}，先确认它装了、并且在 PATH 里。"


def _install_browser() -> str:
    """Chromium 下载是分钟级的，丢后台，别把请求线程挂住。"""
    try:
        from . import shellrun
        r = shellrun.run("npx -y playwright install chromium",
                         timeout=shellrun.LONG_TIMEOUT, background=True)
        return str(r.get("job") or "")
    except Exception:                           # noqa: BLE001
        return ""



def catalog() -> list[dict]:
    """所有已连接 server 的工具清单（名字 + 一句话），给提示词用。"""
    items = []
    for sid, s in list(_SERVERS.items()):
        if not s.ready:
            continue
        for t in s.tools:
            items.append({"server": sid, "name": t["name"],
                          "desc": (t["description"] or "").splitlines()[0][:110]})
    return items


def catalog_text(max_per_server: int = 12) -> str:
    """塞进系统提示的那几行：只报名字，不报 schema。"""
    rows, total = [], 0
    for sid, s in list(_SERVERS.items()):
        if not s.ready:
            continue
        names = [t["name"] for t in s.tools]
        total += len(names)
        shown = ", ".join(names[:max_per_server])
        more = f" …还有 {len(names) - max_per_server} 个" if len(names) > max_per_server else ""
        rows.append(f"- {sid}（{len(names)} 个）：{shown}{more}")
    if not rows:
        return ""
    return ("## 已接入的 MCP 外部工具\n"
            + "\n".join(rows)
            + f"\n共 {total} 个。用 `mcp` 工具调：action=list 看清单，"
              "action=schema 看某个工具要什么参数，action=call 执行。"
              "这些不是内置工具，参数结构必须先 schema 再 call，不要猜。")


# ---------------------------------------------------------------------------
# 给 agent 的入口
# ---------------------------------------------------------------------------
def handle(action: str, args: dict) -> dict:
    action = (action or "list").strip().lower()

    if action in ("list", "servers", ""):
        conf = load_config().get("servers") or {}
        if not conf:
            return {"ok": True, "output": (
                "还没有接入任何 MCP server。\n"
                "内置的三个（不用装任何东西）：fetch 抓网页 / time 时区 / sqlite 查库。\n"
                "接入方式：mcp action=add name=fetch command=\"" + _py() +
                " -m app.mcpserver fetch\"\n"
                "外部 server 例：npx -y @modelcontextprotocol/server-github（或 url=https://… 接远程的）。")}
        live = servers()
        lines = []
        for sid, info in live.items():
            if info["connected"]:
                s = _SERVERS.get(sid)
                names = ", ".join(t["name"] for t in (s.tools if s else [])[:20])
                lines.append(f"- {sid} ✓ {info['tools']} 个工具：{names}")
            else:
                why = info.get("why") or (info.get("error") or "")[:150] or "还没连"
                fix = f"（修复：action=repair server={sid}）" if info.get("kind") else \
                      f"（要连上：action=connect server={sid}）"
                lines.append(f"- {sid} ✗ {why}{fix}")
        return {"ok": True, "output": "\n".join(lines)}

    if action == "connect":
        sid = (args.get("server") or args.get("name") or "").strip()
        if sid:
            cfg = (load_config().get("servers") or {}).get(sid)
            if not cfg:
                return {"ok": False, "output": f"没有叫 {sid} 的 server"}
            close(sid)
            s = _get(sid, cfg, first=True)
            if not s.ready:
                d = diagnose(s.error)
                return {"ok": False, "kind": d["kind"], "why": d["why"],
                        "output": f"{sid} 连不上。\n原因：{d['why']}\n"
                                  f"下一步：{d['fix'] or '看原始输出'}\n\n"
                                  f"原始输出：{(s.error or '')[:600]}"}
            return {"ok": True, "output": f"{sid} 已连上，{len(s.tools)} 个工具"}
        connect_all()
        return {"ok": True, "output": json.dumps(servers(), ensure_ascii=False, indent=2)}

    if action == "add":
        sid = args.get("server") or args.get("name") or ""
        cfg: dict = {}
        if args.get("url"):
            cfg["url"] = str(args["url"]).strip()
            if args.get("headers"):
                cfg["headers"] = args["headers"]
        else:
            cmd = args.get("command") or args.get("cmd") or ""
            if not cmd:
                return {"ok": False, "output": "要么给 command（本地 server），要么给 url（远程 server）"}
            cfg["command"] = _split_cmd(cmd) if isinstance(cmd, str) else list(cmd)
            if args.get("env"):
                cfg["env"] = args["env"]
        if args.get("summary"):
            cfg["summary"] = str(args["summary"])
        info = add_server(sid, cfg)
        # 新接入的一定是「第一次」，要下载依赖，给 240 秒
        s = _get(info["id"], info["config"], first=True)
        if s.ready:
            return {"ok": True, "output": f"已接入 {info['id']}，{len(s.tools)} 个工具可用"}
        d = diagnose(s.error)
        return {"ok": False, "kind": d["kind"], "why": d["why"],
                "output": (f"已保存 {info['id']}，但连不上。\n"
                           f"原因：{d['why']}\n"
                           f"下一步：{d['fix'] or '看下面的原始输出'}\n\n"
                           f"原始输出：{(s.error or '')[:600]}")}

    if action == "repair":
        sid = (args.get("server") or args.get("name") or "").strip()
        if not sid:
            return {"ok": False, "output": "要指定 server"}
        return repair(sid)

    if action == "remove":
        sid = (args.get("server") or args.get("name") or "").strip()
        return {"ok": True, "output": json.dumps(remove_server(sid), ensure_ascii=False)}

    if action == "schema":
        sid = (args.get("server") or "").strip()
        tool = (args.get("tool") or "").strip()
        if not sid or not tool:
            return {"ok": False, "output": "要同时给 server 和 tool"}
        s = _get(sid)
        t = s._tool_index.get(tool)
        if not t:
            close_names = ", ".join(list(s._tool_index)[:30])
            return {"ok": False, "output": f"{sid} 里没有 {tool}。有这些：{close_names}"}
        return {"ok": True, "output": f"{tool}\n{t['description']}\n参数 schema：\n"
                                      + json.dumps(t["schema"], ensure_ascii=False, indent=2)}

    if action == "call":
        sid = (args.get("server") or "").strip()
        tool = (args.get("tool") or "").strip()
        if not sid or not tool:
            return {"ok": False, "output": "要同时给 server 和 tool"}
        payload = args.get("arguments") or args.get("args") or {}
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except Exception:
                return {"ok": False, "output": "arguments 要是对象，不是字符串"}
        s = _get(sid)
        if not s.ready:
            return {"ok": False, "output": f"{sid} 没连上：{s.error}"}
        t0 = time.time()
        try:
            res = s.call(tool, payload,
                         float(args.get("timeout") or CALL_TIMEOUT))
        except MCPError as e:
            return {"ok": False, "output": f"调用失败：{e}"}
        cost = time.time() - t0
        text = res.get("text") or "(没有返回文本)"
        if res.get("is_error"):
            return {"ok": False, "output": text[:8000]}
        return {"ok": True, "output": f"{text[:12000]}\n\n（{tool} · {cost:.1f}s）"}

    return {"ok": False, "output": f"不认识的 action：{action}"
                                   "（用 list/connect/add/repair/remove/schema/call）"}


# ---------------------------------------------------------------------------
# 预设：照着社区里最常用、又真的能跑的来
# ---------------------------------------------------------------------------
PRESETS: list[dict] = [
    {"id": "filesystem", "name": "文件系统",
     "command": "npx -y @modelcontextprotocol/server-filesystem {dir}",
     "summary": "读写指定目录（沙箱外碰不到）", "need": "node"},
    {"id": "fetch", "name": "网页抓取",
     "command": "{py} -m app.mcpserver fetch",
     "summary": "网页转干净文本（内置，秒启动；也能换 uvx mcp-server-fetch）",
     "need": "无（内置）"},
    {"id": "github", "name": "GitHub",
     "command": "npx -y @modelcontextprotocol/server-github",
     "summary": "仓库/Issue/PR 读写", "need": "node + GITHUB_TOKEN",
     "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": ""}},
    {"id": "sqlite", "name": "SQLite",
     "command": "{py} -m app.mcpserver sqlite --db {db}",
     "summary": "只读查本地库（内置；官方 Python 包已与 SDK 不兼容）", "need": "无（内置）"},
    {"id": "memory", "name": "知识图谱记忆",
     "command": "npx -y @modelcontextprotocol/server-memory",
     "summary": "实体-关系图，长期记忆", "need": "node"},
    {"id": "sequential-thinking", "name": "结构化思考",
     "command": "npx -y @modelcontextprotocol/server-sequential-thinking",
     "summary": "把复杂推理拆成可回退的步骤", "need": "node"},
    {"id": "puppeteer", "name": "浏览器自动化",
     "command": "npx -y @modelcontextprotocol/server-puppeteer",
     "summary": "截图/点击/填表（比内置浏览器更重的场景）", "need": "node + Chromium"},
    {"id": "time", "name": "时间与时区",
     "command": "{py} -m app.mcpserver time",
     "summary": "现在几点、时区换算（内置，秒启动）", "need": "无（内置）"},
    {"id": "git", "name": "Git 仓库",
     "command": "uvx mcp-server-git --repository {dir}",
     "summary": "diff/log/blame 结构化读取", "need": "python + uv（首次要下载）"},
]


def preset_by_id(sid: str) -> dict | None:
    for p in PRESETS:
        if p["id"] == sid:
            return p
    return None
