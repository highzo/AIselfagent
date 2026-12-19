"""群聊 / 圆桌：把几个会话拉到一张桌子上，各自带着自己的上下文说话。

为什么不是「一个大模型扮演多个角色」：
每个成员背后是一条**真实的会话**（有自己的历史、自己的工作区上下文、自己的模型），
所以它说「我这边接口已经改成 /v1/state」是有依据的，而不是编的。
主持人只负责最后收敛成分工和接口契约。
"""
from __future__ import annotations

import re
from typing import Iterator

from . import agent, config, memory, providers

MAX_MEMBERS = 5
_BRIEF_CHARS = 420

# 小模型（deepseek-flash 这类）经常把「发言要求」当成任务复述一遍：
# "Need answer as X, 150-220 characters, three things: ..."。
# 这不是发言，是草稿，直接扔掉；扔完是空的就重试一次。
_THOUGHT_HEAD = re.compile(
    r"^(need answer|we need|the user wants|the user asks|i need to|i should|i will|"
    r"let me|okay|alright|sure[,.]|我需要先|我要以|让我先|首先我|好的[，,])", re.I)


def _looks_like_thought(para: str) -> bool:
    p = para.strip()
    if not p:
        return True
    if _THOUGHT_HEAD.match(p):
        return True
    letters = sum(1 for c in p if c.isascii() and c.isalpha())
    cjk = sum(1 for c in p if "\u4e00" <= c <= "\u9fff")
    # 英文为主、又没有中文句子：基本就是思考过程
    if len(p) > 60 and letters > cjk * 1.5:
        return True
    return False


def _clean_speech(text: str) -> str:
    text = (text or "").strip()
    if not text:
        return ""
    paras = [p for p in re.split(r"\n\s*\n", text)]
    while paras and _looks_like_thought(paras[0]):
        paras.pop(0)
    out = "\n\n".join(paras).strip()
    # 整段英文 → 当作失败
    if out and not re.search(r"[\u4e00-\u9fff]", out):
        return ""
    return out


def _clean_summary(text: str) -> str:
    """主持人输出必须带「### 共识」这类小标题；被思考污染就整段作废。"""
    text = (text or "").strip()
    if "###" not in text:
        return ""
    idx = text.find("###")
    return text[idx:].strip()


def _speak(msgs: list[dict], settings: dict, pid: str | None, model: str | None,
           max_tokens: int = 900) -> str:
    """说一句话。第一遍被思考污染就用更低的温度、更硬的约束再来一次。"""
    try:
        r = providers.complete(msgs, settings, pid, model, temperature=0.5, max_tokens=max_tokens)
        out = _clean_speech(r.get("text") or "")
    except Exception:
        raise
    if out:
        return out
    hard = list(msgs)
    hard[-1] = {"role": "user", "content": msgs[-1]["content"]
                + "\n\n（只要发言正文。不要解释你要说什么，不要写英文，不要列提纲。）"}
    r = providers.complete(hard, settings, pid, model, temperature=0.2, max_tokens=max_tokens)
    return _clean_speech(r.get("text") or "")


def _session_brief(sid: str, limit: int = 6) -> str:
    """某个会话最近的进展摘要。群聊时别的成员就靠这个「知道你在干什么」。"""
    sess = memory.get_session(sid)
    if not sess:
        return ""
    msgs = memory.get_messages(sid, limit=200)
    tail = [m for m in msgs if m["role"] in ("user", "assistant") and m["content"].strip()][-limit:]
    if not tail:
        return "（这个会话还没有内容）"
    bits = []
    for m in tail:
        who = "用户" if m["role"] == "user" else "AI"
        text = agent.scrub_history(m["content"]).replace("\n", " ").strip()
        bits.append(f"{who}: {text[:160]}")
    return "\n".join(bits)[-_BRIEF_CHARS:]


def _workspace_files(settings: dict, limit: int = 24) -> str:
    try:
        root = config.get_workspace(settings)
    except Exception:
        return ""
    names = []
    try:
        for p in sorted(root.iterdir())[:limit]:
            names.append(p.name + ("/" if p.is_dir() else ""))
    except OSError:
        return ""
    return "、".join(names)


def _member_system(m: dict, group: dict, members: list[dict], files: str) -> str:
    others = [x.get("name") for x in members if x.get("sid") != m.get("sid") and x.get("name")]
    return (
        f"你是 {m.get('name')}，{m.get('role') or '负责这个项目里的一块'}。"
        f"现在你在参加项目圆桌，会议主题：{group.get('topic') or group.get('name')}。\n"
        f"（下面是你的身份和说话方式，不是待办清单 —— 别复述，直接开口。）\n"
        f"其他同事：{'、'.join(others) or '（暂无）'}。你们各自有独立的会话和代码，"
        "通过这张桌子同步进度、约定接口、要求对方配合。\n"
        f"共享工作区里的文件：{files or '（空）'}\n\n"
        "你说话的样子：\n"
        "- 第一句就是你的事，不说「作为 XX」；\n"
        "- 150–220 字，只讲：我这边的进展/已定的决定 → 需要谁配合什么（点名）→ 我接下来改哪里；\n"
        "- 别人说过的别重复，不同意就直接顶回去；\n"
        "- 不写工具调用、不写代码块、不说客套话、不写英文。"
    )


