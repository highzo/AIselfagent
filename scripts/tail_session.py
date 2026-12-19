"""盯一个会话：轮询已落库的消息，只打新增的。

为什么要有这个：SSE 断一次（网络抖、代理抽风、监工进程被回收），
原来那套 watch_task.py 就彻底瞎了，但服务端的任务还在跑 ——
人以为「卡住了」，其实是「看不见了」。轮询没有长连接，断了下一轮就接上。

用法：
    python scripts/tail_session.py <session_id> [--once] [--interval 4]
"""
from __future__ import annotations

import json
import sys
import time
import urllib.request

BASE = "http://127.0.0.1:8765"
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def fetch(sid: str) -> list[dict]:
    req = urllib.request.Request(f"{BASE}/api/sessions/{sid}")
    with _opener.open(req, timeout=10) as r:
        d = json.loads(r.read().decode("utf-8", "replace"))
    return d.get("messages") or d.get("items") or []


def line(m: dict) -> str:
    role = m.get("role") or "?"
    c = m.get("content") or ""
    meta = m.get("meta") or {}
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except Exception:
            meta = {}
    tag = ""
    if role == "tool":
        tag = f"[{meta.get('name') or 'tool'}] "
    elif meta.get("plan"):
        tag = "[plan] "
    c = " ⏎ ".join(str(c).splitlines())[:600]
    return f"{role:9s} {tag}{c}"


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    sid = sys.argv[1]
    once = "--once" in sys.argv
    interval = 4.0
    if "--interval" in sys.argv:
        try:
            interval = float(sys.argv[sys.argv.index("--interval") + 1])
        except Exception:
            pass

    seen = 0
    idle = 0
    while True:
        try:
            ms = fetch(sid)
        except Exception as e:                       # noqa: BLE001
            print(f"[断开] {type(e).__name__}: {e} —— {interval:.0f}s 后重试", flush=True)
            time.sleep(interval)
            continue
        if len(ms) > seen:
            for m in ms[seen:]:
                print(f"{time.strftime('%H:%M:%S')} {line(m)}", flush=True)
            seen = len(ms)
            idle = 0
        else:
            idle += 1
        if once:
            return 0
        # 连续 15 轮没新增就当它停了（约 1 分钟），收工
        if idle >= 15:
            print(f"--- {idle * interval:.0f}s 无新增，任务应已结束（共 {seen} 条）---", flush=True)
            return 0
        time.sleep(interval)


if __name__ == "__main__":
    raise SystemExit(main())
