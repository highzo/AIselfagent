"""AIselfagent launcher — starts the local server and opens an app window."""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import webbrowser

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

LOG_DIR = os.path.join(ROOT, "logs")


def _fix_console() -> None:
    """Windows 控制台可能是 GBK，打印中文/符号会抛 UnicodeEncodeError 把进程搞崩。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _write_crash(exc: BaseException) -> str | None:
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        path = os.path.join(LOG_DIR, time.strftime("crash-%Y%m%d-%H%M%S.log"))
        with open(path, "w", encoding="utf-8") as f:
            f.write("AIselfagent 启动失败\n")
            f.write(f"时间: {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
            f.write(f"Python: {sys.version}\n")
            f.write(f"解释器: {sys.executable}\n")
            f.write(f"工作目录: {os.getcwd()}\n")
            f.write("-" * 60 + "\n")
            f.write(traceback.format_exc())
        return path
    except Exception:
        return None


def free_port(start: int = 8765) -> int:
    for port in range(start, start + 60):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return start


def find_browser() -> str | None:
    if os.name == "nt":
        candidates = [
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ]
        for c in candidates:
            if os.path.exists(c):
                return c
        return None
    if sys.platform == "darwin":
        for c in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                  "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                  "/Applications/Chromium.app/Contents/MacOS/Chromium"):
            if os.path.exists(c):
                return c
        return None
    # Linux / 国产发行版 / 开发板：chromium 系才支持 --app 窗口
    for name in ("google-chrome", "google-chrome-stable", "chromium",
                 "chromium-browser", "microsoft-edge", "brave-browser", "vivaldi"):
        exe = shutil.which(name)
        if exe:
            return exe
    return None


def open_window(url: str) -> None:
    exe = find_browser()
    if exe:
        extra = []
        if os.name != "nt":
            # 板子上常以 root 登录，Chrome 不给 --no-sandbox 会直接退出
            try:
                if os.geteuid() == 0:
                    extra.append("--no-sandbox")
            except Exception:
                pass
            extra.append("--disable-dev-shm-usage")
        try:
            subprocess.Popen([exe, f"--app={url}", "--window-size=1320,900",
                              "--disable-features=TranslateUI", *extra])
            return
        except Exception:
            pass
    try:
        webbrowser.open(url)
    except Exception:
        pass


def _lan_ip() -> str:
    """板子上没有桌面，用户得知道用哪个 IP 从手机连上来。"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(0.6)
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return ""


def running_instance(port: int = 8765) -> str:
    """看 8765 上是不是已经有一个自己在跑。返回版本号（空串表示没有）。

    这一步必须在挑端口之前做。以前是「8765 被占就试 8766」，结果用户双击了
    六次，六个实例一起跑、抢同一个 sqlite：会话的「正在跑」彼此看不见，
    就成了「发出去没反应、进度对不上」。同一份数据只该有一个进程在写。
    """
    import json as _json
    import urllib.request as _req
    try:
        with _req.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1.5) as r:
            data = _json.loads(r.read().decode("utf-8", "replace"))
        if data.get("ok") and data.get("version"):
            return str(data["version"])
    except Exception:
        pass
    return ""


def main() -> int:
    multi = (os.environ.get("AISELFAGENT_ALLOW_MULTI") or "").strip() in ("1", "true", "yes")
    forced = int(os.environ.get("AISELFAGENT_PORT") or 0)
    quiet = "--no-browser" in sys.argv or os.environ.get("AISELFAGENT_NO_BROWSER") == "1"
    if not forced and not multi:
        ver = running_instance(8765)
        if ver:
            url0 = "http://127.0.0.1:8765"
            print("=" * 56, flush=True)
            print(f"  已经有一个在跑了：{url0}（v{ver}）", flush=True)
            print("  不重复启动 —— 两个实例抢同一份数据，会话和任务状态会互相覆盖。", flush=True)
            print("  想再开一个做测试：设 AISELFAGENT_ALLOW_MULTI=1（端口会自动 +1）", flush=True)
            print("=" * 56, flush=True)
            if not quiet:
                try:
                    open_window(url0)
                except Exception:
                    pass
            return 0
    port = forced or free_port()
    # 默认只听本机；机器人/板子想让同一局域网访问时设 AISELFAGENT_HOST=0.0.0.0
    host = os.environ.get("AISELFAGENT_HOST") or "127.0.0.1"
    url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '::') else host}:{port}"
    quiet = "--no-browser" in sys.argv or os.environ.get("AISELFAGENT_NO_BROWSER") == "1"
    if not quiet:
        threading.Thread(target=lambda: (time.sleep(1.2), open_window(url)), daemon=True).start()
    print("=" * 56, flush=True)
    print("  AIselfagent · 本地自进化智能体", flush=True)
    print(f"  Python: {sys.executable}", flush=True)
    print(f"  地址: {url}", flush=True)
    if host in ("0.0.0.0", "::"):
        ip = _lan_ip()
        print(f"  局域网访问: http://{ip}:{port}" if ip else "  局域网内按本机 IP 访问（已监听所有网卡）",
              flush=True)
    print("  关闭此窗口即可停止服务", flush=True)
    print("=" * 56, flush=True)

    from app.server import serve  # 延迟导入：横幅先出来，后面的报错好定位
    serve(port, host)
    return 0


if __name__ == "__main__":
    _fix_console()
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
    except SystemExit:
        raise
    except BaseException as e:  # noqa: BLE001
        log = _write_crash(e)
        print("", flush=True)
        print("-" * 56, flush=True)
        print("  启动失败 / failed to start", flush=True)
        print(f"  {type(e).__name__}: {e}", flush=True)
        if log:
            print(f"  详细日志: {log}", flush=True)
        print("-" * 56, flush=True)
        traceback.print_exc()
        sys.exit(1)