def _member_messages(m: dict, group: dict, members: list[dict], history: list[dict],
                     user_text: str, spoken: list[dict], files: str) -> list[dict]:
    briefs = []
    for other in members:
        if other.get("sid") == m.get("sid"):
            continue
        b = _session_brief(other.get("sid", ""), limit=4)
        if b:
            briefs.append(f"### {other.get('name')}（{other.get('role') or '同事'}）\n{b}")
    convo = []
    for h in history[-8:]:
        meta = h.get("meta") or {}
        who = meta.get("speaker") or ("用户" if h["role"] == "user" else "同事")
        convo.append(f"{who}：{h['content'][:300]}")
    for s in spoken:
        convo.append(f"{s['name']}：{s['text'][:300]}")
    user = (
        f"## 会议记录\n" + ("\n".join(convo) if convo else "（刚开始）") + "\n\n"
        f"## 用户刚说\n{user_text}\n\n"
        f"## 同事那边的近况（你只能看到这些，别替他们编）\n"
        + ("\n\n".join(briefs) if briefs else "（暂时看不到别人的进展）")
        + "\n\n现在开口。直接说中文，不要写思考过程，不要复述提示。"
    )
    return [{"role": "system", "content": _member_system(m, group, members, files)},
            {"role": "user", "content": user}]


