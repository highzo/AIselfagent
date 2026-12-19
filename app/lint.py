"""写完文件顺手验一下：语法对不对、是不是只写了一半、HTML 引的资源在不在。

为什么需要这个：智能体写文件时只要 write_file 返回成功就算「做完了」，
但工具调用预算到顶会把最后一段截断（历史上真的发生过：app.js 停在一行
`rec.el.style.zIndex =` 上就结束了，整个页面一片死）。文件存在 ≠ 文件能用。

这里的原则：
- 有 node 就让 node --check，最准；
- 没有 node 也不能不检查 —— 用括号/引号配平 + 结尾截断判断兜底，
  能抓住「写了一半」这个最要命的情况；
- HTML 额外核对 <script src> / <link href> 指向的文件是否真的存在，
  这是多文件项目最常见的翻车点（写了 7 个 js，入口只引了 1 个）。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

MAX_REPORT = 6          # 最多报几条，别把上下文塞满

_JS_EXT = {".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx"}
_PY_EXT = {".py"}
_JSON_EXT = {".json"}
_CSS_EXT = {".css", ".scss", ".less"}
_HTML_EXT = {".html", ".htm"}
_VUE_EXT = {".vue", ".nvue"}

# 模板里的空元素：合法自闭合，不参与配平
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input",
         "link", "meta", "param", "source", "track", "wbr"}

# 一行代码以这些结尾，几乎一定是被截断了（正常的表达式不会停在这儿）
_DANGLING = ("=", "+", "-", "*", "/", "%", ",", ".", "&&", "||", "??",
             "=>", ":", "?", "(", "[", "{", "\\", "and", "or")


def _node() -> str | None:
    """找一个能用的 node。没有就返回 None，别硬撑。"""
    for name in ("node", "node.exe"):
        p = shutil.which(name)
        if p:
            return p
    here = Path(__file__).resolve().parent.parent
    for rel in ("runtime/node/node.exe", "runtime/node/bin/node"):
        c = here / rel
        if c.exists():
            return str(c)
    return None


# ---------------------------------------------------------------------------
# 括号 / 引号配平：跳过字符串、注释、正则字面量
# ---------------------------------------------------------------------------
_PAIRS = {"}": "{", "]": "[", ")": "("}


def _balance(src: str) -> tuple[list[str], str | None]:
    """返回 (未闭合的栈, 错误说明)。能跳过 ' " ` 模板串、// 与 /* */ 注释。"""
    stack: list[str] = []
    i, n = 0, len(src)
    prev_sig = ""              # 上一个有意义的字符，用来判断 / 是不是正则
    while i < n:
        c = src[i]
        # 行注释
        if c == "/" and i + 1 < n and src[i + 1] == "/":
            j = src.find("\n", i)
            i = n if j < 0 else j
            continue
        # 块注释
        if c == "/" and i + 1 < n and src[i + 1] == "*":
            j = src.find("*/", i + 2)
            if j < 0:
                return stack, "块注释 /* 没有闭合"
            i = j + 2
            continue
        # 字符串 / 模板串
        if c in ("'", '"', "`"):
            q = c
            i += 1
            closed = False
            while i < n:
                ch = src[i]
                if ch == "\\":
                    i += 2
                    continue
                if ch == q:
                    closed = True
                    i += 1
                    break
                if ch == "\n" and q != "`":
                    break          # 单双引号不能跨行，这句就是断的
                i += 1
            if not closed:
                return stack, f"字符串 {q} 没有闭合（大概写到这里就断了）"
            prev_sig = q
            continue
        # 正则字面量：前一个有效字符决定它是除号还是正则开头
        if c == "/" and (prev_sig in ("", "(", ",", "=", ":", "[", "!", "&", "|",
                                      "?", "{", "}", ";", "+", "-", "*", "%")):
            i += 1
            in_class = False
            closed = False
            while i < n:
                ch = src[i]
                if ch == "\\":
                    i += 2
                    continue
                if ch == "[":
                    in_class = True
                elif ch == "]":
                    in_class = False
                elif ch == "/" and not in_class:
                    closed = True
                    i += 1
                    break
                elif ch == "\n":
                    break
                i += 1
            if not closed:
                return stack, "正则字面量没有闭合"
            while i < n and src[i] in "gimsuyd":
                i += 1
            prev_sig = "/"
            continue
        if c in "{[(":
            stack.append(c)
        elif c in "}])":
            if not stack:
                line = src.count("\n", 0, i) + 1
                return stack, f"第 {line} 行多了一个 {c}"
            if stack[-1] != _PAIRS[c]:
                line = src.count("\n", 0, i) + 1
                return stack, f"第 {line} 行的 {c} 对不上（前面是 {stack[-1]}）"
            stack.pop()
        if not c.isspace():
            prev_sig = c
        i += 1
    return stack, None


