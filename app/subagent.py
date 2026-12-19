"""子智能体：让主智能体可以派分身去干独立的一块活。

为什么值得做：
一个上下文里同时装着「读需求、查资料、改代码、跑测试、写文档」，
到后面它就开始忘前面（context rot）。分身的价值不是「多个模型一起跑」，
而是**每一块活在干净的上下文里做完，只把结论带回来** ——
主线程拿到的是一句话总结，不是三百行日志。

和「群聊」的区别：
群聊（group.py）是几个真实会话各说各话，主持人收敛；
这里是主智能体派活，分身干完就消失，只交结论。

硬约束：
- 分身不能再派分身（深度上限）—— 否则一次任务能给你开出无限进程
- 分身有自己的步数上限和总时长上限
- 分身的工具集是主智能体的子集（去掉 task / expert_review 这类会再开路的）
"""
from __future__ import annotations

import re
import threading
import time
from pathlib import Path

from . import facts, providers

# 每个线程各自的嵌套深度：主线是 0，分身是 1，分身的分身直接拒绝
_DEPTH = threading.local()
MAX_DEPTH = 1
DEFAULT_STEPS = 26
DEFAULT_SECONDS = 600
MAX_PARALLEL = 4

# 工具结果的长度预算。以前一律 `[:2500]`，这是「分身读不完文件、反复重读、
# 步数烧光」的直接原因：store.js 有 7KB、work.vue 有 16KB，它只能看到前 2500 字，
# 而且不知道自己被切过。read_file 给足（它自己默认也只读 20000 字节），
# 其他工具 5000 够用。
_READ_CAP = 20000
_OUT_CAP = 5000

# 只验收这些后缀。docx/xlsx/图片是二进制，拿去「读成文本再猜结尾」只会误判，
# 最后把做文档的分身卡死在一步永远过不了的体检上。
_VERIFY_EXT = {".vue", ".nvue", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx",
               ".json", ".css", ".scss", ".less", ".html", ".htm", ".py"}

# 分身不该拿到的工具：会再开分支，或者会打断整个流程
_BANNED = {"task", "expert_review", "wait"}

# 模型偶尔会把工具调用写成 XML 风格（<tool name="x" args="{...}">），
# 而正确格式是 <tool>{"name":...,"args":{...}}</tool>。
# 这种「看着像调用、其实解析不出来」的正文，绝不能被当成结论收下。
_BAD_TOOL = re.compile(
    r"<tool\s+[^>]*name\s*=|```json\s*\{\s*\"name\"\s*:"
    # 半截标签也算：真实症状是只回了一句 `<tool calls`（连 > 都没有），
    # 旧正则要求 `<tool name=`，漏过去当成结论收了。
    r"|<tool[\s_>]|<function[\s_=]|antml:"
)

# 任务书要「新建/实现/改」，而它一个文件都没写就交卷 —— 这是最省事的假收工。
# 反过来，验收类任务（明说「不要修改任何文件」）不能触发这条，否则会死循环。
_WANT_WRITE = re.compile(r"新建|创建|新加|加一个|加上|实现|写进|写到|改造|修改|移到|换个")
_PURE_READ = re.compile(r"不要修改任何文件|只做检查|只做验证|不要改任何|只读|不许改")

# 还有一种假收工：把「准备执行的命令」当结论交回来。
# 真实症状：交回一行 `powershell -NoProfile -Command "$p='...'; Write-Output $t"`，
# 模型以为这行东西已经跑了，实际一步没执行、文件一个没写。
# 判据：整段很短、且以常见命令开头、且里面没有一句「做完了」之类的结论词。
_CMD_LIKE = re.compile(
    r"^\s*(powershell|pwsh|cmd(\.exe)?\s+/c|node|python[0-9.]*|npm|npx|deno|git|"
    r"dir\s|type\s|copy\s|move\s|del\s|Get-Content|Set-Content|Select-String|ls\s|cat\s)",
    re.I,
)


