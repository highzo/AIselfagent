# -*- coding: utf-8 -*-
"""验收：被截断的时候，这一轮到底有没有老实交代。

为什么专门测这个：智能体被时限/步数砍断时，以前只会甩一句固定话术
「这轮的工具调用用完了 N 次，文件都已经落盘了」。三个毛病都实测过：
  · 明明是 40 分钟到点被砍的，也说「步数用完了」；
  · 无条件说「文件都已经落盘了」—— 它可能正停在一个函数中间；
  · 不说做了什么，用户回「继续」时下一轮得自己重新摸现状。

这个脚本用假模型把三条收尾路径都跑一遍，只看最后一句话对不对：
  A. 步数用满 → 说「工具调用用满了 N 次」
  B. 写坏了一个文件 → 点名那个文件，说「别当成品用」
  C. 到时长上限 → 说「到了单轮时长上限」，不许说成步数用完

不连网、不调真模型、不动 data/ 里的任何东西（session_id=None）。

用法：python scripts/test_wrapup.py
"""
from __future__ import annotations

import sys
import time
import traceback

sys.path.insert(0, r"C:\Users\Administrator\Desktop\AIselfagent")

from app import agent, loop, providers  # noqa: E402

ok_n = fail_n = 0
CALLS = {"n": 0}
SCRIPT: list[str] = []
DELAY = 0.0
BOOM: list[int | None] = [None]     # 第几次调用开始抛 ProviderError


def ok(cond: bool, label: str, detail: str = "") -> bool:
    global ok_n, fail_n
    if cond:
        ok_n += 1
        print(f"  OK   {label}" + (f"  ({detail})" if detail else ""))
    else:
        fail_n += 1
        print(f"  FAIL {label}" + (f"  ({detail})" if detail else ""))
    return cond


def fake_complete(convo, settings, images=None):
    """假模型：按 SCRIPT 逐条吐。吐完就一直重复最后一条。"""
    if DELAY:
        time.sleep(DELAY)
    if BOOM[0] is not None and CALLS["n"] >= BOOM[0]:
        raise providers.ProviderError("模拟：模型 110 秒没返回第一个字节")
    i = min(CALLS["n"], len(SCRIPT) - 1)
    CALLS["n"] += 1
    return {"text": SCRIPT[i]}


def run(script: list[str], *, budget: int = 3, hard: int | None = None,
        soft: int | None = None, delay: float = 0.0,
        boom_after: int | None = None) -> tuple[str, list[dict]]:
    """跑一轮，返回 (最后一段正文, 所有事件)。"""
    SCRIPT.clear()
    SCRIPT.extend(script)
    CALLS["n"] = 0
    globals()["DELAY"] = delay
    BOOM[0] = boom_after

    orig_budget = loop.step_budget
    orig_complete = providers.complete
    loop.step_budget = lambda task, level=None: budget          # noqa: E731
    providers.complete = fake_complete
    try:
        settings = {"auto_evolve": False, "closed_loop": False,
                    "provider": "fake", "model": "fake"}
        if hard is not None:
            settings["hard_limit_sec"] = hard
        if soft is not None:
            settings["soft_limit_sec"] = soft
        evts = list(agent.run_agent(
            [{"role": "user", "content": "把这个项目收拾一下"}],
            settings, session_id=None, mode="agent"))
    finally:
        loop.step_budget = orig_budget
        providers.complete = orig_complete

    tail = "".join(e.get("text", "") for e in evts if e.get("type") == "token")
    return tail, evts


def call(name: str, args: dict) -> str:
    import json
    return "<tool>" + json.dumps({"name": name, "args": args}, ensure_ascii=False) + "</tool>"


def main() -> int:
    # 一个真实存在的小文件，给 read_file 用（不需要它有什么内容）
    probe = "logs/_wrapup_probe.py"
    open(probe, "w", encoding="utf-8").write("x = 1\n")

    print("=== A. 步数用满：说「用满了 N 次」，不许说成到时间 ===")
    read = call("read_file", {"path": probe, "max_bytes": 40})
    tail, _ = run([read], budget=3)
    print("     收尾：" + tail.replace("\n", " ⏎ ")[:220])
    ok("用满" in tail, "说清楚了为什么停", "用满" if "用满" in tail else "没说")
    ok("时长上限" not in tail, "没有把步数用满说成到时间")
    ok("没有写文件" in tail, "如实说这一轮没落盘文件")

    print("\n=== B. 写坏了文件：必须点名，不许说「都已落盘」 ===")
    bad = "logs/_wrapup_broken.py"
    if __import__("os").path.exists(bad):
        __import__("os").remove(bad)
    # 故意写半截：write_file 会落盘后再体检 -> ok=False，但文件已经躺在磁盘上
    write_bad = call("write_file", {"path": bad, "content": "def f(x):\n    return x +"})
    tail, _ = run([write_bad, read, read], budget=3)
    print("     收尾：" + tail.replace("\n", " ⏎ ")[:260])
    ok("别当成品用" in tail, "点出了没写完的文件")
    ok("_wrapup_broken.py" in tail, "文件路径出现在收尾里")
    ok("动过的文件都做了语法检查" not in tail, "没有睁眼说「都检查过了」")

    print("\n=== C. 到时长上限：必须说「时长上限」，不许说成步数用完 ===")
    tail, evts = run([read], budget=50, soft=1, hard=2, delay=1.2)
    print("     收尾：" + tail.replace("\n", " ⏎ ")[:220])
    ok("时长上限" in tail, "说清楚了是到时间被停的")
    ok("用满" not in tail, "没有把到时间说成步数用满")
    # 软线提醒只该发两次（一次收尾、一次逼它只收口）
    nudges = [e for e in evts if e.get("type") == "status" and "收尾" in str(e.get("text"))]
    ok(1 <= len(nudges) <= 2, "软线提醒发过但没刷屏", f"{len(nudges)} 次")

    print("\n=== D. 事件收口：一定要有 done，否则前端永远转圈 ===")
    ok(any(e.get("type") == "done" for e in evts), "最后一个事件是 done",
       str(evts[-1].get("type")))

    print("\n=== E. 模型掉线：给红叉的同时，也要交代已经写了什么 ===")
    bad2 = "logs/_wrapup_boom.py"
    tail, evts2 = run([call("write_file", {"path": bad2, "content": "print('hi')\n"})],
                      budget=8, boom_after=1)
    print("     收尾：" + tail.replace("\n", " ⏎ ")[:240])
    ok(any(e.get("type") == "error" for e in evts2), "错误事件照常抛给前端")
    ok("模型那边断了" in tail, "说清楚了是模型那边断的，不是任务失败")
    ok(bad2 in tail, "已经写过的文件还是列出来了")
    ok("继续" in tail, "给了下一步动作")

    import os
    for p in (probe, bad, bad2):
        try:
            os.remove(p)
        except OSError:
            pass

    print(f"\n{'=' * 46}\n通过 {ok_n} / {ok_n + fail_n}")
    return 0 if fail_n == 0 else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(1)
