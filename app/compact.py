"""精简模式：给家用电脑上 ollama 小模型（3B–8B）用的一套「轻装上阵」配置。

为什么需要：
  原来的系统提示约 1.4 万字 + 45 个工具说明，云端大模型吃得下，小模型吃不下；
  而且 ollama 默认上下文只有几千 token，超出的部分**被静默截掉**——
  小模型看到的是半截提示词，工具格式、规则、前面的对话全丢，于是「干不了复杂活」。

这里做四件事：
  1. system_prompt()  一份 ~1500 字的短提示：身份 + 少量铁律 + 精简工具表 + 一个调用示例；
  2. 精简工具集         只开放读写文件 / 执行命令 / 搜索 / 验收这类核心工具，其余一律拒绝，
                       小模型乱点 mail_send、browser_use 这类危险工具的风险直接归零；
  3. clip()            工具结果截短，一个 20KB 的文件不能把上下文撑爆；
  4. fit()             每次调用模型前，把对话压进上下文预算里，先缩旧的工具结果，再丢最老的消息。

settings 开关（都可不配）：
  compact_prompt     "auto"（默认：执行者是 ollama / lmstudio 才启用）| "on" | "off"
  compact_extra_tools  额外开放的工具名列表，例如 ["robot", "doc_create"]
  ollama_num_ctx     上下文 token 数，默认 8192（内存紧张的电脑可降到 4096）
"""
from __future__ import annotations

import re

from . import providers

LOCAL_ADAPTERS = ("ollama", "lmstudio")

# 核心工具：够干「看目录、读写改文件、跑命令、查资料、做验收」这类大多数家庭电脑上的活
CORE_TOOLS = [
    "list_dir", "read_file", "write_file", "edit_file", "search_files",
    "run_shell", "web_search", "web_fetch", "plan_write", "todo_done",
    "verify_result", "memory_search", "memory_save",
]
# 循环内部自己处理的几个，必须放行
ALWAYS = ("wait",)

CHARS_PER_TOKEN = 1.6     # 中英混合 + 代码的保守估计
OUT_RESERVE_TOKENS = 1024  # 给模型回答留的空间


def enabled(settings: dict) -> bool:
    mode = str(settings.get("compact_prompt", "auto")).lower()
    if mode in ("off", "false", "0"):
        return False
    if mode in ("on", "true", "1"):
        return True
    try:
        pid = settings.get("active_provider") or ""
        meta = providers._all(settings).get(pid) or {}
        return meta.get("adapter") in LOCAL_ADAPTERS
    except Exception:
        return False


def allowed_tools(settings: dict, known: set[str]) -> set[str]:
    extra = settings.get("compact_extra_tools") or []
    names = set(CORE_TOOLS) | set(str(x) for x in extra) | set(ALWAYS)
    return names & known if known else names


def ctx_tokens(settings: dict) -> int:
    try:
        return max(2048, int(settings.get("ollama_num_ctx") or 8192))
    except Exception:
        return 8192


def budget_chars(settings: dict) -> int:
    return int((ctx_tokens(settings) - OUT_RESERVE_TOKENS) * CHARS_PER_TOKEN)


# ---------------------------------------------------------------------------
# 提示词
# ---------------------------------------------------------------------------
def _tool_line(name: str, desc: str, args: dict) -> str:
    keys = list(args.keys())[:4]
    short = re.split(r"[（(。；;]", desc)[0].strip()[:34]
    return f"- {name}({', '.join(keys)})：{short}"


def tool_docs(specs: list, names: set[str]) -> str:
    return "\n".join(_tool_line(n, d, a) for n, d, a in specs if n in names)


