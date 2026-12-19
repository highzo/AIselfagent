"""内置无头浏览器。

只发 HTTP 请求（urllib）拿到的往往是空壳 HTML —— 现在大部分站点是前端渲染，
正文由 JS 注入，静态抓取只能看到 <div id="app"></div>。这个模块调用本机已装的
Edge / Chrome，用 --headless 真跑一遍页面，把渲染后的 DOM 取回来。

不需要装 Playwright，不需要额外的 Python 依赖，也不需要联网下载驱动。
"""
from __future__ import annotations

import html as htmllib
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

# 本机浏览器的常见位置（Windows 为主，顺手兼容 macOS / Linux）
_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files\Chromium\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe"),
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
]

_cache: dict[str, tuple[float, dict]] = {}
CACHE_TTL = 300          # 5 分钟内同一地址不重复启动浏览器
CACHE_MAX = 30
_last_path: str | None = None


def _linux_flags() -> list[str]:
    """板子上常见两种坑：以 root 跑（Chrome 要求 --no-sandbox）、
    /dev/shm 太小（渲染进程会崩）。两种都给上，x86 桌面同样无害。"""
    if os.name == "nt":
        return []
    flags = ["--disable-dev-shm-usage"]
    try:
        if os.geteuid() == 0:  # type: ignore[attr-defined]
            flags.insert(0, "--no-sandbox")
            flags.append("--disable-setuid-sandbox")
    except Exception:
        pass
    return flags


def find_browser() -> str | None:
    """返回可用的浏览器可执行文件路径（找不到返回 None）。"""
    global _last_path
    env = os.environ.get("AISELFAGENT_BROWSER")
    if env and Path(env).is_file():
        return env
    if _last_path and Path(_last_path).is_file():
        return _last_path
    for p in _CANDIDATES:
        try:
            if p and Path(p).is_file():
                _last_path = p
                return p
        except OSError:
            continue
    for name in ("msedge", "chrome", "google-chrome", "chromium"):
        hit = shutil.which(name)
        if hit:
            _last_path = hit
            return hit
    return None


def available() -> bool:
    return find_browser() is not None


def info() -> dict:
    p = find_browser()
    return {"available": bool(p), "path": p or "",
            "name": Path(p).stem if p else ""}


def _clean_html(raw: str) -> str:
    raw = re.sub(r"(?is)<(script|style|noscript|svg|template)\b.*?</\1>", " ", raw)
    raw = re.sub(r"(?is)<!--.*?-->", " ", raw)
    return raw


def to_text(raw: str) -> str:
    """把 HTML 变成人能读的纯文本，尽量保留段落换行。"""
    if not raw:
        return ""
    s = _clean_html(raw)
    s = re.sub(r"(?i)<br\s*/?>", "\n", s)
    s = re.sub(r"(?i)</(p|div|li|tr|h[1-6]|section|article|header|footer|table)>", "\n", s)
    s = re.sub(r"(?i)<li[^>]*>", "\n· ", s)
    s = re.sub(r"(?s)<[^>]+>", " ", s)
    s = htmllib.unescape(s)
    s = s.replace("\u00a0", " ").replace("\u3000", " ")
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    s = re.sub(r" *\n *", "\n", s)
    # 空列表项（只有 · 的行）是导航图标占位，去掉
    s = re.sub(r"(?m)^\s*[·•]\s*$", "", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def title_of(raw: str) -> str:
    m = re.search(r"(?is)<title[^>]*>(.*?)</title>", raw or "")
    return htmllib.unescape(re.sub(r"\s+", " ", m.group(1)).strip()) if m else ""


NORMAL_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
             "(KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36")

# 登录态靠这几处文件；复制到临时目录，避免和正在开着的窗口抢锁
_PROFILE_FILES = ("Local State", "Default/Preferences", "Default/Secure Preferences",
                  "Default/Network/Cookies", "Default/Cookies")


def _clone_profile(src: Path, dst: Path) -> bool:
    got = False
    for rel in _PROFILE_FILES:
        f = src / rel
        if not f.is_file():
            continue
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copy2(f, target)
            got = got or "Cookies" in rel
        except OSError:
            continue
    return got