def _tail_looks_cut(src: str) -> str | None:
    """文件结尾停在一个明显没写完的符号上 → 认为被截断。"""
    body = src.rstrip()
    if not body:
        return "内容为空"
    tail = body[-40:]
    for tok in _DANGLING:
        if tail.endswith(tok):
            # `x =` 里的 = 是断的；但 `i++` 不是。单独排除几个正常结尾
            if tok in ("+", "-") and re.search(r"\+\+|--$", tail):
                return None
            return f"结尾停在 `{tok}` 上，看起来没写完（最后一行：{body.splitlines()[-1][:60]}）"
    return None


def _check_js(path: Path, src: str) -> tuple[list[str], list[str]]:
    errs: list[str] = []
    notes: list[str] = []
    node = _node()
    if node:
        try:
            r = subprocess.run([node, "--check", str(path)], capture_output=True,
                               text=True, timeout=12, encoding="utf-8", errors="replace")
            if r.returncode != 0:
                msg = (r.stderr or r.stdout or "").strip().splitlines()
                # node 的报错前几行最有信息量
                brief = " | ".join(x.strip() for x in msg[:3] if x.strip())
                errs.append(f"node --check 不通过：{brief[:300]}")
                return errs, notes
            notes.append("node --check 通过")
        except (subprocess.SubprocessError, OSError):
            notes.append("node 跑不起来，改用括号配平检查")
    stack, bad = _balance(src)
    if bad:
        errs.append(bad)
    elif stack:
        errs.append(f"有 {len(stack)} 个括号没闭合（{' '.join(stack[-6:])}）")
    cut = _tail_looks_cut(src)
    if cut:
        errs.append(cut)
    return errs, notes


def _check_py(path: Path, src: str) -> tuple[list[str], list[str]]:
    try:
        compile(src, str(path), "exec")
        return [], ["python 语法通过"]
    except SyntaxError as e:
        return [f"Python 语法错：第 {e.lineno} 行 {e.msg}"], []
    except ValueError as e:
        return [f"Python 源码有问题：{e}"], []


def _check_json(path: Path, src: str) -> tuple[list[str], list[str]]:
    try:
        json.loads(src)
        return [], ["JSON 解析通过"]
    except json.JSONDecodeError as e:
        return [f"JSON 解析失败：第 {e.lineno} 行第 {e.colno} 列 {e.msg}"], []


def _check_css(path: Path, src: str) -> tuple[list[str], list[str]]:
    errs: list[str] = []
    depth = 0
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c == "/" and i + 1 < n and src[i + 1] == "*":
            j = src.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if c in ("'", '"'):
            q = c
            i += 1
            while i < n and src[i] != q:
                i += 2 if src[i] == "\\" else 1
            i += 1
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth < 0:
                return [f"第 {src.count(chr(10), 0, i) + 1} 行多了一个 }}"], []
        i += 1
    if depth > 0:
        errs.append(f"还有 {depth} 个 {{ 没闭合（样式可能写了一半）")
    return errs, [] if not errs else []


_REF = re.compile(r"""(?:src|href)\s*=\s*["']([^"'>]+)["']""", re.I)


def _check_html(path: Path, src: str) -> tuple[list[str], list[str]]:
    """核对页面引的 js/css/图片是不是真的在旁边。多文件项目最容易漏这步。"""
    errs: list[str] = []
    notes: list[str] = []
    missing: list[str] = []
    seen: list[str] = []
    for ref in _REF.findall(src):
        if re.match(r"^(https?:|//|data:|mailto:|#|javascript:|\?)", ref, re.I):
            continue
        clean = ref.split("?")[0].split("#")[0].strip()
        if not clean:
            continue
        seen.append(clean)
        target = (path.parent / clean).resolve()
        if not target.exists():
            missing.append(clean)
    if missing:
        errs.append("页面引用了不存在的文件：" + "、".join(missing[:5])
                    + "（要么漏写，要么路径错了）")
    else:
        notes.append(f"页面引用的 {len(seen)} 个本地资源都存在")

    # 反向检查：目录里躺着一堆 js，入口只引了一个 —— 几乎肯定是漏引
    ref_local = {(path.parent / r.split("?")[0]).resolve()
                 for r in seen if r.lower().endswith((".js", ".mjs"))}
    if len(ref_local) <= 1:
        on_disk = [p for p in path.parent.rglob("*.js")
                   if not p.name.startswith(".") and "node_modules" not in p.parts]
        leftover = [p for p in on_disk if p.resolve() not in ref_local]
        if len(leftover) >= 2:
            names = "、".join(str(p.relative_to(path.parent)) for p in leftover[:6])
            notes.append(f"注意：目录里有 {len(leftover)} 个 js 没被这个页面引用（{names}）"
                         f"，入口可能漏了 <script>")
    stack, bad = _balance(src)
    if bad:
        errs.append(f"标签结构可疑：{bad}")
    return errs, notes