def _host_prompt(group: dict, user_text: str, spoken: list[dict]) -> list[dict]:
    body = "\n\n".join(f"### {s['name']}（{s['role']}）\n{s['text']}" for s in spoken)
    system = (
        "你是这场项目圆桌的主持人。把一群人的话收敛成可以直接执行的东西；"
        "如果两个人说的接口对不上，指出来，给出一个统一的版本。\n"
        "只输出一个 JSON 对象。不要解释，不要写思考过程，不要英文，不要 markdown 代码块。"
    )
    user = (
        f"会议主题：{group.get('topic') or group.get('name')}\n"
        f"用户刚说：{user_text}\n\n"
        f"## 各成员发言\n{body}\n\n"
        "输出这个结构（键名照抄，值用中文短句，每条不超过 40 字）：\n"
        '{"consensus":["已经达成一致的"],'
        '"contract":["谁给谁什么：字段名、格式、谁先改"],'
        '"assign":[{"who":"成员名","task":"这次要做的具体一件事"}],'
        '"blocked":["谁的哪件事被卡住，需要用户拍板什么"]}\n'
        "没有内容的键给空数组 []. assign 里只能用上面出现过的成员名。"
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _loads_obj(text: str) -> dict | None:
    """从一堆文字里捞一个 JSON 对象（模型常在前后加废话）。"""
    import json
    for m in re.finditer(r"\{[\s\S]*\}", text or ""):
        raw = m.group(0)
        try:
            obj = json.loads(raw)
        except Exception:
            try:
                import ast
                obj = ast.literal_eval(raw)
            except Exception:
                continue
        if isinstance(obj, dict) and any(k in obj for k in ("consensus", "contract", "assign")):
            return obj
    return None


def _render_summary(d: dict) -> str:
    def sec(title: str, items) -> str:
        rows = []
        for x in items or []:
            if isinstance(x, dict):
                who = str(x.get("who") or x.get("name") or "").strip()
                task = str(x.get("task") or x.get("what") or "").strip()
                if who or task:
                    rows.append(f"- @{who}：{task}" if who else f"- {task}")
            else:
                s = str(x).strip()
                if s:
                    rows.append(f"- {s}")
        if not rows:
            return ""
        return f"\n### {title}\n" + "\n".join(rows) + "\n"

    return ("（主持人汇总）" + sec("共识", d.get("consensus"))
            + sec("接口 / 契约", d.get("contract"))
            + sec("分工", d.get("assign"))
            + sec("还没解决", d.get("blocked"))).strip()


def _dispatch(summary: str, members: list[dict]) -> list[dict]:
    """从主持人汇总的「### 分工」小节里抠出「某人：任务」。
    前端据此生成「派回该会话」按钮 —— 讨论完不落到各自的输入框，等于白开。"""
    names = [(m.get("name") or "").strip() for m in members]
    out, section = [], False
    for raw in summary.splitlines():
        line = raw.strip()
        if line.startswith("#"):
            section = ("分工" in line)
            continue
        if not section or not line:
            continue
        s = re.sub(r"^[-*+·]\s*", "", line).strip()
        # 容忍 @名字 / **名字** / 名字（职责）：任务
        m = re.match(r"[@*]*([^*@：:（(\s]{1,24})[*）)]*[：:]\s*(.+)", s)
        if not m:
            continue
        name, task = m.group(1).strip(), m.group(2).strip()
        for mem in members:
            mn = (mem.get("name") or "").strip()
            if mn and (mn == name or name in mn or mn in name):
                out.append({"sid": mem.get("sid"), "name": mn, "task": task[:200]})
                break
    # 兜底：模型把分工写成「测试A 负责 …」，没有冒号
    if not out:
        for raw in summary.splitlines():
            line = raw.strip().lstrip("-*+· ").strip()
            for nm in names:
                if nm and nm in line and ("负责" in line or "：" in line or ":" in line):
                    out.append({"sid": next((m.get("sid") for m in members
                                             if (m.get("name") or "") == nm), None),
                                "name": nm, "task": line[:200]})
                    break
    return out


def post(gid: str, text: str, settings: dict) -> Iterator[dict]:
    """跑一轮圆桌。产出 SSE 事件，前端按 speaker 分组渲染。"""
    g = memory.get_group(gid)
    if not g:
        yield {"type": "error", "message": "群聊不存在"}
        return
    members = [m for m in (g.get("members") or []) if m.get("sid")][:MAX_MEMBERS]
    if not members:
        yield {"type": "error", "message": "这个群聊还没有成员"}
        return

    text = (text or "").strip()
    if text:
        memory.add_message(f"g:{gid}", "user", text, {"group": True})
    history = memory.get_messages(f"g:{gid}", limit=60)
    files = _workspace_files(settings)
    yield {"type": "group_start", "name": g.get("name"), "topic": g.get("topic") or "",
           "members": [{"name": m.get("name"), "role": m.get("role"), "sid": m.get("sid")}
                       for m in members]}

    spoken: list[dict] = []
    total = len(members)
    for i, m in enumerate(members):
        name = m.get("name") or f"成员{i+1}"
        yield {"type": "speaker", "name": name, "role": m.get("role") or "",
               "sid": m.get("sid"), "index": i, "total": total}
        sess = memory.get_session(m.get("sid")) or {}
        pid = sess.get("provider") or settings.get("active_provider")
        model = sess.get("model") or settings.get("active_model")
        try:
            msgs = _member_messages(m, g, members, history, text, spoken, files)
            out = _speak(msgs, settings, pid, model, max_tokens=900)
        except Exception as e:
            out = ""
            yield {"type": "status", "text": f"{name} 没接上：{type(e).__name__}: {e}"}
        if not out:
            out = "（这一轮没说出正文，可能是模型把要求复述了一遍，等下一条消息我再接。）"
        for piece in agent._chunk(out):
            yield {"type": "token", "text": piece, "speaker": name}
        memory.add_message(f"g:{gid}", "assistant", out,
                           {"group": True, "speaker": name,
                            "role": m.get("role") or "", "sid": m.get("sid")})
        spoken.append({"name": name, "role": m.get("role") or "成员", "text": out})
        yield {"type": "speaker_done", "name": name}

    if not spoken:
        yield {"type": "done", "text": "这轮没有人发言成功。"}
        return

    yield {"type": "speaker", "name": "主持人", "role": "收敛与分工", "sid": "", "index": -1, "total": 1}
    obj = None
    try:
        r = providers.complete(_host_prompt(g, text, spoken), settings,
                               temperature=0.2, max_tokens=900)
        obj = _loads_obj(r.get("text") or "")
        if not obj:
            # 没按 JSON 来（小模型爱自说自话）：加硬约束重来一次
            hard = _host_prompt(g, text, spoken)
            hard[-1] = {"role": "user", "content": hard[-1]["content"]
                        + "\n\n只输出 JSON 本身，第一个字符是 {，最后一个字符是 }。不要任何解释。"}
            r = providers.complete(hard, settings, temperature=0.1, max_tokens=900)
            obj = _loads_obj(r.get("text") or "")
    except Exception:
        obj = None

    if obj:
        summary = _render_summary(obj)
        plan = []
        for row in (obj.get("assign") or []):
            if not isinstance(row, dict):
                continue
            who = str(row.get("who") or row.get("name") or "").strip()
            task = str(row.get("task") or row.get("what") or "").strip()
            if not who or not task:
                continue
            mem = next((m for m in members
                        if (m.get("name") or "").strip() == who
                        or who in (m.get("name") or "")
                        or (m.get("name") or "") in who), None)
            if mem:
                plan.append({"sid": mem.get("sid"), "name": (mem.get("name") or who).strip(),
                             "task": task[:200]})
    else:
        summary = ("### 共识\n- 这轮汇总没成形（模型没按格式输出），但成员发言都在上面，可以直接照着做。\n\n"
                   "### 接口 / 契约\n- 见上面对话\n\n### 分工\n- 各自按上面说的改，改完回群里说一声\n\n"
                   "### 还没解决\n- 汇总失败，再发一句「汇总一下」可以重试")
        plan = []
    for piece in agent._chunk(summary):
        yield {"type": "token", "text": piece, "speaker": "主持人"}
    memory.add_message(f"g:{gid}", "assistant", summary,
                       {"group": True, "speaker": "主持人", "host": True, "dispatch": plan})
    memory.update_group(gid)
    yield {"type": "done", "text": summary, "dispatch": plan}
