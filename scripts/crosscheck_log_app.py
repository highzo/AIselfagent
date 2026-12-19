# -*- coding: utf-8 -*-
"""验收：OmniOS 桌面上的「日志」应用到底通没通。

不听智能体的自述，只验四件事：
  1. serve.py 里真有 /api/log 路由，而且重启后真的返回 {"events":[...]}
  2. log.js 语法能过、真的 OS.register 了
  3. index.html 真的把它引进去了（引了没注册、注册了没引，都是死的）
  4. 无头浏览器里它真的在桌面上、打开后窗口里有内容（不是空壳）

serve.py 是 Python 服务，改完必须重启才生效。这个脚本**在临时端口 8785 起一份全新的**，
验完关掉 —— 不去动正在跑的 8780，免得「验完」等于「顺手把桌面服务关了」。

用法：python scripts/crosscheck_log_app.py [--no-restart]
"""
from __future__ import annotations

import argparse
import os
import json
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(r"C:\Users\Administrator\Desktop\AIselfagent")
OMNI = ROOT / "workspace" / "omnios"
sys.path.insert(0, str(ROOT))

OP = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_TEMP: dict = {}
ok_n = fail_n = 0


def ok(cond: bool, label: str, detail: str = "") -> bool:
    global ok_n, fail_n
    if cond:
        ok_n += 1
        print(f"  OK   {label}" + (f"  ({detail})" if detail else ""))
    else:
        fail_n += 1
        print(f"  FAIL {label}" + (f"  ({detail})" if detail else ""))
    return cond


