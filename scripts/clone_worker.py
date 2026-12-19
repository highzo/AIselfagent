#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""分身执行入口 —— 在分身自己的目录里跑一件活，把结论以 JSON 交回。

这个文件会被复制进每个分身目录。它靠 `__file__` 反推分身根，
所以同一份代码在主目录和分身里跑，用的都是「自己那一套」app/、data/、凭据。

用法（在分身目录里）：

    ./run.sh "把这批文件按类型归一下类"
    python3 scripts/clone_worker.py --task "…" --steps 20 --seconds 900
    python3 scripts/clone_worker.py --self-check      # 只体检，不调模型
    python3 scripts/clone_worker.py --task "…" --mock  # 离线剧本，验证工具链

约定：**stdout 只留一行结果**，格式 `@@CLONE_RESULT@@{json}`；
过程日志一律走 stderr 和 data/clone.log —— 主进程只认那一行，
被日志污染的话解析不出来，调用方会以为分身什么都没干。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

MARK = "@@CLONE_RESULT@@"

# 分身默认只拿这些工具。主智能体的 44 个工具里有做表格、造 PPT、开浏览器、
# 发邮件、跑机器人这些 —— 分身拿不到对应环境只会浪费步数去试，还会把
# system prompt 撑到几千字，轻量模型（glm-4.5-flash 这类）抓不住格式，
# 实测表现就是反复发缺参数的 write_file，十五步都出不来。
# 需要全量时用 --tools all。
CORE_TOOLS = {
    "list_dir", "read_file", "write_file", "edit_file", "search_files",
    "check_code", "run_shell", "http_request", "web_fetch", "web_search",
    "plan_write", "todo_done", "verify_result", "wait", "skill_use",
}