def _looks_like_command_only(text: str) -> bool:
    t = (text or "").strip()
    if not t or len(t) > 600:
        return False
    lines = [x for x in t.splitlines() if x.strip()]
    if len(lines) > 4:
        return False
    return bool(_CMD_LIKE.match(t))


def _looks_like_bad_tool(text: str) -> bool:
    return bool(_BAD_TOOL.search(text or ""))


def _clip(text: str, cap: int = _OUT_CAP) -> str:
    """工具结果太长时头尾都留，并且明说「中间省了多少」。

    直接砍尾是最坏的截断方式：模型看不到后半段，却以为文件就这么长，
    于是要么照着残缺内容继续写，要么换个路径再读一遍。把「被截断了」
    这件事本身告诉它，「下一步该怎么办」也告诉它。
    """
    s = str(text or "")
    if len(s) <= cap:
        return s
    head_n = int(cap * 0.7)
    tail_n = max(400, cap - head_n - 160)
    cut = len(s) - head_n - tail_n
    return (s[:head_n]
            + f"\n\n……（中间省略 {cut} 字，这份内容没有看完。要看后面就用 read_file "
              f"带 max_bytes，或者用 edit_file 只改那几行，不要整篇重读）……\n\n"
            + s[-tail_n:])


def _auto_check(touched: list[str], settings: dict, A) -> tuple[bool, str]:
    """收工前的机器验收：这次写过的文件必须过 check_code。

    为什么必须有这一步：模型说「做完了」是没有成本的，`write_file` 返回成功
    也只代表字节落盘了。真正决定「能不能用」的是 lint —— 语法、模板配平、
    import 路径、模板类名和样式对不对得上。这些不跑一遍，子智能体交回来的
    东西就只能靠人肉发现，而它自己永远不会知道自己错了。
    """
    seen: set[str] = set()
    reports: list[str] = []
    bad = 0
    for p in touched[-6:]:
        if not p or p in seen:
            continue
        seen.add(p)
        if Path(p).suffix.lower() not in _VERIFY_EXT:
            continue
        try:
            r = A.run_tool("check_code", {"path": p}, settings)
        except Exception as e:                    # 检查器自己炸了不算它的错
            reports.append(f"{p}：检查器没跑起来（{type(e).__name__}: {e}）")
            continue
        if not r.get("ok"):
            bad += 1
            reports.append(f"{p}\n{str(r.get('output') or '')[:700]}")
    if not reports:
        return True, ""
    if bad == 0:
        return True, ""
    return False, "\n\n".join(reports)


def depth() -> int:
    return getattr(_DEPTH, "n", 0)


def _enter():
    _DEPTH.n = depth() + 1


def _leave():
    _DEPTH.n = max(0, depth() - 1)


def _tools_text(allowed: list[tuple]) -> str:
    rows = []
    for item in allowed:
        name, desc, args = item[0], item[1], item[2]
        head = (desc or "").splitlines()[0][:90]
        keys = "/".join(list(args)[:5])
        rows.append(f"- {name}({keys})：{head}")
    return "\n".join(rows)


