"""把一份任务书交给分身，并把每一步工具调用实时打印出来。

用途：改完 subagent 之后要能肉眼看到「它到底在干什么」。
之前全靠猜，只知道最后 touched_n=0。

用法：python scripts/spawn.py 任务书.md [步数]
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import config, subagent  # noqa: E402


def main() -> int:
    if len(sys.argv) < 2:
        print("用法：python scripts/spawn.py 任务书.md [步数]")
        return 2
    task = Path(sys.argv[1]).read_text(encoding="utf-8")
    steps = int(sys.argv[2]) if len(sys.argv) > 2 else 26
    settings = config.load_settings()

    n = {"i": 0}
    t0 = time.time()

    def ev(name: str, args: dict):
        n["i"] += 1
        brief = {k: (str(v)[:70].replace("\n", " ") if k != "content" else f"{len(str(v))}字")
                 for k, v in (args or {}).items()}
        print(f"  [{n['i']:02d}] {name:<12} {json.dumps(brief, ensure_ascii=False)}", flush=True)

    r = subagent.run_one(task, settings, role="前端工程师", steps=steps,
                         seconds=900, on_event=ev)
    print("\n=== 结果 ===")
    print(f"ok = {r['ok']} | 步数 = {r['steps']} | 用时 {r['cost']:.0f}s | 工具调用 {n['i']} 次")
    if r.get("note"):
        print("note:", str(r["note"])[:800])
    print("--- 它交的话 ---")
    print(str(r.get("output") or "")[:2500])
    return 0 if r["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
