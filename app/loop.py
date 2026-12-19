"""自主闭环：理解 → 计划 → 干活 → 验收 → 建议。

这个模块存在的理由：光靠提示词说「你要先规划再验证」，模型在压力下就会跳过。
所以把闭环里可以被**代码检查**的部分抽出来，做成运行时能判定的东西：

  complexity(task)        → 这活有多复杂，要不要先出计划
  LoopState               → 一张真的任务清单（可持久化、可核对）
  unsupported_claims()    → 回答里声称"已完成/已发布"，但没有任何成功工具支撑
  verify_target()         → 真的去访问 URL / 检查文件，而不是嘴上说"验证过了"
  suggest_items()         → 收尾给出 2–4 条可点的下一步

设计取向参考了开源技能库 obra/superpowers 里那套
brainstorming → writing-plans → executing-plans → verification-before-completion，
以及 Anthropic Agent Skills 的「可执行验证优于文字保证」思路，
但这里不依赖任何外部包，全部落在几个纯函数上。
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import config

TODO_DIR = config.DATA_DIR / "todos"
TODO_DIR.mkdir(parents=True, exist_ok=True)

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")

MAX_TODOS = 8
DONE = {"done", "ok", "完成", "已完成"}
DOING = {"doing", "run", "进行中"}


# ---------------------------------------------------------------------------
# 1. 判断复杂度：不是所有任务都值得先写计划
# ---------------------------------------------------------------------------
_TRIVIAL = re.compile(
    r"^(你好|hi|hello|在吗|谢谢|多谢|好的|ok|嗯+|早上好|晚上好)[!！。.\s]*$", re.I)
_ASK_ONLY = re.compile(r"^(什么是|啥是|是什么|为什么|为啥|怎么读|什么意思|解释一下)")

_COMPLEX_HINTS = re.compile(
    r"(先.{0,12}(再|然后)|然后|接着|最后|并且|同时|顺便"
    r"|报告|文档|表格|方案|计划书|PPT|幻灯片|word|excel|pdf|csv"
    r"|网站|网页|脚本|程序|代码|接口|API|数据库"
    r"|项目|系统|平台|桌面|框架|整套|从零|多个页面|工程|小程序|插件|后台|全栈|前端|后端"
    r"|发布|上线|部署|推送|提交|注册|报名|抓取|采集|爬取|批量"
    r"|调研|对比|分析|整理|汇总|统计|盘点|核对|逐条|写成|写一份|列一份"
    r"|生成一份|做一份|帮我做|搞一个|确认|验收|发给我|给我一份"
    r"|1[.、)]|2[.、)]|①|②)", re.I)


def complexity(task: str) -> str:
    """trivial（寒暄/一句话问答）| normal（单步活）| complex（多步/有交付物）"""
    t = (task or "").strip()
    if not t:
        return "trivial"
    if len(t) < 14 and (_TRIVIAL.match(t) or _ASK_ONLY.match(t)):
        return "trivial"
    if len(t) > 240:
        return "complex"
    hits = len(_COMPLEX_HINTS.findall(t))
    if hits >= 2 or (hits >= 1 and len(t) > 60):
        return "complex"
    return "normal"


_CONT_RE = re.compile(
    r"^(继续|接着|然后|往下|下一步|继续做|继续吧|go on|continue|keep going|ok|好|行|嗯)[\s,，。.!！]*$",
    re.I)


def is_continuation(task: str) -> bool:
    """「继续 / 接着干」这种是对上一轮任务的续做，任务清单要留着。"""
    t = (task or "").strip()
    if not t:
        return True
    if _CONT_RE.match(t):
        return True
    return len(t) <= 12 and bool(re.search(r"(继续|接着|下一步|然后呢)", t))


_HUGE_HINTS = re.compile(r"(项目|系统|应用|网站|平台|完整|整套|从零|多个页面|桌面|"
                         r"工程|框架|游戏|小程序|插件|后台|全栈)")
_BUILD_VERBS = re.compile(r"(做|写|开发|搭建|实现|创建|生成|重构|移植|打包|改造)")


def step_budget(task: str, level: str | None = None) -> int:
    """这一轮最多允许调几次工具。

    以前一刀切 16 步。写一个 10 文件的项目，光落盘就 10 步，加上看目录、
    读文件、修错，必然写到一半被硬停 —— 最后一个文件留下半行代码，
    整个页面挂掉，而模型还以为自己干完了（真实发生过）。

    预算给够，同时用「剩余 3 次」的提醒逼它收在干净的地方。
    """
    lv = level or complexity(task)
    t = (task or "").strip()
    if lv == "trivial":
        return 6
    # 「做一个项目/系统/桌面」这类：不管复杂度怎么判，都要给足预算
    if len(t) > 18 and _HUGE_HINTS.search(t) and _BUILD_VERBS.search(t):
        return 60
    if len(t) > 400:
        return 60
    if lv == "complex":
        return 40
    return 16


def plan_hint(level: str) -> str:
    """注入系统提示的一段话 —— 让模型知道这一轮该怎么开场。"""
    if level == "trivial":
        return ("\n### 本轮任务判定：一句话问答\n"
                "直接回答，不要出计划、不要建任务清单、不要调用工具。\n")
    if level == "normal":
        return ("\n### 本轮任务判定：单步活\n"
                "不需要建任务清单。直接做完，做完用 verify_result 验一次，"
                "再用一句话说明你验证了什么。\n")
    return ("\n### 本轮任务判定：多步骤任务\n"
            "按这个顺序走，不许跳：\n"
            "1. **计划**：第一轮回复里用 3 行以内说清「目标 / 不做 / 步骤」，"
            "并立刻调用 plan_write 把步骤写进任务清单（每行一步，3–6 步，每步都要能验证）。\n"
            "   **第 1 步必须是能看见的产出**（一个能打开的页面、一条返回 200 的接口、一个能跑的文件），"
            "不许写成「环境体检」「装依赖」—— 环境缺什么边做边补，补不上就绕过。\n"
            "2. **干活**：从第 1 步开始直接做，不要停下等用户批准。"
            "每完成一步调用 todo_done 标记。\n"
            "3. **验收**：宣布完成之前，必须调用 verify_result 真的验一次"
            "（发布类验链接能不能打开，写文件类验文件在不在、多大，命令类看退出码）。\n"
            "4. **建议**：先一句话说清「做了什么 / 产物在哪 / 怎么验的（状态码或字节数）」，"
            "再给「下一步可以」2–4 条，每条一句、可执行、互不重复。\n")


# ---------------------------------------------------------------------------
# 2. 任务清单（可持久化，跨轮次活着）
# ---------------------------------------------------------------------------
class LoopState:
    """一次任务的生命周期状态。挂在 session 上，刷新页面还在。"""

    def __init__(self, session_id: str | None = None):
        self.session_id = re.sub(r"[^A-Za-z0-9_\-]", "", session_id or "") or "adhoc"
        self.items: list[dict] = []
        self.verified: list[str] = []
        self.load()

    # -- persistence ------------------------------------------------------
    @property
    def _path(self) -> Path:
        return TODO_DIR / f"{self.session_id}.json"

    def load(self) -> None:
        try:
            if self._path.exists():
                data = json.loads(self._path.read_text(encoding="utf-8"))
                items = []
                for x in (data.get("items") or []):
                    # 老版本/手改过的存档可能是纯字符串，别让 .get 把整个任务炸掉
                    if isinstance(x, str):
                        x = {"text": x}
                    if not isinstance(x, dict) or not x.get("text"):
                        continue
                    items.append({"n": x.get("n") or len(items) + 1,
                                  "text": str(x["text"])[:160],
                                  "status": x.get("status") or "todo",
                                  "check": x.get("check") or ""})
                self.items = items[:MAX_TODOS]
                self.verified = data.get("verified", []) or []
        except Exception:
            self.items, self.verified = [], []

    def save(self) -> None:
        try:
            self._path.write_text(json.dumps(
                {"items": self.items, "verified": self.verified,
                 "updated": time.time()}, ensure_ascii=False, indent=2),
                encoding="utf-8")
        except Exception:
            pass

    # -- mutation ---------------------------------------------------------
    def write(self, raw: str) -> list[dict]:
        """接受 "1. xxx\\n2. yyy" 或 "xxx; yyy" 或列表，重新建清单。"""
        lines: list[str] = []
        for ln in str(raw or "").splitlines():
            ln = re.sub(r"^\s*(?:[-*•]|\d+[.、)]|[①-⑩])\s*", "", ln).strip()
            if ln:
                lines.append(ln)
        if not lines and raw:
            lines = [x.strip() for x in re.split(r"[;；]", str(raw)) if x.strip()]
        self.items = [{"n": i + 1, "text": t[:160], "status": "todo", "check": ""}
                      for i, t in enumerate(lines[:MAX_TODOS])]
        self.save()
        return self.items

    def mark(self, key) -> tuple[bool, str]:
        """key 可以是序号、序号字符串、或步骤文字里的关键词。"""
        if not self.items:
            return False, "现在还没有任务清单，先用 plan_write 建一个"
        target = None
        s = str(key).strip()
        if s.isdigit():
            n = int(s)
            target = next((x for x in self.items if x["n"] == n), None)
        if target is None and s:
            low = s.lower()
            target = next((x for x in self.items
                           if low in x["text"].lower() and x["status"] not in DONE), None)
            if target is None:
                target = next((x for x in self.items if low in x["text"].lower()), None)
        if target is None:
            # 没指定就取第一个没做的 —— 模型常常只写 todo_done{step:"done"}
            target = self.first_pending()
        if target is None:
            return False, "清单里没有可标记的步骤"
        target["status"] = "done"
        self.save()
        return True, f"已完成第 {target['n']} 步：{target['text']}"

    def first_pending(self) -> dict | None:
        return next((x for x in self.items if x["status"] not in DONE), None)

    def pending(self) -> list[dict]:
        return [x for x in self.items if x["status"] not in DONE]

    def progress(self) -> str:
        if not self.items:
            return ""
        done = len([x for x in self.items if x["status"] in DONE])
        return f"{done}/{len(self.items)}"

    def as_dict(self) -> dict:
        return {"items": self.items, "verified": self.verified,
                "done": len([x for x in self.items if x["status"] in DONE]),
                "total": len(self.items)}


# ---------------------------------------------------------------------------
# 3. 验收：拦住「没验就宣布完成」
# ---------------------------------------------------------------------------
# (声称, 需要的工具, 人话)
_CLAIMS: list[tuple[re.Pattern, set[str], str]] = [
    (re.compile(r"(已(成功)?发布|发布成功|已经上线|已上线|已推送|已投递)"),
     {"yunyunfa_publish", "http_request"}, "发布"),
    (re.compile(r"(链接(是|为|如下)|访问地址|https?://\S+ 可以)"),
     {"yunyunfa_publish", "http_request", "web_fetch"}, "给链接"),
    (re.compile(r"(已(写入|保存|生成|创建|导出|下载)|文件已(生成|保存|写好)|已存到)"),
     {"write_file"}, "写文件"),
    (re.compile(r"(已(读取|解析|看完|读完)|我读(了|过)这份|文件内容(是|如下))"),
     {"read_document", "read_file"}, "读文件"),
    (re.compile(r"(已(运行|执行)|命令跑完|测试通过|构建成功|exit 0)"),
     {"run_shell"}, "跑命令"),
    (re.compile(r"(能(够)?跑起来|能正常运行|可以正常运行|打开就能用|可以直接用|能正常使用|能用了)"),
     {"check_code", "run_shell", "verify_result"}, "可运行"),
    (re.compile(r"(官网(上)?(写|说|显示)|根据官方文档|文档里(写|说)|我查(了|到))"),
     {"web_fetch", "web_search", "http_request", "yunyunfa_search",
      "yunyunfa_taxonomy"}, "引用网页"),
]
_NEG = re.compile(r"(未|没|没有|无法|不能|尚未|失败|抱歉|遗憾)")


def unsupported_claims(answer: str, ok_tools: set[str] | list[str],
                       wrote_code: bool = False) -> list[str]:
    """回答里出现了完成声明，但背后没有对应的成功工具调用 → 返回这些声明。

    只看最后 1500 字（结论区），避免把中间过程话术算进来。
    """
    if not answer:
        return []
    ok = set(ok_tools or ())
    tail = answer[-1500:]
    gaps: list[str] = []
    for pat, need, label in _CLAIMS:
        for m in pat.finditer(tail):
            head = tail[max(0, m.start() - 8):m.start()]
            if _NEG.search(head):
                continue
            if ok & need:
                continue
            frag = tail[max(0, m.start() - 12):m.end() + 18].replace("\n", " ")
            gaps.append(f"{label}：「…{frag.strip()}…」")
            break
    # 这一轮写过代码文件，却一次检查都没跑过 —— 文件存在不等于能打开
    if wrote_code and not (ok & {"check_code", "run_shell", "verify_result"}):
        claim = re.search(r"(做完了|做好了|搭好|搭出来|完成了|已经可以用|已经能用|搞定了)", tail)
        if claim and not _NEG.search(tail[max(0, claim.start() - 10):claim.start()]):
            gaps.append("验收：这轮写了代码文件，但没跑过检查（check_code），"
                        "别说它能用 —— 先检查，或者如实说还没验")
    return gaps[:3]


def has_suggestion(answer: str) -> bool:
    return bool(re.search(r"(下一步|接下来你?可以|建议(你)?(可以|试试)|要不要我)", answer or ""))


_OK_LINE = re.compile(r"^\s*(?:\d+[.、)]|[-*•]|[①-⑩])\s*(.+)$")


def parse_suggestions(answer: str, limit: int = 4) -> list[str]:
    """从「下一步可以」这一段里抠出条目。"""
    if not answer:
        return []
    idx = -1
    for m in re.finditer(r"(下一步|接下来你?可以|建议你?(?:可以|试试))", answer):
        idx = m.start()
    if idx < 0:
        return []
    out: list[str] = []
    for line in answer[idx:].splitlines()[1:]:
        m = _OK_LINE.match(line)
        if m:
            txt = re.sub(r"[*_`>]+", "", m.group(1)).strip()
            txt = re.sub(r"（.*?）$", "", txt).strip()
            if 3 <= len(txt) <= 90:
                out.append(txt)
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------------------
# 4. 建议：模型没给就由运行时兜底（基于这一轮实际做了什么）
# ---------------------------------------------------------------------------
def suggest_items(task: str, ok_tools: list[str], answer: str = "") -> list[str]:
    got = parse_suggestions(answer)
    if got:
        return got[:4]
    ok = set(ok_tools or ())
    t = (task or "").lower()
    if "yunyunfa_publish" in ok:
        return ["把这条链接配一段推广文案，我直接发出去",
                "换一个城市/行业再发一条，覆盖更多搜索词",
                "看看同行业别人怎么写（yunyunfa_search）"]
    if "write_file" in ok:
        return ["把结果再导出一份 Word/Excel",
                "我通读一遍挑毛病，列出需要改的地方",
                "换一种风格再写一版，你对比着选"]
    if "read_document" in ok:
        return ["把文档要点整理成一页摘要",
                "逐条核对里面的数据，标出可疑项",
                "按这份格式再写一份同类文档"]
    if ok & {"web_fetch", "web_search", "http_request"}:
        return ["把查到的结论整理成一份报告",
                "继续深挖其中最关键的 1 条",
                "照这个结论直接动手做，不再讨论方案"]
    if "run_shell" in ok:
        return ["把这次命令固化成脚本，下次一条命令跑完",
                "加一步自检，出错时自动回滚",
                "把输出结果整理成表格"]
    if any(k in t for k in ("写", "报告", "文案", "文档")):
        return ["再写一版更短的（300 字以内）",
                "把这篇拆成公众号/朋友圈两个版本",
                "先别写，我告诉你几个必须满足的点"]
    return ["继续下一步，按你的判断做",
            "给我两个不同方案对比",
            "把这次的做法存成一个技能，下次直接用"]


# ---------------------------------------------------------------------------
# 5. 真去验（给 verify_result 工具用）
# ---------------------------------------------------------------------------
def verify_target(kind: str, target: str, root: Path | None = None,
                  expect: str = "") -> tuple[bool, str]:
    kind = (kind or "url").lower()
    target = (target or "").strip()
    if not target:
        return False, "target 不能为空"

    if kind in ("url", "link", "http"):
        if not target.startswith(("http://", "https://")):
            return False, "url 必须是 http(s) 完整地址"
        try:
            req = urllib.request.Request(target, headers={
                "User-Agent": UA, "Accept": "text/html,*/*",
                "Accept-Language": "zh-CN,zh;q=0.9", "Accept-Encoding": "identity"})
            with urllib.request.urlopen(req, timeout=20) as r:
                ctype = (r.headers.get("Content-Type") or "").lower()
                raw = r.read(300_000)
                code, final = r.status, r.geturl()
            # 音频 / 图片 / PDF 这类二进制：不解码文本，按状态码 + 体积 + 文件头判定
            if ctype.startswith(("audio/", "image/", "video/", "font/")) or \
                    "application/pdf" in ctype or "octet-stream" in ctype:
                head = raw[:4]
                desc = ("ID3/MP3" if head.startswith(b"ID3") or raw[:2] in (b"\xff\xfb", b"\xff\xf3")
                        else "PNG" if head.startswith(b"\x89PNG")
                        else "JPEG" if head.startswith(b"\xff\xd8")
                        else "PDF" if head.startswith(b"%PDF")
                        else "二进制")
                ok = 200 <= code < 400 and len(raw) > 500
                return ok, (f"HTTP {code} · {len(raw)} 字节 · 类型 {ctype or '?'} · 最终地址 {final}\n"
                            f"文件头：{desc}（{'是可直接播放/打开的文件' if ok else '内容太小，可能不是真的文件'}）")
            body = raw.decode("utf-8", "replace")
            title = re.search(r"(?is)<title[^>]*>(.*?)</title>", body)
            t = re.sub(r"\s+", " ", title.group(1)).strip() if title else ""
            size = len(body)
            ok = 200 <= code < 400
            plain = re.sub(r"(?is)<(script|style).*?</\1>", " ", body)
            plain = re.sub(r"\s+", " ", re.sub(r"(?s)<[^>]+>", " ", plain))
            hook = ""
            expect = (expect or "").strip()
            if expect:
                hit = expect.lower() in plain.lower() or expect in body
                hook = ("\n核对：页面里" + ("找到了" if hit else "没有") + f"「{expect[:40]}」")
                ok = ok and hit
            return ok, (f"HTTP {code} · {size} 字节 · 最终地址 {final}\n"
                        f"标题：{t or '(无)'}\n正文开头：{plain[:160].strip()}" + hook)
        except urllib.error.HTTPError as e:
            return False, f"HTTP {e.code} —— 链接打不开（这不算发布成功）"
        except Exception as e:
            return False, f"打不开：{type(e).__name__}: {e}"

    if kind in ("file", "path"):
        raw = (target or "").strip().strip('"').strip("'")
        try:
            p = Path(raw).expanduser()
            # 验收是只读动作：桌面/下载里的成品也得能验，不能只认工作区
            p = p.resolve() if p.is_absolute() else config.safe_join(root or config.get_workspace(), raw)
        except Exception as e:
            return False, f"路径不合法：{e}"
        if not p.exists():
            return False, f"文件不存在：{target}（说明没真的写成功）"
        if p.is_dir():
            n = len(list(p.iterdir()))
            return True, f"目录存在，{n} 个条目"
        st = p.stat()
        head = ""
        try:
            head = p.read_text(encoding="utf-8", errors="replace")[:160]
        except Exception:
            pass
        return True, f"{p.name} 存在 · {st.st_size} 字节 · 修改于 {time.strftime('%H:%M:%S', time.localtime(st.st_mtime))}\n开头：{head.strip()}"

    if kind in ("text", "contains"):
        return True, "text 类型请把要核对的内容路径传进来，或用 url/file"

    return False, f"不认识的 kind: {kind}（可用 url / file）"
