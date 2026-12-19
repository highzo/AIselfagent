# -*- coding: utf-8 -*-
"""验证：客户端断开后，任务是否继续在后台跑完。

为什么要测这个：以前 `_chat_stream` 把 BrokenPipeError 当成「用户要停」，
直接 stop_run。结果是关掉网页 / 刷新 / 命令行监工被杀，
正在写的文件就烂在那里，而且没有任何提示 —— 用户以为任务还在跑。

测法：发一个任务，读 8 秒就主动断线（模拟监工被清理），
然后只看会话消息数会不会继续涨、最后有没有 assistant 回复和 task_complete。
"""
from __future__ import annotations

import json
import socket
import sys
import time
import urllib.request

BASE = "http://127.0.0.1:8765"
TASK = ("用 robot 工具：先 reset，再 walk 2 步，然后用一句话告诉我现在的位置。"
        "（这是一次连接稳定性测试，请照常干活，不要提到测试）")


def post_stream(task: str) -> str:
    """发任务，读几秒后强制断开，返回 session_id。"""
    body = json.dumps({"message": task, "mode": "agent"}).encode("utf-8")
    req = urllib.request.Request(
        BASE + "/api/chat/stream", data=body,
        headers={"Content-Type": "application/json"}, method="POST")
    OP = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    sid = ""
    t0 = time.time()
    resp = OP.open(req, timeout=30)
    try:
        while time.time() - t0 < 8:
            line = resp.readline()
            if not line:
                break
            s = line.decode("utf-8", "replace").strip()
            if not s.startswith("data: "):
                continue
            try:
                evt = json.loads(s[6:])
            except Exception:
                continue
            if evt.get("session_id"):
                sid = evt["session_id"]
            if evt.get("type") == "tool":
                print(f"    [{time.time() - t0:5.1f}s] 工具 {evt.get('name')}")
    finally:
        # 关键：直接掐掉底层 socket，模拟进程被杀（不是优雅关闭）
        try:
            resp.fp.raw._sock.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass
        try:
            resp.close()
        except Exception:
            pass
    return sid


def msgs(sid: str) -> list:
    OP = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with OP.open(f"{BASE}/api/sessions/{sid}", timeout=8) as r:
        return json.loads(r.read().decode("utf-8"))["messages"]


def main() -> int:
    print("=== 1. 发任务，8 秒后强行断线 ===")
    sid = post_stream(TASK)
    if not sid:
        print("没拿到 session_id，测试失败")
        return 1
    print(f"    session = {sid}")
    n_at_cut = len(msgs(sid))
    print(f"    断线时消息数 = {n_at_cut}")

    print("\n=== 2. 断线后继续观察（任务应该还在跑）===")
    grew = False
    final = None
    for i in range(40):                    # 最多等 200 秒
        time.sleep(5)
        ms = msgs(sid)
        n = len(ms)
        last = ms[-1] if ms else {}
        role = (last.get("meta") or {}).get("name") or last.get("role")
        print(f"    [{5 * (i + 1):3d}s] 消息 {n}")

        if n > n_at_cut:
            grew = True
        if ms and ms[-1].get("role") == "assistant":
            final = ms[-1].get("content") or ""
            break

    ok_grow = grew
    ok_final = bool(final)

    print("\n=== 3. 结论 ===")
    print(f"  断线后还在推进 : {'是' if ok_grow else '否'}")
    print(f"  拿到了最终回复 : {'是' if ok_final else '否'}")
    if final:
        print(f"  回复内容：{final[:300]}")

    # 再看事件表里有没有 task_complete（说明是正常收尾，不是被掐死）
    import sqlite3
    c = sqlite3.connect("data/aiselfagent.db")
    row = c.execute(
        "select payload from events where type='task_complete' "
        "order by id desc limit 1").fetchone()
    print(f"  最后一条 task_complete : {'有' if row else '没有'}")

    ok(True) if False else None
    good = ok_grow and ok_final
    print(f"\n{'=' * 46}\n{'通过' if good else '未通过'}")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
