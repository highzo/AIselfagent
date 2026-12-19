"""内置浏览器（人机共用）。

不弹任何原生浏览器窗口 —— 内核进程在后台跑（--headless=new），
画面用 CDP 的 screencast 实时推到右侧面板里，用户的点击 / 滚轮 / 键盘
再原路送回内核。看到的就是应用自己的浏览器，跟豆包那种内嵌浏览器一样。

为什么不是「自己写个内核」：Chrome / Edge / 豆包 / 微信内置浏览器，
全世界的「自研浏览器」都是自己做外壳、内核用 Chromium。从零写排版引擎
不是一个人几年能干完的事。这里只换了一种取内核的方式 —— 借系统里已有的
Edge / Chrome / Chromium（0 MB 下载，永远是最新版），外壳和交互是我们自己的。

    · 登录在一次就够：登录态落在 data/browser/profile，重启后还在
    · 扫码 / 验证码 / 密码框都在面板里直接看、直接填，不用切窗口
    · 智能体通过 CDP 操作**同一个**标签页，人和 AI 共用一份登录态

对外：status / launch / goto / frame / stream / set_viewport / mouse /
click / type_text / press / scroll / read / shot / back / forward / reload /
new_tab / close_tab / reset。所有调用共用一把锁，多个请求同时打进来也
不会把 CDP 会话搅乱。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import queue
import re
import shutil
import socket
import struct
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from collections import deque
from pathlib import Path
from typing import Iterator

from . import browser as _plain
from . import config

BROWSER_DIR = config.DATA_DIR / "browser"
PROFILE_DIR = BROWSER_DIR / "profile"
PORT_FILE = BROWSER_DIR / "port.txt"
for _d in (BROWSER_DIR, PROFILE_DIR):
    _d.mkdir(parents=True, exist_ok=True)

_LOCK = threading.RLock()
_STATE: dict = {
    "proc": None, "port": 0, "tab": "", "cdp": None, "ws": None,
    "url": "", "title": "", "error": "", "started": 0.0,
    # 面板尺寸：页面按面板的真实像素排版，画面 1:1 送去，字才不糊。
    # 0 表示「前端还没报过」，这时不要去覆盖已有视口（多客户端会互相打架）
    "vw": 0, "vh": 0, "dpr": 1.0, "streams": 0,
}

VIEW_W, VIEW_H = 1400, 900
NAV_TIMEOUT = 18.0


# --------------------------------------------------------------- WebSocket
class _WS:
    """最小 WebSocket 客户端（RFC6455，只跑在 127.0.0.1 上）。

    标准库没有 ws 客户端，而 CDP 只认 ws。这里手写握手 + 帧收发，
    够用就行：文本帧、分片、ping/pong、超长帧（截图 base64 会超过 64KB）。
    """

    def __init__(self, url: str, timeout: float = 10.0):
        u = urllib.parse.urlparse(url)
        self.sock = socket.create_connection((u.hostname or "127.0.0.1",
                                              u.port or 80), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        path = u.path or "/"
        if u.query:
            path += "?" + u.query
        req = (f"GET {path} HTTP/1.1\r\nHost: {u.netloc}\r\n"
               "Upgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("握手被对端关闭")
            buf += chunk
            if len(buf) > 65536:
                raise ConnectionError("握手响应异常")
        head, self._buf = buf.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise ConnectionError("WebSocket 握手失败：" +
                                  head.split(b"\r\n")[0].decode("latin-1"))
        # 读线程和调用线程都会往同一个 sock 写（recv 里要回 pong），得串起来
        self._send_lock = threading.Lock()

    # -- 收发 ------------------------------------------------------------
    def _read(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("连接已断开")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def send(self, text: str):
        payload = text.encode("utf-8")
        n = len(payload)
        head = bytearray([0x81])
        if n < 126:
            head.append(0x80 | n)
        elif n < 65536:
            head.append(0x80 | 126)
            head += struct.pack(">H", n)
        else:
            head.append(0x80 | 127)
            head += struct.pack(">Q", n)
        mask = os.urandom(4)
        head += mask
        masked = bytearray(payload)
        for i in range(n):
            masked[i] ^= mask[i & 3]
        with self._send_lock:
            self.sock.sendall(bytes(head) + bytes(masked))

    def recv(self, timeout: float = 20.0) -> dict:
        deadline = time.time() + max(0.05, timeout)
        while True:
            left = deadline - time.time()
            if left <= 0:
                raise TimeoutError("等待 CDP 响应超时")
            self.sock.settimeout(left)
            op, data = self._frame()
            if op == 0x8:
                raise ConnectionError("浏览器关掉了连接")
            if op == 0x9:                       # ping → pong
                self._pong(data)
                continue
            if op == 0xA:                       # pong 忽略
                continue
            try:
                return json.loads(data.decode("utf-8", "replace"))
            except Exception:
                continue

    def _pong(self, data: bytes):
        mask = os.urandom(4)
        body = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
        with self._send_lock:
            self.sock.sendall(bytes([0x8A, 0x80 | len(data)]) + mask + body)

    def _frame(self) -> tuple[int, bytes]:
        b1, b2 = self._read(2)
        fin, op = b1 & 0x80, b1 & 0x0F
        masked, ln = b2 & 0x80, b2 & 0x7F
        if ln == 126:
            ln = struct.unpack(">H", self._read(2))[0]
        elif ln == 127:
            ln = struct.unpack(">Q", self._read(8))[0]
        mask = self._read(4) if masked else b""
        data = self._read(ln) if ln else b""
        if masked and data:
            data = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
        if not fin and op in (0x1, 0x2):        # 分片：攒到最后一帧
            pieces = [data]
            while True:
                b1, b2 = self._read(2)
                ln = b2 & 0x7F
                if ln == 126:
                    ln = struct.unpack(">H", self._read(2))[0]
                elif ln == 127:
                    ln = struct.unpack(">Q", self._read(8))[0]
                m = self._read(4) if (b2 & 0x80) else b""
                part = self._read(ln) if ln else b""
                if m and part:
                    part = bytes(b ^ m[i & 3] for i, b in enumerate(part))
                pieces.append(part)
                if b1 & 0x80:
                    break
            data = b"".join(pieces)
        return op, data

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass


class _Cdp:
    """一条到某个标签页的 CDP 会话。

    只开一条 WebSocket，一个读线程专门收包：响应按 id 交给等它的调用，
    推送（screencastFrame / 各种 event）进队列。这样「推流」和「点一下」
    能同时在跑 —— 早先同步读的写法，一推流就没法再发命令了。
    """

    def __init__(self, ws_url: str):
        self.ws = _WS(ws_url, timeout=8)
        self.n = 0
        self.events: deque = deque(maxlen=80)
        self.frames: queue.Queue = queue.Queue(maxsize=2)
        self.screencast_on = False
        self._pending: dict[int, list] = {}
        self._plock = threading.RLock()
        self._closed = False
        self._t = threading.Thread(target=self._reader, name="cdp-reader", daemon=True)
        self._t.start()

    # -- 读线程 ----------------------------------------------------------
    def _reader(self):
        while not self._closed:
            try:
                msg = self.ws.recv(3600)
            except TimeoutError:
                continue
            except Exception:                   # 连接断了 / 被 close()
                break
            mid = msg.get("id")
            if mid is not None:
                with self._plock:
                    slot = self._pending.pop(mid, None)
                if slot:
                    slot[0] = msg
                    slot[1].set()
                continue
            method = msg.get("method") or ""
            if method == "Page.screencastFrame":
                p = msg.get("params") or {}
                fr = {"d": p.get("data") or "", "sid": p.get("sessionId"),
                      "t": time.time()}
                try:
                    self.frames.put_nowait(fr)
                except queue.Full:             # 慢客户端：丢掉旧的，保最新
                    try:
                        self.frames.get_nowait()
                    except queue.Empty:
                        pass
                    try:
                        self.frames.put_nowait(fr)
                    except queue.Full:
                        pass
                if fr["sid"] is not None:      # 必须回 ack，否则内核不再发下一帧
                    self.fire("Page.screencastFrameAck", {"sessionId": fr["sid"]})
                continue
            self.events.append(msg)
        # 连接没了：把还在等响应的调用全部叫醒，别让它们干等到超时
        with self._plock:
            for slot in self._pending.values():
                slot[1].set()
            self._pending.clear()

    # -- 发命令 ----------------------------------------------------------
    def call(self, method: str, params: dict | None = None, timeout: float = 25.0):
        if self._closed:
            raise ConnectionError("CDP 会话已关闭")
        with self._plock:
            self.n += 1
            mid = self.n
            slot: list = [None, threading.Event()]
            self._pending[mid] = slot
        try:
            self.ws.send(json.dumps({"id": mid, "method": method,
                                     "params": params or {}}))
        except Exception:
            with self._plock:
                self._pending.pop(mid, None)
            raise
        if not slot[1].wait(timeout):
            with self._plock:
                self._pending.pop(mid, None)
            raise TimeoutError(f"{method} 超时")
        msg = slot[0]
        if msg is None:
            raise ConnectionError("CDP 连接已断开")
        if "error" in msg:
            raise RuntimeError(str((msg["error"] or {}).get("message") or msg["error"]))
        return msg.get("result") or {}

    def fire(self, method: str, params: dict | None = None):
        """只发不等回（ack 这类高频小包）。"""
        with self._plock:
            self.n += 1
            mid = self.n
        try:
            self.ws.send(json.dumps({"id": mid, "method": method,
                                     "params": params or {}}))
        except Exception:
            pass

    def js(self, expr: str, timeout: float = 15.0):
        r = self.call("Runtime.evaluate", {
            "expression": expr, "returnByValue": True,
            "awaitPromise": True, "userGesture": True}, timeout=timeout)
        if r.get("exceptionDetails"):
            d = r["exceptionDetails"]
            ex = d.get("exception") or {}
            # description 才是真正的堆栈；只取 text 会永远看到一句没用的 "Uncaught"
            msg = ex.get("description") or ex.get("value") or d.get("text") or "页面脚本报错"
            raise RuntimeError(str(msg)[:600])
        return (r.get("result") or {}).get("value")

    # -- 推流 ------------------------------------------------------------
    def screencast_start(self, w: int, h: int, quality: int = 60):
        if self.screencast_on:
            return
        self.frames = queue.Queue(maxsize=2)
        self.call("Page.startScreencast", {
            "format": "jpeg", "quality": int(quality),
            "maxWidth": int(w), "maxHeight": int(h),
            "everyNthFrame": 1}, timeout=10)
        self.screencast_on = True

    def screencast_stop(self):
        if not self.screencast_on:
            return
        self.screencast_on = False
        try:
            self.call("Page.stopScreencast", timeout=5)
        except Exception:
            pass

    def close(self):
        self._closed = True
        try:
            self.ws.close()
        except Exception:
            pass


# ------------------------------------------------------------- 进程 / 端口
def _http(port: int, path: str, method: str = "GET", timeout: float = 8.0):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method)
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
    return json.loads(body.decode("utf-8", "replace")) if body else {}


def _free_port(start: int = 9333) -> int:
    for p in range(start, start + 40):
        if _port_free(p):
            return p
    return start


def _port_free(p: int) -> bool:
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", p))
            return True
        except OSError:
            return False


def _port() -> int:
    if _STATE["port"]:
        return int(_STATE["port"])
    try:
        p = int(PORT_FILE.read_text(encoding="utf-8").strip() or 0)
    except Exception:
        p = 0
    _STATE["port"] = p
    return p


def _alive() -> bool:
    p = _port()
    if not p:
        return False
    try:
        v = _http(p, "/json/version", timeout=1.5)
        return bool(v.get("webSocketDebuggerUrl") or v.get("Browser"))
    except Exception:
        return False


def _headless() -> bool:
    """默认无头 —— 不弹原生窗口，画面走面板。

    想在系统里看见那个真窗口（排障用），设 AISELFAGENT_BROWSER_VISIBLE=1。
    没有图形界面（服务器 / 开发板）时永远无头。
    """
    if os.environ.get("AISELFAGENT_BROWSER_VISIBLE") == "1":
        if os.name != "nt":
            return not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
        return False
    return True


def _flags() -> list[str]:
    if os.name == "nt":
        return []
    out = ["--disable-dev-shm-usage"]
    try:
        if os.geteuid() == 0:      # type: ignore[attr-defined]
            out += ["--no-sandbox", "--disable-setuid-sandbox"]
    except Exception:
        pass
    return out


def _spawn(port: int, url: str) -> dict:
    exe = _plain.find_browser()
    if not exe:
        return {"ok": False, "error": ("没找到浏览器内核。装一个 Edge / Chrome / Chromium "
                                       "就能用内置浏览器（Windows 一般自带 Edge）")}
    cmd = [exe,
           f"--remote-debugging-port={port}",
           f"--user-data-dir={PROFILE_DIR}",
           "--remote-allow-origins=*",
           "--no-first-run", "--no-default-browser-check",
           "--disable-blink-features=AutomationControlled",
           "--disable-features=Translate,MediaRouter,OptimizationHints",
           "--disable-background-timer-throttling",
           "--disable-renderer-backgrounding",
           "--disable-backgrounding-occluded-windows",
           f"--window-size={VIEW_W},{VIEW_H}",
           *_flags()]
    if _headless():
        cmd += ["--headless=new", "--hide-scrollbars", "--mute-audio",
                "--disable-gpu", "--force-device-scale-factor=1"]
    cmd.append(url or "about:blank")
    try:
        proc = subprocess.Popen(cmd, close_fds=True,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"启动浏览器失败：{type(e).__name__}: {e}"}
    _STATE["proc"] = proc
    _STATE["started"] = time.time()
    # 先记住端口，否则 _alive() 会去读旧端口，一辈子等不到
    _STATE["port"] = port
    try:
        PORT_FILE.write_text(str(port), encoding="utf-8")
    except Exception:
        pass

    end = time.time() + 20
    while time.time() < end:
        if _alive():
            return {"ok": True, "port": port, "pid": proc.pid}
        if proc.poll() is not None and time.time() - _STATE["started"] > 3:
            # 进程秒退：最常见是同一个 profile 被另一个实例占着
            return {"ok": False, "error": (
                "浏览器没起来。多半是上一次的窗口还开着（同一个登录目录只能有一个实例）。"
                "把残留的浏览器窗口关掉再试。")}
        time.sleep(0.3)
    return {"ok": False, "error": "浏览器启动超时（20 秒）。可能是安全软件拦了调试端口。"}


# ------------------------------------------------------------------ 标签页
def _targets(port: int | None = None) -> list[dict]:
    try:
        rows = _http(port or _port(), "/json/list", timeout=6)
        return [r for r in rows if r.get("type") == "page"]
    except Exception:
        return []


def _new_tab(url: str) -> dict:
    port = _port()
    for method in ("PUT", "GET"):
        try:
            return _http(port, "/json/new?" + urllib.parse.quote(url, safe=":/?=&%#"), method)
        except Exception:
            continue
    try:                                   # 老内核只认 GET
        return _http(port, "/json/new?" + urllib.parse.quote(url, safe=""), "GET")
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)}


def _attach(tab: dict | None = None) -> _Cdp:
    port = _port()
    if _STATE["cdp"] and not tab:
        return _STATE["cdp"]
    rows = _targets(port)
    if tab:
        rows = [r for r in rows if r.get("id") == tab.get("id")] or rows
    if not rows:
        _new_tab("about:blank")
        time.sleep(0.4)
        rows = _targets(port)
    if not rows:
        raise RuntimeError("没有可用的标签页")
    pick = rows[0]
    for r in rows:
        if r.get("id") == _STATE.get("tab"):
            pick = r
    url = pick.get("webSocketDebuggerUrl")
    if not url:
        raise RuntimeError("标签页没有调试地址")
    cdp = _Cdp(url)
    try:
        cdp.call("Page.enable", timeout=8)
        cdp.call("Runtime.enable", timeout=8)
    except Exception:
        pass
    # 越早装越好：页面加载期的 console.error / 未捕获异常也要收得到
    try:
        _install_probe(cdp)
    except Exception:
        pass
    _STATE["cdp"] = cdp
    _STATE["tab"] = pick.get("id") or ""
    _STATE["url"] = pick.get("url") or ""
    _STATE["title"] = pick.get("title") or ""
    try:
        _apply_ua(cdp)
    except Exception:
        pass
    # 重连后把面板尺寸和下载目录重新贴上去（前端还没报尺寸就先不贴）
    try:
        if _STATE.get("vw") and _STATE.get("vh"):
            _apply_viewport(cdp, _STATE["vw"], _STATE["vh"], _STATE["dpr"])
        _apply_downloads(cdp)
    except Exception:
        pass
    return cdp


def _drop():
    try:
        if _STATE.get("cdp"):
            _STATE["cdp"].close()
    except Exception:
        pass
    _STATE["cdp"] = None
    # 换了会话，注入过的收集器就没了，下次连上要重装
    try:
        _PROBE["on"] = False
    except Exception:
        pass


def _cdp() -> _Cdp:
    """拿到可用会话；坏了就重连一次。"""
    if _STATE.get("cdp"):
        return _STATE["cdp"]
    return _attach()


def _retry(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except (ConnectionError, TimeoutError, OSError, RuntimeError):
        _drop()
        return fn(*a, **kw)


# ------------------------------------------------------------- 视口 / 下载
def _apply_viewport(c: _Cdp, w: int, h: int, dpr: float):
    """把页面排版尺寸改成面板尺寸。

    deviceScaleFactor 用 DPR 时，截图像素 = CSS 像素 × DPR。面板 560 宽、
    DPR=2 就得到 1120px 的清晰画面，再缩到 560 显示 —— 文字是清的，
    不是把 1400px 的整页硬压成一条模糊的纸。
    """
    w = max(320, min(3200, int(w or 1200)))
    h = max(240, min(2400, int(h or 800)))
    c.call("Emulation.setDeviceMetricsOverride", {
        "width": w, "height": h, "deviceScaleFactor": float(dpr or 1.0),
        "mobile": False, "screenWidth": w, "screenHeight": h,
        "screenOrientation": {"type": "portraitPrimary", "angle": 0},
    }, timeout=10)
    return w, h


def _apply_ua(c: _Cdp):
    """把 UA 里的 Headless 抹掉。

    无头模式默认的 UA 带 HeadlessChrome，很多站点（百度、淘宝、12306）
    看到就直接丢验证码出来。内核还是同一个，UA 换成普通 Chrome 即可。
    """
    ua = ""
    try:
        ua = str(c.js("navigator.userAgent") or "")
    except Exception:
        return
    if not ua or "Headless" not in ua:
        return
    clean = (ua.replace("HeadlessChrome", "Chrome")
               .replace("HeadlessEdge", "Edg")
               .replace("Headless", ""))
    try:
        c.call("Emulation.setUserAgentOverride", {
            "userAgent": clean,
            "acceptLanguage": "zh-CN,zh;q=0.9,en;q=0.8",
            "platform": "Win32" if os.name == "nt" else "Linux x86_64",
        }, timeout=8)
    except Exception:
        pass


def _apply_downloads(c: _Cdp):
    """页面里点「下载」的东西直接落到工作区，不弹系统保存对话框。"""
    try:
        target = config.get_workspace() / "下载"
        target.mkdir(parents=True, exist_ok=True)
        c.call("Page.setDownloadBehavior",
               {"behavior": "allow", "downloadPath": str(target)}, timeout=8)
    except Exception:
        pass


def set_viewport(w: int = 0, h: int = 0, dpr: float = 1.0) -> dict:
    """前端的 ResizeObserver 调这个：面板多大，页面就多大。"""
    # 面板越宽，倍数越往下收：画面宽度封顶 1800px，再大只是白烧带宽
    try:
        w0 = max(320, min(3200, int(w or 1200)))
        dpr = max(1.0, min(float(dpr or 1.0), 1800.0 / w0, 2.0))
    except Exception:
        dpr = 1.0
    with _LOCK:
        try:
            c = _cdp()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}
        try:
            w2, h2 = _apply_viewport(c, w, h, dpr)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}
        _STATE.update({"vw": w2, "vh": h2, "dpr": float(dpr or 1.0)})
        # 推流有 max 尺寸，视口变了要重开一次，否则画面会带黑边/发虚
        if c.screencast_on:
            c.screencast_stop()
            try:
                c.screencast_start(int(w2 * float(dpr or 1.0)),
                                   int(h2 * float(dpr or 1.0)))
            except Exception:
                pass
        return {"ok": True, "w": w2, "h": h2, "dpr": float(dpr or 1.0)}


def stream(max_seconds: float = 1800.0, quality: int = 55) -> Iterator[dict]:
    """SSE 用的画面流：内核一渲染完就推一帧过来，不靠前端轮询。

    产出两种事件：
      {"t": "f", "d": "<base64 jpeg>", "w":…, "h":…, "url":…, "title":…}
      {"t": "p"}   心跳（让前端知道连接还活着，也顺便冲刷代理缓冲）
    """
    with _LOCK:
        if not _alive():
            yield {"t": "e", "error": "浏览器没在跑"}
            return
        c = _cdp()
        vw = _STATE.get("vw") or VIEW_W
        vh = _STATE.get("vh") or VIEW_H
        dpr = _STATE.get("dpr") or 1.0
        w, h = int(vw * dpr), int(vh * dpr)
        c.screencast_start(w, h, quality)
        _STATE["streams"] += 1
    end = time.time() + max_seconds
    last_meta = 0.0
    sent = {"url": "", "title": ""}

    def _meta():
        """地址和标题单独报一次：页面不动的时候没有新帧，但标题可能变了。"""
        try:
            tabs = _targets()
        except Exception:
            return None
        cur = next((t for t in tabs if t.get("id") == _STATE.get("tab")), None)
        if not cur:
            return None
        _STATE["url"] = cur.get("url") or _STATE["url"]
        _STATE["title"] = cur.get("title") or _STATE["title"]
        if (_STATE["url"], _STATE["title"]) == (sent["url"], sent["title"]):
            return None
        sent["url"], sent["title"] = _STATE["url"], _STATE["title"]
        return {"t": "m", "url": sent["url"], "title": sent["title"],
                "w": _STATE["vw"], "h": _STATE["vh"]}

    try:
        while time.time() < end:
            try:
                fr = c.frames.get(timeout=1.2)
            except queue.Empty:
                if not _alive():
                    break
                m = _meta()
                if m:
                    yield m
                yield {"t": "p"}
                continue
            data = fr.get("d") or ""
            if not data:
                continue
            # 地址/标题跟着帧走，但不用每帧都去查（那是 HTTP 请求）
            now = time.time()
            if now - last_meta > 1.0:
                last_meta = now
                m = _meta()
                if m:
                    yield m
            yield {"t": "f", "d": data, "w": _STATE["vw"], "h": _STATE["vh"],
                   "dpr": _STATE["dpr"], "url": sent["url"] or _STATE["url"],
                   "title": sent["title"] or _STATE["title"]}
    finally:
        with _LOCK:
            _STATE["streams"] = max(0, _STATE["streams"] - 1)
            if _STATE["streams"] <= 0:
                try:
                    c.screencast_stop()
                except Exception:
                    pass


# -------------------------------------------------------------------- 启动
def _prune_tabs(keep: str = ""):
    """只留一个标签页。上次是被硬杀的话，内核会把旧标签页全恢复出来。"""
    rows = _targets()
    if len(rows) <= 1:
        return
    keep = keep or _STATE.get("tab") or ""
    for r in rows:
        if r.get("id") and r.get("id") != keep:
            try:
                _http(_port(), f"/json/close/{r['id']}", timeout=4)
            except Exception:
                pass


def launch(url: str = "", show: bool = True) -> dict:
    """确保浏览器在跑；url 非空就在当前标签打开它。"""
    with _LOCK:
        if not _alive():
            _drop()
            # 上次用的端口可能被别的程序占了，占着就换一个
            port = _port()
            if not port or not _port_free(port):
                port = _free_port()
            # 先开空白页：UA 等设置在连上后才会生效，一上来就导航会带着无头特征
            r = _spawn(port, "about:blank")
            if not r.get("ok"):
                _STATE["error"] = r.get("error", "")
                return r
            _STATE["error"] = ""
            _STATE["cdp"] = None
            _STATE["tab"] = ""
            if url:
                time.sleep(0.8)
        if url:
            goto(url)
        else:
            try:
                _cdp()
            except Exception as e:  # noqa: BLE001
                return {"ok": False, "error": f"连不上浏览器：{e}"}
        try:
            _prune_tabs()
        except Exception:
            pass
        return status()


def status() -> dict:
    with _LOCK:
        alive = _alive()
        info = {"ok": True, "running": alive, "port": _port() if alive else 0,
                "profile": str(PROFILE_DIR), "headless": _headless(),
                "builtin": True, "streams": _STATE.get("streams", 0),
                "vw": _STATE.get("vw"), "vh": _STATE.get("vh"),
                "url": _STATE.get("url", ""), "title": _STATE.get("title", ""),
                "browser": Path(_plain.find_browser() or "").stem,
                "error": _STATE.get("error", "")}
        if alive:
            tabs = _targets()
            info["tabs"] = [{"id": t.get("id"), "url": t.get("url"),
                             "title": t.get("title")} for t in tabs][:12]
            cur = next((t for t in tabs if t.get("id") == _STATE.get("tab")), None)
            if cur:
                info["url"] = cur.get("url") or info["url"]
                info["title"] = cur.get("title") or info["title"]
        return info


def shutdown() -> dict:
    with _LOCK:
        _drop()
        # 先请内核自己退出：硬杀会被记成「崩溃」，下次启动就把旧标签页全恢复出来
        try:
            port = _port()
            if port and _alive():
                ver = _http(port, "/json/version", timeout=3)
                burl = ver.get("webSocketDebuggerUrl")
                if burl:
                    b = _Cdp(burl)
                    try:
                        b.call("Browser.close", timeout=5)
                    finally:
                        b.close()
        except Exception:
            pass
        proc = _STATE.get("proc")
        try:
            if proc and proc.poll() is None:
                time.sleep(0.4)
                if proc.poll() is None:
                    proc.terminate()
        except Exception:
            pass
        _STATE.update({"proc": None, "tab": "", "url": "", "title": ""})
        try:
            PORT_FILE.unlink()
        except Exception:
            pass
        _STATE["port"] = 0
        return {"ok": True}


def reset() -> dict:
    """清空登录态：关掉浏览器，删掉 profile，下次从干净状态开始。"""
    with _LOCK:
        shutdown()
        time.sleep(0.6)
        try:
            shutil.rmtree(PROFILE_DIR, ignore_errors=True)
        except Exception:
            pass
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        try:
            PORT_FILE.unlink()
        except Exception:
            pass
        _STATE["port"] = 0
        return {"ok": True, "note": "登录态已清空"}


# ------------------------------------------------------------------ 动作
def goto(url: str) -> dict:
    url = (url or "").strip()
    if not url:
        return {"ok": False, "error": "地址是空的"}
    if not url.startswith(("http://", "https://", "about:", "file:", "chrome://")):
        if " " in url or "." not in url:
            return {"ok": False, "error": "不是有效网址"}
        url = "https://" + url

    def _go():
        with _LOCK:
            c = _cdp()
            _install_probe(c)          # 导航前装好，加载期的报错才不会漏
            c.call("Page.navigate", {"url": url}, timeout=20)
            end = time.time() + NAV_TIMEOUT
            while time.time() < end:
                time.sleep(0.25)
                try:
                    if c.js("document.readyState") == "complete":
                        break
                except Exception:
                    pass
            try:
                cur = c.js("location.href") or url
                title = c.js("document.title") or ""
            except Exception:
                cur, title = url, ""
            _STATE["url"], _STATE["title"] = cur, title
            return {"ok": True, "url": cur, "title": title}
    try:
        return _retry(_go)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"打开失败：{e}"}


def read(max_chars: int = 6000) -> dict:
    def _do():
        with _LOCK:
            c = _cdp()
            data = c.js(
                "({url:location.href,title:document.title,"
                "text:(document.body?document.body.innerText:'').slice(0,20000),"
                "sel:String(window.getSelection()||'')})")
            _STATE["url"] = (data or {}).get("url", "")
            _STATE["title"] = (data or {}).get("title", "")
            text = (data or {}).get("text") or ""
            return {"ok": True, "url": _STATE["url"], "title": _STATE["title"],
                    "text": text[:max_chars], "chars": len(text),
                    "selection": ((data or {}).get("sel") or "")[:2000]}
    try:
        return _retry(_do)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


def _center(selector: str) -> dict:
    c = _cdp()
    # 一个选择器可能命中好几个（有的藏在页面里宽高为 0），挑第一个真的看得见的
    expr = (
        "(function(){var l=document.querySelectorAll(%s);"
        "for(var i=0;i<l.length;i++){var e=l[i];var r=e.getBoundingClientRect();"
        "if(r.width>1&&r.height>1){e.scrollIntoView({block:'center'});"
        "var q=e.getBoundingClientRect();"
        "return {x:q.left+q.width/2,y:q.top+q.height/2,w:q.width,h:q.height,"
        "tag:e.tagName.toLowerCase(),id:e.id||''};}}"
        "return null;})()" % json.dumps(selector))
    r = c.js(expr)
    if not r:
        raise RuntimeError(f"页面上找不到看得见的 {selector}")
    if float(r.get("w") or 0) < 2 or float(r.get("h") or 0) < 2:
        raise RuntimeError(f"{selector} 在页面上不可见（宽高为 0），换个选择器，"
                           "或者先用 read 看看页面结构")
    return r


def click(x: float | None = None, y: float | None = None,
          selector: str = "", button: str = "left",
          click_count: int = 1) -> dict:
    try:
        if selector:
            with _LOCK:
                p = _center(selector)
            cx, cy = p["x"], p["y"]
        else:
            cx, cy = float(x or 0), float(y or 0)
        r = mouse("click", cx, cy, button=button, click_count=click_count)
        if not r.get("ok"):
            return r
        return {"ok": True, "x": cx, "y": cy,
                "note": f"已点击 {'(' + selector + ')' if selector else f'({int(cx)}, {int(cy)})'}"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


def type_text(text: str, selector: str = "", enter: bool = False,
              clear: bool = False) -> dict:
    def _do():
        with _LOCK:
            c = _cdp()
            if selector:
                ok = c.js("(function(){var e=document.querySelector(%s);"
                          "if(!e)return false;e.focus();"
                          "if(%s){e.value='';e.dispatchEvent(new Event('input',{bubbles:true}));}"
                          "return true;})()" % (json.dumps(selector),
                                                "true" if clear else "false"))
                if not ok:
                    raise RuntimeError(f"页面上找不到输入框 {selector}")
            else:
                cur = str(c.js("(function(){var e=document.activeElement;"
                               "return e?(e.tagName+'#'+(e.id||'')):'';})()") or "")
                if cur.upper().startswith(("BODY", "HTML")):
                    return {"ok": False, "error": "页面现在没有输入焦点，先点一下输入框再输入"}        
            c.call("Input.insertText", {"text": text}, timeout=10)
            if enter:
                press("Enter")
            return {"ok": True, "note": f"已输入 {len(text)} 个字符"}
    try:
        return _retry(_do)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


_MODS = {"alt": 1, "option": 1, "ctrl": 2, "control": 2, "cmd": 4, "command": 4,
         "meta": 4, "win": 4, "shift": 8}


def mouse(kind: str, x: float | None = None, y: float | None = None,
          button: str = "left", buttons: int | None = None,
          click_count: int = 1, dx: int = 0, dy: int = 0) -> dict:
    """把面板上的一个指针动作原样转给内核。

    down/move/up 分开是为了拖拽选中文字、拖动滑块 —— 只发 click 做不到。
    """
    kind = (kind or "click").strip().lower()

    def _do():
        with _LOCK:
            c = _cdp()
            vp = viewport()
            cx = float(x if x is not None else vp["w"] / 2)
            cy = float(y if y is not None else vp["h"] / 2)
            cx = max(0.0, min(float(vp["w"] - 1), cx))
            cy = max(0.0, min(float(vp["h"] - 1), cy))
            if kind == "wheel":
                c.call("Input.dispatchMouseEvent", {
                    "type": "mouseWheel", "x": cx, "y": cy,
                    "deltaX": int(dx), "deltaY": int(dy)}, timeout=10)
                return {"ok": True}
            btn = button if button in ("left", "right", "middle") else "left"
            bit = {"left": 1, "right": 2, "middle": 4}.get(btn, 1)
            held = bit if buttons is None else int(buttons)
            if kind == "move":
                c.call("Input.dispatchMouseEvent", {
                    "type": "mouseMoved", "x": cx, "y": cy,
                    "button": btn if held else "none", "buttons": held}, timeout=10)
                return {"ok": True}
            if kind == "down":
                c.call("Input.dispatchMouseEvent", {
                    "type": "mouseMoved", "x": cx, "y": cy,
                    "button": "none", "buttons": 0}, timeout=10)
                c.call("Input.dispatchMouseEvent", {
                    "type": "mousePressed", "x": cx, "y": cy, "button": btn,
                    "buttons": bit, "clickCount": int(click_count)}, timeout=10)
                return {"ok": True, "x": cx, "y": cy}
            if kind == "up":
                c.call("Input.dispatchMouseEvent", {
                    "type": "mouseReleased", "x": cx, "y": cy, "button": btn,
                    "buttons": 0, "clickCount": int(click_count)}, timeout=10)
                return {"ok": True, "x": cx, "y": cy}
            # click：完整的一次按下抬起
            c.call("Input.dispatchMouseEvent", {
                "type": "mouseMoved", "x": cx, "y": cy, "button": "none",
                "buttons": 0}, timeout=10)
            for typ, bs in (("mousePressed", bit), ("mouseReleased", 0)):
                c.call("Input.dispatchMouseEvent", {
                    "type": typ, "x": cx, "y": cy, "button": btn,
                    "buttons": bs, "clickCount": int(click_count)}, timeout=10)
                time.sleep(0.02)
            return {"ok": True, "x": cx, "y": cy}
    try:
        return _retry(_do)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


_KEYS = {
    "Enter": (13, "Enter", "Enter", "\r"),
    "Tab": (9, "Tab", "Tab", ""),
    "Backspace": (8, "Backspace", "Backspace", ""),
    "Escape": (27, "Escape", "Escape", ""),
    "Delete": (46, "Delete", "Delete", ""),
    "Home": (36, "Home", "Home", ""),
    "End": (35, "End", "End", ""),
    "ArrowDown": (40, "ArrowDown", "ArrowDown", ""),
    "ArrowUp": (38, "ArrowUp", "ArrowUp", ""),
    "ArrowLeft": (37, "ArrowLeft", "ArrowLeft", ""),
    "ArrowRight": (39, "ArrowRight", "ArrowRight", ""),
    "PageDown": (34, "PageDown", "PageDown", ""),
    "PageUp": (33, "PageUp", "PageUp", ""),
    "Space": (32, "Space", " ", " "),
}


def press(key: str, modifiers=()) -> dict:
    """按键。支持 "Enter"、单字符、"Ctrl+A" 这种组合。"""
    raw = str(key or "Enter").strip()
    mods = 0
    if isinstance(modifiers, (list, tuple, set)):
        for m in modifiers:
            mods |= _MODS.get(str(m).lower(), 0)
    elif modifiers:
        mods |= _MODS.get(str(modifiers).lower(), 0)
    if "+" in raw and len(raw) > 1:
        seg = [s.strip() for s in raw.split("+") if s.strip()]
        for s in seg[:-1]:
            mods |= _MODS.get(s.lower(), 0)
        raw = seg[-1] if seg else raw

    text = ""
    if raw in _KEYS:
        vk, code, kname, text = _KEYS[raw]
        if mods:
            text = ""
    elif len(raw) == 1:
        kname = raw
        if ord(raw) > 127:                  # 中文等：直接插入字符，别走按键
            return type_text(raw)
        up = raw.upper()
        vk = ord(up) if up.isascii() and up.isalnum() else 0
        code = ("Key" + up) if (up.isascii() and up.isalpha()) else ""
        if not (mods & (2 | 4)):            # 带 Ctrl/Cmd 的组合键不输入文字
            text = raw
    else:
        return {"ok": False, "error": f"不支持的按键 {raw}"}

    def _do():
        with _LOCK:
            c = _cdp()
            base = {"key": kname, "code": code, "windowsVirtualKeyCode": vk,
                    "nativeVirtualKeyCode": vk, "modifiers": mods}
            down = {"type": "keyDown", **base}
            if text:
                down["text"] = text
                down["unmodifiedText"] = text
            c.call("Input.dispatchKeyEvent", down, timeout=10)
            c.call("Input.dispatchKeyEvent", {"type": "keyUp", **base}, timeout=10)
            return {"ok": True, "note": f"已按键 {key}"}
    try:
        return _retry(_do)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


def scroll(dy: int = 600, x: float | None = None, y: float | None = None) -> dict:
    def _do():
        with _LOCK:
            c = _cdp()
            vp = viewport()
            cx = float(x if x is not None else vp["w"] / 2)
            cy = float(y if y is not None else vp["h"] / 2)
            c.call("Input.dispatchMouseEvent", {
                "type": "mouseWheel", "x": cx, "y": cy,
                "deltaX": 0, "deltaY": int(dy)}, timeout=10)
            return {"ok": True, "note": f"已滚动 {dy}px"}
    try:
        return _retry(_do)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


def viewport() -> dict:
    """面板视角的尺寸（CSS 像素）—— 就是页面排版用的那个尺寸。"""
    if _STATE.get("vw") and _STATE.get("vh"):
        return {"w": int(_STATE["vw"]), "h": int(_STATE["vh"])}
    try:
        m = _cdp().call("Page.getLayoutMetrics", timeout=10)
        v = m.get("cssVisualViewport") or m.get("visualViewport") or {}
        return {"w": int(v.get("clientWidth") or VIEW_W),
                "h": int(v.get("clientHeight") or VIEW_H)}
    except Exception:
        return {"w": VIEW_W, "h": VIEW_H}


_LAST_SHOT = {"t": 0.0, "hash": "", "b64": "", "v": 0, "w": 0, "h": 0}


def frame(since: int = -1, min_gap: float = 0.28) -> dict:
    """给前端镜像用的 JPEG。

    since 是前端手上那一版的版本号：版本一样就不重复传 200KB，
    否则一律把当前帧带上 —— 之前用全局「相同就不发」，
    第二个客户端就永远拿不到画面了。
    """
    with _LOCK:
        now = time.time()
        cached = _LAST_SHOT["b64"]
        if cached and now - _LAST_SHOT["t"] < min_gap:
            if int(since) == _LAST_SHOT["v"]:
                return {"ok": True, "same": True, "v": _LAST_SHOT["v"],
                        "w": _LAST_SHOT["w"], "h": _LAST_SHOT["h"],
                        "url": _STATE["url"], "title": _STATE["title"]}
            return {"ok": True, "same": False, "v": _LAST_SHOT["v"],
                    "w": _LAST_SHOT["w"], "h": _LAST_SHOT["h"], "data": cached,
                    "url": _STATE["url"], "title": _STATE["title"]}

        def _grab():
            c = _cdp()
            r = c.call("Page.captureScreenshot",
                       {"format": "jpeg", "quality": 62, "fromSurface": True,
                        "captureBeyondViewport": False}, timeout=20)
            return r.get("data") or ""
        try:
            b64 = _retry(_grab)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

        if not b64:
            return {"ok": False, "error": "截图是空的"}
        h = hashlib.md5(b64.encode()).hexdigest()[:12]
        changed = h != _LAST_SHOT["hash"]
        if changed:
            _LAST_SHOT["v"] += 1
        vp = viewport()
        _LAST_SHOT.update({"t": now, "b64": b64, "w": vp["w"], "h": vp["h"], "hash": h})
        # 地址变了也顺手带出去，前端地址栏能跟着走
        tabs = _targets()
        cur = next((t for t in tabs if t.get("id") == _STATE.get("tab")), None)
        if cur:
            _STATE["url"] = cur.get("url") or _STATE["url"]
            _STATE["title"] = cur.get("title") or _STATE["title"]
        return {"ok": True, "same": (not changed) and int(since) == _LAST_SHOT["v"],
                "v": _LAST_SHOT["v"], "w": vp["w"], "h": vp["h"], "data": b64,
                "url": _STATE["url"], "title": _STATE["title"]}


def shot(path: str | Path) -> dict:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        try:
            r = _cdp().call("Page.captureScreenshot",
                            {"format": "png", "fromSurface": True}, timeout=25)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}
    data = r.get("data") or ""
    if not data:
        return {"ok": False, "error": "截图是空的"}
    out.write_bytes(base64.b64decode(data))
    return {"ok": True, "path": str(out), "bytes": out.stat().st_size}


def back() -> dict:
    return _hist("Page.navigateToHistoryEntry", -1)


def forward() -> dict:
    return _hist("Page.navigateToHistoryEntry", 1)


def _hist(_mode: str, _step: int) -> dict:
    def _do():
        with _LOCK:
            c = _cdp()
            c.js("history.go(%d)" % _step)
            time.sleep(0.5)
            return {"ok": True, "url": c.js("location.href") or ""}
    try:
        return _retry(_do)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


def reload() -> dict:
    def _do():
        with _LOCK:
            _cdp().call("Page.reload", {"ignoreCache": True}, timeout=15)
            return {"ok": True}
    try:
        return _retry(_do)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


def new_tab(url: str = "about:blank") -> dict:
    with _LOCK:
        if not _alive():
            return launch(url)
        r = _new_tab(url or "about:blank")
        if r.get("webSocketDebuggerUrl"):
            _drop()
            _STATE["tab"] = r.get("id") or ""
            _STATE["url"] = r.get("url") or url
            return {"ok": True, "url": _STATE["url"]}
        return {"ok": False, "error": str(r.get("error") or "新标签开不出来")}


def close_tab() -> dict:
    with _LOCK:
        tab = _STATE.get("tab")
        if tab:
            try:
                _http(_port(), f"/json/close/{tab}")
            except Exception:
                pass
        _drop()
        _STATE["tab"] = ""
        tabs = _targets()
        if tabs:
            _STATE["tab"] = tabs[0].get("id") or ""
        return {"ok": True, "tabs": len(tabs)}


def context(max_chars: int = 1500) -> dict:
    """「转发」用：当前页面的标题、地址、选中内容。"""
    r = read(max_chars=max_chars)
    if not r.get("ok"):
        return {"ok": False, "error": r.get("error", "")}
    sel = (r.get("selection") or "").strip()
    text = sel or (r.get("text") or "")
    return {"ok": True, "url": r["url"], "title": r["title"],
            "selection": sel, "text": text[:max_chars]}


# ------------------------------------------------------- 可断言原语（自证用）
# 「点了按钮之后到底有没有生效」不能靠 sleep 完读一眼正文猜。
# 这一组把页面变成可以断言的：跑一个表达式、等一个条件成立、收控制台报错、
# 一次跑一组断言。UI 活的验收就落在这里 —— 断言过 = 真的生效了。
_PROBE_SRC = r"""(() => {
  if (window.__aisaProbe) return;
  window.__aisaProbe = 1;
  const box = {err: [], warn: [], snap: []};
  window.__aisaLog = box;
  const fmt = (a) => {
    try {
      return Array.prototype.slice.call(a).map(x => {
        if (typeof x === 'string') return x;
        try { return JSON.stringify(x); } catch (e) { return String(x); }
      }).join(' ');
    } catch (e) { return ''; }
  };
  const push = (k, a) => {
    try {
      box[k].push(String(fmt(a)).slice(0, 600));
      if (box[k].length > 80) box[k].shift();
    } catch (e) {}
  };
  const ce = console.error, cw = console.warn;
  console.error = function () { push('err', arguments); return ce.apply(console, arguments); };
  console.warn = function () { push('warn', arguments); return cw.apply(console, arguments); };
  window.addEventListener('error', function (e) {
    push('err', ['[未捕获] ' + (e.message || '') + ' @' + (e.filename || '') + ':' + (e.lineno || 0)]);
  });
  window.addEventListener('unhandledrejection', function (e) {
    const r = e.reason;
    push('err', ['[promise 未处理] ' + ((r && (r.stack || r.message)) || r)]);
  });
  window.__aisaClear = function () {
    box.err.length = 0; box.warn.length = 0; box.snap.length = 0;
  };
})();"""

_PROBE = {"on": False}


def _install_probe(c: "_Cdp") -> None:
    """装收集器：控制台报错 + 未捕获异常。只注入一次，导航后自动再装。"""
    try:
        if not _PROBE["on"]:
            c.call("Page.addScriptToEvaluateOnNewDocument", {"source": _PROBE_SRC})
            _PROBE["on"] = True
        c.js(_PROBE_SRC)
    except Exception:
        pass


def evaluate(expr: str, timeout: float = 20.0) -> dict:
    """在页面里执行一段 JS，把结果按值取回来（对象会转成 JSON）。"""
    expr = (expr or "").strip()
    if not expr:
        return {"ok": False, "error": "表达式是空的"}

    def _do():
        with _LOCK:
            c = _cdp()
            _install_probe(c)
            return c.js(expr, timeout=timeout)

    try:
        v = _retry(_do)
        return {"ok": True, "value": v, "type": type(v).__name__}
    except Exception as e:  # noqa: BLE001
        msg = f"{type(e).__name__}: {e}"
        # 只有「语法不成立」才值得当语句再包一层跑。
        # 页面运行时抛的错必须原样报出来 —— 以前一律重试，把 reject 吞成了 null，
        # 表现是「eval 返回空、看着像成功」，最容易骗过自己。
        if not re.search(r"(SyntaxError|Unexpected|Invalid or unexpected|missing \) )", msg):
            return {"ok": False, "error": msg}
        try:
            v = _retry(lambda: _do2(expr, timeout))
            return {"ok": True, "value": v, "type": type(v).__name__}
        except Exception:
            return {"ok": False, "error": msg}


def _do2(expr: str, timeout: float):
    with _LOCK:
        c = _cdp()
        return c.js("(() => { %s })()" % expr, timeout=timeout)


def wait_for(expr: str, timeout: float = 10.0, interval: float = 0.25) -> dict:
    """等一个条件成立（表达式返回真值）。返回用时和最后取到的值。"""
    expr = (expr or "").strip()
    if not expr:
        return {"ok": False, "error": "等待条件不能为空"}
    timeout = max(0.5, min(180.0, float(timeout or 10.0)))
    t0 = time.time()
    last = None
    err = ""
    while True:
        r = evaluate(expr)
        if r.get("ok"):
            last = r.get("value")
            if last:
                return {"ok": True, "ms": int((time.time() - t0) * 1000), "value": last}
        else:
            err = r.get("error", "")
        if time.time() - t0 >= timeout:
            break
        time.sleep(max(0.05, min(1.0, float(interval or 0.25))))
    return {"ok": False, "ms": int((time.time() - t0) * 1000), "last": last,
            "error": (f"等了 {timeout:g} 秒条件还是不成立：{expr}"
                      + (f"（页面报错：{err}）" if err else ""))}


def console_log(clear: bool = True) -> dict:
    """取页面控制台的报错/警告（含未捕获异常、未处理的 Promise）。"""
    r = evaluate("window.__aisaLog ? {err: window.__aisaLog.err.slice(-30), "
                 "warn: window.__aisaLog.warn.slice(-20)} : {err: [], warn: []}")
    if not r.get("ok"):
        # 收集器没装上（老页面/刚导航）：至少把 CDP 侧的事件捞一遍
        evs = [e for e in list(getattr(_STATE.get("cdp"), "events", []) or [])
               if (e.get("method") or "") in ("Runtime.exceptionThrown", "Log.entryAdded")]
        return {"ok": True, "err": [str(e)[:300] for e in evs][-10:], "warn": []}
    data = r.get("value") or {}
    if clear:
        try:
            evaluate("window.__aisaClear && window.__aisaClear()")
        except Exception:
            pass
    return {"ok": True, "err": data.get("err") or [], "warn": data.get("warn") or []}


def exists(selector: str) -> dict:
    """元素在不在、看不看得见、里面什么字。"""
    sel = (selector or "").strip()
    if not sel:
        return {"ok": False, "error": "选择器是空的"}
    expr = ("(() => { const q = %s; const es = Array.from(document.querySelectorAll(q));"
            " if (!es.length) return {exists: false, count: 0};"
            " const e = es[0], r = e.getBoundingClientRect(), st = getComputedStyle(e);"
            " return {exists: true, count: es.length, tag: e.tagName.toLowerCase(),"
            " visible: !!(r.width && r.height) && st.visibility !== 'hidden'"
            " && st.display !== 'none' && Number(st.opacity || 1) > 0.05,"
            " text: String(e.innerText || e.value || '').slice(0, 400),"
            " rect: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)]};"
            " })()") % json.dumps(sel)
    r = evaluate(expr)
    if not r.get("ok"):
        return r
    v = r.get("value") or {}
    return {"ok": True, **v}


def probe(checks: list, timeout: float = 6.0) -> dict:
    """一次跑一组断言，给「这一步做对了没有」一个明确答案。

    checks: [{"name":"弹窗出现", "expr":"!!document.querySelector('#x')"},
             {"name":"页数=3", "expr":"__fp.pages()", "expect":3}]
    expect 省略时按「为真」判。会等到全部成立或超时，再统一报结果。
    """
    rows = [c for c in (checks or []) if isinstance(c, dict) and (c.get("expr") or "").strip()]
    if not rows:
        return {"ok": False, "error": "没有可执行的断言（每条要有 expr）"}
    t0 = time.time()
    timeout = max(0.5, min(180.0, float(timeout or 6.0)))
    state = {i: {"name": r.get("name") or r["expr"][:40], "pass": False,
                 "got": None, "error": "", "done": False}
             for i, r in enumerate(rows)}
    while True:
        for i, r in enumerate(rows):
            row = state[i]
            if row["done"]:
                continue
            got = evaluate(r["expr"])
            if not got.get("ok"):
                # 页面还没准备好（变量未定义之类）→ 继续等，别急着判失败
                row["error"] = got.get("error", "")
                continue
            val = got.get("value")
            row["got"] = val
            if "expect" in r:
                # 给了期望值：取到就定论，不再空等
                row["pass"] = (val == r["expect"])
                row["done"] = True
            elif val:
                row["pass"] = True
                row["done"] = True
        if all(v["done"] for v in state.values()):
            break
        if time.time() - t0 >= timeout:
            break
        time.sleep(0.3)
    rows_out = [state[i] for i in range(len(rows))]
    failed = [r for r in rows_out if not r["pass"]]
    return {"ok": not failed, "ms": int((time.time() - t0) * 1000),
            "passed": len(rows_out) - len(failed), "total": len(rows_out),
            "failed": [{"name": r["name"], "got": r["got"], "error": r["error"]} for r in failed],
            "rows": rows_out}