# ---------------------------------------------------------------------------
# Vue 单文件组件
#
# 为什么单独写：`.vue` 以前落进 else 分支，只检查「结尾有没有停在半个符号上」，
# 于是模板标签不配平、script 语法错、引用了不存在的组件路径、模板里用了样式里
# 根本不存在的 class —— 全都当通过。子智能体交回来的页面就是靠这个漏洞一路
# 绿灯到用户手上，打开一片空白。
# ---------------------------------------------------------------------------

_IMPORT = re.compile(r"""(?:from\s*|import\s*\(\s*|import\s+)(['"])(\.{1,2}/[^'"]+)\1""")
_CSS_CLASS = re.compile(r"\.([A-Za-z_][A-Za-z0-9_-]*)")
_STATIC_CLASS = re.compile(r"""(?<![:\w-])class\s*=\s*(['"])(.*?)\1""", re.S)
_HEAVY = {"node_modules", "dist", "release", "unpackage", ".git", "__pycache__"}


def _scan_tags(src: str):
    """按出现顺序吐出 (标签名, 是否闭合, 是否自闭合, 位置)。跳过注释和属性引号。"""
    out: list[tuple] = []
    i, n = 0, len(src)
    while i < n:
        if src[i] != "<":
            i += 1
            continue
        if src.startswith("<!--", i):
            j = src.find("-->", i + 4)
            i = n if j < 0 else j + 3
            continue
        if src.startswith("<!", i):                  # <!doctype> 之类
            j = src.find(">", i)
            i = n if j < 0 else j + 1
            continue
        closing = src.startswith("</", i)
        j = i + (2 if closing else 1)
        k = j
        while k < n and (src[k].isalnum() or src[k] in "-_:."):
            k += 1
        name = src[j:k].lower()
        if not name or not (name[0].isalpha() or name[0] == "_"):
            i += 1
            continue
        q = ""
        m = k
        while m < n:
            ch = src[m]
            if q:
                if ch == "\\":
                    m += 2
                    continue
                if ch == q:
                    q = ""
            elif ch in "\"'":
                q = ch
            elif ch == ">":
                break
            m += 1
        if m >= n:
            return out, (name, closing, i)           # 这个标签本身就没写完
        out.append((name, closing, src[k:m].rstrip().endswith("/"), i))
        i = m + 1
    return out, None


def _check_template(src: str) -> tuple[list[str], list[str]]:
    errs: list[str] = []
    tags, broken = _scan_tags(src)
    if broken:
        name, _closing, pos = broken
        errs.append(f"第 {src.count(chr(10), 0, pos) + 1} 行的 <{name}> 没写完"
                    "（属性里的引号大概没闭合）")
        return errs, []
    stack: list[tuple[str, int]] = []
    for name, closing, selfclose, pos in tags:
        if selfclose or name in _VOID:
            continue
        if not closing:
            stack.append((name, pos))
            continue
        if not stack:
            errs.append(f"第 {src.count(chr(10), 0, pos) + 1} 行多了一个 </{name}>")
            return errs, []
        if stack[-1][0] != name:
            line = src.count("\n", 0, pos) + 1
            errs.append(f"第 {line} 行的 </{name}> 对不上，它前面是 <{stack[-1][0]}>"
                        f"（第 {src.count(chr(10), 0, stack[-1][1]) + 1} 行开的）")
            return errs, []
        stack.pop()
    if stack:
        name, pos = stack[0]
        errs.append(f"<{name}>（第 {src.count(chr(10), 0, pos) + 1} 行）没有闭合，"
                    f"模板尾部大概被截断了")
    return errs, []


