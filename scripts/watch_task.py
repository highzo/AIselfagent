"""监工：把任务交给 8765 上的智能体，实时打印它每一步在干什么。

用法：
    python scripts/watch_task.py "任务内容"
    python scripts/watch_task.py "继续" <session_id>

输出每一行：时间 / 事件 / 摘要。完整事件落到 logs/watch_*.jsonl，
事后可以逐条回看它到底在哪一步绕圈。
"""
from __future__ import annotations

import json
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:8765"
LOG_DIR = ROOT / "logs"


def short(v, n=180) -> str:
    if isinstance(v, str):
        s = v
    else:
        try:
            s = json.dumps(v, ensure_ascii=False)
        except Exception:
            s = str(v)
    s = s.replace("\n", " ⏎ ")
    return s[:n] + ("…" if len(s) > n else "")


_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _messages(sid: str) -> list[dict]:
    req = urllib.request.Request(f"{BASE}/api/sessions/{sid}")
    with _opener.open(req, timeout=10) as r:
        d = json.loads(r.read().decode("utf-8", "replace"))
    return d.get("messages") or []


def _poll_on(sid: str, out, t0: float, steps: int, tools: dict,
             errors: list[str], log) -> tuple[int, list[str], str]:
    """长连接断了之后的兜底：轮询已落库的消息，直到连续两分钟没新增。"""
    if not sid:
        out.write("  没拿到 session_id，没法接着盯。\n")
        return steps, errors, ""
    try:
        seen = len(_messages(sid))
    except Exception:                            # noqa: BLE001
        seen, = (0,)
    idle = 0
    final = ""
    while idle < 24:                             # 24 × 5s = 2 分钟
        time.sleep(5)
        try:
            ms = _messages(sid)
        except Exception as e:                   # noqa: BLE001
            out.write(f"  [重连中] {type(e).__name__}\n")
            out.flush()
            continue
        if len(ms) > seen:
            idle = 0
            for m in ms[seen:]:
                meta = m.get("meta") or {}
                if isinstance(meta, str):
                    try:
                        meta = json.loads(meta)
                    except Exception:
                        meta = {}
                name = meta.get("name") or m.get("role") or "?"
                body = str(m.get("content") or "")
                ts = f"[{int(time.time() - t0):4d}s]"
                if meta.get("name"):
                    steps += 1
                    tools[name] = tools.get(name, 0) + 1
                    out.write(f"{ts} ↻ ▸ {steps:2d} {name:14s} {short(body, 150)}\n")
                elif m.get("role") == "assistant":
                    final = body
                    out.write(f"{ts} ↻ ✓ 回答：{short(body, 300)}\n")
                else:
                    out.write(f"{ts} ↻ {name}: {short(body, 200)}\n")
                log.write(json.dumps({"t": round(time.time() - t0, 2),
                                      "type": "poll", "role": m.get("role"),
                                      "name": meta.get("name"), "text": body},
                                     ensure_ascii=False) + "\n")
            seen = len(ms)
            out.flush()
        else:
            idle += 1
            if idle % 6 == 0:
                out.write(f"[{int(time.time() - t0):4d}s] … 还在盯（{idle * 5}s 无新增）\n")
                out.flush()
    return steps, errors, final


def watch(message: str, sid: str | None = None, timeout: float = 2400) -> dict:
    body = {"message": message, "mode": "agent"}
    if sid:
        body["session_id"] = sid
    req = urllib.request.Request(
        BASE + "/api/chat/stream",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    LOG_DIR.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    logpath = LOG_DIR / f"watch_{stamp}.jsonl"
    log = logpath.open("w", encoding="utf-8")

    t0 = time.time()
    steps = 0
    tools: dict[str, int] = {}
    errors: list[str] = []
    final = ""
    out = sys.stdout
    out.write(f"=== 任务 {stamp} ===\n{message}\n\n")
    out.flush()

    resp = None
    for attempt in range(15):
        try:
            resp = urllib.request.urlopen(req, timeout=timeout)
            break
        except urllib.error.HTTPError as e:
            # 409 = 这个会话上一轮还在收尾。等几秒再发，别把任务丢掉。
            if e.code == 409 and attempt < 14:
                out.write(f"（会话忙，{5}s 后重试 {attempt + 1}/14）\n")
                out.flush()
                time.sleep(5)
                continue
            raise
    if resp is None:
        raise SystemExit("会话一直忙，任务没发出去。")

    seen_sid = sid or ""
    try:
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data: "):
                continue
            try:
                evt = json.loads(line[6:])
            except Exception:
                continue
            if not seen_sid and evt.get("session_id"):
                seen_sid = str(evt["session_id"])
            log.write(json.dumps({"t": round(time.time() - t0, 2), **evt},
                                 ensure_ascii=False) + "\n")
            log.flush()
            kind = evt.get("type")
            ts = f"[{int(time.time() - t0):4d}s]"
            if kind == "token":
                final += evt.get("text") or ""
                continue
            if kind == "tool":
                steps += 1
                name = evt.get("name") or evt.get("tool") or "?"
                tools[name] = tools.get(name, 0) + 1
                args = evt.get("args") or evt.get("arguments") or {}
                out.write(f"{ts} ▸ {steps:2d} {name:14s} {short(args, 150)}\n")
            elif kind == "tool_result":
                text = evt.get("output") or evt.get("text") or evt.get("result") or ""
                ok = "" if evt.get("ok", True) else "✗ "
                out.write(f"{ts}      → {ok}{short(text, 170)}\n")
                if evt.get("ok") is False:
                    errors.append(short(text, 200))
            elif kind == "status":
                out.write(f"{ts} … {short(evt.get('text'), 150)}\n")
            elif kind == "error":
                msg = evt.get("message") or ""
                errors.append(msg)
                out.write(f"{ts} !! {short(msg, 300)}\n")
            elif kind == "done":
                out.write(f"{ts} ✓ done\n")
            elif kind in ("plan", "mode", "suggest", "stopped"):
                out.write(f"{ts} · {kind}: {short(evt, 140)}\n")
            out.flush()
    except Exception as e:                       # noqa: BLE001
        # 长连接断了不等于任务停了 —— 服务端可能还在跑。
        # 以前这里一断就退出，人以为「卡住了」，其实是「看不见了」。
        out.write(f"[{int(time.time() - t0):4d}s] ⚠ 长连接断了（{type(e).__name__}: "
                  f"{short(str(e), 80)}），切成轮询继续盯\n")
        out.flush()
        steps, errors, polled = _poll_on(seen_sid, out, t0, steps, tools, errors, log)
        if polled:
            final = polled

    cost = time.time() - t0
    out.write("\n=== 汇总 ===\n")
    out.write(f"耗时 {cost:.0f}s · 工具调用 {steps} 次 · 事件日志 {logpath.name}\n")
    out.write("工具分布：" + ", ".join(f"{k}×{v}" for k, v in
                                    sorted(tools.items(), key=lambda x: -x[1])) + "\n")
    if errors:
        out.write(f"失败 {len(errors)} 处：\n" + "\n".join(" - " + e for e in errors[:6]) + "\n")
    out.write(f"最终回答（{len(final)} 字）：\n{final[:3000]}\n")
    log.close()
    return {"cost": cost, "steps": steps, "tools": tools,
            "errors": errors, "final": final, "log": str(logpath)}


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    watch(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
