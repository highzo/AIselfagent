# -*- coding: utf-8 -*-
"""外部智能体桥接：让 Codex / Claude Code / Gemini 这些程序替我们干活。

两类东西要分清，混在一起就是骗人：

1. **CLI 智能体**（codex、claude、gemini、aider…）
   它们装在本机，是个可执行程序。能不能用完全取决于装没装 ——
   所以这里第一件事是 `shutil.which()`，找不到就直接说「没装」，
   不给「调用失败」这种含糊话，也不假装成功。

2. **模型端点**（豆包 / DeepSeek / 智谱 / OpenAI…）
   走 HTTP，key 有就是能用。这层已经有 providers 模块，这里只做统一入口。

「学习怎么干活」的做法：让外部智能体把活干一遍，把它的答案蒸馏成
SKILL.md 存进技能库。下次同类任务不用再叫外援 —— 这是我们自己的东西了。
蒸馏出来的技能默认标 `verified: false`，因为「别人说的」还没被我们跑通过。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import config, providers, skills

_OVERRIDE_FILE = config.DATA_DIR / "bridges.json"


class BridgeError(Exception):
    """带上「为什么」和「下一步」的错误。"""


# 命令行形态按各家官方文档的「非交互模式」写。装完版本变了参数也可能变，
# 所以允许用户在 data/bridges.json 里覆盖，不用改代码。
CLIS: list[dict] = [
    {
        "id": "codex",
        "name": "OpenAI Codex CLI",
        "bin": "codex",
        "argv": ["codex", "exec", "{prompt}"],
        "docs": "https://github.com/openai/codex",
        "note": "非交互执行：codex exec \"任务\"",
    },
    {
        "id": "claude",
        "name": "Claude Code",
        "bin": "claude",
        "argv": ["claude", "-p", "{prompt}"],
        "docs": "https://docs.anthropic.com/en/docs/claude-code",
        "note": "打印模式：claude -p \"任务\"",
    },
    {
        "id": "gemini",
        "name": "Gemini CLI",
        "bin": "gemini",
        "argv": ["gemini", "-p", "{prompt}"],
        "docs": "https://github.com/google-gemini/gemini-cli",
        "note": "gemini -p \"任务\"",
    },
    {
        "id": "aider",
        "name": "Aider",
        "bin": "aider",
        "argv": ["aider", "--message", "{prompt}", "--yes"],
        "docs": "https://aider.chat",
        "note": "aider --message \"任务\" --yes",
    },
    {
        "id": "qwen",
        "name": "Qwen Code",
        "bin": "qwen",
        "argv": ["qwen", "-p", "{prompt}"],
        "docs": "https://github.com/QwenLM/qwen-code",
        "note": "qwen -p \"任务\"",
    },
    {
        "id": "workbuddy",
        "name": "WorkBuddy",
        "bin": "workbuddy",
        "argv": ["workbuddy", "-p", "{prompt}"],
        "docs": "https://www.workbuddy.cn",
        "note": "装好命令行版后：workbuddy -p \"任务\"。没有 CLI 的版本就用下面的「自定义」接它的接口。",
    },
    {
        "id": "openclaw",
        "name": "OpenClaw（小龙虾）",
        "bin": "openclaw",
        "argv": ["openclaw", "agent", "--message", "{prompt}"],
        "docs": "https://github.com/openclaw/openclaw",
        "note": "openclaw agent --message \"任务\"（参数随版本变，认不出来就改命令行）",
    },
    {
        "id": "deepseek",
        "name": "DeepSeek CLI",
        "bin": "deepseek",
        "argv": ["deepseek", "-p", "{prompt}"],
        "docs": "https://github.com/deepseek-ai",
        "note": "没装 CLI 也没关系 —— 在「模型与密钥」填 DeepSeek 的 key，走接口一样能干活。",
    },
    {
        "id": "cursor",
        "name": "Cursor Agent",
        "bin": "cursor-agent",
        "argv": ["cursor-agent", "-p", "{prompt}"],
        "docs": "https://cursor.com/cli",
        "note": "cursor-agent -p \"任务\"",
    },
]


def _overrides() -> dict:
    try:
        if _OVERRIDE_FILE.exists():
            return json.loads(_OVERRIDE_FILE.read_text(encoding="utf-8")) or {}
    except Exception:
        pass
    return {}


def set_argv(bridge_id: str, argv: list[str]) -> dict:
    """用户自己指定调用命令。各家 CLI 参数变得比文档快，留个后门。"""
    av = [str(x) for x in argv if str(x).strip()]
    if not av:
        raise BridgeError("命令行不能空，例如：my-agent --task {prompt}")
    # 自己接的命令行智能体：命令就存在它自己身上，不再另存一份覆盖。
    # 两份并存迟早打架 —— 一份是它自己，一份是给内置 CLI 留的后门。
    items = [x for x in (_overrides().get(_CUSTOM_KEY) or []) if isinstance(x, dict)]
    for it in items:
        if it.get("id") == bridge_id and it.get("kind") != "http":
            it["argv"] = av
            _save_custom(items, drop_override=bridge_id)
            return {"argv": av}
    data = _overrides()
    data[bridge_id] = {"argv": av}
    try:
        _OVERRIDE_FILE.parent.mkdir(parents=True, exist_ok=True)
        _OVERRIDE_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
    except Exception as e:
        raise BridgeError(f"写不进 data/bridges.json：{e}") from None
    return data[bridge_id]


def _argv_of(meta: dict) -> list[str]:
    ov = (_overrides().get(meta["id"]) or {}).get("argv")
    return list(ov) if ov else list(meta["argv"])


# ---------------------------------------------------------------- 自定义智能体
# 用户自己写的东西（自研 agent、内部服务、别的框架）不能靠我们预置，
# 所以留两种接法：命令行（带 {prompt} 占位）和 HTTP（OpenAI 兼容或纯文本）。
_CUSTOM_KEY = "_custom"
_HTTP_TIMEOUT = 120


def custom_agents() -> list[dict]:
    raw = _overrides().get(_CUSTOM_KEY) or []
    out = []
    for d in raw:
        if not isinstance(d, dict) or not str(d.get("id") or "").strip():
            continue
        kind = "http" if d.get("kind") == "http" else "cli"
        argv = [str(x) for x in (d.get("argv") or []) if str(x).strip()]
        if kind == "cli" and not argv:
            continue
        if kind == "http" and not str(d.get("url") or "").strip():
            continue
        out.append({"id": d["id"], "name": d.get("name") or d["id"], "kind": kind,
                    "argv": argv, "url": d.get("url") or "",
                    "model": d.get("model") or "", "key": d.get("key") or "",
                    "docs": d.get("docs") or "", "custom": True,
                    "note": d.get("note") or "我自己接的"})
    return out


def _save_custom(items: list[dict], drop_override: str = "") -> None:
    """存自己接的智能体。

    drop_override：顺手清掉同 id 的旧「改过命令行」记录。自己接的智能体 id 是
    从名字算出来的，同名重新加一个时，若留着旧覆盖，新写的命令会被旧命令悄悄
    顶掉 —— 表现就是「我明明改了，它还是跑老命令」。
    """
    data = _overrides()
    data[_CUSTOM_KEY] = items
    if drop_override:
        data.pop(drop_override, None)
    try:
        _OVERRIDE_FILE.parent.mkdir(parents=True, exist_ok=True)
        _OVERRIDE_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
    except Exception as e:
        raise BridgeError(f"写不进 data/bridges.json：{e}") from None


def split_command(s: str) -> list[str]:
    """把用户写的命令行拆成 argv。

    Windows 上不能用 shlex 的 posix 模式：它会把 `C:\\Users\\a\\x.py` 里的
    反斜杠当转义吃掉，路径直接废掉。所以 Windows 用 posix=False（保留反斜杠），
    再把每个 token 两端成对的引号去掉 —— 引号是给人写命令用的，argv 里不需要。
    """
    raw = str(s or "").strip()
    if not raw:
        return []
    if os.name != "nt":
        try:
            return shlex.split(raw, posix=True)
        except ValueError as e:
            raise BridgeError(f"命令行拆不开（{e}）。检查引号是不是成对。") from None
    try:
        parts = shlex.split(raw, posix=False)
    except ValueError as e:
        raise BridgeError(f"命令行拆不开（{e}）。检查引号是不是成对。") from None
    out = []
    for p in parts:
        if len(p) >= 2 and p[0] == p[-1] and p[0] in "\"'":
            p = p[1:-1]
        out.append(p)
    return out


def add_custom(payload: dict) -> dict:
    """加一个自己的智能体。同 id 覆盖，方便改命令行时直接存。"""
    kind = "http" if payload.get("kind") == "http" else "cli"
    name = str(payload.get("name") or "").strip()[:40]
    if len(name) < 2:
        raise BridgeError("给它起个名字（至少 2 个字），不然列表里认不出。")
    raw_id = re.sub(r"[^a-z0-9]+", "-", str(payload.get("id") or name).lower()).strip("-")
    if not raw_id:
        # 中文名字洗成 slug 会变空 —— 用短哈希，否则所有中文名都会撞成同一个 id
        raw_id = hashlib.md5(name.encode("utf-8")).hexdigest()[:8]
    bid = "my-" + raw_id[:24]

    if kind == "cli":
        cmd = payload.get("command")
        argv = ([str(x) for x in cmd if str(x).strip()] if isinstance(cmd, list)
                else split_command(str(cmd or "")))
        if not argv:
            raise BridgeError("命令行不能空，例如：my-agent --task {prompt}")
        if not any("{prompt}" in a for a in argv):
            raise BridgeError("命令行里要留一个 {prompt} 占位，否则任务文本没处塞。"
                              "例如：my-agent --task {prompt}")
        item = {"id": bid, "name": name, "kind": "cli", "argv": argv,
                "docs": str(payload.get("docs") or "")[:200], "note": "我自己接的"}
    else:
        url = str(payload.get("url") or "").strip()
        if not url.lower().startswith(("http://", "https://")):
            raise BridgeError("接口地址要以 http:// 或 https:// 开头。")
        item = {"id": bid, "name": name, "kind": "http", "url": url,
                "model": str(payload.get("model") or "").strip()[:60],
                "key": str(payload.get("key") or "").strip()[:200],
                "docs": str(payload.get("docs") or "")[:200],
                "note": "我自己接的（HTTP）"}

    items = [x for x in (_overrides().get(_CUSTOM_KEY) or []) if isinstance(x, dict)]
    items = [x for x in items if x.get("id") != bid] + [item]
    _save_custom(items, drop_override=bid)
    return item


def remove_custom(bridge_id: str) -> bool:
    items = [x for x in (_overrides().get(_CUSTOM_KEY) or []) if isinstance(x, dict)]
    left = [x for x in items if x.get("id") != bridge_id]
    if len(left) == len(items):
        return False
    _save_custom(left, drop_override=bridge_id)
    return True


def _cli_entry(meta: dict, custom: bool = False) -> dict:
    # 自己接的命令行：它自己的 argv 就是唯一真相。内置 CLI 才去看「改过的命令行」。
    argv = list(meta["argv"]) if custom else _argv_of(meta)
    exe = shutil.which(argv[0]) if argv else ""
    if not exe and meta.get("bin"):
        exe = shutil.which(meta["bin"])
    return {
        "id": meta["id"], "name": meta["name"], "kind": "cli",
        "installed": bool(exe), "path": exe or "",
        "argv": argv, "docs": meta.get("docs", ""),
        "how": " ".join(argv),
        "note": meta.get("note", ""),
        "custom": custom,
    }


def cli_status() -> list[dict]:
    """本机装了哪些 CLI。这是唯一可信的来源 —— 不猜、不缓存旧的结论。"""
    out = [_cli_entry(meta) for meta in CLIS]
    out += [_cli_entry(meta, True) for meta in custom_agents() if meta["kind"] == "cli"]
    return out


def http_status() -> list[dict]:
    """自己接的 HTTP 智能体：能不能用取决于地址填没填，不打网络探测
    （探测会把它当成健康检查，很多自研服务被探一次就报警）。"""
    out = []
    for a in custom_agents():
        if a["kind"] != "http":
            continue
        out.append({"id": a["id"], "name": a["name"], "kind": "http",
                    "installed": bool(a["url"]), "path": a["url"],
                    "how": "POST " + a["url"], "model": a["model"],
                    "docs": a["docs"], "note": a["note"], "custom": True, "argv": []})
    return out


def model_status(settings: dict | None = None) -> list[dict]:
    """能当「外援」的模型端点。有 key 才算能用。"""
    settings = settings or config.load_settings()
    out = []
    for p in providers.provider_list(settings):
        if p["id"] in ("local_train", "ollama", "lmstudio"):
            continue
        out.append({
            "id": p["id"], "name": p["name"], "kind": "model",
            "installed": bool(p["has_key"]),
            "path": p["base_url"] or "",
            "models": p["models"][:6],
            "docs": p.get("docs", ""),
            "how": "HTTP /chat/completions",
            "note": p.get("note", ""),
        })
    return out


def status(settings: dict | None = None) -> dict:
    settings = settings or config.load_settings()
    clis = cli_status()
    models = model_status(settings)
    https = http_status()
    return {
        "cli": clis,
        "models": models,
        "http": https,
        "cli_ready": [c["id"] for c in clis if c["installed"]],
        "model_ready": [m["id"] for m in models if m["installed"]],
        "http_ready": [h["id"] for h in https if h["installed"]],
        # 这句是给界面直接显示的：一个都没装就直说，别让人以为「配一下就能用」。
        "summary": _summary(clis, models, https),
        "custom": [a for a in custom_agents()],
    }


def _summary(clis: list[dict], models: list[dict],
             https: list[dict] | None = None) -> str:
    have_cli = [c["name"] for c in clis if c["installed"]]
    have_model = [m["name"] for m in models if m["installed"]]
    have_http = [h["name"] for h in (https or []) if h["installed"]]
    bits = []
    if have_cli:
        bits.append("本机已装：" + "、".join(have_cli))
    else:
        bits.append("本机没装任何外部智能体 CLI")
    if have_http:
        bits.append("自己接的：" + "、".join(have_http))
    if have_model:
        bits.append("可用的模型端点：" + "、".join(have_model[:5]))
    return "；".join(bits)


def _split(target: str) -> tuple[str, str]:
    t = (target or "").strip()
    if ":" in t:
        kind, _, rest = t.partition(":")
        if kind in ("cli", "model", "http"):
            return kind, rest
    return "", t


def _find_cli(bid: str) -> dict | None:
    for meta in CLIS:
        if meta["id"] == bid:
            return _cli_entry(meta)
    for meta in custom_agents():
        if meta["id"] == bid and meta["kind"] == "cli":
            return _cli_entry(meta, True)
    return None


def ask(target: str, prompt: str, settings: dict | None = None,
        timeout: int = 240, cwd: str = "") -> dict:
    """让某个外部智能体干一件事，返回它的原始答案。

    不替它美化、不替它总结 —— 调用方要能看到原话，才判断得出它靠不靠谱。
    """
    settings = settings or config.load_settings()
    prompt = (prompt or "").strip()
    if not prompt:
        raise BridgeError("要问它什么？prompt 不能为空。")

    kind, bid = _split(target)
    if not kind:
        # 没写前缀就自动认：先看是不是装了的 CLI，再看 HTTP，最后看模型端点
        cli = _find_cli(bid)
        http = next((h for h in http_status() if h["id"] == bid), None)
        if cli and cli["installed"]:
            kind = "cli"
        elif http:
            kind = "http"
        elif any(m["id"] == bid and m["installed"] for m in model_status(settings)):
            kind = "model"
        else:
            raise BridgeError(
                f"找不到可用的「{bid}」。本机装了的 CLI："
                f"{', '.join(status(settings)['cli_ready']) or '（没有）'}；"
                f"配了 key 的模型：{', '.join(status(settings)['model_ready']) or '（没有）'}。"
                "要用外部程序就先装上，要用模型就先在「模型与密钥」里填 key。")

    if kind == "cli":
        meta = _find_cli(bid)
        if not meta:
            raise BridgeError(f"没有登记过这个 CLI：{bid}")
        return _ask_cli(meta, prompt, timeout=timeout, cwd=cwd)
    if kind == "http":
        http = next((h for h in http_status() if h["id"] == bid), None)
        if not http:
            raise BridgeError(f"没有登记过这个 HTTP 智能体：{bid}")
        return _ask_http(http, prompt, timeout=timeout)

    return _ask_model(bid, prompt, settings)


def _ask_cli(meta: dict, prompt: str, timeout: int, cwd: str) -> dict:
    argv = meta["argv"]
    if not meta["installed"]:
        raise BridgeError(
            f"本机没装 {meta['name']}（找不到 `{argv[0] if argv else meta.get('bin')}` 命令）。"
            f"装上之后这里会自动认出来，不用改配置。安装说明：{meta.get('docs') or '看官方文档'}")

    cmd = [prompt if x == "{prompt}" else x for x in argv]
    work = cwd or config.WORKSPACE_DIR
    t0 = time.time()
    try:
        # 不用 shell：prompt 里可能有引号、$、反引号，交给 shell 就是一条注入路。
        p = subprocess.run(cmd, cwd=str(work), capture_output=True, text=True,
                           timeout=timeout, encoding="utf-8", errors="replace",
                           env={**os.environ, "NO_COLOR": "1", "TERM": "dumb"})
    except FileNotFoundError:
        raise BridgeError(f"{meta['name']} 装是装了，但启动失败（文件找不到）。") from None
    except subprocess.TimeoutExpired:
        raise BridgeError(
            f"{meta['name']} 跑了 {timeout} 秒没结束，我掐断了。"
            "它可能在等交互输入 —— 确认你用的是非交互参数（比如 codex exec / claude -p）。") from None

    out = (p.stdout or "").strip()
    err = (p.stderr or "").strip()
    if p.returncode != 0 and not out:
        raise BridgeError(f"{meta['name']} 退出码 {p.returncode}：{err[:400] or '没有任何输出'}")
    return {"ok": True, "bridge": meta["id"], "name": meta["name"], "kind": "cli",
            "text": out or err, "stderr": err[-800:], "code": p.returncode,
            "seconds": round(time.time() - t0, 1)}


def _ask_http(meta: dict, prompt: str, timeout: int = _HTTP_TIMEOUT) -> dict:
    """调自己接的 HTTP 智能体。

    两种约定都试：OpenAI 兼容（有 /chat/completions 或给了模型名）
    和极简的 {"prompt": "..."}。先按 OpenAI 发，返回里找不到正文再退化 ——
    自研服务大多照着 OpenAI 写，少数只回 {"text": "..."}。
    """
    t0 = time.time()
    url = meta["path"] if "path" in meta else meta["url"]
    body: dict = {"messages": [{"role": "user", "content": prompt}], "stream": False}
    if meta.get("model"):
        body["model"] = meta["model"]
    headers = {"Content-Type": "application/json", "User-Agent": "AIselfagent/1.0"}
    if meta.get("key"):
        headers["Authorization"] = "Bearer " + meta["key"]

    def _post(payload: dict, path: str) -> dict:
        req = urllib.request.Request(path, data=json.dumps(payload).encode("utf-8"),
                                     method="POST", headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))

    target = url
    if meta.get("model") and not url.rstrip("/").endswith(("/chat/completions", "/completions")):
        target = url.rstrip("/") + "/chat/completions"
    try:
        data = _post(body, target)
    except urllib.error.HTTPError as e:
        raise BridgeError(f"{meta['name']} 返回 HTTP {e.code}："
                          f"{e.read().decode('utf-8', 'replace')[:300]}") from None
    except urllib.error.URLError as e:
        raise BridgeError(f"连不上 {meta['name']}（{target}）：{e.reason}") from None

    text = _pick_text(data)
    if not text:
        # 退化：有些自研服务只认 {"prompt": ...}
        try:
            data = _post({"prompt": prompt, "query": prompt}, url)
            text = _pick_text(data)
        except Exception:
            text = ""
    if not text:
        raise BridgeError(f"{meta['name']} 有响应，但里面没有正文。"
                          f"返回结构：{json.dumps(data, ensure_ascii=False)[:300]}")
    return {"ok": True, "bridge": meta["id"], "name": meta["name"], "kind": "http",
            "text": text, "seconds": round(time.time() - t0, 1)}


def _pick_text(data: object) -> str:
    """从各种常见返回结构里挖出正文。挖不到就返回空，不硬猜。"""
    if isinstance(data, str):
        return data.strip()
    if not isinstance(data, dict):
        return ""
    for key in ("text", "output", "answer", "content", "result", "response"):
        v = data.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip()
    choices = data.get("choices")
    if isinstance(choices, list) and choices:
        c0 = choices[0] if isinstance(choices[0], dict) else {}
        msg = c0.get("message") or {}
        if isinstance(msg, dict):
            c = msg.get("content")
            if isinstance(c, str) and c.strip():
                return c.strip()
            if isinstance(c, list):
                parts = [p.get("text") for p in c if isinstance(p, dict) and p.get("text")]
                if parts:
                    return "".join(parts).strip()
        if isinstance(c0.get("text"), str):
            return c0["text"].strip()
    return ""


def _ask_model(pid: str, prompt: str, settings: dict) -> dict:
    t0 = time.time()
    res = providers.complete([{"role": "user", "content": prompt}],
                             settings=settings, provider_id=pid,
                             temperature=settings.get("temperature", 0.7),
                             max_tokens=min(int(settings.get("max_tokens") or 2048), 4096))
    return {"ok": True, "bridge": pid, "name": res.get("provider") or pid, "kind": "model",
            "text": res.get("text") or "", "model": res.get("model"),
            "seconds": round(time.time() - t0, 1),
            "failover": res.get("failover")}


_LEARN_PROMPT = """下面是另一个智能体做这件事的过程。请把它整理成一份可复用的技能文档。