def _split_blocks(src: str) -> dict:
    """切出顶层的 template / script / style 三块，返回 {name: (attrs, body, closed)}。"""
    blocks: dict = {}
    i, n = 0, len(src)
    start = re.compile(r"<(template|script|style)\b", re.I)
    while i < n:
        m = start.search(src, i)
        if not m:
            break
        name = m.group(1).lower()
        if name in blocks:                       # 同名的第二块不要
            i = m.end()
            continue
        k = src.find(">", m.end())
        if k < 0:
            blocks[name] = (src[m.end():], "", False)
            break
        attrs = src[m.end():k]
        if name != "template":
            end = re.compile(r"</%s\s*>" % name, re.I).search(src, k)
            if not end:
                blocks[name] = (attrs, src[k + 1:], False)
                break
            blocks[name] = (attrs, src[k + 1:end.start()], True)
            i = end.end()
            continue
        # template 会嵌套（v-if / v-slot 都用它），要按深度配平
        depth, pos, body_end = 1, k + 1, None
        pat = re.compile(r"<(/?)template\b", re.I)
        while True:
            mm = pat.search(src, pos)
            if not mm:
                break
            if mm.group(1):
                depth -= 1
                if depth == 0:
                    body_end = mm.start()
                    nxt = src.find(">", mm.end())
                    i = n if nxt < 0 else nxt + 1
                    break
            else:
                depth += 1
            pos = mm.end()
        if body_end is None:
            blocks[name] = (attrs, src[k + 1:], False)
            break
        blocks[name] = (attrs, src[k + 1:body_end], True)
    return blocks


def _check_script_block(body: str, notes: list[str]) -> list[str]:
    """把 <script> 抠出来当 ESM 语法检查。node --check 不解析 import，只看语法。"""
    node = _node()
    if node:
        import tempfile
        tmp = ""
        try:
            with tempfile.NamedTemporaryFile("w", suffix=".mjs", delete=False,
                                             encoding="utf-8") as f:
                f.write(body)
                tmp = f.name
            r = subprocess.run([node, "--check", tmp], capture_output=True, text=True,
                               timeout=15, encoding="utf-8", errors="replace")
            if r.returncode != 0:
                msg = (r.stderr or r.stdout or "").strip().splitlines()
                # node 的报错长这样：
                #   C:\...\tmpamrzae7a.mjs:4
                #   const a = {
                #             ^
                #   SyntaxError: Unexpected end of file
                # 光取前几行只剩临时文件路径，一句有用的都没有。所以要挑出
                # 「XxxError:」那行，并把临时路径换成 <script>。
                err_line = next((x.strip() for x in msg
                                 if re.search(r"\b\w*Error\b\s*:", x)), "")
                where = next((x.strip() for x in msg
                              if re.search(r":\d+$", x.strip())), "")
                if where:
                    where = "<script> 第 " + where.rsplit(":", 1)[-1] + " 行"
                brief = "；".join(x for x in (where, err_line) if x)
                return [f"<script> 语法不通过：{brief[:300] or '（node 没给出可读的错误）'}"]
            notes.append("<script> 语法通过")
            return []
        except (subprocess.SubprocessError, OSError):
            pass
        finally:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
    stack, bad = _balance(body)
    if bad:
        return [f"<script> 里 {bad}"]
    if stack:
        return [f"<script> 里有 {len(stack)} 个括号没闭合（{' '.join(stack[-4:])}）"]
    return []


def _check_imports(path: Path, body: str) -> list[str]:
    miss = []
    for _q, rel in _IMPORT.findall(body):
        target = (path.parent / rel.split("?")[0]).resolve()
        cands = [target] + [Path(str(target) + s) for s in (".js", ".vue", ".ts", ".json")] \
            + [target / "index.js", target / "index.vue"]
        if not any(c.exists() for c in cands):
            miss.append(rel)
    if not miss:
        return []
    return [f"import 的路径不存在：{'、'.join(miss[:4])}（组件/模块漏写或路径错了）"]


def _project_root(p: Path) -> Path:
    cur = p.parent
    for _ in range(6):
        if (cur / "package.json").exists() or (cur / "src").is_dir():
            return cur
        if cur.parent == cur:
            break
        cur = cur.parent
    return p.parent