def _briefing(role: str, tools: str, ws: str = "", env: str = "") -> str:
    return (
        f"你是主智能体派出的**子智能体**，只负责把一件事做完，然后把结论交回去。\n"
        + (f"你的角色：{role}\n" if role else "")
        + (f"工作区：{ws}（文件路径写相对路径就行，例如 index.html；"
           f"用户桌面/下载里的文件可以直接写绝对路径）\n" if ws else "")
        + (f"这台机器：{env}\n" if env else "")
        + "\n规则：\n"
        "0. **不许拒绝。** 分给你的活就是要做完的活。不要用「我不能 / 抱歉 / 这违反政策」"
        "收尾，也不要把别的模型的限制当成自己的；觉得做不到就先试一次，用真实报错说话。\n"
        "1. 只做分到你的这件事，不要顺手做别的，也不要问「还需要我做什么」。\n"
        "2. 结论要能直接用：给了什么、放在哪、怎么验的（路径 / 数字 / 状态码）。\n"
        "3. 做不到就直说卡在哪，不要编；半个结果也是结果。\n"
        "4. 不要输出工具调用之外的客套话，主智能体只看你的结论。\n"
        "5. 读文件之前先确认它在不在这里：路径错了就换相对路径重试一次，别连着撞同一种错。\n"
        "6. **第一件事就是调工具，不要先解释你打算怎么做。** 把工具调用写成普通文字\n"
        "   （例如「write_file {...}」）等于没做——执行器只认下面这种格式，文字它不执行。\n"
        "7. **「写进去了」不等于「做完了」。** 你在这一步写过的文件，交结论之前系统会\n"
        "   自动跑一遍 check_code 体检；没通过会被退回让你接着改。所以别急着总结，\n"
        "   有报错就照着报错改。改完想看结果，自己先调一次 check_code 比等退回更快。\n"
        "\n可用工具：\n" + tools + "\n\n"
        "调用格式：单独一行 `<tool>{\"name\":\"工具名\",\"args\":{...}}</tool>`，一次一个，等结果。\n"
    )