只输出 Markdown，不要解释你在做什么。格式必须是：

---
name: 技能名（不超过 20 字）
description: 一句话说清它解决什么问题
tags: 标签1, 标签2
---

# 技能名

## 什么时候用
## 步骤
1. …
## 判断表
（遇到什么情况该怎么选）
## 坑
（容易错的地方，尽量具体到命令或参数）

要求：
- 步骤要能照着做，不要写「注意要仔细」这种空话
- 能从材料里看出具体命令/参数的，写进去
- 材料里没有的信息不要编，宁可少写

任务：{task}

材料：
{material}
"""


def learn(target: str, task: str, settings: dict | None = None,
          timeout: int = 240, save: bool = True) -> dict:
    """叫外援干一遍，然后把过程蒸馏成我们自己的技能。

    这是「离开别的智能体也能自己干活」的具体做法：先借它的脑子，
    把结论沉下来，下次就不用再叫它了。
    """
    settings = settings or config.load_settings()
    ans = ask(target, task, settings=settings, timeout=timeout)
    material = (ans.get("text") or "").strip()
    if len(material) < 40:
        raise BridgeError(f"{ans.get('name')} 的回复太短（{len(material)} 字），"
                          "整理不出步骤。换个更具体的任务描述再试。")

    res = providers.complete(
        [{"role": "user", "content": _LEARN_PROMPT.format(task=task[:600],
                                                          material=material[:6000])}],
        settings=settings, temperature=0.3,
        max_tokens=min(int(settings.get("max_tokens") or 2048), 2400))
    doc = (res.get("text") or "").strip()

    m = re.match(r"^---\s*\n(.*?)\n---\s*\n(.*)$", doc, re.S)
    if not m:
        raise BridgeError("整理出来的内容没有 front-matter，没法当技能存。"
                          f"原文开头：{doc[:120]}")
    meta = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip().lower()] = v.strip()
    body = m.group(2).strip()
    name = meta.get("name") or "学来的技能"
    sid = "learned-" + re.sub(r"[^a-z0-9]+", "-", (name or "skill").lower()).strip("-")[:20]
    sid = (sid.rstrip("-") or "learned-skill") + "-" + str(int(time.time()))[-5:]

    path = config.SKILLS_DIR / f"{sid}.md"
    if save:
        # verified: false 是诚实的标记：这是别的智能体说的，我们还没跑通。
        head = (f"---\nname: {name}\ndescription: {meta.get('description','')}\n"
                f"tags: {meta.get('tags','')}\ncategory: learned\n"
                f"source: {ans.get('name')} ({target})\nverified: false\n---\n\n")
        try:
            path.write_text(head + body, encoding="utf-8")
        except Exception as e:
            raise BridgeError(f"技能写不进 {path}：{e}") from None

    return {"ok": True, "bridge": target, "name": ans.get("name"),
            "material_chars": len(material), "skill_id": sid,
            "path": str(path) if save else "", "preview": body[:400],
            "note": "已存为技能，但标记为「未验证」—— 先自己跑通一次，再拿去发布或长期依赖。"}