def open_window(url: str, profile: Path | str | None = None,
                size: str = "1280,900") -> dict:
    """用可见的真实浏览器打开页面（登录、改密码、看后台用这个）。

    用户在这个窗口里登录，登录态会写进 profile 目录；之后 render(profile=...)
    就能带着这个登录态抓页面。
    """
    exe = find_browser()
    if not exe:
        return {"ok": False, "error": "本机没找到 Edge 或 Chrome"}
    udd = Path(profile) if profile else Path(tempfile.mkdtemp(prefix="aisa-open-"))
    try:
        udd.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return {"ok": False, "error": f"登录目录建不出来：{e}"}
    cmd = [exe, f"--user-data-dir={udd}", "--no-first-run",
           "--no-default-browser-check", "--disable-blink-features=AutomationControlled",
           f"--window-size={size}", "--new-window", url]
    try:
        proc = subprocess.Popen(cmd, close_fds=True,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    return {"ok": True, "pid": proc.pid, "profile": str(udd), "url": url,
            "note": "浏览器已打开，登录完成后关掉窗口即可；登录态已经存在这个目录里"}


def render(url: str, wait_ms: int = 6000, timeout: int = 75,
           force: bool = False, profile: Path | str | None = None) -> dict:
    """用无头浏览器打开 url，返回渲染后的 HTML。

    结果结构：{ok, url, title, html, text, chars, error, cached, browser}
    profile 传入登录态目录时，会带上该用户的 Cookies（站点看到的是已登录状态）。
    """
    url = (url or "").strip()
    if not url.startswith(("http://", "https://")):
        return {"ok": False, "url": url, "error": "仅支持 http(s)", "html": "",
                "text": "", "chars": 0, "title": "", "cached": False}
    now = time.time()
    prof = Path(profile) if profile else None
    logged_in = False
    key = url + (f"|{prof.name}" if prof else "")
    if not force and key in _cache:
        ts, res = _cache[key]
        if now - ts < CACHE_TTL:
            out = dict(res)
            out["cached"] = True
            return out

    exe = find_browser()
    if not exe:
        return {"ok": False, "url": url, "html": "", "text": "", "chars": 0,
                "title": "", "cached": False,
                "error": ("本机没找到 Edge 或 Chrome。装一个 Edge 就能用浏览器模式；"
                          "也可以直接用 web_fetch 取静态页面。")}

    # 纯文本 / JSON / markdown 不需要渲染，直接取原文（llms.txt、openapi.json 之类）
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0",
            "Accept": "text/plain,application/json,text/markdown,*/*"})
        with urllib.request.urlopen(req, timeout=15) as r:
            ctype = (r.headers.get("Content-Type") or "").lower()
            if any(k in ctype for k in ("text/plain", "application/json",
                                        "text/markdown", "application/xml", "text/xml")):
                body = r.read(400_000).decode("utf-8", "replace")
                res = {"ok": True, "url": r.geturl(), "html": "", "text": body,
                       "chars": len(body), "title": "", "cached": False,
                       "browser": "raw", "error": "", "logged_in": logged_in}
                _cache[key] = (now, res)
                return res
    except Exception:
        pass

    tmp = tempfile.mkdtemp(prefix="aisa-browser-")
    if prof and prof.is_dir():
        logged_in = _clone_profile(prof, Path(tmp))
    base = [
        exe,
        "--disable-gpu", "--no-first-run", "--no-default-browser-check",
        "--disable-extensions", "--disable-background-networking",
        "--disable-sync", "--mute-audio", "--hide-scrollbars",
        "--disable-blink-features=AutomationControlled",
        *_linux_flags(),
        f"--user-agent={NORMAL_UA}",
        "--window-size=1440,900",
        f"--user-data-dir={tmp}",
        f"--virtual-time-budget={max(1000, int(wait_ms))}",
    ]
    last_err = ""
    raw = ""
    for flag in ("--headless=new", "--headless"):
        cmd = base[:1] + [flag] + base[1:] + ["--dump-dom", url]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=timeout,
                                  creationflags=(subprocess.CREATE_NO_WINDOW
                                                 if hasattr(subprocess, "CREATE_NO_WINDOW") else 0))
        except subprocess.TimeoutExpired:
            last_err = f"浏览器打开超时（>{timeout}s），页面可能太重或需要登录"
            break
        except Exception as e:  # noqa: BLE001
            last_err = f"{type(e).__name__}: {e}"
            break
        out = (proc.stdout or b"").decode("utf-8", "replace")
        if len(out) > 200 and "<html" in out.lower():
            raw = out
            break
        last_err = ((proc.stderr or b"").decode("utf-8", "replace") or "").strip()[:300] \
            or f"浏览器没有返回内容（exit {proc.returncode}）"

    try:
        shutil.rmtree(tmp, ignore_errors=True)
    except Exception:
        pass

    if not raw:
        res = {"ok": False, "url": url, "html": "", "text": "", "chars": 0,
               "title": "", "cached": False, "error": last_err or "浏览器渲染失败"}
        return res

    text = to_text(raw)
    res = {"ok": True, "url": url, "html": raw, "text": text,
           "chars": len(text), "title": title_of(raw), "cached": False,
           "browser": Path(exe).stem, "error": "", "logged_in": logged_in}
    _cache[key] = (now, res)
    if len(_cache) > CACHE_MAX:
        for k in sorted(_cache, key=lambda k: _cache[k][0])[:len(_cache) - CACHE_MAX]:
            _cache.pop(k, None)
    return res


def screenshot(url: str, out_path: str, wait_ms: int = 6000,
               size: str = "1280,900", timeout: int = 75) -> dict:
    """整页截一张图（给用户看「智能体看到的页面」，也让视觉模型能读）。"""
    exe = find_browser()
    if not exe:
        return {"ok": False, "error": "本机没找到 Edge 或 Chrome"}
    tmp = tempfile.mkdtemp(prefix="aisa-shot-")
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [exe, "--headless=new", "--disable-gpu", "--no-first-run",
           "--no-default-browser-check", "--hide-scrollbars", "--mute-audio",
           *_linux_flags(),
           f"--window-size={size}", f"--user-data-dir={tmp}",
           f"--virtual-time-budget={max(1000, int(wait_ms))}",
           f"--screenshot={out}", url]
    try:
        subprocess.run(cmd, capture_output=True, timeout=timeout,
                       creationflags=(subprocess.CREATE_NO_WINDOW
                                      if hasattr(subprocess, "CREATE_NO_WINDOW") else 0))
    except Exception as e:  # noqa: BLE001
        shutil.rmtree(tmp, ignore_errors=True)
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    shutil.rmtree(tmp, ignore_errors=True)
    if out.is_file() and out.stat().st_size > 1000:
        return {"ok": True, "path": str(out), "bytes": out.stat().st_size}
    return {"ok": False, "error": "截图没生成"}
