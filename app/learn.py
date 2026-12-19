"""Turn a finished conversation into a reusable skill (SKILL.md).

Preferred path: ask the active model to distill the transcript into an
operating manual. Fallback path: build a structured skill deterministically so
the feature still works with no API key.
"""
from __future__ import annotations

import hashlib
import re

from . import memory, providers, skills

_SYSTEM = (
    "你是技能蒸馏器。用户会给你一段真实的智能体工作记录，你要把它改写成一份可复用的技能手册。\n"
    "只输出 Markdown 正文，不要 YAML frontmatter，不要任何解释或开场白。\n"
)

_ASK = """把下面这段工作记录蒸馏成一个技能。

结构固定为：
# <一句话说明这个技能解决什么问题>
## 适用场景
## 步骤
## 关键判断
## 常见坑
## 验收清单

要求：
- 用第二人称祈使句，写给未来执行同类任务的智能体看；
- 保留会话里真实用到的路径、命令、参数、工具名；
- 不要编造记录里没有的事实，不确定的地方写成「如果…则…」；
- 300–900 字，中文，不要重复原始对话。

工作记录：
---
{transcript}
---
"""


def _transcript(msgs: list[dict], limit: int = 12000) -> str:
    lines = []
    for m in msgs:
        role = m.get("role")
        content = (m.get("content") or "").strip()
        if not content:
            continue
        if role == "tool":
            meta = m.get("meta") or {}
            name = meta.get("name") or "tool"
            body = content[:400]
            lines.append(f"TOOL[{name}] {body}")
        elif role == "user":
            lines.append("USER: " + content[:1200])
        else:
            lines.append("ASSISTANT: " + content[:1600])
    text = "\n\n".join(lines)
    return text[-limit:]


def _strip_frontmatter(text: str) -> str:
    t = text.strip()
    t = re.sub(r"^```(?:markdown|md)?\s*\n", "", t)
    t = re.sub(r"\n```\s*$", "", t)
    m = re.match(r"^---\s*\n.*?\n---\s*\n", t, re.S)
    if m:
        t = t[m.end():]
    return t.strip()


def _first_sentence(body: str, fallback: str) -> str:
    for line in body.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        sent = re.split(r"(?<=[。！？.!?])\s*", line)[0]
        if sent:
            return sent[:150]
    return fallback[:150]


def _title(body: str) -> str:
    for line in body.splitlines():
        if line.startswith("# "):
            return line[2:].strip()[:80]
    return ""


def _fallback(sess: dict, msgs: list[dict]) -> str:
    users = [m["content"].strip() for m in msgs if m.get("role") == "user" and m.get("content")]
    tools = []
    for m in msgs:
        if m.get("role") == "tool":
            meta = m.get("meta") or {}
            args = meta.get("args") or {}
            brief = ""
            if isinstance(args, dict):
                brief = str(args.get("path") or args.get("command") or args.get("query") or "")[:80]
            tools.append(f"- `{meta.get('name', 'tool')}` {brief}".rstrip())
    last = ""
    for m in reversed(msgs):
        if m.get("role") == "assistant" and (m.get("content") or "").strip():
            last = m["content"].strip()
            break

    steps = "\n".join(f"{i + 1}. {t[2:]}" for i, t in enumerate(tools[:15])) or "1. 明确目标与边界\n2. 先计划再执行\n3. 执行后自检结果"
    parts = [
        f"# {sess.get('title') or '未命名任务'}",
        "## 适用场景",
        f"当用户提出与「{users[0][:60] if users else sess.get('title', '')}」同类的问题时使用。",
        "## 步骤",
        steps,
        "## 关键判断",
        "- 先确认输入输出的位置和格式，再动手；\n- 涉及删除、覆盖、外发时先征得确认。",
        "## 常见坑",
        "- 直接开干而不先列计划，容易返工；\n- 工具执行失败后不读错误信息就重试。",
        "## 验收清单",
    ]
    if last:
        parts.append("最终结果需满足的要求（来自本次交付）：\n\n" + last[:600])
    else:
        parts.append("- 结果可复现\n- 文件落在约定位置\n- 关键结论已说明")
    return "\n\n".join(parts)


def _slug(text: str, limit: int = 40) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:limit]


def _skill_id(title: str, session_id: str) -> str:
    """Chinese titles have no ASCII slug — fall back to a short stable hash."""
    base = _slug(title)
    if len(base) < 3:
        base = "learned-" + hashlib.sha1(
            (title + "|" + session_id).encode("utf-8")).hexdigest()[:8]
    elif not base.startswith("learned"):
        base = "learned-" + base
    return base[:60]


def _unique_id(base: str) -> str:
    taken = {s["id"] for s in skills.all_skills()}
    if base not in taken:
        return base
    i = 2
    while f"{base}-{i}" in taken:
        i += 1
    return f"{base}-{i}"


def preview(session_id: str, use_model: bool = True) -> dict:
    """Distill a session, without saving it yet."""
    sess = memory.get_session(session_id)
    if not sess:
        raise ValueError("会话不存在")
    msgs = memory.get_messages(session_id)
    if not msgs:
        raise ValueError("这个会话还没有内容，先聊两轮再生成技能。")

    body, warning, used_model = "", "", False
    if use_model:
        try:
            r = providers.complete(
                [{"role": "system", "content": _SYSTEM},
                 {"role": "user", "content": _ASK.format(transcript=_transcript(msgs))}],
                max_tokens=1800, temperature=0.3,
            )
            body = _strip_frontmatter(r.get("text") or "")
            if body.strip():
                used_model = True
            else:
                warning = "模型返回了空内容，已用结构化模板兜底。"
        except Exception as e:
            warning = f"{type(e).__name__}: {e}"
    if not body.strip():
        body = _fallback(sess, msgs)

    title = _title(body) or (sess.get("title") or "未命名技能")
    desc = _first_sentence(body, title)
    return {
        "session_id": session_id,
        "name": title[:80],
        "description": desc,
        "body": body.strip(),
        "suggested_id": _unique_id(_skill_id(title, session_id)),
        "messages": len(msgs),
        "used_model": used_model,
        "warning": warning,
    }