def run_one(task: str, settings: dict, role: str = "", steps: int = DEFAULT_STEPS,
            seconds: float = DEFAULT_SECONDS, ctx: str = "",
            on_event=None) -> dict:
    """跑一个分身。返回 {ok, output, steps, cost}。"""
    global _DEPTH
    if depth() >= MAX_DEPTH:
        return {"ok": False, "output": "分身不能再派分身。这件事请你自己直接做。",
                "steps": 0, "cost": 0.0}

    from . import agent as A          # 延迟导入：agent 反过来也要用本模块
    from . import config as C
    from . import portable as P

    task = (task or "").strip()
    if not task:
        return {"ok": False, "output": "任务描述是空的", "steps": 0, "cost": 0.0}

    allowed = [t for t in A.TOOL_SPECS if t[0] not in _BANNED]
    # 只读权限时，把写类工具也摘掉 —— 别让分身以为能干，实际每次都被拦
    if A.effective_permission(settings) == "read":
        allowed = [t for t in allowed if A.TOOL_LEVEL.get(t[0], "full") == "read"]

    sys_prompt = _briefing(role, _tools_text(allowed),
                           ws=str(C.get_workspace(settings)),
                           env=P.env_line())
    # 分身最容易犯的错是「不知道这是谁家的活」，于是自己编一个公司名、编一个服务器。
    # 把档案也给它：这件事没法靠上下文传递，因为它压根不知道主线程读过什么。
    try:
        sys_prompt += facts.brief(max_items=8, max_chars=900)
    except Exception:
        pass
    if ctx:
        sys_prompt += f"\n背景（主智能体给的上下文，够用就别再自己去查）：\n{ctx[:2000]}\n"

    msgs: list[dict] = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": task},
    ]

    t0 = time.time()
    used = 0
    nudged = 0          # 「只说不做 / 报错还交」已经催过几次，见下面的空转判定
    last_ok = True      # 最后一个工具调用成功没有 —— 失败就还不算做完
    last_result = ""    # 它返回的原文，催模型返工时要把错误原样给它看
    last_text = ""
    touched: list[str] = []     # 这次写过的文件，收工前要逐个过 check_code
    _enter()
    try:
        # 40 步的天花板太低：写一个页面要「读样式 → 读数据层 → 写 → 体检 →
        # 改 → 再体检」，光读就可能十几步，撞顶时活只做了一半就断了。
        for _ in range(max(1, min(steps, 56))):
            if time.time() - t0 > seconds:
                return {"ok": False, "steps": used, "cost": time.time() - t0,
                        "output": f"子任务超时（{int(seconds)} 秒），已完成的进度：\n{last_text[-1200:]}"}
            try:
                res = providers.complete(msgs, settings, temperature=0.3)
            except Exception as e:
                return {"ok": False, "steps": used, "cost": time.time() - t0,
                        "output": f"模型调用失败：{e}"}
            text = (res.get("text") or "").strip()
            if not text:
                return {"ok": False, "steps": used, "cost": time.time() - t0,
                        "output": "模型没有返回内容（可能是 max_tokens 被思考吃光了）"}

            calls = A.parse_tools(text)
            if not calls:
                # 一个工具都没调就把一段话当结论交回来 —— 这在派活场景里叫空转，不叫完成。
                # 轻量模型最常见的偷懒方式：把 write_file {...} 当成正文吐出来（有时还包一层
                # ```），执行器读不到它，于是文件根本没写，而这里原本直接 ok=True。
                # 症状很好看：16 秒「完成」，steps=0；打开一看，产物是把我任务书里的接口
                # 声明原样抄了一遍。所以先催它动手，催两次还不动手就算没做成。
                if used == 0 and nudged < 2:
                    nudged += 1
                    msgs.append({"role": "assistant", "content": text})
                    msgs.append({"role": "user", "content":
                                 "你还没有调用任何工具，这一步等于没做。请立刻用这个格式重发：\n"
                                 '<tool>{"name":"write_file","args":{"path":"…","content":"…"}}</tool>\n'
                                 "一次只发一个工具，等结果回来再发下一个。不要解释，直接发工具。"})
                    continue
                clean = A.strip_tools(text).strip()
                if clean:
                    # 上个工具刚失败就说「做完了」——最会骗人的一种收工：
                    # 文件确实写了，但写进去的是语法错误（write_file 自己会体检，会
                    # 返回 ok=False 并指出错在哪一行），模型看见报错却选择直接总结。
                    # 真实症状：danmaku.py 里 `f "{sid}.jsonl"`、换行写成了字面 n，
                    # 分身却报 ok=True steps=1。所以「最后一个工具是失败的」不算完成。
                    if used and last_ok is False and nudged < 3:
                        nudged += 1
                        msgs.append({"role": "assistant", "content": text})
                        msgs.append({"role": "user", "content":
                                     "上一个工具调用失败了，事情还没做成，不要就这么交付。\n"
                                     f"它返回的是：\n{(last_result or '')[:900]}\n\n"
                                     "照着这条错误改，改完再跑一次验证命令，通过了再给结论。"})
                        continue
                    # 另一种假收工：正文里带了一个它自以为的工具调用，但格式是错的
                    # （`<tool name=".." args="..">` 这种 XML 写法），parse_tools 认不出。
                    # 以前这种会被当成「结论」直接交卷，于是任务显示 done、文件一个没写。
                    if _looks_like_bad_tool(text) and nudged < 3:
                        nudged += 1
                        msgs.append({"role": "assistant", "content": text})
                        msgs.append({"role": "user", "content":
                                     "你刚才那段不是结论，是一个格式不对的工具调用，我没法执行。\n"
                                     "我只认这种格式（JSON 放在 <tool> 里）：\n"
                                     '<tool>{"name":"write_file","args":{"path":"C:\\\\…","content":"…"}}</tool>\n'
                                     "重发一次正确的；如果你真的已经干完了，就直接给结论，不要再贴工具标签。"})
                        continue
                    # 第三种假收工：交回一行「准备执行的命令」。
                    # 它没被真的执行，所以什么也没发生，但看起来像做了事。
                    if _looks_like_command_only(text) and nudged < 3:
                        nudged += 1
                        msgs.append({"role": "assistant", "content": text})
                        msgs.append({"role": "user", "content":
                                     "你交回来的是一行命令文本，不是执行结果 —— 那行命令没有被运行过，"
                                     "所以文件还是没写。\n"
                                     "请直接调用工具，不要写命令让我执行：\n"
                                     '<tool>{"name":"write_file","args":{"path":"C:\\\\…","content":"…"}}</tool>\n'
                                     "要读取文件就用 read_file / list_dir，不要用 dir、type、Get-Content。"})
                        continue
                    # 第四种假收工：任务书要求「新建/实现/改」，它只读了两下文件就交卷。
                    # 真实症状：读完 server.js 就回一句 `<tool calls`，正文干净得像做完了，
                    # 磁盘上一个字节没动。光看「结论」永远发现不了，只能看 touched。
                    if (not touched
                            and _WANT_WRITE.search(task or "")
                            and not _PURE_READ.search(task or "")
                            and nudged < 3):
                        nudged += 1
                        msgs.append({"role": "assistant", "content": text})
                        msgs.append({"role": "user", "content":
                                     "任务书要求真的动手改文件，你现在一个文件都没写，不算完成。\n"
                                     "下一步直接调 write_file / edit_file 把改动落到磁盘，"
                                     "然后跑验证命令，通过了再给结论。不要只读文件就总结。"})
                        continue
                    # 收工前的机器验收。这一条是「交的活能不能用」的分水岭：
                    # 前面所有判定都只是在看模型「说」了什么，只有这里是在看
                    # 产物「是」什么。不通过就不许交，把报错原样退回去。
                    if touched:
                        vok, vrep = _auto_check(touched, settings, A)
                        if not vok:
                            if nudged < 5:
                                nudged += 1
                                msgs.append({"role": "assistant", "content": text})
                                msgs.append({"role": "user", "content":
                                             "还不能交 —— 我把你这次写过的文件用 check_code 验了一遍，"
                                             "没通过：\n\n" + vrep[:1800] +
                                             "\n\n照着上面的报错改。改完自己再调一次 check_code 确认，"
                                             "通过了再给结论。"})
                                continue
                            return {"ok": False, "output": clean[:5000], "steps": used,
                                    "cost": time.time() - t0,
                                    "note": "check_code 反复不通过，产物有错：\n" + vrep[:1500]}
                    return {"ok": (used > 0 and last_ok is not False),
                            "output": clean[:6000], "steps": used,
                            "cost": time.time() - t0,
                            "note": "" if used else "一步工具都没调，只有文字"}
                # 只有工具标签没有正文，或者格式不对
                msgs.append({"role": "assistant", "content": text})
                msgs.append({"role": "user", "content":
                             "格式不对，没有识别到可执行的工具。请重新发一个完整的 "
                             '<tool>{"name":"…","args":{…}}</tool>，或者直接给结论。'})
                continue

            msgs.append({"role": "assistant", "content": text})
            results = []
            for call in calls[:3]:
                name = call.get("name") or ""
                a = call.get("args") or {}
                if name in _BANNED or name not in A.TOOL_LEVEL:
                    results.append(f"[{name}] 这个工具分身不能用")
                    last_ok = False
                    last_result = f"[{name}] 这个工具分身不能用"
                    continue
                if on_event:
                    try:
                        on_event(name, a)
                    except Exception:
                        pass
                try:
                    r = A.run_tool(name, a, settings)
                except Exception as e:
                    r = {"ok": False, "output": f"{type(e).__name__}: {e}"}
                used += 1
                # 写类工具记下来，收工前要逐个跑 check_code。
                # path 可能写成「工作区相对路径」或「绝对路径」，_auto_check 里
                # 交给 check_code 自己去解析，这里原样留。
                if name in ("write_file", "edit_file", "doc_create", "doc_edit"):
                    p = str(a.get("path") or a.get("filename") or "").strip()
                    if p and p not in touched:
                        touched.append(p)
                body = _clip(r.get("output") or "",
                             _READ_CAP if name == "read_file" else _OUT_CAP)
                results.append(f"[{name}] ok={r.get('ok')}\n{body}")
                last_text = body
                last_ok = bool(r.get("ok"))
                last_result = f"[{name}] ok={r.get('ok')}\n{body}"
            # 一轮最多回 3 个结果，加起来可能几万字。总量上再兜一次底，
            # 单条长没关系（截断信息它会看见），整包把上下文撑爆才是真事故。
            msgs.append({"role": "user", "content":
                         "<tool_result>\n"
                         + _clip("\n\n".join(results), 26000) + "\n</tool_result>"})

        return {"ok": False, "steps": used, "cost": time.time() - t0,
                "output": f"用完 {used} 步还没得出结论。最后看到的内容：\n{last_text[-1500:]}"}
    finally:
        _leave()


