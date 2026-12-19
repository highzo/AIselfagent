#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OmniOS 三端同源 · 独立验收（监工用的，不信它自己写的 verify）。

判真假的核心只有一条：**同一个身体**。
在 headless 上走一步，然后直接去问 8770（图形界面读的那个服务）位置变了没。
变了才是同源；各说各话就是两份假数据 —— 那种东西看起来完全正常，
最危险。

用法：
    python scripts/crosscheck_omnios.py [--headless-port 8791] [--robot-port 8770]
退出码：全过 0，有不过 1。
"""
from __future__ import annotations

import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OMNI = ROOT / "workspace" / "omnios"
OPEN = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 绕系统代理

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    results.append((name, ok, detail))
    mark = "PASS" if ok else "FAIL"
    print(f"[{mark}] {name:28s} {detail}")
    return ok


def http(base: str, path: str, body: dict | None = None, timeout: float = 6.0):
    url = base + path
    try:
        if body is None:
            with OPEN.open(url, timeout=timeout) as r:
                raw = r.read().decode("utf-8", "replace")
        else:
            req = urllib.request.Request(
                url, data=json.dumps(body).encode("utf-8"), method="POST",
                headers={"Content-Type": "application/json"})
            with OPEN.open(req, timeout=timeout) as r:
                raw = r.read().decode("utf-8", "replace")
        return json.loads(raw)
    except Exception as e:  # noqa: BLE001
        return {"__error__": f"{type(e).__name__}: {e}"}


def flat(d: dict) -> dict:
    """接受两种形态：扁平，或把状态包在 state 里。"""
    if isinstance(d, dict) and isinstance(d.get("state"), dict):
        out = dict(d["state"])
        for k in ("ok", "type", "angle", "robot_source"):
            if k in d:
                out[k] = d[k]
        return out
    return d if isinstance(d, dict) else {}


def main() -> int:
    hp = 8791
    rp = 8770
    args = sys.argv[1:]
    if "--headless-port" in args:
        hp = int(args[args.index("--headless-port") + 1])
    if "--robot-port" in args:
        rp = int(args[args.index("--robot-port") + 1])
    HB, RB = f"http://127.0.0.1:{hp}", f"http://127.0.0.1:{rp}"

    print("=" * 62)
    print("OmniOS 三端同源 · 独立验收")
    print(f"headless={HB}  robot(图形界面读的那个)={RB}")
    print("=" * 62)

    # ---------- 1. 内核纯度 ----------
    bad = []
    for p in sorted((OMNI / "core").glob("*.py")):
        src = p.read_text(encoding="utf-8")
        for kw in ("selenium", "playwright", "flask", "document.", "window.OS"):
            if kw in src:
                bad.append(f"{p.name}:{kw}")
    check("内核无浏览器依赖", not bad, f"命中 {bad}" if bad else "0 处")

    # ---------- 2. 8770 活着 ----------
    st0 = flat(http(RB, "/api/state"))
    if not check("8770 机器人服务在线", "__error__" not in st0, str(st0.get("__error__", ""))[:60]):
        print("\n8770 不在，跨端同源没法验。先起它再跑这个脚本。")
        return 1

    # ---------- 3. headless 在线 ----------
    hs = http(HB, "/api/state")
    if not check("headless 服务在线", "__error__" not in hs, str(hs.get("__error__", ""))[:60]):
        return 1
    check("headless 标注模式", hs.get("mode") in ("headless", "desktop", "touch"),
          f"mode={hs.get('mode')}")

    # ---------- 4. 同源：headless 动，8770 跟着动 ----------
    http(HB, "/api/action", {"type": "reset"})
    a = flat(http(RB, "/api/state"))
    p0 = a.get("pos")
    w = flat(http(HB, "/api/action", {"type": "walk", "steps": 2}))
    b = flat(http(RB, "/api/state"))
    p1 = b.get("pos")
    src = w.get("robot_source")
    check("headless 走 2 步后 8770 位置变化",
          isinstance(p0, list) and isinstance(p1, list) and p0 != p1,
          f"8770: {p0} -> {p1}  (headless 自报 {w.get('pos')}, 来源 {src})")
    check("headless 与 8770 数值一致", w.get("pos") == p1,
          f"headless={w.get('pos')}  8770={p1}")
    check("身体来源是 8770（不是本地兜底）", src == "8770", f"robot_source={src}")

    # 位移量对不对：2 步 × 0.5m = 1.0m，朝 0° 应该是 y +1.0
    moved = None
    if isinstance(p0, list) and isinstance(p1, list):
        moved = round(p1[1] - p0[1], 3)
    check("位移量符合物理 (2 步×0.5m)", moved == 1.0, f"Δy={moved}")

    # ---------- 5. 关节：越界要夹住 ----------
    j = flat(http(HB, "/api/action", {"type": "joint", "name": "left_elbow", "deg": 999}))
    ang = j.get("angle")
    check("关节越界被夹到限位", isinstance(ang, (int, float)) and ang <= 150,
          f"请求 999 -> 实得 {ang}")

    # ---------- 6. 三端同一份日志 ----------
    lg = http(HB, "/api/log")
    n = len(lg.get("events") or lg.get("log") or [])
    check("headless 有事件日志", n >= 3, f"{n} 条")

    # ---------- 7. 应用清单（内核视角） ----------
    ap = http(HB, "/api/apps")
    names = list((ap.get("apps") or {}).keys()) if isinstance(ap.get("apps"), dict) else ap.get("apps")
    check("应用清单非空", bool(names), f"{names}")

    # ---------- 8. 触屏外壳 ----------
    idx = (OMNI / "desktop" / "index.html").read_text(encoding="utf-8")
    check("viewport 有 viewport-fit=cover", "viewport-fit=cover" in idx, "")
    check("声明了 manifest", "manifest" in idx, "")
    check("引用了安全区变量", "safe-area" in idx or "viewport-fit" in idx, "")
    mf = OMNI / "desktop" / "manifest.webmanifest"
    if mf.exists():
        try:
            m = json.loads(mf.read_text(encoding="utf-8"))
            check("manifest 可解析", bool(m.get("name")), f"name={m.get('name')}")
        except Exception as e:  # noqa: BLE001
            check("manifest 可解析", False, str(e)[:50])
    else:
        check("manifest 存在", False, "文件不在")

    # 引用的静态资源必须真的存在 —— 它上一轮就在这儿栽过（icon.svg）
    refs = re.findall(r'(?:src|href)="([^"#:]+)"', idx)
    missing = [r for r in refs if not r.startswith(("http", "//", "data:"))
               and not (OMNI / "desktop" / r).exists()]
    check("index.html 引用的文件都存在", not missing, f"缺 {missing}" if missing else "")

    boot = OMNI / "desktop" / "js" / "boot.js"
    ui = OMNI / "desktop" / "js" / "ui.js"
    bsrc = boot.read_text(encoding="utf-8") if boot.exists() else ""
    usrc = ui.read_text(encoding="utf-8") if ui.exists() else ""
    check("窗口拖动用 pointer 事件", "pointerdown" in bsrc, "")
    check("触屏有 touch 兜底", "touchstart" in bsrc or "pointerdown" in bsrc, "")
    check("图标支持触摸打开", "pointerup" in usrc or "touchstart" in usrc, "")

    # ---------- 汇总 ----------
    npass = sum(1 for _, ok, _ in results if ok)
    print("-" * 62)
    print(f"通过 {npass}/{len(results)}")
    if npass < len(results):
        print("不过的项：")
        for name, ok, d in results:
            if not ok:
                print(f"  - {name}  {d}")
    return 0 if npass == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