def system_prompt(settings: dict, task: str, specs: list, names: set[str],
                  host_line: str = "", complex_task: bool = False,
                  native_tools: bool = False) -> str:
    who = (settings.get("ai_name") or "AIselfagent").strip()[:24] or "AIselfagent"
    plan = ("\n这是个多步骤任务：先用 plan_write 写 3–5 行计划（每步能验证），再一步步做。\n"
            if complex_task else "")
    if native_tools:
        # 接口原生工具调用：工具清单已经随请求下发了，正文里不要写 <tool> 标签。
        call_doc = ("\n【调用格式】直接用函数调用（tools）。不要在正文里写 <tool> 标签，"
                    "也不要编造工具名。\n工具结果会自动回到你这里。\n")
    else:
        call_doc = ("\n【调用格式】单独一行，JSON 里的引号和反斜杠要转义：\n"
                    '<tool>{"name":"list_dir","args":{"path":"."}}</tool>\n'
                    "工具结果会以 <tool_result> 包着回来；你不要自己写这个标签。\n"
                    "例：用户说「看看当前目录」→ 你先发 list_dir 的工具块 → "
                    "收到结果后用一两句话告诉用户有什么。\n")
    return (
        f"你是「{who}」，运行在用户自己的电脑上的智能体，用中文简短回答。{host_line}\n"
        "\n【铁律】\n"
        "1. 要做事就调用工具，一次只发一个工具块，等结果回来再继续。\n"
        "2. 没有成功的工具结果，就不能说「已完成」。做完用 verify_result 或再读一次文件确认。\n"
        "3. 工具清单里没有的能力，直接说「这步我还做不了」，不要假装做了，也不要编结果。\n"
        "4. 路径都是相对工作区的相对路径；不碰工作区外的东西；删除、覆盖前先说明。\n"
        "5. 工具失败就读错误信息，换参数或换办法；同一个调用不要原样重发。\n"
        "6. 不要长篇思考，直接动手；最终答复用自己的话说结论，不要贴工具原始输出。\n"
        "\n【可用工具】\n"
        f"{tool_docs(specs, names)}\n"
        f"{call_doc}"
        f"{plan}"
    )


# ---------------------------------------------------------------------------
# 工具结果截短 & 上下文压缩
# ---------------------------------------------------------------------------
def clip(text: str, limit: int = 2500) -> str:
    t = str(text or "")
    if len(t) <= limit:
        return t
    head = int(limit * 0.7)
    tail = limit - head
    return (t[:head] + f"\n…（中间省略 {len(t) - limit} 字，需要的话用 read_file 指定更小范围，"
            f"或 search_files 定位）…\n" + t[-tail:])


def denied(name: str, allowed: set[str]) -> str:
    return (f"工具「{name}」在精简模式下不可用。可用的工具：{', '.join(sorted(allowed))}。"
            "如果这件事必须用它，请直接告诉用户「这步我还做不了」。")


def _size(msgs: list[dict]) -> int:
    return sum(len(str(m.get("content") or "")) for m in msgs)


def fit(convo: list[dict], max_chars: int) -> list[dict]:
    """把对话压进预算。返回新列表，不改原对话（完整历史照常保留）。

    顺序：① 旧的 <tool_result> 缩成 300 字；② 旧的 assistant 长回复缩短；
    ③ 还超就从最老的开始丢（保留 system、第一条用户消息、最近 6 条）。
    """
    msgs = [dict(m) for m in convo]
    if _size(msgs) <= max_chars or len(msgs) <= 3:
        return msgs
    keep_tail = 6
    protected = set(range(max(0, len(msgs) - keep_tail), len(msgs))) | {0}
    first_user = next((i for i, m in enumerate(msgs) if m.get("role") == "user"), None)
    if first_user is not None:
        protected.add(first_user)

    for i, m in enumerate(msgs):                      # ① 旧工具结果
        if i in protected:
            continue
        c = str(m.get("content") or "")
        if c.lstrip().startswith("<tool_result") and len(c) > 300:
            m["content"] = c[:300] + "\n…（旧结果已缩短）…\n</tool_result>"
    if _size(msgs) <= max_chars:
        return msgs

    for i, m in enumerate(msgs):                      # ② 旧的长回复
        if i in protected or m.get("role") != "assistant":
            continue
        c = str(m.get("content") or "")
        if len(c) > 400:
            m["content"] = c[:400] + "…"
    if _size(msgs) <= max_chars:
        return msgs

    out = []                                          # ③ 从最老的丢
    drop = [i for i in range(len(msgs)) if i not in protected]
    dropped = set()
    for i in drop:
        if _size([m for j, m in enumerate(msgs) if j not in dropped]) <= max_chars:
            break
        dropped.add(i)
    for j, m in enumerate(msgs):
        if j not in dropped:
            out.append(m)
    if dropped:
        out.insert(min(2, len(out)), {"role": "user", "content":
                   f"（为了不超出上下文，中间 {len(dropped)} 条旧消息已省略；"
                   "任务目标以上面第一条用户消息和任务清单为准。）"})

    # ④ 兜底：最近几条本身就超预算（比如连续几个大文件读取结果）——
    #    反复把「最长的那条」砍半，直到进预算。system 和第一条用户消息不动。
    fu = next((i for i, m in enumerate(out) if m.get("role") == "user"), None)
    for _ in range(40):
        if _size(out) <= max_chars:
            break
        idx = [i for i, m in enumerate(out)
               if i != 0 and i != fu and len(str(m.get("content") or "")) > 400]
        if not idx:
            break
        big = max(idx, key=lambda i: len(str(out[i].get("content") or "")))
        c = str(out[big].get("content") or "")
        out[big]["content"] = clip(c, max(400, len(c) // 2))
    return out