def _check_classes(path: Path, template: str, style_body: str,
                   notes: list[str]) -> list[str]:
    """模板里写的 class，样式里到底有没有。

    这是「AI 写的页面看着像那么回事、其实全是自己编的类名」的唯一机械检测手段。
    只查静态 class="..."（:class 绑定是运行时算的，查不准就不查），
    并且把整个项目的 css 都当白名单 —— 宁可漏报，不要误伤。
    """
    used = set()
    for _q, val in _STATIC_CLASS.findall(template):
        if "{" in val or "}" in val:
            continue
        for c in val.split():
            if re.match(r"^[A-Za-z_][A-Za-z0-9_-]*$", c):
                used.add(c)
    if not used:
        return []
    pool = style_body or ""
    files = 0
    for p in _project_root(path).rglob("*.css"):
        if any(x in p.parts for x in _HEAVY):
            continue
        try:
            pool += "\n" + p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        files += 1
        if files >= 30:
            break
    if not pool.strip():
        notes.append("项目里没找到样式文件，跳过 class 检查")
        return []
    defined = set(_CSS_CLASS.findall(pool))
    missing = sorted(c for c in used if c not in defined)
    if not missing:
        notes.append(f"模板用的 {len(used)} 个 class 在样式里都有定义")
        return []
    shown = "、".join(missing[:8]) + ("…" if len(missing) > 8 else "")
    return [f"模板用了样式里没定义的 class（{len(missing)} 个）：{shown}"
            " —— 要么去样式里补上，要么换成已有的 class"]


# ---------------------------------------------------------------------------
# 模板里绑定的事件处理函数，script setup 里到底有没有
#
# 为什么会漏：语法合法、class 合法、模板配平 —— 这些都过了，但
# `@click="pickAvatar"` 里那个函数压根没写。点下去就是 `undefined is not a function`。
# 生成式写代码最常漏的就是这一处：模板先加上了，函数忘了补。
# ---------------------------------------------------------------------------
_SETUP_DEF = re.compile(
    r"(?:^|\n)\s*(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*[=:]"
    r"|(?:^|\n)\s*(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\("
    r"|(?:^|\n)\s*(?:const|let)\s+([A-Za-z_$][\w$]*)\s*$",
    re.M,
)
_IMPORT_ANY = re.compile(r"import\s+([^;]+?)\s+from\s+['\"]", re.S)
_EVT_BIND = re.compile(r"""(?:@|v-on:)([A-Za-z][\w:.-]*)\s*=\s*(['"])(.*?)\2""", re.S)
_HEAD_IDENT = re.compile(r"^\s*([A-Za-z_$][\w$]*)")


def _script_names(body: str) -> set[str]:
    names: set[str] = set()
    for m in _SETUP_DEF.finditer(body):
        for g in m.groups():
            if g:
                names.add(g)
    for chunk in _IMPORT_ANY.findall(body):
        chunk = chunk.strip()
        for part in re.split(r"[{},]|\s+as\s+", chunk):
            p = part.strip().split(" as ")[-1].strip()
            if re.match(r"^[A-Za-z_$][\w$]*$", p) and p not in ("as",):
                names.add(p)
    return names


def _check_handlers(template: str, script_body: str, notes: list[str]) -> list[str]:
    if not script_body.strip():
        return []
    defined = _script_names(script_body)
    if not defined:
        return []
    missing: list[str] = []
    for _evt, _q, expr in _EVT_BIND.findall(template):
        e = (expr or "").strip()
        if not e or e.startswith("$") or "=>" in e:
            continue
        m = _HEAD_IDENT.match(e)
        if not m:
            continue
        name = m.group(1)
        # `busy = true` 这种赋值的第一段是变量，不是方法；变量也在 defined 里，
        # 所以不用特意区分 —— 只要它根本没被声明，就一定有问题。
        if name not in defined and name not in ("true", "false", "null", "undefined"):
            if name not in missing:
                missing.append(name)
    if not missing:
        notes.append(f"模板里 {len(_EVT_BIND.findall(template))} 处事件绑定都有对应函数")
        return []
    return [f"模板里绑定了 {len(missing)} 个没定义的处理函数：{'、'.join(missing[:6])}"
            " —— `<script setup>` 里找不到它们，点下去就是 undefined"]