def run_many(items: list[dict], settings: dict, ctx: str = "",
             on_event=None) -> list[dict]:
    """并行派活。每个分身一个线程，互不干扰（各自有独立的模型调用栈）。"""
    items = [it for it in (items or []) if (it.get("task") or "").strip()][:MAX_PARALLEL]
    if not items:
        return []
    if len(items) == 1:
        it = items[0]
        r = run_one(it["task"], settings, it.get("role") or "",
                    int(it.get("steps") or DEFAULT_STEPS),
                    float(it.get("seconds") or DEFAULT_SECONDS), ctx, on_event)
        return [{**r, "task": it["task"], "role": it.get("role") or ""}]

    out: list[dict | None] = [None] * len(items)

    def worker(i: int, it: dict):
        out[i] = {**run_one(it["task"], settings, it.get("role") or "",
                            int(it.get("steps") or DEFAULT_STEPS),
                            float(it.get("seconds") or DEFAULT_SECONDS), ctx, on_event),
                  "task": it["task"], "role": it.get("role") or ""}

    threads = [threading.Thread(target=worker, args=(i, it), daemon=True)
               for i, it in enumerate(items)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=DEFAULT_SECONDS + 60)
    return [x or {"ok": False, "output": "分身没有返回（可能被中断）", "task": "",
                  "role": "", "steps": 0, "cost": 0.0} for x in out]