def getj(url: str, timeout: float = 6) -> tuple[int, dict | list | None]:
    try:
        with OP.open(url, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:                        # noqa: BLE001
        return 0, {"err": f"{type(e).__name__}: {e}"}


def restart_omni() -> bool:
    """在**临时端口**起一份全新的 serve.py 来验，不碰正在跑的 8780。

    两个教训换来的写法：
    ① 一开始按「命令行里含 omnios/serve.py」杀进程，可真占着 8780 的那个命令行是
       `python serve.py --port 8780`，一个字都不匹配 —— 旧进程没死，新进程绑不上，
       验收打到的是加代码之前的老进程，于是「日志永远是 0 条」。按端口最可靠。
    ② 后来改成杀 8780 再重启，结果验收一跑完，用户的桌面服务就没了 ——
       验收不该把正在用的东西弄坏。现在起在 8785，验完就关，8780 一点不受影响。
    """
    ps = ("$c = Get-NetTCPConnection -LocalPort 8785 -State Listen -ErrorAction SilentlyContinue; "
          "foreach ($x in $c) { try { Stop-Process -Id $x.OwningProcess -Force } catch {} }; "
          "Start-Sleep -Milliseconds 700; 'ok'")
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                       capture_output=True, timeout=30)
    except Exception as e:                        # noqa: BLE001
        print(f"       停旧进程失败：{e}")
    # 不脱离父进程：这个临时实例就该跟着验收一起生、一起死。
    # （脱开过一次，结果脚本退出后它成了孤儿，占着 8785 没人管。）
    _TEMP["proc"] = subprocess.Popen(
        [sys.executable, str(OMNI / "serve.py"), "--port", "8785"],
        cwd=str(OMNI), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(20):
        time.sleep(0.5)
        code, _d = getj("http://127.0.0.1:8785/api/self", timeout=2)
        if code == 200:
            return True
    return False


def stop_temp() -> None:
    """把临时实例关掉，别在机器上留孤儿进程。"""
    proc = _TEMP.get("proc")
    if proc is None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-restart", action="store_true")
    a = ap.parse_args()

    print("=== 1. 后端接口 ===")
    serve = OMNI / "serve.py"
    src = serve.read_text(encoding="utf-8", errors="replace") if serve.exists() else ""
    ok("/api/log" in src, "serve.py 里出现了 /api/log 路由")
    # 路由必须挂在 do_GET 那一串 if 里，不能只是出现在注释里
    ok(bool(re.search(r'p\s*==\s*["\']\/api\/log["\']', src)), "是真的 if p == \"/api/log\" 分支")

    if not a.no_restart:
        print("       在 8785 起一份全新的 serve.py…")
        ok(restart_omni(), "临时实例起来了（8785）")

    code, data = getj("http://127.0.0.1:8785/api/log?n=5")
    ok(code == 200, "/api/log 返回 200", str(code))
    evts = (data or {}).get("events") if isinstance(data, dict) else None
    ok(isinstance(evts, list), "返回里有 events 数组",
       str(type(evts).__name__))
    if isinstance(evts, list):
        ok(len(evts) > 0, "里面有真事件", f"{len(evts)} 条")
        if evts:
            one = evts[0] if isinstance(evts[0], dict) else {}
            ok(bool(one), "事件是对象（不是字符串）", str(list(one)[:6]))
    code200, big = getj("http://127.0.0.1:8785/api/log?n=999")
    if isinstance(big, dict) and isinstance(big.get("events"), list):
        ok(len(big["events"]) <= 200, "n 被夹到 200 以内", f"{len(big['events'])} 条")

    print("\n=== 2. 前端文件 ===")
    js = OMNI / "desktop" / "js" / "apps" / "log.js"
    ok(js.exists(), "log.js 存在", str(js.stat().st_size) + " 字节" if js.exists() else "没有")
    if js.exists():
        r = subprocess.run(["node", "--check", str(js)], capture_output=True, text=True)
        ok(r.returncode == 0, "node --check 通过", (r.stderr or "").strip()[:120])
        body = js.read_text(encoding="utf-8", errors="replace")
        ok("OS.register" in body, "里面有 OS.register")
        ok("api/log" in body, "它真的去请求 /api/log")
        ok("esc(" in body or "textContent" in body, "有防注入处理（esc/textContent）")

    print("\n=== 3. 接进桌面了吗 ===")
    idx = OMNI / "desktop" / "index.html"
    h = idx.read_text(encoding="utf-8", errors="replace") if idx.exists() else ""
    ok("js/apps/log.js" in h, "index.html 引了 log.js")
    if "js/apps/log.js" in h and "js/apps/self.js" in h:
        ok(h.index("js/apps/self.js") < h.index("js/apps/log.js"),
           "放在 self.js 后面（顺序符合要求）")

    print("\n=== 4. 真的能在桌面上打开 ===")
    from app import dualbrowser as db
    r = db.launch("http://127.0.0.1:8785/", show=False)
    ok(bool(r.get("ok")), "无头浏览器打开桌面")
    time.sleep(4.5)
    c = db._cdp()
    apps = str(c.js('Object.keys(window.OS?OS.APPS:{}).join(",")'))
    print(f"       现有应用：{apps}")
    ok("log" in [x.strip() for x in apps.split(",")], "OS.APPS 里有 log")

    c.js("(function(){try{OS.openApp('log');return 1}catch(e){return e.message}})()")
    time.sleep(3.0)
    txt = str(c.js('(function(){var w=document.querySelectorAll(".win, .window");'
                   'var t="";for(var i=0;i<w.length;i++){t+=w[i].innerText+" "}'
                   'return t.slice(0,1200)})()'))
    has_time = bool(re.search(r"\d{2}:\d{2}:\d{2}", txt))
    ok(has_time, "窗口里出现了时间戳（说明真渲染了事件）", txt[:60].replace("\n", " "))
    ok(len(txt.strip()) > 20, "窗口里有内容，不是空壳", f"{len(txt)} 字符")
    ok("拿不到日志" not in txt, "没有落到「拿不到日志」的兜底")

    print("\n=== 5. 截图 ===")
    try:
        print("     ", db.shot(str(ROOT / "logs" / "log_app.jpg")))
    except Exception as e:                        # noqa: BLE001
        print(f"       截图失败（不影响结论）：{e}")

    stop_temp()
    print(f"\n{'=' * 46}\n通过 {ok_n} / {ok_n + fail_n}")
    return 0 if fail_n == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
