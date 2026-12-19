"""机器人的身体：把 OmniOS 里那台模拟机器人接成智能体能用的工具。

设计上的两个决定：

1. **懒启动**。第一次调用 `robot` 时如果 8770 没起，就在这里把
   `workspace/omnios/robot/server.py` 拉起来，等它就绪再发请求。
   用户不用先开终端、再回来聊天 —— 那是最容易劝退的一步。

2. **失败要说人话**。端口被占、脚本不在、内核崩了，都是不同原因，
   报错要能直接指向下一步，而不是丢一个 ConnectionRefused。

它和 `embody` 的关系：embody 是「我现在累不累、在干嘛」，
robot 是「我的手在哪、前面有没有东西」。前者是状态，后者是身体。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import config, shellrun

BASE = os.environ.get("OMNIOS_ROBOT_BASE") or "http://127.0.0.1:8770"
ROOT = config.APP_ROOT / "workspace" / "omnios" / "robot"
SERVER = ROOT / "server.py"

_proc: subprocess.Popen | None = None
# 本机请求绝对不能走系统代理：用户开了 Clash/公司代理时，127.0.0.1:8770
# 会被代理当成上游，回一个 502，看起来像「机器人服务挂了」。
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_last_boot = 0.0


def _req(path: str, payload: dict | None = None, timeout: float = 6) -> dict:
    url = BASE + path
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if data else "GET")
    with _opener.open(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8", "replace")
    try:
        return json.loads(raw)
    except Exception:
        return {"raw": raw[:2000]}


def _alive() -> bool:
    try:
        _req("/api/state", timeout=2)
        return True
    except Exception:
        return False


_STATE_KEYS = ("pos", "pose", "radar", "camera")


def _sane(d: dict) -> bool:
    """8770 上答话的，是不是「我们这只」机器人。

    真出过这种事：端口上有个旧进程/别的实现也在答 /api/state，形状对不上，
    智能体就会拿到「位置 (0,0)、眼前空旷」这种假状态，然后一本正经地
    汇报说走完了 —— 比报错更坏，因为它看起来是对的。
    """
    d = _unwrap(d) if isinstance(d, dict) else {}
    if not isinstance(d, dict):
        return False
    if not all(k in d for k in _STATE_KEYS):
        return False
    return isinstance(d.get("pos"), (list, tuple)) and len(d["pos"]) >= 2


def _tail(path: Path, n: int = 1200) -> str:
    """日志最后一段。子进程的 stderr 已经不是管道了，只能回头读文件。"""
    try:
        data = path.read_bytes()
    except Exception:
        return ""
    return data[-n:].decode("utf-8", "replace").strip()


def _bindable(port: int) -> bool:
    import socket
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _pick_port() -> int:
    """8770 被别的程序占着时往下找一个空的。

    这类碰撞真发生过：主程序端口自动 +1，一路漂到 8770，和机器人抢同一个口，
    表现成「机器人服务起不来」，但现场看端口是通的 —— 只是通的是别人。
    """
    for p in range(8770, 8800):
        if _bindable(p):
            return p
    return 8770


def ensure_server(wait: float = 12.0) -> str:
    """确保机器人服务在跑。返回空串表示正常，否则返回错误说明。"""
    global _proc, _last_boot, BASE
    healthy = False
    if _alive():
        try:
            healthy = _sane(_req("/api/state", timeout=3))
        except Exception:                       # noqa: BLE001
            healthy = False
        if healthy:
            return ""
    if not SERVER.exists():
        return (f"找不到机器人服务：{SERVER}\n"
                "OmniOS 的 robot 模块还没写出来（server.py 不存在）。")
    log = config.DATA_DIR / "logs" / "robot-server.log"
    if _proc is not None and _proc.poll() is None:
        pass                                    # 进程活着但还没响应，往下等
    else:
        # 起在项目根下：server.py 里 import sim 才找得到兄弟模块
        log.parent.mkdir(parents=True, exist_ok=True)
        port = int(BASE.rsplit(":", 1)[-1])
        if not _bindable(port):                 # 口被占了，换一个再起
            port = _pick_port()
            BASE = f"http://127.0.0.1:{port}"
        # 不用 PIPE：父进程（7845 那次调用）一退出，管道就断了，
        # 子进程下一次写日志就崩 —— 表现是「刚连上就断」。写文件最稳。
        env = os.environ.copy()
        env["OMNIOS_ROBOT_PORT"] = str(port)
        kwargs = dict(cwd=str(ROOT), stdin=subprocess.DEVNULL, env=env)
        if os.name == "nt":
            # DETACHED_PROCESS：让它自己活，不随这次工具调用结束
            kwargs["creationflags"] = (getattr(subprocess, "CREATE_NO_WINDOW", 0)
                                       | getattr(subprocess, "DETACHED_PROCESS", 0))
        try:
            with open(log, "ab") as fh:         # 子进程已继承句柄，父进程关掉不泄漏
                kwargs["stdout"] = fh
                kwargs["stderr"] = fh
                _proc = subprocess.Popen([sys.executable, str(SERVER)], **kwargs)
            _last_boot = time.time()
        except Exception as e:                  # noqa: BLE001
            return f"机器人服务起不来：{type(e).__name__}: {e}"

    deadline = time.time() + wait
    while time.time() < deadline:
        if _alive():
            return ""
        if _proc is not None and _proc.poll() is not None:
            err = _tail(log)
            return ("机器人服务启动后立刻退出了（大概率是端口被占或脚本报错）。\n"
                    + (err if err else "没有留下错误输出。"))
        time.sleep(0.4)
    return f"机器人服务 {wait:.0f} 秒内没响应（{BASE}）。可能端口被别的程序占着。"


def _unwrap(d: dict) -> dict:
    """动作接口把状态包在 state 里，读接口直接给状态 —— 这里抹平。"""
    if isinstance(d, dict) and isinstance(d.get("state"), dict):
        return d["state"]
    return d


def state() -> dict:
    err = ensure_server()
    if err:
        raise RuntimeError(err)
    return _unwrap(_req("/api/state"))


def act(payload: dict) -> dict:
    err = ensure_server()
    if err:
        raise RuntimeError(err)
    return _unwrap(_req("/api/action", payload))


def _fmt_state(d: dict) -> str:
    pos = d.get("pos") or [0, 0]
    heading = d.get("heading", 0)
    try:
        pos_s = f"({float(pos[0]):.2f}, {float(pos[1]):.2f})"
    except Exception:
        pos_s = str(pos)
    lines = [f"位置 {pos_s} · 朝向 {heading}°"]

    cam = d.get("camera") or []
    if cam:
        def _cam(c):
            dist = c.get("distance", c.get("dist", 0)) or 0
            name = c.get("name") or f"({c.get('x', 0):.1f},{c.get('y', 0):.1f})"
            return f"{name} {float(dist):.2f}m {float(c.get('bearing', 0)):+.0f}°"
        lines.append("眼前：" + "、".join(_cam(c) for c in cam[:5]))
    else:
        lines.append("眼前：空旷")

    radar = d.get("radar") or []
    hits = [r for r in radar if isinstance(r.get("distance"), (int, float))
            and r["distance"] < 90]
    if hits:
        near = min(hits, key=lambda r: r["distance"])
        lines.append(f"雷达：{len(hits)} 个方向有回波，最近 {near['distance']:.2f}m "
                     f"在 {near['angle']}°")
    elif radar:
        lines.append("雷达：一圈扫完没有回波")

    pose = d.get("pose") or {}
    if pose:
        top = sorted(pose.items(), key=lambda kv: -abs(float(kv[1] or 0)))[:5]
        lines.append("关节：" + "、".join(f"{k}={float(v):.0f}°" for k, v in top))
    return "\n".join(lines)


def handle(args: dict) -> dict:
    """给 agent 的入口。action 缺省就是看一眼自己现在什么样。"""
    action = str(args.get("action") or args.get("act") or "state").strip().lower()
    try:
        if action in ("state", "look", "see", ""):
            return {"ok": True, "output": _fmt_state(state())}

        if action == "walk":
            steps = args.get("steps") or args.get("n") or 1
            try:
                steps = max(1, min(int(steps), 20))
            except Exception:
                steps = 1
            d = act({"type": "walk", "steps": steps})
            return {"ok": True, "output": f"走了 {steps} 步。\n" + _fmt_state(d)}

        if action in ("joint", "move"):
            name = str(args.get("name") or args.get("joint") or "").strip()
            if not name:
                return {"ok": False, "output": "要指定关节名，比如 left_elbow"}
            deg = args.get("deg", args.get("angle", 0))
            d = act({"type": "joint", "name": name, "deg": deg})
            now = (d.get("pose") or {}).get(name)
            return {"ok": True, "output": f"{name} → {now}°\n" + _fmt_state(d)}

        if action == "reset":
            return {"ok": True, "output": "已回原点。\n" + _fmt_state(act({"type": "reset"}))}

        if action in ("radar", "scan"):
            d = state()
            radar = d.get("radar") or []
            rows = [f"{r['angle']:>3}° {r['distance']:.2f}m"
                    for r in radar if isinstance(r.get("distance"), (int, float))]
            return {"ok": True, "output": "雷达一圈（10° 采样）：\n" + "  ".join(rows)}

        if action in ("camera", "camera_frame"):
            d = state()
            cam = d.get("camera") or []
            if not cam:
                return {"ok": True, "output": "视野内没有东西。"}
            return {"ok": True, "output": "视野内：\n" + "\n".join(
                f"- ({c.get('x', 0):.1f}, {c.get('y', 0):.1f}) "
                f"{float(c.get('distance', 0)):.2f}m 方位 {float(c.get('bearing', 0)):+.0f}°"
                for c in cam)}

        return {"ok": False, "output": f"不认识的 action：{action}"
                                       "（用 state / walk / joint / reset / radar / camera）"}
    except Exception as e:                      # noqa: BLE001
        return {"ok": False, "output": f"机器人没应答：{type(e).__name__}: {e}"}


def shutdown() -> None:
    global _proc
    if _proc is not None and _proc.poll() is None:
        try:
            if os.name == "nt":
                shellrun.run(f"taskkill /F /T /PID {_proc.pid}", timeout=10)
            else:
                _proc.terminate()
        except Exception:
            pass
    _proc = None