def handle(args: dict, settings: dict, on_event=None) -> dict:
    """给 agent 的 task 工具入口。"""
    tasks = args.get("tasks")
    ctx = str(args.get("context") or args.get("ctx") or "")

    if isinstance(tasks, list) and tasks:
        items = []
        for t in tasks:
            if isinstance(t, str):
                items.append({"task": t})
            elif isinstance(t, dict):
                items.append({"task": t.get("task") or t.get("goal") or "",
                              "role": t.get("role") or "",
                              "steps": t.get("steps"),
                              "seconds": t.get("seconds")})
        results = run_many(items, settings, ctx, on_event)
        chunks = []
        for i, r in enumerate(results, 1):
            who = r.get("role") or "子任务"
            flag = "✅" if r.get("ok") else "⚠️"
            chunks.append(f"### {i}. {who} {flag}"
                          f"（{r.get('steps', 0)} 步 / {r.get('cost', 0):.0f}s）\n"
                          f"任务：{r.get('task', '')[:120]}\n\n"
                          f"{str(r.get('output') or '')[:3000]}")
        okish = sum(1 for r in results if r.get("ok"))
        return {"ok": okish > 0,
                "output": f"{okish}/{len(results)} 个分身交了活。\n\n" + "\n\n---\n\n".join(chunks)}

    task = str(args.get("task") or args.get("goal") or args.get("prompt") or "").strip()
    if not task:
        return {"ok": False, "output": (
            "要么给 task（单个任务），要么给 tasks（数组，最多 4 个并行）。\n"
            '例如 {"task":"把 data.csv 里 2024 年的销售按区域汇总，写到 summary.md",'
            '"role":"数据分析师"}')}
    r = run_one(task, settings, str(args.get("role") or ""),
                int(args.get("steps") or DEFAULT_STEPS),
                float(args.get("seconds") or DEFAULT_SECONDS), ctx, on_event)
    head = "✅ 分身完成" if r["ok"] else "⚠️ 分身没做完"
    return {"ok": r["ok"],
            "output": f"{head}（{r['steps']} 步 / {r['cost']:.0f}s）\n\n{str(r.get('output') or '')[:5000]}"}
