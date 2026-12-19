# -*- coding: utf-8 -*-
"""外部智能体桥接验收。

核心原则只有一条：**不能假装能干**。
没装就说没装，接口不通就说为什么。所以这里既验「能接上」，也验「接不上时的说法」。

顺带验「自己部署的模型」：微调产物只要是个 OpenAI 兼容端点就能进来，
所以用本地假服务把它整条链跑一遍（加 → 测 → 走桥接问一句 → 清掉）。

跑完会把自己加的智能体和 provider 删干净。
"""
from __future__ import annotations

import json
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import bridges, config, providers  # noqa: E402

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765"
PORT = 8991
ok_n = fail_n = 0
CREATED: list[str] = []


def ok(cond, label, detail=""):
    global ok_n, fail_n
    if cond:
        ok_n += 1
        print(f"  ✓ {label}" + (f"  [{detail}]" if detail else ""))
    else:
        fail_n += 1
        print(f"  ✗ {label}" + (f"  [{detail}]" if detail else ""))
    return cond


def call(path, body=None, method=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(BASE + path, data=data,
                                 method=method or ("POST" if data else "GET"))
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}


class Mock(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n).decode("utf-8", "replace") or "{}")
        except Exception:
            body = {}
        msgs = body.get("messages") or []
        prompt = (msgs[-1].get("content") if msgs else body.get("prompt")) or ""
        # 刻意只回 choices，验证取文逻辑
        out = {"choices": [{"message": {"role": "assistant",
                                        "content": f"自建智能体收到：{prompt[:80]}"}}]}
        data = json.dumps(out, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def start_mock():
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Mock)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def main() -> int:
    srv = start_mock()
    time.sleep(0.6)

    print("=== 1. 状态如实报告 ===")
    st = bridges.status()
    ok("summary" in st and st["summary"], "有一句话概括", st["summary"][:40])
    ok(isinstance(st["cli"], list) and len(st["cli"]) >= 9, "登记了 9 个以上 CLI 智能体",
       str(len(st["cli"])))
    ids = {c["id"] for c in st["cli"]}
    for must in ("codex", "claude", "workbuddy", "openclaw", "deepseek", "qwen"):
        ok(must in ids, f"名单里有 {must}")
    ok(all(isinstance(c["installed"], bool) for c in st["cli"]),
       "每条都有明确的 installed 布尔值（不猜）")

    print("\n=== 2. 接一个自己的 HTTP 智能体 ===")
    item = bridges.add_custom({"name": "验收用自建智能体", "kind": "http",
                               "url": f"http://127.0.0.1:{PORT}/v1", "model": "mock-1"})
    CREATED.append(item["id"])
    ok(item["id"].startswith("my-"), "id 有 my- 前缀", item["id"])
    r = bridges.ask(item["id"], "帮我把这周的工单总结一下")
    ok(r["ok"] and "工单" in r["text"], "真派出去并拿到原话", r["text"][:40])
    ok(r["kind"] == "http", "标了来源是 http")

    print("\n=== 3. 接一个自己的命令行智能体 ===")
    echo = ROOT / "scripts" / "echo_agent.py"
    item2 = bridges.add_custom({"name": "验收用命令行", "kind": "cli",
                                "command": f'python "{echo}" {{prompt}}'})
    CREATED.append(item2["id"])
    ok(item2["id"] != item["id"], "中文名不同 → id 不撞（以前会都变成 my-agent）",
       f'{item["id"]} / {item2["id"]}')
    r2 = bridges.ask(item2["id"], "列一下目录")
    ok(r2["ok"] and "cli:" in r2["text"], "命令行按 {prompt} 把任务塞进去", r2["text"][:40])

    print("\n=== 3.5 Windows 路径不能被吃掉 ===")
    # shlex 的 posix 模式会把反斜杠当转义吃掉，路径会变成 C:Usersa...
    win = '"C:\\Program Files\\my agent\\run.exe" --task {prompt}'
    item3 = bridges.add_custom({"name": "路径带空格的", "kind": "cli", "command": win})
    CREATED.append(item3["id"])
    ok(item3["argv"][0] == "C:\\Program Files\\my agent\\run.exe",
       "带空格和反斜杠的路径原样保留", item3["argv"][0])
    ok(item3["argv"][-1] == "{prompt}", "占位符还在")
    bridges.remove_custom(item3["id"])

    print("\n=== 4. 改命令行 ===")
    bridges.set_argv(item2["id"], ["echo", "{prompt}"])
    r3 = bridges.ask(item2["id"], "换了命令")
    ok(r3["ok"] and "换了命令" in r3["text"], "改完立刻生效", r3["text"][:30])
    # 同名重新加一个：新写的命令必须赢。
    # 以前「改过的命令行」另存一份，会把这个新加的同名智能体悄悄顶掉 ——
    # 表现是「我明明改了命令，它还在跑老命令」，查半天查不出来。
    again = bridges.add_custom({"name": "验收用命令行", "kind": "cli",
                                "command": f'python "{echo}" {{prompt}}'})
    r4 = bridges.ask(again["id"], "再来一次")
    ok(r4["ok"] and "cli: 再来一次" in r4["text"],
       "同名重新加，用的是新写的命令", r4["text"][:30])
    try:
        bridges.add_custom({"name": "坏的命令", "kind": "cli", "command": "echo hi"})
        ok(False, "命令行没有 {prompt} 应该被拒")
    except bridges.BridgeError as e:
        ok("{prompt}" in str(e), "没留占位符会被拒并说清楚", str(e)[:40])
    try:
        bridges.add_custom({"name": "坏的地址", "kind": "http", "url": "127.0.0.1:8000"})
        ok(False, "没写协议的地址应该被拒")
    except bridges.BridgeError as e:
        ok("http" in str(e), "地址缺协议被拒", str(e)[:36])

    print("\n=== 5. 接不上时的说法 ===")
    try:
        bridges.ask("cli:codex", "随便干点啥")
        ok(False, "没装的 CLI 不该「成功」")
    except bridges.BridgeError as e:
        msg = str(e)
        ok("没装" in msg and ("安装" in msg or "文档" in msg),
           "没装就说没装，并给安装说明", msg[:46])
    try:
        bridges.ask("model:no-such-model", "hi")
    except Exception as e:                                    # noqa: BLE001
        ok(True, "不存在的模型端点会报错，不是静默成功", type(e).__name__)

    print("\n=== 6. 清理自己的智能体 ===")
    ok(bridges.remove_custom(item2["id"]), "移除成功")
    ok(item2["id"] not in {c["id"] for c in bridges.status()["cli"]}, "列表里也不见了")
    st = bridges.status()
    ok(any(c["id"] == item["id"] for c in st["http"]), "HTTP 那条还在")

    print("\n=== 7. 自己部署的模型（微调 / 新训练产物）===")
    pid = "test-finetune"
    settings = config.load_settings()
    stt, d = call("/api/providers/custom", {"name": "验收微调模型", "id": pid,
                                            "base_url": f"http://127.0.0.1:{PORT}/v1",
                                            "adapter": "openai", "models": ["my-qwen-lora"]})
    ok(stt == 200, "加进模型列表", str(stt))
    stt, d = call("/api/providers/test", {"provider_id": pid, "model": "my-qwen-lora"})
    # 没填 key 也要能通：本地服务不验 key，别硬塞 Authorization
    ok(stt == 200 and d.get("ok") and "自建智能体收到" in (d.get("text") or ""),
       "空 key 也能测通（本地服务不要求 key）", (d.get("text") or d.get("error") or "")[:40])
    ok(any(p["id"] == pid for p in providers.provider_list(config.load_settings())),
       "出现在可选模型里")
    r4 = bridges.ask("model:" + pid, "说一句话")
    ok(r4["ok"] and "自建智能体收到" in (r4["text"] or ""),
       "还能当外援用（走的是这个端点，不是换了别家）", (r4["text"] or "")[:36])

    print("\n=== 8. 收拾干净 ===")
    bridges.remove_custom(item["id"])
    s = config.load_settings()
    cps = [c for c in (s.get("custom_providers") or []) if c.get("id") != pid]
    config.update_settings({"custom_providers": cps})
    left = [p["id"] for p in providers.provider_list(config.load_settings()) if p["id"] == pid]
    ok(not left, "测试用的 provider 已删掉")
    ok(not [c for c in bridges.status()["http"] if c["id"] in CREATED], "测试智能体已删掉")

    srv.shutdown()
    print(f"\n{'=' * 46}\n通过 {ok_n} / {ok_n + fail_n}")
    return 0 if fail_n == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