def log(msg: str) -> None:
    try:
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        print(line, file=sys.stderr, flush=True)
        p = ROOT / "data"
        p.mkdir(parents=True, exist_ok=True)
        with open(p / "clone.log", "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def emit(payload: dict) -> None:
    sys.stdout.write("\n" + MARK + json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _mock_complete(msgs, settings=None, temperature=None, **kw):
    """离线剧本：不联网，但**真的走工具链**（写文件、跑 shell 都会真执行）。

    有这个分支，才能在没额度、没网、或者刚拷到手机上还没配 key 的时候，
    验证「分身能不能干活」这件事本身 —— 而不是等充值了才知道坏没坏。
    """
    msgs = msgs or []
    last = str((msgs[-1] or {}).get("content") or "") if msgs else ""
    if "<tool_result>" in last:
        return {"text": "已完成（mock 模式）：产物已写入 MOCK_REPORT.md。",
                "usage": {}, "provider": "mock", "model": "mock"}
    task = ""
    for m in msgs:
        if m.get("role") == "user":
            task = str(m.get("content") or "")
            break
    body = ("# mock 运行记录\n\n"
            f"- 时间：{time.strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"- 分身：{os.environ.get('AISELF_CLONE') or ROOT.name}\n"
            f"- 任务：{task[:400]}\n\n"
            "这条文件是分身用 `write_file` 工具真实写出来的，"
            "说明工具链、工作区、权限都通了。\n")
    call = {"name": "write_file", "args": {"path": "MOCK_REPORT.md", "content": body}}
    return {"text": "<tool>" + json.dumps(call, ensure_ascii=False) + "</tool>",
            "usage": {}, "provider": "mock", "model": "mock"}


def self_check() -> dict:
    """不碰模型的体检：这条在手机上、没额度时都能跑。"""
    from app import config, portable

    settings = config.load_settings()
    pid = settings.get("active_provider") or ""
    prov = (settings.get("providers") or {}).get(pid) or {}
    try:
        from app import agent
        tools = len(agent.TOOL_SPECS)
        perm = agent.effective_permission(settings)
    except Exception as e:                                      # noqa: BLE001
        return {"ok": False, "stage": "import agent", "error": f"{type(e).__name__}: {e}"}
    ws = config.get_workspace(settings)
    ws.mkdir(parents=True, exist_ok=True)
    probe = ws / ".clone_write_probe"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        writable = True
    except Exception:
        writable = False
    return {
        "ok": bool(prov.get("api_key")) and writable,
        "root": str(ROOT),
        "platform": sys.platform,
        "android": portable.is_android(),
        "termux": portable.is_termux(),
        "python": sys.version.split()[0],
        "provider": pid,
        "model": settings.get("active_model"),
        "key_present": bool(prov.get("api_key")),
        "permission": perm,
        "tools": tools,
        "workspace": str(ws),
        "workspace_writable": writable,
        "skills": len(list((ROOT / "skills").glob("*.md"))) if (ROOT / "skills").is_dir() else 0,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="分身执行入口")
    ap.add_argument("task_pos", nargs="*", help="任务（也可以直接写 ./run.sh \"任务\"）")
    ap.add_argument("--task", default="", help="任务文本")
    ap.add_argument("--task-file", default="", help="从文件读任务")
    ap.add_argument("--role", default="", help="给这个分身一个角色限定")
    ap.add_argument("--steps", type=int, default=14)
    ap.add_argument("--seconds", type=float, default=600)
    ap.add_argument("--mock", action="store_true", help="离线剧本，不调模型")
    ap.add_argument("--tools", default="core", choices=("core", "all"),
                    help="core=干活够用的精简集（默认），all=主智能体全量工具")
    ap.add_argument("--self-check", action="store_true", help="只体检，不干活")
    a = ap.parse_args()

    log(f"分身启动 root={ROOT} py={sys.version.split()[0]} pid={os.getpid()}")

    if a.self_check:
        r = self_check()
        log("体检完成")
        emit(r)
        return 0 if r.get("ok") else 1

    task = (a.task or "").strip()
    if not task and a.task_file:
        try:
            task = Path(a.task_file).read_text(encoding="utf-8").strip()
        except Exception as e:                                  # noqa: BLE001
            emit({"ok": False, "output": f"读不了任务文件：{e}", "steps": 0})
            return 2
    if not task and a.task_pos:
        task = " ".join(a.task_pos).strip()
    if not task:
        emit({"ok": False, "output": "没给任务。用法：./run.sh \"要做什么\"", "steps": 0})
        return 2

    t0 = time.time()
    try:
        from app import agent, config, providers, subagent

        settings = config.load_settings()
        if a.tools != "all":
            # 只影响本进程：模块级的工具表在这里改，主智能体那边一点不受牵连
            before = len(agent.TOOL_SPECS)
            agent.TOOL_SPECS = [t for t in agent.TOOL_SPECS if t[0] in CORE_TOOLS]
            log(f"工具集：{len(agent.TOOL_SPECS)}/{before}（精简）")
        if a.mock:
            providers.complete = _mock_complete        # 只在本进程内生效
            log("mock 模式：不调用真实模型")
        pid = settings.get("active_provider") or ""
        prov = (settings.get("providers") or {}).get(pid) or {}
        log(f"provider={pid} model={settings.get('active_model')} "
            f"key={'有' if prov.get('api_key') else '无'} steps={a.steps}")

        # 轻量模型最容易犯的错不是「不会做」，是「工具参数给一半」。
        # 把这条写进角色说明里，比在工具报错后再纠正省好几轮。
        role = (a.role or "执行型分身") + (
            "。一次只调一个工具，参数必须给全：write_file 要同时给 "
            "path 和 content，run_shell 要给 command。")
        r = subagent.run_one(task, settings, role=role,
                             steps=max(2, min(40, a.steps)),
                             seconds=max(20, a.seconds),
                             ctx=(f"你所在的项目根目录（只读参考，写绝对路径时用这个前缀）：{ROOT}\n"
                                  f"你的工作区（相对路径默认落在这里，产物也放这里）："
                                  f"{config.get_workspace(settings)}\n"
                                  f"注意：这两个不是同一个地方 —— 「项目」指前者，"
                                  f"「我的工作区」指后者。任务没说明时，产物一律写到工作区。"))
        payload = {
            "ok": bool(r.get("ok")),
            "output": r.get("output") or "",
            "steps": r.get("steps") or 0,
            "seconds": round(time.time() - t0, 1),
            "provider": "mock" if a.mock else pid,
            "model": "mock" if a.mock else settings.get("active_model"),
            "root": str(ROOT),
            "workspace": str(config.get_workspace(settings)),
            "platform": sys.platform,
        }
        log(f"完成 ok={payload['ok']} steps={payload['steps']} "
            f"{payload['seconds']}s")
        emit(payload)
        return 0 if payload["ok"] else 1
    except Exception as e:                                      # noqa: BLE001
        tb = traceback.format_exc()[-1500:]
        log("崩了：\n" + tb)
        emit({"ok": False, "output": f"{type(e).__name__}: {e}",
              "steps": 0, "seconds": round(time.time() - t0, 1),
              "root": str(ROOT)})
        return 3


if __name__ == "__main__":
    sys.exit(main())
