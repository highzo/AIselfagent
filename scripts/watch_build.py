# -*- coding: utf-8 -*-
"""在真服务上把一个任务交给智能体，我在这儿看它一步步干（监督，不代劳）。

为什么不用 UI 点：这是要留证据的 —— 每一轮它调了什么工具、工具回了什么、
最后交付了什么，全写进 logs/build-<时间>.jsonl。出了问题能倒查是哪一步走偏的。

用法：
  python scripts/watch_build.py "任务描述" [--limit 1800]
  python scripts/watch_build.py --file task.txt
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE = "http://127.0.0.1:8765"


def short(s, n=200) -> str:
    s = " ".join(str(s or "").split())
    return s[:n] + ("…" if len(s) > n else "")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("task", nargs="?", default="")
    ap.add_argument("--file", default="")
    ap.add_argument("--limit", type=int, default=1800, help="最多看多少秒")
    ap.add_argument("--session", default="")
    ap.add_argument("--quiet", action="store_true", help="不打印正文，只看动作")
    a = ap.parse_args()

    task = a.task or (Path(a.file).read_text(encoding="utf-8") if a.file else "")
    if not task.strip():
        print("没有任务")
        return 2

    stamp = time.strftime("%m%d-%H%M%S")
    log = ROOT / "logs" / f"build-{stamp}.jsonl"
    log.parent.mkdir(exist_ok=True)
    print(f"任务交给智能体了，日志：{log}\n" + "-" * 70)
    print(short(task, 400) + "\n" + "-" * 70, flush=True)

    body = {"message": task, "mode": "agent"}
    if a.session:
        body["session_id"] = a.session
    req = urllib.request.Request(BASE + "/api/chat/stream",
                                 data=json.dumps(body).encode("utf-8"),
                                 method="POST")
    req.add_header("Content-Type", "application/json")

    t0 = time.time()
    tokens: list[str] = []
    tools = 0
    fails = 0
    done = False
    pending_tool = ""
    fh = open(log, "w", encoding="utf-8")

    with urllib.request.urlopen(req, timeout=a.limit + 30) as r:
        for raw in r:
            if time.time() - t0 > a.limit:
                print(f"\n[我这边等满了 {a.limit} 秒，先断开]")
                break
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            try:
                e = json.loads(line[5:].strip())
            except ValueError:
                continue
            e["_t"] = round(time.time() - t0, 1)
            fh.write(json.dumps(e, ensure_ascii=False) + "\n")
            fh.flush()
            t = e.get("type")
            if t == "token":
                tokens.append(e.get("text") or "")
                if not a.quiet:
                    piece = e.get("text") or ""
                    if piece.strip():
                        print(piece.replace("\n", "\n  "), end="", flush=True)
            elif t == "status":
                print(f"\n· {short(e.get('text'), 120)}", flush=True)
            elif t == "tool":
                tools += 1
                args = e.get("args") or {}
                key = next(iter(args), "")
                val = short(args.get(key), 90) if key else ""
                pending_tool = e.get("name") or ""
                print(f"\n→ [{e['_t']}s] {pending_tool}({key}={val})", flush=True)
            elif t == "tool_result":
                okk = e.get("ok")
                if not okk:
                    fails += 1
                print(f"   ← {'ok ' if okk else 'FAIL'} {short(e.get('output'), 160)}", flush=True)
            elif t == "suggest":
                items = [i.get("text") if isinstance(i, dict) else str(i)
                         for i in (e.get("items") or [])]
                print(f"\n（它建议下一步：{' / '.join(items[:3])}）", flush=True)
            elif t == "error":
                print(f"\n!! 错误：{short(e.get('message'), 300)}", flush=True)
            elif t == "done":
                done = True
                print("\n" + "=" * 70, flush=True)
                print(short(e.get("text") or "".join(tokens), 3000), flush=True)

    fh.close()
    dt = time.time() - t0
    print("\n" + "=" * 70)
    print(f"用时 {dt / 60:.1f} 分钟；工具调用 {tools} 次，失败 {fails} 次；"
          f"{'正常收尾' if done else '没等到 done 事件'}")
    print(f"完整事件：{log}")
    return 0 if done else 2


if __name__ == "__main__":
    raise SystemExit(main())
