"""云端顾问：本地智能体碰到没把握的活，向云端「要计划」，自己动手干。

原则（照你说的）：
  - 云端只出主意，**不执行**：这里只拿文字，不给云端任何工具；
  - 本地**校验**后才用：计划里的工具必须是本地真有的，没有的记成「能力缺口」，不硬凑；
  - 上云前**脱敏**：路径里的用户名、邮箱、手机号、密钥一类先抹掉；
  - 云端给过、本地用它成功过的计划会缓存，同类任务下次不再问；
  - 断网 / 失败一律静默跳过，本地照常干，绝不因为问不了云端而卡住。

settings 里的开关（都可不配）：
  advisor_mode      "auto"（默认）| "always" | "off"
                    auto   = 执行者是本机模型（ollama/lmstudio/localtrain）才问
                    always = 复杂任务且本地没把握时，不管执行者是谁都问
  advisor_provider  指定顾问用哪家（不填就用当前这家）
  advisor_model     指定顾问用哪个模型（建议填最强的那个）
"""
from __future__ import annotations

import json
import re

from . import config, experience, providers

LOCAL_ADAPTERS = ("ollama", "lmstudio", "localtrain")
MAX_STEPS = 8

# 云端回的文字里不能带任何「像工具调用」的东西，防止被当成指令执行
_TOOLISH = re.compile(r"<\s*/?\s*(tool_call|function|parameter|invoke|tool_result|antml)[^>]*>"
                      r"|｜｜DSML｜｜|<\|im_(start|end)\|>", re.I)

_REDACT = [
    (re.compile(r"(?i)\b(sk|key|token|secret|bearer)[-_a-z0-9]{0,6}[-_ :=]+[A-Za-z0-9_\-\.]{16,}"), "[密钥]"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[邮箱]"),
    (re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "[手机号]"),
    (re.compile(r"(?i)([A-Z]:\\Users\\)[^\\\s]+"), r"\1[用户]"),
    (re.compile(r"(/home/|/Users/)[^/\s]+"), r"\1[用户]"),
]


def redact(text: str) -> str:
    out = text or ""
    for pat, rep in _REDACT:
        out = pat.sub(rep, out)
    return out


def executor_is_local(settings: dict) -> bool:
    try:
        pid = settings.get("active_provider") or ""
        meta = providers._all(settings).get(pid) or {}
        return meta.get("adapter") in LOCAL_ADAPTERS
    except Exception:
        return False


def should_advise(settings: dict, level: str, best_score: float, plan_mode: bool = False) -> bool:
    mode = (settings.get("advisor_mode") or "auto").lower()
    if mode == "off" or level != "complex" or plan_mode:
        return False
    if best_score >= experience.SIM_STRONG:      # 本地有把握了，不用问
        return False
    if mode == "always":
        return True
    return executor_is_local(settings)


_SYS = (
    "你是一个资深顾问，只负责给计划，不负责执行。对方是一个能力有限的本地智能体，"
    "它会自己照你的计划一步步动手。\n"
    "严格输出一个 JSON 对象，不要任何别的文字，不要 Markdown 代码块，不要输出任何工具调用标签：\n"
    '{"steps":[{"do":"这一步做什么（一句话）","tool":"用哪个工具（只能从给定清单里选，没有合适的就留空）",'
    '"check":"怎么确认这一步做对了"}],"pitfalls":["最容易踩的坑（最多3条）"]}\n'
    "要求：3 到 6 步；每步都要可验证；工具清单里没有的能力不要假装有，tool 留空并在 do 里写清需要什么；"
    "不要替它执行、不要给出你「已经做完」的结论。"
)


def _extract_json(text: str) -> dict | None:
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    try:
        v = json.loads(t)
        return v if isinstance(v, dict) else None
    except Exception:
        pass
    i, j = t.find("{"), t.rfind("}")
    if i >= 0 and j > i:
        try:
            v = json.loads(t[i:j + 1])
            return v if isinstance(v, dict) else None
        except Exception:
            return None
    return None


def validate(raw: dict, tool_names: set[str]) -> tuple[dict, list[str]]:
    """把云端的计划洗成安全的结构。返回 (干净计划, 能力缺口列表)。"""
    steps, gaps = [], []
    for s in (raw.get("steps") or [])[:MAX_STEPS]:
        if not isinstance(s, dict):
            continue
        do = _TOOLISH.sub("", str(s.get("do") or "")).strip()[:160]
        if not do:
            continue
        tool = str(s.get("tool") or "").strip()
        if tool and tool not in tool_names:
            gaps.append(f"{tool}：{do[:60]}")       # 云端指了本地没有的工具 → 记缺口
            tool = ""
        steps.append({"do": do, "tool": tool,
                      "check": _TOOLISH.sub("", str(s.get("check") or "")).strip()[:120]})
    pits = [_TOOLISH.sub("", str(p)).strip()[:120] for p in (raw.get("pitfalls") or [])[:3]
            if str(p).strip()]
    return {"steps": steps, "pitfalls": pits}, gaps


def format_block(plan: dict) -> str:
    if not plan.get("steps"):
        return ""
    lines = ["\n### 顾问建议（外部顾问给的思路，只是参考；动手的是你，每一步都要自己核对）\n"]
    for i, s in enumerate(plan["steps"], 1):
        tool = f"（工具：{s['tool']}）" if s.get("tool") else ""
        chk = f" ✓确认：{s['check']}" if s.get("check") else ""
        lines.append(f"{i}. {s['do']}{tool}{chk}\n")
    if plan.get("pitfalls"):
        lines.append("容易踩的坑：" + "；".join(plan["pitfalls"]) + "\n")
    lines.append("注意：建议里没有对应工具的步骤，不要假装做了，直接说「这步我还做不了」。\n")
    return "".join(lines)


def advise(task: str, settings: dict, tool_names: set[str]) -> tuple[str, int, list[str]]:
    """返回 (提示词片段, advice_id, 能力缺口)。拿不到就返回 ("", 0, [])，调用方照常往下走。"""
    cached = experience.cached_advice(task)
    if cached:
        return format_block(cached["plan"]), int(cached["id"]), list(cached["gaps"])

    hints = experience.similar(task, 2, success=True)
    ref = ""
    if hints:
        ref = "\n本地以前做成过的类似任务（供你参考，不必照抄）：\n" + "\n".join(
            f"- {h['task'][:60]}：" + "；".join(h["steps"][:4]) for h in hints)
    names = ", ".join(sorted(tool_names))[:1800]
    user = (f"任务：{redact(task)[:700]}\n\n本地智能体可用的工具名：{names}\n{redact(ref)}\n"
            "请给计划。")
    try:
        r = providers.complete(
            [{"role": "system", "content": _SYS}, {"role": "user", "content": user}],
            settings,
            provider_id=settings.get("advisor_provider") or None,
            model=settings.get("advisor_model") or None,
            temperature=0.2, max_tokens=900)
        raw = _extract_json(r.get("text") or "")
    except Exception:
        return "", 0, []          # 断网 / 额度没了 / 超时：本地自己干
    if not raw:
        return "", 0, []
    plan, gaps = validate(raw, tool_names)
    if not plan["steps"]:
        return "", 0, []
    aid = experience.save_advice(task, plan, gaps,
                                 provider=str(settings.get("advisor_provider") or
                                              settings.get("active_provider") or ""))
    return format_block(plan), aid, gaps