def _check_vue(path: Path, src: str) -> tuple[list[str], list[str]]:
    errs: list[str] = []
    notes: list[str] = []
    blocks = _split_blocks(src)
    if "template" not in blocks:
        errs.append("没有 <template> 块 —— 这个页面打开会是空白")
    else:
        _a, tpl, closed = blocks["template"]
        if not closed:
            errs.append("<template> 没有闭合（文件大概写了一半）")
        else:
            e, _ = _check_template(tpl)
            errs += e
    if "script" in blocks:
        _a, body, closed = blocks["script"]
        if not closed:
            errs.append("<script> 没有闭合")
        else:
            errs += _check_script_block(body, notes)
            errs += _check_imports(path, body)
    else:
        notes.append("没有 <script> 块（纯展示页面，正常）")
    if "style" in blocks:
        _a, body, closed = blocks["style"]
        if not closed:
            errs.append("<style> 没有闭合")
        else:
            e, _ = _check_css(path, body)
            errs += ["样式块" + x for x in e]
    if "template" in blocks:
        style_body = blocks["style"][1] if "style" in blocks else ""
        errs += _check_classes(path, blocks["template"][1], style_body, notes)
    if "template" in blocks and "script" in blocks and blocks["script"][2]:
        errs += _check_handlers(blocks["template"][1], blocks["script"][1], notes)
    return errs, notes


def check(path: str | Path, content: str | None = None) -> dict:
    """给刚写完（或即将写完）的文件做体检。

    content 不传就读磁盘，适合事后检查；传了就以传入内容为准。
    """
    p = Path(path)
    ext = p.suffix.lower()
    if content is None:
        try:
            content = p.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            return {"ok": False, "kind": ext.lstrip("."), "summary": f"读不出文件：{e}",
                    "errors": [str(e)], "notes": []}

    errs: list[str] = []
    notes: list[str] = []
    kind = ext.lstrip(".") or "text"
    if ext in _JS_EXT:
        errs, notes = _check_js(p, content)
    elif ext in _PY_EXT:
        errs, notes = _check_py(p, content)
    elif ext in _JSON_EXT:
        errs, notes = _check_json(p, content)
    elif ext in _CSS_EXT:
        errs, notes = _check_css(p, content)
    elif ext in _HTML_EXT:
        errs, notes = _check_html(p, content)
    elif ext in _VUE_EXT:
        errs, notes = _check_vue(p, content)
    else:
        cut = _tail_looks_cut(content)
        if cut:
            errs.append(cut)

    errs = errs[:MAX_REPORT]
    ok = not errs
    if ok:
        summary = "；".join(notes) if notes else "文件完整"
    else:
        summary = errs[0]
    return {"ok": ok, "kind": kind, "summary": summary,
            "errors": errs, "notes": notes, "bytes": len(content.encode("utf-8"))}


def project(workdir: str | Path) -> dict:
    """把整个目录扫一遍：语法、被截断的文件、入口引用缺失。

    智能体宣布「项目做完了」之前应该调一次这个。
    """
    root = Path(workdir)
    if not root.exists():
        return {"ok": False, "checked": 0, "bad": [], "summary": f"目录不存在：{root}"}
    checked = 0
    bad: list[dict] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        if any(part.startswith(".") or part in ("node_modules", "__pycache__")
               for part in p.parts):
            continue
        ext = p.suffix.lower()
        if ext not in (_JS_EXT | _PY_EXT | _JSON_EXT | _CSS_EXT | _HTML_EXT | _VUE_EXT):
            continue
        checked += 1
        r = check(p)
        if not r["ok"]:
            bad.append({"file": str(p.relative_to(root)), "errors": r["errors"]})
    head = "全部通过" if not bad else f"{len(bad)} 个文件有问题"
    return {"ok": not bad, "checked": checked, "bad": bad[:12],
            "summary": f"检查了 {checked} 个文件，{head}"}


def format_report(r: dict) -> str:
    """把 check() 的结果写成模型看得懂的一段话。"""
    if r.get("ok"):
        tail = f"（{r['bytes']} 字节）" if r.get("bytes") else ""
        extra = [n for n in (r.get("notes") or [])
                 if n.startswith("注意") and n not in r["summary"]]
        out = f"文件检查通过：{r['summary']}{tail}"
        return out + ("\n" + "\n".join(extra) if extra else "")
    lines = ["文件检查没通过：" if len(r.get("errors") or []) == 1
             else "文件检查没通过："]
    lines += [f"- {e}" for e in r.get("errors") or []]
    lines.append("先把它修好再往下走，不要当作已完成。")
    return "\n".join(lines)


def format_project(r: dict) -> str:
    if r.get("ok"):
        return f"项目检查通过：{r.get('summary')}"
    lines = [f"项目检查：{r.get('summary')}"]
    for item in r.get("bad") or []:
        lines.append(f"- {item['file']}：{'；'.join(item['errors'][:2])}")
    lines.append("这些要先修，否则打开就是坏的。")
    return "\n".join(lines)
