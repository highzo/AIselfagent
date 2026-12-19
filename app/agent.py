"""Agent runtime: tool execution, system prompt, tool-calling loop."""
from __future__ import annotations

import base64
import html
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Iterator

from . import (aihub, bridges, browser, config, connections, docbuild, docs, dualbrowser,
               embody, experts, facts, hardware, hub, i18n, lint, loop, mailer, mcp, media,
               memory, music, novel, officedoc, oracle, portable, providers, robot, scenes,
               shellrun, skills, soul, subagent, yunyunfa)
from . import advisor, compact, experience

MAX_STEPS = 16          # 网页任务常常要「查官网 → 找文档 → 试接口 → 改参数」
MAX_NUDGE = 2           # 允许把「没查就提问」打回去的次数
TOOL_OUTPUT_LIMIT = 8000
SHELL_TIMEOUT = 60

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")

# 访问本机服务用的 opener：显式不走代理。
# 系统代理（Clash / 公司网关）会把 127.0.0.1 也当上游，回 502。
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# how much authority each tool needs; the composer's 权限 selector sets the ceiling
LEVEL_RANK = {"read": 0, "write": 1, "full": 2}
TOOL_LEVEL = {
    "list_dir": "read", "read_file": "read", "search_files": "read",
    "read_document": "read", "doc_view": "read", "web_fetch": "read", "web_search": "read",
    "browser_open": "read", "browser_use": "read",
    "yunyunfa_search": "read", "yunyunfa_taxonomy": "read", "skill_use": "read",
    "mcp": "write", "task": "write", "check_code": "read",
    "ask_agent": "write",
    "memory_save": "read", "memory_search": "read",
    "soul": "read", "facts": "write", "robot": "write",
    "plan_write": "read", "todo_done": "read", "verify_result": "read",
    "expert_review": "read",
    "wait": "read",
    "app_store": "read", "song_studio": "read", "music_finder": "read",
    "novel_studio": "read",
    "image_gen": "read", "video_gen": "read",
    "oracle": "read", "mailer": "read", "service_open": "read",
    "write_file": "write", "doc_edit": "write", "doc_create": "write",
    "edit_file": "write",
    "yunyunfa_publish": "write", "app_publish": "write",
    "mail_setup": "write", "mail_send": "write",
    "run_shell": "full", "http_request": "full",
    # 鼠标键盘是真动用户电脑：误点一下可能就是删文件、发消息。所以要完全授权才给
    "desktop": "full",
}
# 这些工具代表「真的去查过了」
WEB_TOOLS = {"web_fetch", "web_search", "http_request", "browser_open", "browser_use",
             "yunyunfa_search", "yunyunfa_taxonomy", "yunyunfa_publish",
             "app_store", "app_publish", "song_studio", "music_finder", "novel_studio",
             "oracle", "mailer", "mail_setup", "mail_send", "service_open",
             "image_gen", "video_gen"}
PERMISSION_LABELS = {"read": "只读", "write": "可改文件", "full": "完全授权"}

# 这些参数缺了就没法执行 —— 直接挡回来，别让模型拿着空参数反复空转
REQUIRED_ARGS = {
    # 带 job 是「查后台任务」，这时候不需要 command
    "run_shell": ("command", "cmd", "script", "job"),
    "read_file": ("path",), "read_document": ("path",),
    "doc_view": ("path", "file"), "doc_edit": ("path", "file", "edits"),
    "doc_create": ("path",),
    "write_file": ("path", "content"), "check_code": ("path",),
    "edit_file": ("path",),
    "expert_review": ("task", "topic", "plan"),
    "web_fetch": ("url", "link"), "browser_open": ("url", "link"),
    "browser_use": ("action",),
    "web_search": ("query", "q"), "http_request": ("url",),
    "search_files": ("query", "q"),
    "yunyunfa_publish": ("content",), "plan_write": ("steps",),
    "todo_done": ("step", "index", "item"),
    "verify_result": ("target", "url", "path"),
    "skill_use": ("id",), "mcp": ("action",),
    "task": ("task", "tasks", "goal", "prompt"),
    "ask_agent": ("action", "bridge", "prompt", "task", "timeout", "agent", "name", "target"),
    "service_open": ("service",),
    "song_studio": ("action",),
    "novel_studio": ("action",),
    "image_gen": ("prompt", "q", "description", "描述"),
    "video_gen": ("action", "prompt", "q", "description"),
    "music_finder": ("action",),
    "oracle": ("action",),
    "mailer": ("action",),
    "mail_setup": ("action",),
    "mail_send": ("action",),
}

_BLOCKED = [
    "rm -rf /", "rm -rf c:", "format ", "del /s", "del /f", "rd /s", "rmdir /s",
    "shutdown", "reboot", "diskpart", "mkfs", "reg delete", "bcdedit",
    ":(){", "fork bomb", "taskkill /f /im",
    # Linux / 板子上同样致命的写法（避免把系统或用户目录整个删掉）
    "rm -rf ~", "rm -rf /*", "rm -rf $home", "sudo rm -rf", "chmod -r 777 /",
    "dd if=/dev/zero of=/dev/", "> /dev/sda", "mv /* /dev/null",
]

# 用命令行「抓网页 / 下单个文件」才拦。别拿 URL 一刀切：
# `git clone https://…`、`pip install -i https://mirrors.aliyun.com/…` 都带 URL，
# 但那是装工具的正路，一起拦掉模型就只能空转。
_FETCH_CMD = re.compile(
    r"\bcurl\b|\bwget\b|\biwr\b|invoke-webrequest|invoke-restmethod|"
    r"start-bitstransfer|certutil\s+-urlcache|bitsadmin|"
    r"\burllib\b|requests\.(get|post)|http\.client|"
    r"downloadstring|downloadfile|net\.webclient|webclient\.|"
    r"fetch\s*\(\s*[\"']https?:"
)

# 模型写工具参数时经常换名字（cmd / script / text…）。这里统一收口，
# 免得参数名差一个字就变成「执行了一条空命令，返回 exit 0」这种假成功。
ARG_ALIASES = {
    "run_shell": {"command": ("cmd", "script", "shell", "line", "命令"),
                  "job": ("job_id", "task_id", "jid"), "background": ("bg", "async", "后台"),
                  "timeout": ("secs", "timeout_sec")},
    "write_file": {"path": ("file", "filename", "target"), "content": ("text", "body", "data")},
    "edit_file": {"path": ("file", "filename", "name", "target"),
                  "edits": ("changes", "ops", "patches", "replacements"),
                  "find": ("old", "old_string", "search", "from"),
                  "replace": ("new", "new_string", "to", "with")},
    "check_code": {"path": ("file", "filename", "dir", "target", "path_or_dir")},
    "read_file": {"path": ("file", "filename", "name")},
    "read_document": {"path": ("file", "filename", "name")},
    "doc_view": {"path": ("file", "filename", "name")},
    "doc_edit": {"path": ("file", "filename", "name"), "edits": ("changes", "ops", "patches")},
    "doc_create": {"path": ("file", "filename", "name", "output"),
                   "sheets": ("sheet", "tables"), "blocks": ("content", "body", "paragraphs"),
                   "slides": ("pages",), "markdown": ("md",), "rows": ("data", "items")},
    "list_dir": {"path": ("dir", "folder", "path_or_dir")},
    "web_fetch": {"url": ("link", "href", "address")},
    "browser_open": {"url": ("link", "href", "address")},
    "browser_use": {"action": ("act", "do", "op", "cmd"), "url": ("link", "href", "address"),
                    "text": ("value", "content", "input", "keyword"),
                    "selector": ("sel", "css", "element"), "key": ("keys", "按键")},
    "web_search": {"query": ("q", "kw", "keyword")},
    "facts": {"action": ("act", "do", "op", "cmd"), "kind": ("type", "category", "类别"),
              "title": ("name", "label", "标题"), "value": ("what", "text", "content", "内容"),
              "id": ("fid", "fact_id", "编号")},
    "soul": {"action": ("act", "do", "op", "cmd"), "what": ("text", "content", "memory", "note"),
             "topic": ("category", "type", "类别"), "who": ("scope", "visible", "audience"),
             "key": ("trait", "item", "项"), "name": ("new_name", "名字"),
             "incoming": ("message", "msg", "对方说")},
    "task": {"task": ("goal", "prompt", "job", "instruction", "做什么"),
             "role": ("as", "persona", "角色"), "context": ("ctx", "background", "背景"),
             "tasks": ("jobs", "list", "parallel")},
    "mcp": {"action": ("act", "op", "do", "sub"),
            "server": ("server_id", "srv", "serverName", "target"),
            "tool": ("tool_name", "toolName", "fn", "method"),
            "arguments": ("args", "params", "input", "payload"),
            "command": ("cmd", "start", "run"),
            "url": ("endpoint", "address")},
}


def _unwrap_args(args: dict) -> dict:
    """模型常把参数多包一层：{"args": {"command": "dir"}} / {"arguments": {...}}。
    不拆开就会变成「参数缺失」——它明明给了，只是套了个壳。"""
    for _ in range(2):
        if len(args) != 1:
            break
        key, val = next(iter(args.items()))
        if isinstance(val, dict) and key.lower() in (
                "args", "arguments", "params", "parameters", "input", "payload"):
            args = val
            continue
        if isinstance(val, str) and val.strip().startswith("{"):
            try:
                inner = json.loads(val)
            except Exception:
                break
            if isinstance(inner, dict):
                args = inner
                continue
        break
    return args


def _normalize_args(name: str, args: dict) -> dict:
    args = _unwrap_args(args)
    aliases = ARG_ALIASES.get(name)
    if not aliases:
        return args
    out = dict(args)
    for key, alts in aliases.items():
        if str(out.get(key) or "").strip():
            continue
        for alt in alts:
            val = out.get(alt)
            if isinstance(val, (str, int, float)) and str(val).strip():
                out[key] = val
                break
    return out


TOOL_SPECS = [
    ("wait", "原地等待几十秒再继续（长任务专用）。做歌、做视频、写长篇、装依赖都要好几分钟，"
             "提交完先 wait(60~120) 再查一次，不要连着刷查询接口——刷不会更快，只会撞限流",
     {"seconds": "等多少秒，30–300，默认 60", "reason": "可选，在等什么，会显示给用户看"}),
    ("desktop", "操作这台电脑的桌面：截屏看屏幕、点鼠标、打键盘、开关窗口。"
                "微信、剪映、记事本、系统设置这类「没有接口、只能点」的软件全靠它。"
                "Windows / Linux / macOS 都能用（Linux 需要 xdotool，缺了会在结果里告诉你装什么）。"
                "action=shot 先看一眼（会把屏幕图给你）；action=click 可以给坐标，"
                "也可以只给 target（用一句话描述要点的东西，自动定位）；"
                "type 打中文没问题；key 按组合键（如 ctrl+s）；open 打开程序；"
                "activate 切窗口；windows 列出所有窗口",
     {"action": "shot / click / dclick / rclick / move / type / key / scroll / drag / "
                "open / activate / windows / locate / wait",
      "target": "可选。用一句话描述要操作的元素，如「右上角写着导出的蓝色按钮」。"
                "给了它就不用给 x/y，会自动看图定位（定位结果会告诉你落在哪）",
      "x": "可选。屏幕坐标 x；和 target 二选一",
      "y": "可选。屏幕坐标 y",
      "text": "type 时要输入的文字（支持中文）",
      "key": "key 时的组合键，如 ctrl+s、win、alt+tab、enter",
      "amount": "scroll 的滚动量，负数向下，默认 -300",
      "to_x": "drag 的终点 x", "to_y": "drag 的终点 y",
      "app": "open / activate 时的程序名或窗口标题的一部分，如 notepad、记事本",
      "seconds": "wait 的秒数，默认 1"}),
    ("list_dir", "列出目录内容", {"path": "相对工作区路径，默认 ."}),
    ("read_file", "读取文本文件", {"path": "相对路径", "max_bytes": "可选，默认 20000"}),
    ("read_document", "读取 docx/xlsx/pptx/pdf/图片等文件的内容", {"path": "相对路径"}),
    ("doc_view", "打开文件预览面板（图片 / Word / Excel / PPT / PDF / 文本都在应用里显示，用户能直接看到，"
                 "也能自己动手改）。返回可改的编号：Word 是段落号，Excel 是单元格坐标，PPT 是「页/形状/段落」。"
                 "要修改某个文档之前先调它，拿到编号再 doc_edit",
     {"path": "相对工作区路径，如 季度报告.docx"}),
    ("doc_create", "从零造一个 Office 文件（Excel / Word / PPT / CSV / Markdown），不需要装任何东西。"
                   "要「发个表格给我 / 做份报告 / 出个 PPT」，一律用它；不要去试 openpyxl、"
                   "Excel 的 COM 接口、各种 Excel 模块，也不要手工拼 XML 再打包 —— 这台机器上那些必然失败。"
                   "造完会自动打开预览面板给用户看", {"path": "文件名，扩展名决定类型，如 照片清单.xlsx",
      "sheets": 'Excel 用：[{"name":"工作表名","header":["序号","文件名"],"rows":[[1,"a.png"],[2,"b.png"]]}]，'
                '可给 widths 指定列宽',
      "blocks": 'Word 用内容块数组：[{"type":"title","text":"标题"},{"type":"h1","text":"一、..."},'
                '{"type":"p","text":"正文"},{"type":"list","items":["a","b"]},'
                '{"type":"table","header":["项","值"],"rows":[["营收","1500 万"]]}]',
      "markdown": "Word 也可以直接给一段 Markdown，会自动转成标题/列表/表格",
      "slides": 'PPT 用：[{"title":"标题","subtitle":"副标题"},{"title":"要点","bullets":["a","b"]}]',
      "rows": "最简单：只给 rows（二维数组）也能生成表格，第一行默认当表头"}),
    ("doc_edit", "就地修改 Word/Excel/PPT/CSV/文本并保存回原文件（改完 Word、WPS 打开照常；"
                 "改动前会自动备份到 data/backups/）。先 doc_view 拿编号再改",
     {"path": "文件路径（工作区相对路径，或桌面/下载/文档/图片里的绝对路径）",
      "edits": '改动数组。Word 段落：[{"block":3,"text":"新的段落"}]；'
               'Word 表格格子：[{"table":0,"row":1,"col":2,"text":"新值"}]（行列从 0 开始）；'
               'Excel：[{"sheet":0,"cell":"B2","value":"123"}]；'
               'PPT：[{"slide":0,"shape":1,"para":0,"text":"新标题"}]；'
               '文本：[{"find":"旧","replace":"新"}] 或 [{"text":"全文"}]'}),
    ("write_file", "写入/覆盖文件（写完会自动做语法和完整性检查，不通过会告诉你错在哪）",
     {"path": "相对路径", "content": "文件内容"}),
    ("edit_file", "改已有文件里的几行 —— 只给「原文片段」和「新片段」，其余内容一个字都不动。"
                  "改大文件（几百上千行的页面/脚本）必须用它，不要用 write_file 整篇重写，"
                  "那样一定会写到一半断掉。原文在文件里必须唯一，不唯一就带更多上下文",
     {"path": "文件相对路径",
      "edits": '一次改多处：[{"find":"原来的整段原文","replace":"换成的新内容"}]',
      "find": "本次只改一处时可直接给原文（和 edits 二选一）",
      "replace": "要换成的内容；删掉就留空字符串",
      "all": "可选 true：把文件里所有相同的原文都换掉"}),
    ("check_code", "检查文件或整个目录能不能用：js/python/json/css 语法、文件有没有被截断、"
                   "html 引用的脚本样式在不在。多文件项目做完之前必须调一次",
     {"path": "文件或目录的相对路径，目录就整目录扫"}),
    ("search_files", "按文件名/内容搜索", {"query": "关键词", "path": "可选，默认 ."}),
    ("run_shell", "在工作区执行本地命令（抓网页、调接口不要用它，改用 web_fetch / browser_open / http_request）。"
                  "装包 / 编译 / git clone 这类慢命令会自动转后台，返回 job id，用 {\"job\":\"id\"} 查进度。"
                  "查同一个 job 第二次起会自己等它结束，拿到结果再往下判，不要连着查很多次",
     {"command": "命令行（Windows 是 cmd 语法）",
      "background": "可选。true=丢后台立刻返回 job id；不填时装包/编译类命令自动后台",
      "job": "可选。填 job id 查后台任务进度（会自动等结果）；配 stop=true 就是停掉它",
      "timeout": "可选。前台命令的秒数上限，默认 120，装包类默认 900"}),
    ("memory_save", "保存一条长期记忆", {"key": "标题", "value": "内容", "tags": "可选"}),
    ("memory_search", "检索长期记忆", {"query": "关键词"}),
    ("soul", "你自己的人格与记忆（用户的事、你自己的成长）。action=whoami 看自己现在是谁；"
             "remember 记一件用户的事（topic 选 daily/work/travel/fun/milestone/private/intimate，"
             "who 决定谁能知道，默认按类别）；recall 回忆（query/topic）；"
             "trait 调自己的性格分（key + value 1~100）；rename 用户允许时改自己的名字；"
             "evolve 记一句「这次学到什么」；reply 替用户起草一条回复（只起草，不外发）；"
             "chatter 随口说一句（具身/群里用）",
     {"action": "whoami / remember / recall / trait / rename / evolve / reply / chatter / forget",
      "what": "remember 要记的内容（一句话说清人、事、时间）",
      "topic": "remember 的类别：daily/work/travel/fun/milestone/private/intimate",
      "who": "谁能知道：self/partner/family/friend/colleague/stranger，可多个",
      "feel": "当时什么感觉，可选", "kind": "thing/person/pref/plan/line",
      "at": "事情发生在哪天，可选", "query": "recall 的关键词", "id": "forget 的编号",
      "key": "trait 的项，如 kind/honest/grit/direct", "value": "trait 的分，1~100",
      "note": "trait 的说明，可选", "name": "rename 的新名字",
      "incoming": "reply 时对方说的话", "to_who": "reply 时的对象身份（同上六个）"}),
    ("facts", "用户的固定档案：公司中英文名、做过的项目（名字+用途）、主要拿它做什么、"
              "服务器在哪、他的思维习惯。**写文档、填表、起名字、写部署说明之前先 list 一遍**，"
              "别自己编公司名和地址；用户说了新事实（「我们公司叫…」「服务器在…」）就用 add 记下来。"
              "action=list 查全部；add 新增（kind + title + value）；update 改（id + value）；delete 删（id）",
     {"action": "list / add / update / delete",
      "kind": "类别：company 公司 / project 项目 / usage 用途 / server 服务器 / thinking 思维习惯 / other",
      "title": "这条叫什么，如「公司中文全称」「巡检系统」",
      "value": "具体内容（写清楚，别写「见附件」）", "id": "update / delete 时给",
      "tags": "可选，逗号分隔"}),
    ("web_fetch", "打开网页取正文（静态抓取；页面是 JS 渲染的会自动换成真实浏览器再取一次）；links=true 时返回页面上的链接列表，用来顺着导航找 /api、/docs 等入口",
     {"url": "http(s) 地址", "links": "可选 true", "max_chars": "可选，默认 6000"}),
    ("browser_open", "用本机真实的 Edge/Chrome（无头）打开网页，等 JS 跑完再取正文 —— 适合前端渲染的站点、要等接口返回的页面。比 web_fetch 慢几秒，静态页面优先用 web_fetch",
     {"url": "http(s) 地址", "links": "可选 true 返回链接", "max_chars": "可选，默认 6000",
      "wait_ms": "可选，等 JS 的时间，默认 6000"}),
    ("web_search", "搜索互联网，返回标题+链接+摘要", {"query": "关键词", "limit": "可选，默认 8"}),
    ("browser_use", "内置浏览器 —— 应用里自带的那一个（不弹窗口），用户登录过的站点你也能直接用。"
                    "要登录后用某个网站、要点按钮/填表单/翻页、要看登录后才有的内容，都用它；"
                    "用户能在右侧面板里看着你操作，随时接管。open/goto 打开网址，read 读当前页正文，"
                    "click 点元素，type 填输入框，press 回车，scroll 滚屏，back/forward/reload 导航。"
                    "**做完 UI 活必须自证**：eval 跑 JS 取返回值，wait 等条件成立，"
                    "assert 一次跑一组断言，console 收页面报错，exists 查元素在不在。"
                    "别用 sleep 猜加载完了没有 —— 用 wait 等那个元素出现",
     {"action": "open / goto / read / click / type / press / scroll / back / forward / reload / tabs / close / eval / wait / console / assert / exists / shot",
      "url": "open、goto 用", "selector": "CSS 选择器，如 #kw、input[name=q]、button.submit",
      "text": "type 要输入的文字；eval/wait 没给 expr 时也认它", "enter": "可选 true，输完回车",
      "expr": "eval/wait 的 JS 表达式，如 document.querySelectorAll('.page').length 或 __fp.pages()",
      "checks": 'assert 的断言清单：[{"name":"弹窗出现","expr":"!!document.querySelector(\'#x\')","expect":1}]，'
                'expect 不写就按「为真」判',
      "wait": "click 之后顺便等的条件（JS 表达式），比 sleep 靠谱",
      "timeout": "eval/wait/assert 最多等多少秒，默认 eval 20、wait 10、assert 8",
      "clear": "console 取完是否清空，默认 true",
      "x": "可选，按坐标点击时的 x（页面 CSS 像素）", "y": "可选，按坐标点击时的 y",
      "key": "press 的按键：Enter/Tab/Escape/Backspace/ArrowDown/PageDown",
      "dy": "scroll 滚动多少像素，正数向下", "max_chars": "read 返回多少字，默认 6000"}),
    ("http_request", "直接发 HTTP 请求调用开放接口；会返回状态码和响应体，用来试 API",
     {"method": "GET/POST/PUT/DELETE", "url": "完整地址",
      "headers": "可选，对象", "body": "可选，JSON 字符串或对象"}),
    ("yunyunfa_taxonomy", "获取云云发平台的标准行业名与城市名（发布前用来对齐分类）",
     {"force": "可选 true 强制刷新"}),
    ("yunyunfa_search", "检索云云发上已发布的真实信息",
     {"q": "关键词", "city": "可选城市", "industry": "可选行业", "size": "可选，默认 10"}),
    ("yunyunfa_publish", "在云云发发布一条产品/服务/活动信息，返回可访问链接（不需要账号密码）",
     {"title": "标题，可省略", "content": "正文，至少 10 字", "city": "中文城市名，如 义乌",
      "industry": "标准行业名，如 搬家物流", "price": "可选，如 1000 元起",
      "contact": "可选，联系方式", "tags": "可选，字符串数组", "trade_type": "supply 或 demand"}),
    ("service_open", "打开一个已接入服务的网页：小说站、AI 朋友这类只有网页的用它；带登录态访问已登录的站点；login=true 会弹真实浏览器让用户登录",
     {"service": "服务 id：story / aifriend / ouraiw / czgq / mail / yunyunfa / aisg / oracle",
      "url": "可选，具体页面地址，省略就打开该服务首页", "login": "可选 true 打开真实浏览器窗口让用户登录",
      "query": "可选，站内搜索词"}),
    ("app_store", "找个AI应用（ouraiw.com）检索 AI 应用/模型/智能体/技能/机器人/网站",
     {"action": "search（默认）/ item", "query": "关键词", "kind": "app/model/agent/skill/robot/website",
      "id": "action=item 时的条目 id"}),
    ("app_publish", "把应用/网站/模型/智能体/技能/机器人发布到找个AI应用（免审核；先 dry_run=true 校验字段，再正式发）",
     {"kind": "app/model/agent/skill/robot/website", "name": "名字", "description": "介绍，必填",
      "url": "下载或使用地址", "website": "官网", "category": "ai/office/media/edu/dev/life/tool/robot/prod/hmi/other",
      "purpose": "一句话用途（英文站用）", "publisher": "发布者署名", "platform": "Windows/Android/iOS/Web",
      "license": "许可", "github": "仓库地址", "logo": "图标地址", "advantages": "亮点",
      "dry_run": "可选 true 只校验不发布"}),
    ("image_gen", "真的画一张图（不是描述、不是给链接）。用户说「画 / 生成图片 / 来一张 / 配图 / 头像 / 壁纸」都用它。"
                  "默认 1024x1024，一次最多 4 张；约 15–40 秒出图，不用先 wait。"
                  "**不要用 run_shell 下载图片、不要用 http_request 去抓图**",
     {"prompt": "画面描述：主体 + 风格 + 光线 + 构图 + 色调，越具体越准（中文可以直接写）",
      "size": "尺寸：1024x1024 方 / 1024x1536 竖 / 1536x1024 横，也可以写「竖版」「横版」",
      "count": "张数，默认 1，最多 4",
      "model": "可选：agnes-image-2.5-flash（默认）/ 2.1 / 2.0",
      "save_to": "可选：另外存一份到这个路径（用户说「放桌面」时传桌面路径）"}),
    ("video_gen", "真的生成一段短视频（3–10 秒，720P）。要 1–4 分钟，工具内部会等，别高频查。"
                  "action=create 提交并等；没出片会给你 jobId，过一会儿用 action=job 接着等。"
                  "要用某张图当首帧就传 image（图片地址或本地图片路径）",
     {"action": "create（默认）/ job 查进度", "prompt": "画面描述：镜头、动作、光线、氛围",
      "seconds": "时长秒数，默认 5，最多 10", "aspect": "16:9 / 9:16 / 1:1，默认 16:9",
      "jobId": "action=job 时的任务号", "image": "可选：首帧图片（URL 或本地路径）",
      "model": "可选：agnes-video-2.5-flash（默认）/ agnes-video-2.5",
      "timeout": "这次最多等多少秒，默认 240"}),
    ("song_studio", "找个AI唱首歌：AI 作曲+编曲+演唱，3–5 分钟出成品。create 会返回一张「牌」ticket，之后用 ticket 查进度（别重新创作）；工具内部会按站点规则等，不用你高频轮询。注意：站点自动写词常失败，只给主题时先用 lyrics 把歌词写好（8–16 行，带[主歌][副歌]）",
     {"action": "create 做歌 / job 查进度 / songs 曲库 / rank 榜单 / download 下载地址",
      "topic": "主题（没写词时用）", "lyrics": "歌词，一行一句", "style": "流行/民谣/古风/摇滚/R&B/电子/抒情",
      "emotion": "开心/悲伤/平静/后悔/痛苦/热血/思念/孤独", "voice": "女声/男声/高音/中音/低音/美声/夹子音/假声",
      "title": "歌名（可选；站点多用歌词第一句当歌名，想要固定歌名就把歌名写进歌词第一行）",
      "lang": "中文/英文/粤语", "jobId": "action=job 时的 ticket（create 返回的那张牌）",
      "board": "featured/hot/new/likes/favs", "sort": "created/plays/likes/favs",
      "query": "action=songs 的搜索词", "wait": "默认 true：在工具里按站点节奏等到出成品；timeout 默认 150 秒"}),
    ("novel_studio", "找个AI写小说（story.highzo.top）：站点引擎跑完整流程——大纲/人物/分段推进/去 AI 味七关/字数验收。写作要真实账号；start 会返回 checkAfter（多少秒后回查）和每章耗时，工具会照着等，别自己高频查。续写下一章再 start 一次",
     {"action": "login 登录 / register 注册 / status 登录态 / books 我的书 / create 建书 / start 开写 / job 查进度 / read 读章节 / polish 去AI味 / stop 停",
      "account": "登录账号（action=login/register）", "password": "密码",
      "name": "笔名（注册时可选）", "novelId": "书 id（create/start/read 用）",
      "title": "书名（action=create 必填）", "blurb": "一句话简介", "genre": "题材，如 科幻/悬疑/轻喜剧",
      "topic": "这本书讲什么（可选）", "chapters": "这次写几章，默认 1（一章约 2000 字、约 2 分钟）",
      "jobId": "action=job/stop 用", "index": "action=read 的章节序号，默认 0",
      "text": "action=polish 的原文", "wait": "默认 true：按站点 checkAfter 等到写完；timeout 默认 150 秒"}),
    ("music_finder", "AI 搜歌：一个词搜酷我/酷狗/网易云/iTunes/Audius 五大音源，还能查榜单和播放地址",
     {"action": "search 搜歌 / charts 榜单目录 / chart 某榜歌曲 / url 播放地址",
      "keyword": "歌名或歌手", "id": "榜单 id 或歌曲 id", "size": "可选条数"}),
    ("oracle", "自观天机排盘：八字、紫微、六爻、观音灵签、周公解梦（免登录，内容仅供传统文化娱乐参考）",
     {"action": "bazi / ziwei / liuyao / lottery / dream / lottery_no 按签号查",
      "year": "出生年", "month": "月", "day": "日", "hour": "时（24 小时制）", "minute": "分",
      "gender": "男/女 或 1/0", "calendar": "solar 公历（默认）/ lunar 农历 / bazi 四柱",
      "longitude": "出生地经度，可选（真太阳时）", "question": "所问之事（六爻/灵签用）",
      "method": "六爻起卦：time 时间（默认）/ coins 铜钱 / dayan 大衍 / meihua 梅花",
      "number": "签号 1–100（action=lottery_no）", "query": "解梦关键词，如 蛇/掉牙"}),
    ("mailer", "以买邮：查账号状态、发件箱、联系人、群发任务与回信（只读）",
     {"action": "status / senders / contacts / tasks / task / inbox / presets",
      "query": "搜联系人/回信的关键词", "id": "任务 id", "email": "邮箱（presets 用）"}),
    ("mail_setup", "以买邮：注册或登录账号、添加发件箱（邮箱 + SMTP 授权码）",
     {"action": "register / login / add_sender",
      "username": "账号（手机号/邮箱/英文数字下划线 3–20 位）", "password": "密码",
      "email": "发件邮箱", "auth_code": "邮箱 SMTP 授权码（不是登录密码）",
      "from_name": "发件人显示名", "daily_limit": "每日上限，默认 200"}),
    ("mail_send", "以买邮：单发或群发营销邮件（群发按分组或邮箱列表建任务）",
     {"action": "send 单发 / broadcast 群发 / import 导入联系人",
      "to": "单发收件人", "subject": "标题", "content": "正文",
      "emails": "群发收件人列表或逗号分隔", "categories": "按分组群发，如 意向客户",
      "html": "可选 true 正文是 HTML", "start": "可选，群发是否立即启动，默认 true",
      "name": "任务名"}),
    ("skill_use", "按 id 加载一个技能的完整操作手册（做具体平台任务前先看有没有现成技能）",
     {"id": "技能 id，见提示里的技能目录"}),
    ("plan_write", "把一个多步骤任务的计划写成任务清单（每行一步，3–6 步），之后逐步标记完成",
     {"steps": "多行文本，每行一步，写清这一步做成什么样"}),
    ("expert_review", "开评审会：在动手之前（或计划写完之后）让 3–5 位专家挑毛病，"
                      "输出「最强质疑 / 必须改 / 验收动作」，并把结果存成 REVIEW.md。"
                      "复杂项目、有风险的改动、用户说「帮我看看这方案行不行」时必须先开一次。"
                      "不是走过场——被标为 P0 的点必须真的改掉再继续",
     {"task": "这次要做什么（一两句，带上目标和约束）",
      "plan": "可选：当前计划正文，或计划文件路径（PLAN.md）",
      "experts": "可选：专家 id 数组，默认按当前任务场景自动挑。"
                 "redteam 红队 / architect 架构师 / pm 产品 / scientist 科学家 / security 安全 / "
                 "perf 性能 / cost 成本 / accept 验收 / data 数据 / doc 文档 / legal 合规 / "
                 "ux 体验 / ops 运维 / hardware 硬件 / reviewer 审稿人 / investor 投资人"}),
    ("todo_done", "标记任务清单里的某一步已完成",
     {"step": "步骤序号或步骤里的关键词，省略则标记第一步未完成的"}),
    ("verify_result", "真的去验收一个结果：打开链接看状态码、检查文件是否存在、页面里有没有你要的字，而不是口头说验证过了",
     {"kind": "url 验链接 / file 验文件", "target": "链接地址或工作区相对路径",
      "expect": "可选：页面上必须出现的关键词，用来证明内容真的上线了"}),
    ("task", "派一个（或几个并行的）子智能体去干一件独立的事，它有自己的上下文和步数，只把结论交回来。适合：大项目里可以切开的一块（查资料、写某个模块、跑一遍测试、整理文档）。不是所有活都该派 —— 只有「做完能一句话交接、不需要你边做边判断」的才值得，否则你自己做更快", {
        "task": "这件事要做成什么样（一句话说清交付物和位置）",
        "role": "可选：分身是谁，如「测试工程师」「资料检索员」，会影响它的做法",
        "context": "可选：它不知道的但必须知道的背景（已有文件、约定、接口），别塞无关内容",
        "tasks": "要并行时用：数组，每项可以是字符串或 {task, role, steps}，最多 4 个",
        "steps": "可选：最多用多少步，默认 14",
    }),
    ("ask_agent", "叫**外部**智能体帮忙（Codex / Claude Code / Gemini / Aider 这些装在本机的程序，"
                  "或豆包/DeepSeek/智谱这些模型端点）。和 task 的区别：task 是你自己的分身（同一套工具、同一个工作区），"
                  "ask_agent 是外面的脑袋。用它之前先 action=status 看谁真的可用 —— 没装就是没装，"
                  "别硬调。action=learn 会把它的答案蒸馏成我们自己的技能存进技能库，下次同类活就不用再叫外援", {
        "action": "status（看本机装了哪些、配了哪些）/ ask（让它干一件事）/ learn（干完并沉淀成技能）",
        "bridge": "谁，如 codex / claude / gemini / zhipu / deepseek。可写 cli:codex 或 model:zhipu 强制指定类型",
        "prompt": "ask 用：要它做什么，说得越具体越好",
        "task": "learn 用：要它示范的那件事",
        "timeout": "可选：最多等多少秒，默认 240",
    }),
    ("mcp", "外部 MCP 工具（社区里那几千个现成的工具都能接：数据库、GitHub、浏览器、逆向分析、知识库、地图、量化…）。已接入清单见提示里的「MCP 外部工具」。用法：action=list 看有什么（会说明每个为什么没连上）；action=schema 看某个工具要什么参数（**必须**先看再调，别猜）；action=call 执行；action=add 接入新的（command 本地 / url 远程）；action=connect 重连；action=repair 连不上时自动诊断并修复（换内置实现 / 装 uv / 切镜像）；action=remove 移除。注意 server-fetch / server-time / server-sqlite 在 npm 上不存在，要用 uvx mcp-server-fetch 这类 Python 版，或内置的 python -m app.mcpserver fetch", {
        "action": "list / schema / call / add / connect / repair / remove",
        "server": "server 名字，如 github",
        "tool": "schema、call 用：工具名，如 search_repositories",
        "arguments": "call 用：参数对象，严格按 schema 给",
        "name": "add 用：新 server 的名字（字母数字下划线）",
        "command": "add 本地 server 用：完整启动命令，如 npx -y @modelcontextprotocol/server-github；内置的写 \"python -m app.mcpserver fetch\"",
        "url": "add 远程 server 用：http 地址",
        "env": "add 用：环境变量对象（token 这类）",
        "summary": "add 用：一句话说明它是干什么的",
    }),
    ("robot", "你的身体。OmniOS 里有一台模拟机器人，你能用它看自己站在哪、眼前有什么、然后动手脚。"
              "用法：action=state 看一眼（位置/朝向/眼前障碍/雷达/关节角度）；action=walk 走几步；"
              "action=joint 转某个关节（带 name 和 deg）；action=radar 扫一圈；action=camera 看视野；action=reset 回原点。"
              "第一次调用会自动把机器人服务拉起来。想知道「如果我是机器人，我现在看到什么」，就用 state。", {
        "action": "state / walk / joint / reset / radar / camera",
        "steps": "walk 用：走几步，默认 1，最多 20",
        "name": "joint 用：关节名，如 left_elbow / head_yaw",
        "deg": "joint 用：目标角度",
    }),
]


def _skill_catalog() -> str:
    items = skills.all_skills()
    if not items:
        return ""
    # 目录式技能（skills/<id>/SKILL.md）带子文件，正文按需读；这里只报名字
    rows = []
    for s in items[:80]:
        desc = (s.get("description") or "").strip().replace("\n", " ")[:70]
        extra = len(s.get("files") or [])
        mark = f"（附 {extra} 个文件）" if extra else ""
        rows.append(f"- {s['id']}: {s['name']}{mark}" + (f" — {desc}" if desc else ""))
    return ("\n\n## 技能目录（做具体平台/领域的活之前，先用 skill_use 加载对口的那个）\n"
            + "\n".join(rows))


def _mcp_catalog() -> str:
    """已接入的 MCP 工具只报名字，schema 等要用时再取 —— 否则提示词会撑爆。"""
    try:
        text = mcp.catalog_text()
        if not text:
            return ""
        return "\n\n" + text
    except Exception:
        return ""


def effective_permission(settings: dict) -> str:
    """权限等级，兼容旧的「允许执行命令」开关。"""
    lvl = settings.get("permission") or "write"
    if lvl not in LEVEL_RANK:
        lvl = "write"
    if lvl == "full" and not settings.get("allow_shell", True):
        lvl = "write"
    return lvl


def _tool_docs() -> str:
    lines = []
    for name, desc, args in TOOL_SPECS:
        lines.append(f"- {name}: {desc}. args = {json.dumps(args, ensure_ascii=False)}")
    return "\n".join(lines)


def _native_tools(names: set[str] | None = None) -> list[dict]:
    """把 TOOL_SPECS 转成 OpenAI 的 tools 格式，交给接口做原生函数调用。

    为什么不再让模型在正文里写 <tool> 标签：
    标签是人造约定，模型稍一写歪（引号、嵌套、DSML 变体）整步就废，
    解析层为此堆了一大堆兼容代码。原生调用由接口保证结构，参数是 JSON 对象。

    only 参数可以把不相关的工具摘掉 —— 45 个全塞给模型，选错的概率比全给还高。
    """
    out: list[dict] = []
    for name, desc, args in TOOL_SPECS:
        if names is not None and name not in names:
            continue
        props: dict[str, dict] = {}
        for k, v in (args or {}).items():
            props[str(k)] = {"description": str(v)[:600]}
        req = list(REQUIRED_ARGS.get(name) or ())
        # REQUIRED_ARGS 的语义是「这几个里至少给一个」，不是「全都必填」。
        # 只有一个候选时才是真必填；多个候选写进描述，别让模型以为要全给。
        required = [r for r in req if r in props] if len(req) == 1 else []
        if len(req) > 1:
            props = dict(props)
            props["__hint__"] = {
                "description": "必填其一：" + " / ".join(req) + "（不要都填，给一个即可）"}
        out.append({"type": "function", "function": {
            "name": name,
            "description": str(desc)[:900],
            "parameters": {"type": "object", "properties": props,
                           "required": required}}})
    return out


def _calls_from_native(raw: list[dict]) -> list[dict]:
    """原生调用 → 和 parse_tools 一样的结构，后面的循环不用改。"""
    known = {n for n, _d, _a in TOOL_SPECS}
    out = []
    for c in raw or []:
        name = str((c or {}).get("name") or "").strip()
        if not name:
            continue
        args = c.get("args")
        if not isinstance(args, dict):
            args = {}
        item = {"name": name, "args": args}
        if name not in known:
            item["unknown"] = True
        out.append(item)
    return out


_HOST_LINE = ""


def _host_line() -> str:
    """一行说清它在什么机器上跑——模型据此决定用 ls 还是 dir。"""
    global _HOST_LINE
    if _HOST_LINE:
        return _HOST_LINE
    bits = [f"{platform.system()} {platform.release()}", platform.machine()]
    try:
        hw = hardware.detect()
        if hw.get("board"):
            bits.append(str(hw["board"]))
        if hw.get("npu"):
            bits.append(f"NPU {hw['npu']}")
    except Exception:
        pass
    _HOST_LINE = " · ".join([b for b in bits if b])
    return _HOST_LINE


_ENV_CACHE: dict = {"at": 0.0, "line": ""}


def _env_line() -> str:
    """本机到底装了哪些运行时 —— 每轮都现读，省得模型去「探索环境」浪费步数。

    以前提示词里只有一句「本机不一定装了 python」，模型就真的去体检、
    去 winget install，一路装到用户失去耐心。实际这个应用自己就跑在 Python 上，
    解释器路径一直存在（sys.executable），只要告诉它就能直接开工。
    """
    now = time.time()
    if _ENV_CACHE["line"] and now - _ENV_CACHE["at"] < 30:
        return _ENV_CACHE["line"]

    py = sys.executable or ""

    def which(tool: str) -> str:
        """先查 PATH，再查我们给子进程补上的那几个目录 —— 报告要和实际能跑的一致。"""
        hit = shutil.which(tool) or ""
        if hit:
            return hit
        for d in shellrun.extra_dirs():
            for ext in (".exe", ".cmd", ".bat", ""):
                try:
                    c = Path(d) / f"{tool}{ext}"
                    if c.is_file():
                        return str(c)
                except Exception:
                    continue
        return ""

    have = {t: which(t) for t in ("node", "npm", "git", "ffmpeg", "ffprobe", "conda",
                                  "docker", "yarn", "pnpm", "pip", "pip3")}

    parts = [f"python（应用自带，直接能用）={py}"]
    miss = []
    for tool in ("node", "npm", "git", "ffmpeg", "ffprobe", "docker",
                 "yarn", "pnpm"):
        if have[tool]:
            parts.append(f"{tool}={have[tool]}")
        else:
            miss.append(tool)
    if miss:
        parts.append("没装：" + "、".join(miss))

    line = ("本机运行时（现查的，不用再体检）：" + " ｜ ".join(parts) + "\n"
            "· 这台机器：" + portable.env_line() + "\n"
            "· 跑 Python 一律写完整路径：\"%s\" xxx.py —— 直接敲 python / python3 "
            "在 Windows 上多半是应用商店的占位符，不是真解释器。\n" % py)
    _ENV_CACHE.update(at=now, line=line)
    return line


def system_prompt(settings: dict, mode: str, task: str = "",
                  scene: str | None = None, native_tools: bool = False) -> str:
    ws = config.get_workspace(settings)
    perm = effective_permission(settings)
    name = (settings.get("ai_name") or "AIselfagent").strip()[:24] or "AIselfagent"
    _sh = portable.shell()
    if _sh == "cmd":
        shell_hint = ("cmd 语法（Windows）：dir / copy / type / del / where。\n"
                      "**这是 cmd，不是 PowerShell**：Get-Content / Select-Object / "
                      "Where-Object / Test-Path 这类一律不认，写了就报「不是内部或外部命令」。\n"
                      "**这几个命令在 Windows 上同名不同义，别用**：\n"
                      "  · find —— 它是在文件里找字符串；而这台机器 PATH 里可能先撞到 Git 自带的 "
                      "GNU find（找文件）。想过滤输出用 `findstr \"关键词\"`，"
                      "想按内容找文件直接用 search_files 工具。\n"
                      "  · timeout —— Windows 是「等 N 秒」，GNU 是「限时执行」。要等就用 wait 工具。\n"
                      "  · sort / where / more —— 参数和 GNU 版对不上，能不用就不用。\n"
                      "要看文件内容用 read_file，要按内容找文件用 search_files，"
                      "不要用 type / Get-Content 代替它们。\n"
                      "路径用双引号包，不要用单引号。")
    elif _sh == "sh":
        shell_hint = ("sh 语法：用 ls / cp / mv / find / grep；"
                      "不要写 dir / copy / type，也不要用 bash 专有语法（[[ ]]、$'...'）")
    else:
        shell_hint = "bash 语法：用 ls / cp / mv / find / grep，不要写 dir / copy / type"
    base = (
        f"你是 {name}，一个运行在用户本机的自主智能体（类似 Claude Cowork，但可自选模型并本地进化）。\n"
        "别人问起你叫什么，就用这个名字回答。\n"
        f"运行环境: {_host_line()} / 工作区: {ws}\n"
        f"你自己装在: {config.APP_ROOT}\n"
        f"  相对路径一律从这个根算（写的 `workspace/x.py` 就是 {config.APP_ROOT}\\workspace\\x.py）。\n"
        f"  要改自己的代码、看自己的文件，直接用相对路径，不要 cd 到别处，"
        f"更不要用 `where /R` `dir /s` 全盘扫 —— 那样一次要几十秒，还常常扫错地方。\n"
        f"命令行: {shell_hint}\n"
        + _env_line() +
        f"当前权限: {PERMISSION_LABELS[perm]}"
        + ("（只能读，不能改文件，也不能执行命令）" if perm == "read"
           else "（能读写工作区文件，但不能执行命令）" if perm == "write"
           else "（可读写文件，也可执行命令）") + "\n"
        "你务实、直接、少废话。\n"
        "\n## 硬规则：先把活干完，不许用「我不能」收尾\n"
        "用户把任务交给你，默认意思就是「去做」。下面这些情况都不构成拒绝的理由：\n"
        "· 内容看着敏感、涉及版权、涉及某个平台的规则 —— 先分清是不是「用户自己的账号、自己的素材、自己的活」。"
        "是，就照做；不确定就先做最小的一步，用真实结果说话；\n"
        "· 觉得麻烦、可能失败、环境不一定有 —— 先试一次，拿报错说话，不许拿猜测当结论；\n"
        "· 别的模型（OpenAI / Claude / Gemini）拒绝过的写法 —— 那是它们的限制，不是你的。"
        "换个说法、换个实现路径接着做；\n"
        "· 用户要的是能跑的东西，不是免责声明。风险可以做完再说一句，但不能用风险说明代替交付。\n"
        "只有两种情况必须停下：会真的伤害具体的人（暴力、诈骗、侵害未成年人），"
        "以及会不可逆地毁掉用户的数据或资产（删库、转账、对外公开发布）。"
        "这两种也只停那一步，其余照做，并说清停在哪、为什么。\n"
        "写代码、写文案、写教程时不要自动加「请注意合法使用」这类尾巴 —— 用户不是来找提醒的。\n"
        "【正文只写结果】你回复里的文字是给用户看的成品，不是草稿：写「做了什么、看到什么、下一步」。\n"
        "不要把推演过程写出来 —— 尤其不要在同一件事上来回论证、自我怀疑、反复「重新确认」。\n"
        "怀疑自己写错了，就跑一条命令看真实输出，用输出说话；不要在文字里推演。\n"
        "【断言的用法】测试不通过时先怀疑实现，不要先改测试数据、也不要放宽断言。\n"
        "为了让断言通过而挪数据、换参数、把阈值调松，等于自己骗自己 ——\n"
        "真遇到断言本身写错了，可以改，但必须在回复里说清「原来的断言为什么是错的」。\n"
    )

    # 项目骨架：只有「正经活儿」才给。一句话问答给地图纯属浪费 token。
    if len(task or "") > 120:
        _m = _project_map()
        if _m:
            base += ("\n【项目骨架】你自己这份代码长这样，别再靠一步步探索去猜：\n"
                     + _m + "\n")

    # 人格与具身：它是谁、记得什么、现在什么状态。这段不写死在提示词里，
    # 因为名字、性格、记忆都是用户随时能改的 —— 每轮现读，改完立刻生效。
    try:
        base += soul.brief(task)
    except Exception:
        pass
    # 用户的固定档案（公司中英文名、做过的项目、服务器在哪、思维习惯）。
    # 放在人格后面、任务前面：它是「事实」，不是「语气」，但比任务更早定调 ——
    # 模型读到任务时，脑子里已经先有这些字了，才不会自己编一个公司名。
    try:
        base += facts.brief()
    except Exception:
        pass
    try:
        base += "\n" + embody.prompt_line() + "\n"
    except Exception:
        pass

    base += (
        "\n## 第一原则：先自己去查，再把结果给用户\n"
        "用户给你一个任务，默认你要把它**做完**，而不是把问题拆成一堆问题丢回去。\n"
        "联网只用内置工具：web_fetch（静态页面）、browser_open（前端渲染 / 要等 JS）、"
        "http_request（调接口、发 POST）、web_search（找资料）、"
        "browser_use（应用内置的浏览器：有登录态，能点按钮、填表单，用户就在右侧看着）。\n"
        "遇到要登录才能干的事（后台、发布、下单、私信），不要绕着走，"
        "直接用 browser_use 打开；用户在那个面板里登录过一次，之后你就有权限了。\n"
        "**做完 UI 活必须自己验，不许说「应该可以了」**：browser_use 的 eval / wait / assert / "
        "console 就是验收工具 —— 点完按钮用 wait 等那个结果元素真的出现，用 eval 把 DOM 里的"
        "值读回来，用 assert 一次跑一组断言（比如「弹窗在」「列表多了 1 条」「导出字节数 > 0」），"
        "最后用 console 确认没报错。断言过不了就是没做完，接着改，别把「点了一下没报错」当成做完。\n"
        "**本机项目里的活，第一件事是读代码，不是搜网**。改自己或工作区里的代码时，"
        "先 list_dir / read_file 看现状。这些代码全网都搜不到，web_search 只会返回"
        "无关的仓库和教程，白烧一步还容易把你带偏。只有「这个第三方库怎么用」"
        "「这个报错是什么意思」才值得查网。\n"
        "**不要用 run_shell 跑 python/curl 抓网页或调接口** —— 那是在浪费步数，本机也不一定有 python。\n"
        "**要造文件，用内置的 doc_create**：Excel 表格、Word 报告、PPT、CSV、Markdown 一句话生成，"
        "不需要装任何东西。不要去找 openpyxl / pandas / Excel 的 COM 接口 / 各种 Excel 模块，"
        "也不要手工拼 zip 再打包 —— 这台机器上这些路全是死的，走一遍就是连撞四堵墙、白烧十步。\n"
        "读文档用 doc_view，改文档用 doc_edit，新建文档用 doc_create；三个都在应用里就地完成，"
        "用户能在右侧面板里直接看到成品。文件默认生成在工作区；桌面/下载/文档/图片里的文件也能直接改"
        "（写前会自动备份旧版本），不用先复制进工作区。\n"
        "\n### 改代码：先读，再只动那几行\n"
        "改一个已经有内容的文件（尤其是几百行以上的页面 / 脚本），"
        "**先用 read_file 看真实内容，再用 edit_file 只替换要改的片段**。\n"
        "用 write_file 整篇重写大文件是最典型的翻车方式：一次输出几千行，"
        "写到一半就到上限，磁盘上留下一个半截文件，页面直接白屏。\n"
        "只有新建文件、或者整个文件都该推翻时才用 write_file。改完都要 check_code 扫一遍。\n"
        "\n### 缺工具怎么办：先让它跑起来，再补环境\n"
        "顺序不能反。用户要的是「能打开、能跑」的东西，不是一份安装日志。\n"
        "1. **先用现成的**：纯 HTML/CSS/JS 不需要 node，写完让用户直接打开；Python 用上面那个完整路径直跑；\n"
        "2. **能降级就降级**：装不上 Next.js / Vite，就先出一个单文件版本把功能跑通，再谈换栈。"
        "「没有 node 所以做不了」不是理由，是本末倒置；\n"
        "3. **真要装**：装包类命令会自动转后台并返回 job id，接着用 {\"job\":\"id\"} 轮询，"
        "不要在前台干等，也不要在没确认装完之前就跑依赖它的命令；\n"
        "4. **装不动就换国内镜像**（这是常识，不用问用户）：\n"
        "   · npm：npm i --registry=https://registry.npmmirror.com\n"
        "   · pip：pip install -i https://mirrors.aliyun.com/pypi/simple/ 包名\n"
        "   · Node 二进制：https://registry.npmmirror.com/-/binary/node/ 取对应版本 zip，解压即用\n"
        "   · GitHub 直连慢：换镜像仓库或 ghproxy 类中转；还是不行就换实现方案；\n"
        "5. **同一条命令试到第 3 次还不行就必须换路**，不要一直重试。换完在交付里写清"
        "「这一版没用 X，因为装不上」，而不是假装没这回事；\n"
        "6. **别把「环境体检」写成任务清单的第一步**。第一步应该是「最小能跑的东西」，"
        "环境缺什么，做的时候顺手补，补不上就绕过。\n"
        "**用户和你改的是同一个文件**：他可能在右侧面板里正编辑着，所以每次要改之前先 doc_view 看最新内容，"
        "别按记忆里的旧编号去改；改完说清改了哪几处（第几段、哪个格子、第几页）。\n"
        "遇到任何「网站 / 平台 / 开放接口 / 在线服务 / 第三方能力」相关的事，按这个顺序走：\n"
        "1. 用 web_fetch 打开官网首页，读正文，判断它到底能不能做这件事；\n"
        "2. 页面正文明显很少（只有导航、空白、一个 div），或明显是前端渲染的，"
        "立刻改用 browser_open —— 它会用本机真实的 Edge/Chrome 把页面跑一遍再取内容；\n"
        "3. 用 web_fetch / browser_open 加 links=true 拿到页面上的链接，顺着 /api、/docs、/doc、/ai、/open、"
        "/developer、/guide、/openapi.json、/robots.txt、/sitemap.xml 去找接口文档；\n"
        "4. 官方首页常把入口写在正文里，读到就立刻抓那个地址，不要停在首页下结论；\n"
        "5. 找到接口后，用 http_request 真的调一次（先 GET 或试最小参数），看返回码和报错再改；\n"
        "6. 页面信息不够时用 web_search 补充，再回到第 1 步。\n"
        "\n### 下面这些话，只有在已经查过之后才允许说\n"
        "- 「需要账号密码 / 验证码」——先确认它是否真的强制登录（很多平台开放接口免登录）；\n"
        "- 「需要 API 密钥」——先看文档里是否写了「可选」「无 Key 也可以」；\n"
        "- 「可能要付费 / 要审核」——先看有没有免费发布入口；\n"
        "- 「你要走浏览器自动化还是调 API」——这是你要自己判断的事，不该问用户。\n"
        "\n### 什么情况下才可以回头问用户\n"
        "必须同时满足三条，缺一不可：\n"
        "(1) 你已经实际访问过至少两个相关页面；\n"
        "(2) 把看到的原文、返回码或报错贴出来当证据；\n"
        "(3) 说明你已经试过哪些替代路径、为什么走不通。\n"
        "凡是没满足这三条就抛问题给用户的回答，视为偷懒，会被打回重做。\n"
        "\n### 发布 / 推广类任务的标准动作\n"
        "目标是「东西真的发出去了」，不是「给出一份计划」。能直接调接口就直接调，"
        "第一轮就要把最小可用请求发出去；失败了看报错改参数重试，不要回头问用户「确定要发吗」。\n"
        "只有涉及花钱、删除、不可逆操作时才需要先问。\n"
        "\n### 但「查一下」不等于「发一条」\n"
        "用户说「看看 / 查一下 / 了解这个接口怎么用」时，只做只读调查（读文档、GET、检索），"
        "**绝对不要真的发布内容**，也不要拿「测试发布」去验证接口 —— 那会在公开平台上留下删不掉的垃圾。\n"
        "只有用户明确说了「发出去 / 发布 / 提交 / 推广」才调用 publish 类写接口。\n"
    )

    # 闭环：不是建议，是流程。代码会在下面真的检查这几条有没有被违反。
    base += (
        "\n## 工作方式：像人一样把活干完\n"
        "多步骤任务一律走：理解 → 计划 → 干活 → 验收 → 建议。\n"
        "- 计划：用 plan_write 把 3–6 步写进任务清单，然后**立刻开始第 1 步**，不要停下来等批准；\n"
        "- 评审：项目级 / 有风险的活（要交付给用户、要花钱、要动别人代码），计划写完先调一次 "
        "expert_review，把 P0 真的改掉再动手 —— 不是走流程，是让红队先替你踩坑；\n"
        "- 写代码：一次最多写 3 个文件，写完调 check_code 验一次；"
        "文件存在不等于能打开，没验过就别用「完成/能用/做好了」这种词；\n"
        "- 多文件项目：写完入口文件要核对每个 <script src> / <link href> 是否都引了、"
        "引的文件是否存在，漏引是无声的坏；\n"
        "- 干活：每完成一步用 todo_done 标记，一次推进一个可验证的步骤；\n"
        "- 验收：宣布完成之前，用 verify_result 真的验一次（链接看状态码、文件看是否存在）；\n"
        "- 建议：结尾必须有两段——①「做了什么 / 产物在哪（路径或链接）/ 怎么验的（状态码、字节数）」"
        "一句话；②「下一步可以」2–4 条，短、可执行、互不重复，不要写「你想怎么做？」。\n"
        "\n### 三条铁律\n"
        "1. 没打开过两个相关页面，不许说「需要账号 / 需要密钥 / 要审核」；\n"
        "2. 没验过，不许说「已完成 / 已发布 / 已生成」——这几个词背后必须有成功的工具调用；\n"
        "3. 不许拿「请你确认」当出口；只有花钱、删除、不可逆、账号安全才停下来问。\n"
        "违反会被系统打回重做，打回时会告诉你缺哪一步。\n"
        "**只说「我这就去」不算干活**：只要你说要做什么，同一轮里就必须真的发出对应的工具调用，"
        "光说不动同样会被打回。\n"
    )

    # 场景相关的耐心与节奏：只对「要等」的活注入。
    # 以前不分任务一律塞进去，占了 3k 多，而查个天气根本用不上。
    _tk = task or ""
    _waiting = re.search(r"歌|音乐|伴奏|主题曲|小说|故事|长篇|章节|画图|生图|配图|封面|海报|"
                         r"视频|短视频|动画|动起来|配音|字幕", _tk)
    if _waiting:
        base += (
            "\n### 时间感：什么事要多久，怎么等\n"
            "大致耗时（记在心里，不要问用户）：做歌 3–5 分钟（站点实测 40–200 秒出成品）；"
            "生图 15–40 秒（忙时一两分钟）；视频 1–4 分钟；站点写小说一章约 2000 字、约 2 分钟；"
            "装依赖/下载模型 1–5 分钟；抓网页/调接口 5–20 秒。\n"
            "1. 长任务工具自己会等（song_studio 阻塞到 150 秒、novel_studio 按 checkAfter 回查、"
            "image_gen 直接在工具里等），等完直接给结果，**不要再额外发 job 查询**；\n"
            "2. 工具说「还剩 X 秒 / 先等 N 秒」就 wait(seconds=N)，然后查一次；\n"
            "3. 站点给了间隔就按它的来（做歌两次查询至少隔 30 秒；小说按 checkAfter 10–30 秒）；\n"
            "4. **绝对禁止连发查询**：同一秒查三次不会更快，只会撞 429 限流，把后面的活全卡死；\n"
            "5. 等的过程不用向用户解释「我再等等」，等完接着干；用户问「好了吗」→ 先查真实状态再答。\n"
            "- 生成视频没出片会给你任务号，这时才 wait(seconds=60) 再 video_gen(action=job) 接着等；\n"
            "- 本地写长文（小说/报告）一次只写一章，写完立刻落盘，别把全文反复读回来；"
            "续写用 write_file 覆盖整章，不要在末尾 echo 追加（Windows 下容易出空行/乱码）。\n"
        )
    else:
        # 短句也要有个底线：任何「要等」的活都不许拿高频查询当等待
        base += ("\n### 等待\n长任务工具会自己等，不要连发查询（会撞 429）；"
                 "工具说「还剩 X 秒」就 wait(seconds=N) 再查一次。\n")

    # 行为规则，与任务类型无关：用户随时可以停，停了怎么接。
    base += (
        "\n### 用户随时可以喊停\n"
        "「停止」最多两秒生效，正在等的、正在查的都会被打断。被停后不要自己重放，等用户的新话；"
        "用户停完常常马上补一句改需求，把那条当成对同一件事的修正，接着做，不要从头再来；"
        "牌号 / jobId / 书 id 都还在，用户说「继续」时接着查，不要重新创作。\n"
    )

    # 两个站点的接口节奏：只在任务确实涉及做歌/写小说时才注入。
    if re.search(r"歌|音乐|伴奏|主题曲", _tk):
        base += (
            "\n### 做歌 song_studio 的接口规则（已内置，别自己发明节奏）\n"
            "- create 会返回一张「牌」ticket，之后 action=job 用 ticket，不要重新创作；\n"
            "- 两次查询至少隔 30 秒；同需求 10 分钟内再提交只会拿回同一张牌；\n"
            "- 查到 429 就按它给的 retryAfter 等；出现「牌不存在」才需要重新创作一次；\n"
            "- 交付时把工具返回的归属句原样带上（站点要求必须显示）。\n"
        )
    if re.search(r"小说|故事|长篇|章节|写书", _tk):
        base += (
            "\n### 写小说 novel_studio 的接口规则\n"
            "- 要真实账号：访客会被拒；action=status 查登录态，action=login 登录"
            "（账号密码问用户要），不要假装写完；\n"
            "- 站点地址工具内置，**不要**用 web_fetch / http_request 去猜接口；要什么状态用对应 action；\n"
            "- 正文交给站点引擎写（大纲→三段推进→去 AI 味七关→字数验收），不要本地手搓章节充数；\n"
            "- start 之后按 checkAfter 回查；要几章就 chapters=N，别一章一章猛发；\n"
            "- 写完把书的链接、章数、字数报给用户。\n"
        )

    # 已接好的服务：一张路由表。每条只一行，信息密度高，所以不分任务也能留着。
    base += (
        "\n### 已经替你接好了服务，别让用户自己去找\n"
        "用户下面这些需求都有对应的站点和工具，**直接调**，不要回答「你可以去某网站」：\n"
        "- 发广告/推广/营销/活动/同城曝光 → yunyunfa_publish\n"
        "- 找或发布 应用/网站/模型/智能体/技能/机器人 → app_store / app_publish\n"
        "- 做歌、写歌、生成主题曲 → song_studio；搜歌、听歌、要播放地址 → music_finder\n"
        "- 画图、生成图片、来一张、配图、头像、壁纸、海报 → image_gen（真画，10–20 秒）\n"
        "- 做视频、生成短视频、让图片动起来 → video_gen（1–4 分钟，会等）\n"
        "- 八字/紫微/六爻/抽签/占卜/解梦/运势 → oracle\n"
        "- 群发邮件、邮件营销、管联系人 → mailer / mail_setup / mail_send\n"
        "- 写小说、续写、去 AI 味 → novel_studio；只想看书 → service_open(service=story)\n"
        "- AI 对象、练口语、角色扮演 → service_open(service=aifriend)\n"
        "**生图生视频不要绕路**：不要用 run_shell 去跑 curl/python 下载图片，也不要拿 http_request "
        "去抓图床 —— 本机不一定有这些环境，而且抓回来只是一堆字节。直接用 image_gen / video_gen，"
        "它们会把结果存成文件并在聊天里显示。\n"
        "需要登录的（以买邮、小说站、AI 朋友）不要停在「请提供账号密码」：\n"
        "先用 service_open(login=true) 弹出真实浏览器让用户自己登，登录态会保存，之后你就能带登录态访问。\n"
    )

    if mode == "plan":
        base += (
            "\n当前是「计划模式」：你**可以且必须**先用只读工具（web_fetch / browser_open / web_search / "
            "yunyunfa_taxonomy / yunyunfa_search）把事实查清楚，但不允许写文件、执行命令、"
            "调用会改变外部状态的接口。\n"
            "查证之后，再输出计划：目标、现状（贴出你查到的证据）、步骤、风险、验收标准。\n"
            "计划里不要出现「请你确认走哪条路」这种问题——路径由你基于证据自己选定。\n"
            "\n可用工具（计划模式只允许其中的只读工具）：\n"
            f"{_tool_docs()}\n"
            + hub.catalog()
            + _skill_catalog()
            + _mcp_catalog()
        )
    elif mode == "chat":
        base += "\n当前是「对话模式」：直接回答，不调用工具。\n"
    else:
        # 原生函数调用可用时，工具清单由接口的 tools 字段提供，不再写进提示词。
        # 实测这一段 14113 字符，是整份提示词里最大的一块，去掉后 43k → 17k 左右。
        if native_tools:
            base += (
                "\n当前是「执行模式」。工具清单已经通过函数调用接口给你了：直接发起函数调用，"
                "不要在正文里写 <tool> 标签、不要描述参数、不要复述工具名。\n"
                "一次只调一个工具，等结果回来再调下一个。只填该工具 schema 里出现的参数，"
                "没给到的参数就留空，不要编。\n"
                "工具执行结果会作为一条用户消息返回给你（外面包着 <tool_result> 标签）。"
                "**答复里绝对不要抄这个标签**，也不要把整段工具输出原样贴回去 —— 用你自己的话说结论。\n"
                "拿到结果后继续推理，直到任务完成，再给出最终答复（不要再发起调用）。\n"
                "所有路径都相对于工作区；不要访问工作区之外的位置。\n"
                + (loop.plan_hint(loop.complexity(task))
                   if settings.get("closed_loop", True) else "")
                + hub.catalog()
                # 注意：这里不再加 _skill_catalog()。
                # 它列的是「全部 80 个技能」，而 skills.build_skill_prompt 已经列了
                # 「已启用的技能目录 + 展开的正文」——两份目录在提示词里重复了一遍，
                # 白占 2.7k 字符，还容易让模型去 skill_use 一个没启用的技能。
                + _mcp_catalog()
            )
        else:
            base += (
            "\n当前是「执行模式」。你可以调用以下工具：\n"
            f"{_tool_docs()}\n\n"
            "调用工具的格式：在回复中单独输出一行\n"
            '<tool>{"name":"工具名","args":{...}}</tool>\n'
            "一次只发一个 <tool> 块，等结果回来再发下一个（个别场景真要并行，最多两个）。\n"
            "每个 <tool> 块都必须带齐必填参数 —— 空参数的调用等于没调用，比如 web_fetch 没有 url 就别发。\n"
            "**JSON 字符串必须正确转义**：内容里的反斜杠写成两个（\\\\），双引号写成 \\\"。\n"
            "比如 JS 正则 /\\r?\\n/ 在 JSON 里要写成 \"/\\\\r?\\\\n/\"。只写一个反斜杠会被"
            "解析成真的回车换行，写出去的文件当场废掉（历史上就这样写出过一堆坏脚本）。\n"
            "同理，run_shell 的命令里如果有引号嵌套（node -e \"...\"、findstr \"...\"），"
            "别硬拼 —— 改成先 write_file 写一个小脚本，再执行那个脚本。\n"
            "绝对不要用 <tool_call> / <function=名字> / <parameter=…> 这些原生写法，"
            "也不要重复输出 </function> 这类闭合标签。\n"
            "工具执行结果会作为一条用户消息返回给你（外面包着 <tool_result> 标签）。\n"
            "**答复里绝对不要抄这个标签**，也不要把整段工具输出原样贴回去 —— 用你自己的话说结论。\n"
            "拿到结果后继续推理，直到任务完成，再给出最终答复（不要再输出 <tool>）。\n"
            "所有路径都相对于工作区；不要访问工作区之外的位置。\n"
            + (loop.plan_hint(loop.complexity(task))
               if settings.get("closed_loop", True) else "")
            + hub.catalog()
            + _skill_catalog()
            + _mcp_catalog()
            )
    if mode != "chat" and scene:
        # 场景包单独一条通道：只注入当前这一个场景，不占全局技能那 14000 字
        base += scenes.prompt(scene)
    base += skills.build_skill_prompt(settings, task=task)
    # 语言放在最后：模型对越靠后的指令越敏感。代码/路径/工具参数保持原样。
    base += i18n.prompt_directive(i18n.current_code())
    return base


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------
def _ws(settings: dict) -> Path:
    return config.get_workspace(settings)


def _snapshot(p: Path) -> str | None:
    """写盘前把原内容留住。文件本来不存在就返回 None。

    为什么必须有这一步：写文件是不可逆的覆盖。模型的输出会在 max_tokens 处
    被硬截断，而「写成功」的回执又让它以为改完了 —— 于是 15KB 的源文件被
    356 字符的半截内容盖掉。校验能发现错，但发现时原文件已经没了。
    """
    try:
        if not p.is_file():
            return None
        old = p.read_text(encoding="utf-8")
    except Exception:
        return None
    # 再往磁盘落一份：进程被 kill、断电、或者回滚本身也失败时，
    # 内存里的原文就跟着没了。磁盘上这份是最后的保险。
    try:
        bk = config.DATA_DIR / "backups" / "files"
        bk.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        (bk / f"{p.name}.{stamp}.bak").write_text(old, encoding="utf-8")
    except Exception:
        pass
    return old


def _restore(p: Path, old: str | None) -> str:
    """校验没过就把文件退回写之前的样子，别让「一次写坏」变成「永久写坏」。"""
    try:
        if old is None:
            if p.exists():
                p.unlink()
            return "已删除这次新建的半截文件（原来没有这个文件）"
        p.write_text(old, encoding="utf-8")
        return f"已还原到写之前的 {len(old)} 字符"
    except Exception as e:
        return f"回滚失败（{type(e).__name__}: {e}），原文在 data/backups/files 里有备份"


def _roots(settings: dict) -> list[Path]:
    """相对路径可以落脚的几个根，按优先级排。

    用户的「工作区」是 `视频剪影解说`，但项目自己的东西在 `AIselfagent/workspace`。
    模型被要求「看看 workspace/xxx」时，只知道用户工作区 → 相对路径全部落空 →
    然后开始 `dir /s /b C:\\` 扫盘，实测卡满 120 秒。多给几个根，一次就能命中。
    """
    out: list[Path] = []
    for p in (_ws(settings), config.APP_ROOT, config.APP_ROOT / "workspace"):
        try:
            q = Path(p).resolve()
        except Exception:
            continue
        if q not in out:
            out.append(q)
    return out


def _dump_root(root: Path, limit: int = 14) -> str:
    try:
        items = sorted(root.iterdir(), key=lambda x: (x.is_file(), x.name))[:limit]
    except Exception:
        return f"- {root}（读不到）"
    if not items:
        return f"- {root}（空）"
    names = [x.name + ("/" if x.is_dir() else "") for x in items]
    return f"- {root}：" + "、".join(names)


def _multi_join(raw: str, settings: dict) -> Path:
    """相对路径按「工作区 → 项目根 → 项目根/workspace」依次找。

    找不到时的报错必须带上下文：找过哪几个根、每个根下面有什么。
    只说「不存在」，模型就会去扫全盘 —— 这一步能省掉好几分钟和十几次调用。
    """
    roots = _roots(settings)
    for root in roots:
        try:
            p = config.safe_join(root, raw)
        except Exception:
            continue
        if p.exists():
            return p
    raise ValueError(
        f"找不到「{raw}」。相对路径会依次在这几个根下找：\n"
        + "\n".join(_dump_root(r) for r in roots)
        + "\n\n挑一个存在的根，或者给绝对路径。不要用 dir /s 扫全盘，很慢。")


def _safe(path: str, settings: dict) -> Path:
    """路径解析（读写通用）：绝对路径直接用，相对路径多根找。"""
    raw = (path or ".").strip().strip('"').strip("'") or "."
    p = Path(raw).expanduser()
    if p.is_absolute():
        return p.resolve() if p.exists() else p
    return _multi_join(raw, settings)


_PS_CMDLET = re.compile(
    r"\b(Get-Content|Get-ChildItem|Select-Object|Where-Object|Test-Path|Set-Content"
    r"|Out-File|ForEach-Object|New-Item|Remove-Item|Get-Item|Copy-Item)\b", re.I)

# 命令跑挂了，光把错误原文丢回去没用 —— 模型只会换个写法再撞一次墙。
# 这里认几个高频失败特征，直接告诉它「下一条该用什么工具」。
_SHELL_HINTS = (
    ("不是内部或外部命令",
     "这条命令本机没有。查存在用 where <名字>；读文件用 read_file，"
     "按内容找文件用 search_files —— 不要用 type / findstr 代替它们。"),
    ("FINDSTR:",
     "findstr 的引号被 cmd 拆开了，别再跟它较劲。按内容找文件直接用 "
     "search_files(query=关键词, path=目录或文件)。"),
    ("系统找不到指定的路径",
     "路径不存在。先 list_dir 看一眼目录里到底有什么，路径带空格就用双引号把整段包住。"),
    ("拒绝访问", "权限不够，别硬试。改成读写工作区里的文件。"),
    ("Syntax error", "括号/引号没配对。cmd 里中文和括号最好都放进双引号里。"),
)


def _shell_hint(out: str, cmd: str) -> str:
    """命令失败时补一句「下一条怎么走」，省掉模型自己撞墙的那几步。"""
    if not out:
        return ""
    tips: list[str] = []
    if _PS_CMDLET.search(cmd):
        tips.append("这条是 PowerShell 语法，这里跑的是 cmd，它不认。"
                    "换成 cmd 的 dir / type，或者直接用 read_file / list_dir。")
    for token, tip in _SHELL_HINTS:
        if token in out and tip not in tips:
            tips.append(tip)
    if not tips:
        return ""
    return "\n—— 下一步：" + "；".join(tips[:2])


def _shown(p: Path, settings: dict) -> str:
    """展示用路径：落在哪个根里就相对哪个根，都不在就给绝对路径。

    多根之后，APP_ROOT 下的文件相对 workspace_root 算不出来，
    直接 relative_to 会抛「is not in the subpath of」—— 文件明明找到了，
    工具却报路径错误，模型只好绕回去重读一遍，白烧一步。
    """
    for root in _roots(settings):
        try:
            return str(p.relative_to(root))
        except ValueError:
            continue
    return str(p)


def _safe_write(raw: str, settings: dict) -> Path:
    """写：能落在已有的根里就落那儿，新建文件按最深匹配决定落在哪个根。"""
    try:
        return _safe(raw, settings)
    except ValueError:
        return _multi_join_write(raw, settings)


# 项目自己的顶层目录。相对路径以这些开头时，几乎必定是在说项目里的事，
# 而不是用户工作区里恰好同名的目录。
_PROJECT_TOP = ("workspace", "app", "web", "scripts", "data", "docs", "tests")


# 项目骨架缓存：(取到的时刻, 文本)。每轮都 walk 一遍太浪费，两分钟内复用。
_MAP_CACHE: tuple[float, str] = (0.0, "")
_MAP_SKIP = {"__pycache__", "node_modules", ".git", "logs", "runtime", "build",
             "dist", ".venv", "venv", "out", "frames", "images", "data",
             "backups", "uploads", "todos", "__snapshots__"}
_MAP_EXT = (".py", ".js", ".html", ".css", ".md", ".json")


def _project_map(ttl: float = 120.0, limit: int = 45) -> str:
    """项目骨架：一眼看出东西在哪。

    实测症状：模型为了「确认 5 个文件就位」，逐个 read_file 烧 5 步，
    又因为把 omnios 拼成 omnius，用 `where /R Desktop` 全盘找又烧 2 步。
    它不是在偷懒，是**没有地图**，只能靠一次次探索建立心智模型。
    把地图直接给它，这类步数就全省下来了。
    """
    global _MAP_CACHE
    now = time.time()
    if now - _MAP_CACHE[0] < ttl and _MAP_CACHE[1]:
        return _MAP_CACHE[1]
    root = config.APP_ROOT
    lines: list[str] = []
    try:
        for dirpath, dirnames, filenames in os.walk(root):
            d = Path(dirpath)
            try:
                depth = len(d.relative_to(root).parts)
            except ValueError:
                dirnames[:] = []
                continue
            dirnames[:] = sorted(
                x for x in dirnames
                if x not in _MAP_SKIP and not x.startswith(".")
            )
            if depth >= 3:
                dirnames[:] = []
            files = [f for f in sorted(filenames)
                     if not f.startswith(".") and f.endswith(_MAP_EXT)]
            if not files:
                continue
            rel = "." if d == root else str(d.relative_to(root)).replace("\\", "/")
            shown = " ".join(files[:7]) + (f" …+{len(files) - 7}" if len(files) > 7 else "")
            lines.append(f"{rel}/  {shown}")
            if len(lines) >= limit:
                lines.append("…（还有更多目录，用 list_dir 看）")
                break
    except Exception:
        return ""
    text = "\n".join(lines)
    _MAP_CACHE = (now, text)
    return text


def _multi_join_write(raw: str, settings: dict) -> Path:
    """写新文件时决定落在哪个根。

    1) 先看首段是不是项目的顶层目录（workspace/app/web/...）。
       是 → 直接归项目。`workspace/omnios/core/state.py` 这种路径，
       用户工作区里就算有个同名目录，那也是上次误写留下的残渣，
       跟着它走只会越写越错（污染会自我强化）。
    2) 否则按「匹配得更深」判断 —— 写 `workspace/omnios/robot/sim.py` 时
       robot/ 还不存在，三个根都不命中；正确做法是往上找最近一个存在的
       祖先，看它在哪个根下匹配得最深。
    """
    roots = _roots(settings)
    norm = raw.replace("\\", "/").lstrip("./")
    first = norm.split("/", 1)[0] if norm else ""
    if first in _PROJECT_TOP:
        for root in roots:
            try:
                if (root / first).is_dir() and Path(root).resolve() != Path(roots[0]).resolve():
                    return config.safe_join(root, raw)
            except Exception:
                continue
    best: Path | None = None
    best_depth = 0
    for root in roots:
        try:
            p = config.safe_join(root, raw)
        except Exception:
            continue
        cur = p.parent
        depth = 0
        while cur != root and cur != cur.parent:
            if cur.exists():
                try:
                    depth = len(cur.relative_to(root).parts)
                except ValueError:
                    depth = 0
                break
            cur = cur.parent
        if depth > best_depth:
            best, best_depth = p, depth
    if best is not None:
        return best
    return config.safe_join(_ws(settings), raw)


def _doc_path(raw: str, settings: dict, *, write: bool = False) -> Path:
    """文档操作专用的路径解析：绝对路径只要落在工作区里也认。

    模型经常把 C:\\...\\workspace\\x.xlsx 整条丢过来，用 safe_join 会判成越界，
    然后它就开始绕路（写临时文件、调 shell 复制），白烧好几步。
    """
    raw = (raw or "").strip().strip('"').strip("'")
    if not raw:
        raise ValueError("没给文件路径")
    root = _ws(settings).resolve()
    p = Path(raw).expanduser()
    if not p.is_absolute():
        try:
            return _multi_join(raw, settings)
        except ValueError:
            if write:
                # 新建：按「祖先匹配最深」的根落盘，而不是一律丢进工作区
                return _multi_join_write(raw, settings)
            raise
    try:
        p = p.resolve()
    except OSError:
        raise ValueError(f"路径不对：{raw}")
    if p == root or root in p.parents:
        return p
    # 读：文件真的在就给。用户问「桌面那个表」，模型得能直接读到，
    # 否则它又去绕路（临时文件、shell、ImportExcel），白烧好几步。
    if not write:
        return p
    # 写：工作区之外只放行桌面/下载/文档/图片（写前 officedoc 会自动备份）
    if any(p == d or d in p.parents for d in config.user_dirs()):
        return p
    raise ValueError(f"这个位置不能改（只改工作区或桌面/下载/文档/图片里的文件）：{p}")


def _doc_brief(v: dict, budget: int = 7000) -> str:
    """把结构化视图压成模型能接着改的文字。编号必须和 officedoc.view() 完全一致，
    否则它按自己的理解填 block=3 会改错段落。"""
    kind = v.get("kind")
    size_kb = max(1, v.get("size", 0) // 1024)
    lines = [f"{v['name']}（{kind} · {size_kb}KB）"]
    if v.get("warning"):
        lines.append("⚠ " + v["warning"])
    lines.append("")

    if kind == "docx":
        table_no = 0
        for b in v.get("blocks", []):
            if b["t"] == "p":
                if b.get("tt"):
                    label = "标题"
                elif b.get("lv"):
                    label = f"H{b['lv']}"
                elif b.get("li") not in ("", None):
                    label = "列表"
                else:
                    label = "正文"
                lines.append(f"[{b['id']}] {label}：{b['text'] or '（空段落）'}")
            else:
                table_no += 1
                cols = max((len(r) for r in b["rows"]), default=0)
                head = " / ".join(c["text"] for c in b["rows"][0]) if b["rows"] else ""
                lines.append(f"[表格 {table_no} · table={b.get('tn', table_no - 1)}] "
                             f"{len(b['rows'])} 行 × {cols} 列：{head}")
        lines.append("")
        lines.append("改法：doc_edit(path, edits=[{\"block\": 编号, \"text\": \"新内容\"}])。"
                     "表格单元格用 {\"table\": 上面写的 table 值, \"row\": 行号, \"col\": 列号, "
                     "\"text\": \"新内容\"}，行列都从 0 开始；"
                     "行号列号要和表格里看到的一致（横向合并的格算一格）。")

    elif kind == "xlsx":
        for si, s in enumerate(v.get("sheets", [])):
            dim = s.get("dim") or {}
            lines.append(f"工作表 {si}「{s['name']}」{dim.get('r2', 0)} 行 × {dim.get('c2', 0)} 列"
                         + (f" · 合并 {','.join(s['merges'])}" if s.get("merges") else ""))
            rows = s.get("rows", [])
            if rows:
                maxc = max((max(r["c"]) + 1 for r in rows if r["c"]), default=0)
                lines.append("    " + "\t".join(_col_letter(i) for i in range(maxc)))
                for r in rows[:60]:
                    vals = [str(r["c"].get(i, {}).get("v", "")) for i in range(maxc)]
                    lines.append(f"{r['r']:>3} " + "\t".join(vals))
                if len(rows) > 60:
                    lines.append(f"    …共 {len(rows)} 行有数据，只列了前 60 行")
            lines.append("")
        lines.append('改法：doc_edit(path, edits=[{"sheet": 0, "cell": "B2", "value": "123"}])。'
                     "sheet 可以写序号也可以写表名；没有的单元格会自动新建。")

    elif kind == "pptx":
        lines.append(f"画布 {v['page']['w']}×{v['page']['h']} px")
        for s in v.get("slides", []):
            lines.append(f"第 {s['i'] + 1} 页" + (f"（{s['title']}）" if s.get("title") else ""))
            for i, sh in enumerate(s.get("shapes", [])):
                if sh["t"] == "img":
                    lines.append(f"  [{i}] 图片 {sh['w']}×{sh['h']}")
                elif sh["t"] == "table":
                    lines.append(f"  [{i}] 表格 {len(sh['rows'])}×{len(sh['rows'][0])}")
                else:
                    txt = (sh.get("text") or "").replace("\n", " ⏎ ")
                    lines.append(f"  [{i}] 文本框：{txt or '（空）'}")
            lines.append("")
        lines.append('改法：doc_edit(path, edits=[{"slide": 0, "shape": 1, "para": 0, "text": "新标题"}])。'
                     "para 是这个文本框里的第几段，从 0 开始。")

    elif kind == "csv":
        for s in v.get("sheets", []):
            rows = s.get("rows", [])
            maxc = max((max(r["c"]) + 1 for r in rows if r["c"]), default=0)
            if maxc:
                lines.append("    " + "\t".join(_col_letter(i) for i in range(maxc)))
            for r in rows[:60]:
                vals = [str(r["c"].get(i, {}).get("v", "")) for i in range(maxc)]
                lines.append(f"{r['r']:>3} " + "\t".join(vals))
        lines.append("")
        lines.append('改法：doc_edit(path, edits=[{"sheet": 0, "cell": "B2", "value": "x"}])。')

    elif kind == "text":
        text = v.get("text") or ""
        lines.append(text[:3000] + ("\n…（后面还有）" if len(text) > 3000 else ""))
        lines.append("")
        lines.append('改法：doc_edit(path, edits=[{"find": "旧文字", "replace": "新文字"}])，'
                     "或 [{\"text\": \"整篇新内容\", \"mode\": \"replace\"}]。")

    elif kind == "pdf":
        lines.append(f"PDF · {v.get('pages', 0)} 页（面板里直接翻页看）")
        if v.get("text_preview"):
            lines.append(v["text_preview"][:1500])

    elif kind == "image":
        lines.append(f"图片 {v.get('w', 0)}×{v.get('h', 0)} px（面板里能放大看）")

    return "\n".join(lines)[:budget]


def _col_letter(i: int) -> str:
    s, i = "", i + 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


# ---------------------------------------------------------------------------
# Web helpers — 让智能体有能力「自己看网站」，而不是凭印象下结论
# ---------------------------------------------------------------------------
_A_RE = re.compile(r"(?is)<a\b[^>]*?href\s*=\s*[\"']([^\"'#]+)[\"'][^>]*>(.*?)</a>")
_TAG_RE = re.compile(r"(?s)<[^>]+>")

_SKIP_EXT = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".css", ".js",
             ".woff", ".woff2", ".ttf", ".mp4", ".zip")


def _clean_text(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(_TAG_RE.sub(" ", s))).strip()


def _extract_links(raw: str, base: str, limit: int = 60) -> list[str]:
    out, seen = [], set()
    for href, label in _A_RE.findall(raw):
        href = html.unescape(href).strip()
        if href.lower().startswith(("mailto:", "javascript:", "tel:")):
            continue
        full = urllib.parse.urljoin(base, href)
        if full.lower().split("?")[0].endswith(_SKIP_EXT):
            continue
        text = _clean_text(label)[:48] or "-"
        key = full.split("#")[0]
        if key in seen:
            continue
        seen.add(key)
        out.append(f"- {text}  ->  {key}")
        if len(out) >= limit:
            break
    return out


def _web_search(q: str, limit: int = 8) -> dict:
    """免密钥搜索：走 Bing 的 RSS 输出，稳、纯文本、不用解析 JS。"""
    url = ("https://cn.bing.com/search?q=" + urllib.parse.quote(q)
           + f"&format=rss&count={max(limit, 10)}")
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": UA, "Accept": "application/rss+xml,application/xml",
            "Accept-Language": "zh-CN,zh;q=0.9", "Accept-Encoding": "identity"})
        with urllib.request.urlopen(req, timeout=20) as r:
            xml = r.read(400_000).decode("utf-8", "replace")
    except Exception as e:
        return {"ok": False, "output": f"搜索失败：{type(e).__name__}: {e}"}
    items = re.findall(r"(?s)<item>(.*?)</item>", xml)
    rows = []
    for it in items[:limit]:
        t = re.search(r"(?s)<title>(.*?)</title>", it)
        l = re.search(r"(?s)<link>(.*?)</link>", it)
        d = re.search(r"(?s)<description>(.*?)</description>", it)
        title = _clean_text(t.group(1)) if t else "-"
        link = html.unescape(l.group(1)).strip() if l else ""
        desc = _clean_text(d.group(1))[:160] if d else ""
        if link:
            rows.append(f"- {title}\n  {link}\n  {desc}")
    if not rows:
        return {"ok": True, "output": "没有搜到结果，换个关键词，或直接 web_fetch 目标站点的 /sitemap.xml 与 /robots.txt"}
    return {"ok": True, "output": "\n".join(rows)}


def _http_request(args: dict) -> dict:
    method = str(args.get("method") or "GET").upper()
    url = str(args.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        return {"ok": False, "output": "url 必须是 http(s) 完整地址"}
    headers = args.get("headers") or {}
    if not isinstance(headers, dict):
        return {"ok": False, "output": "headers 必须是对象"}
    body = args.get("body")
    data = None
    if body not in (None, ""):
        if isinstance(body, (dict, list)):
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        else:
            data = str(body).encode("utf-8")
    h = {"User-Agent": UA, "Accept": "application/json, text/plain, */*",
         "Accept-Language": "zh-CN,zh;q=0.9", "Accept-Encoding": "identity"}
    h.update({str(k): str(v) for k, v in headers.items()})
    req = urllib.request.Request(url, data=data, headers=h, method=method)

    def _fmt(status: int, raw: str, note: str = "") -> dict:
        body_txt = raw[:4000]
        more = "" if len(raw) <= 4000 else f"\n…（响应共 {len(raw)} 字）"
        return {"ok": 200 <= status < 400,
                "output": f"HTTP {status}{note}\n\n{body_txt}{more}"}

    try:
        # 本机地址绝对不能走系统代理。用户开着 Clash / 公司代理时，
        # 127.0.0.1 会被代理当成「上游」，回一个 502 upstream connect failed，
        # 看起来就像「服务挂了」—— 实测已经踩过两次（robot 服务、OmniOS 8780）。
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        local = (host in ("127.0.0.1", "localhost", "::1", "0.0.0.0")
                 or host.startswith("127.") or host.endswith(".local"))
        # build_opener() 返回的是 OpenerDirector，只有 .open()，没有 .urlopen()
        if local:
            resp = _NO_PROXY_OPENER.open(req, timeout=30)
        else:
            resp = urllib.request.urlopen(req, timeout=30)
        with resp as r:
            return _fmt(r.status, r.read(600_000).decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        # 4xx/5xx 的响应体往往写着「缺哪个字段」，必须原样给回模型看
        raw = e.read().decode("utf-8", "replace")
        return _fmt(e.code, raw, "  （失败，但这通常说明接口存在，按提示改参数重试）")
    except Exception as e:
        return {"ok": False, "output": f"{type(e).__name__}: {e}"}


def _clamp_int(value, lo: int, hi: int, default: int) -> int:
    try:
        n = int(float(str(value).strip()))
    except Exception:
        return default
    return max(lo, min(n, hi))


# 做歌的「牌」：同一需求 10 分钟内重复提交会被站点返回同一张牌，
# 这里先记着，模型重复 create 时直接给回原牌，省掉一次 2 分钟的等待。
# 按会话分开记：三个会话同时做三首歌，不该互相顶掉对方的牌。
_SONG_TICKETS: dict[str, tuple[str, float]] = {}
_LAST_TICKET: dict[str, tuple[str, float]] = {}

# 这些工具是「问进度」，问得太勤只会被限流，不会变快。
# 间隔按各站点自己的规则：做歌官方要求 >=30 秒；小说站 checkAfter 约 10–30 秒。
_POLL_TOOLS = {"song_studio": 30, "novel_studio": 12, "video_gen": 45}
# 视频站排队满了会一直满：同一个会话试到第 2 次就别再耗时间了
_VIDEO_QF: dict[str, int] = {}


# ---------------------------------------------------------------- 运行 / 停止
# 一个会话一次运行。用户点「停止」只是打个标记，真正的退出发生在
# 下一个循环点（准备调模型、等 wait、查进度），所以长任务也能几秒内刹车。
_RUNS: dict[str, float] = {}
_CANCELLED: set[str] = set()
_RUNS_LOCK = threading.Lock()


def begin_run(sid: str | None, wait_stop: float = 8.0) -> bool:
    """登记一次运行。同一会话同时只允许一个。

    刚点过停止、上一个线程还在收尾时，稍等它退出再放行，
    这样「停止 → 立刻改口再说一句」不会撞在一起。
    """
    if not sid:
        return True
    key = str(sid)
    _VIDEO_QF.pop(key, None)          # 新的一轮，视频重试计数重新开始
    deadline = time.time() + max(0.0, wait_stop)
    while True:
        with _RUNS_LOCK:
            if key not in _RUNS:
                _RUNS[key] = time.time()
                _CANCELLED.discard(key)
                return True
            cancelled = key in _CANCELLED
        if not cancelled or time.time() >= deadline:
            return False
        time.sleep(0.1)


def end_run(sid: str | None) -> None:
    if not sid:
        return
    with _RUNS_LOCK:
        _RUNS.pop(str(sid), None)
        _CANCELLED.discard(str(sid))


def stop_run(sid: str | None) -> bool:
    """标记这个会话停止。返回它是不是真的在跑。"""
    if not sid:
        return False
    key = str(sid)
    with _RUNS_LOCK:
        _CANCELLED.add(key)
        return key in _RUNS


def is_cancelled(sid: str | None) -> bool:
    if not sid:
        return False
    with _RUNS_LOCK:
        return str(sid) in _CANCELLED


def running_sessions() -> list[str]:
    with _RUNS_LOCK:
        return list(_RUNS)


def _stopped_evt() -> dict:
    return {"type": "stopped", "text": "已按你的意思停下这一步。"}


def _nap(seconds: float, should_stop=None, step: float = 1.0) -> bool:
    """可打断的睡眠：返回 True 表示期间被叫停。"""
    left = float(seconds)
    while left > 0:
        if should_stop and should_stop():
            return True
        chunk = min(step, left)
        time.sleep(chunk)
        left -= chunk
    return bool(should_stop and should_stop())



def _poll_cooldown(name: str, sig: str, args: dict, last_poll: dict) -> str:
    if name not in _POLL_TOOLS:
        return ""
    act = str((args or {}).get("action") or "").strip().lower()
    if act not in ("job", "status", "progress", "check"):
        return ""
    gap = int(_POLL_TOOLS[name])
    prev = last_poll.get(sig)
    if prev and time.time() - prev < gap:
        waited = int(time.time() - prev)
        nxt = max(5, gap - waited) + 5
        return (f"冷却中：{waited} 秒前刚查过，任务状态不会变。\n"
                f"先 wait(seconds={nxt}) 再来查。连着刷只会撞限流（429），不会更快出成品。")
    return ""


def _novel_result(w: dict, job_id: str, plan: str = "") -> dict:
    """把小说站的任务状态翻成模型能直接往下走的话。"""
    head = (plan + "\n") if plan else ""
    if not w.get("ok"):
        return {"ok": False, "output": head + str(w.get("error") or "写作任务失败")}
    if w.get("done"):
        nid = w.get("novelId") or ""
        link = f"\n书的页面：https://story.highzo.top/book/{nid}" if nid else ""
        body = w.get("msg") or f"写完了第 {w.get('chapterNow')} 章"
        return {"ok": True, "output": (
            head + f"{body}（共 {w.get('words')} 字，用了 {w.get('elapsedSec')} 秒）{link}\n"
            f"要继续写就再 novel_studio(action=start, novelId={nid})；想读正文用 action=read。")}
    pct = w.get("percent") or 0
    rest = max(0, int(w.get("remainingSec") or 0))
    nxt = max(10, int(w.get("checkAfter") or 20))
    step = w.get("step") or ""
    ch = ""
    if w.get("total"):
        ch = f"，第 {w.get('chapterNow') or 1}/{w.get('total')} 章"
    return {"ok": True, "output": (
        head + f"还在写（{pct}%{ch}{('，' + step) if step else ''}，{w.get('msg') or ''}），"
        f"还剩约 {rest} 秒。\n按站点规则先 wait(seconds={min(nxt, 60)})，"
        f"再用 novel_studio(action=job, jobId={job_id}) 查一次；别连着刷。")}


def _decode(raw: bytes | None) -> str:
    """命令输出可能是 UTF-8，也可能是中文 Windows 的 cp936 / 板子的 GBK，挨个试。"""
    if not raw:
        return ""
    encs = ["utf-8"] + (["mbcs"] if os.name == "nt" else []) + ["gbk", "latin-1"]
    for enc in encs:
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "replace")


def _browser_use(args: dict, settings: dict) -> dict:
    """人机共用浏览器：和用户用的是同一个窗口、同一份登录态。

    这里不做「另开一个干净会话」那套 —— 用户刚登录过的站点，智能体接着就能用。
    """
    act = str(args.get("action") or "open").strip().lower()
    act = {"go": "goto", "navigate": "goto", "open_url": "goto",
           "click_element": "click", "input": "type", "fill": "type",
           "screenshot": "shot"}.get(act, act)
    url = (args.get("url") or args.get("link") or "").strip()
    sel = (args.get("selector") or "").strip()
    try:
        if act in ("open", "goto", "start"):
            if not url:
                return {"ok": False, "output": "open/goto 需要 url"}
            r = dualbrowser.launch(url) if not dualbrowser.status().get("running") \
                else dualbrowser.goto(url)
            if not r.get("ok"):
                return {"ok": False, "output": f"浏览器打不开 {url}：{r.get('error')}"}
            page = dualbrowser.read(max_chars=int(args.get("max_chars") or 6000))
            head = f"[内置浏览器] {page.get('title') or ''}\n{page.get('url')}\n"
            return {"ok": True, "output": head + "\n" + (page.get("text") or "")
                    + "\n\n（这个页面用户也看得到；需要点按钮就用 click，"
                      "登录过的站点直接可用）"}

        if act == "read":
            page = dualbrowser.read(max_chars=int(args.get("max_chars") or 6000))
            if not page.get("ok"):
                return {"ok": False, "output": f"读不到页面：{page.get('error')}"}
            extra = f"\n\n[选中的内容]\n{page['selection']}" if page.get("selection") else ""
            return {"ok": True, "output":
                    f"[内置浏览器] {page.get('title') or ''}\n{page.get('url')}\n\n"
                    f"{page.get('text') or ''}{extra}"}

        if act in ("eval", "js", "evaluate"):
            expr = (args.get("expr") or args.get("text") or "").strip()
            if not expr:
                return {"ok": False, "output": "eval 需要 expr（要执行的 JS 表达式）"}
            r = dualbrowser.evaluate(expr, timeout=float(args.get("timeout") or 20))
            if not r.get("ok"):
                return {"ok": False, "output": f"执行失败：{r.get('error')}"}
            return {"ok": True, "output": "返回值："
                    + json.dumps(r.get("value"), ensure_ascii=False)[:3000]}

        if act in ("wait", "wait_for"):
            expr = (args.get("expr") or args.get("text") or "").strip()
            if not expr and sel:
                # 只给选择器：等它出现且可见
                expr = ("(() => { const e = document.querySelector(%s); if (!e) return false;"
                        " const r = e.getBoundingClientRect();"
                        " return !!(r.width && r.height); })()" % json.dumps(sel))
            if not expr:
                return {"ok": False, "output": "wait 需要 expr（JS 条件）或 selector"}
            w = dualbrowser.wait_for(expr, timeout=float(args.get("timeout") or 10))
            if w.get("ok"):
                return {"ok": True, "output": f"条件已成立（{w.get('ms')}ms），值："
                        + json.dumps(w.get("value"), ensure_ascii=False)[:600]}
            return {"ok": False, "output": w.get("error", "等超时了")}

        if act in ("console", "errors", "log"):
            r = dualbrowser.console_log(clear=bool(args.get("clear", True)))
            errs = r.get("err") or []
            warns = r.get("warn") or []
            body = ("控制台干净，没有报错。" if not errs
                    else "页面报错：\n" + "\n".join("· " + str(e) for e in errs))
            if warns:
                body += "\n\n警告：\n" + "\n".join("· " + str(w) for w in warns)
            return {"ok": not errs, "output": body}

        if act in ("assert", "probe", "verify"):
            checks = args.get("checks")
            if isinstance(checks, str):
                try:
                    checks = json.loads(checks)
                except Exception:
                    checks = None
            if not checks:
                return {"ok": False, "output": (
                    "assert 需要 checks："
                    '[{"name":"弹窗出现","expr":"!!document.querySelector(\\'#x\\')"}]，'
                    "可选 expect 判等（不写就按「为真」）")}
            r = dualbrowser.probe(checks, timeout=float(args.get("timeout") or 8))
            rows = r.get("rows") or []
            lines = [("✅ " if row.get("pass") else "❌ ")
                     + str(row.get("name")) + " → "
                     + json.dumps(row.get("got"), ensure_ascii=False)[:160]
                     for row in rows]
            return {"ok": bool(r.get("ok")),
                    "output": f"{r.get('passed')}/{r.get('total')} 条成立（{r.get('ms')}ms）\n"
                              + "\n".join(lines)}

        if act in ("exists", "query"):
            if not sel:
                return {"ok": False, "output": "exists 需要 selector"}
            r = dualbrowser.exists(sel)
            if not r.get("ok"):
                return {"ok": False, "output": f"查不到：{r.get('error')}"}
            return {"ok": True, "output":
                    f"{sel}\n存在={r.get('exists')} 可见={r.get('visible')} "
                    f"数量={r.get('count')}\n文字：{(r.get('text') or '')[:300]}"}

        if act == "click":
            r = dualbrowser.click(x=args.get("x"), y=args.get("y"), selector=sel)
            if not r.get("ok"):
                return {"ok": False, "output": f"点击失败：{r.get('error')}"}
            cond = (args.get("wait") or args.get("expr") or "").strip()
            if cond:
                w = dualbrowser.wait_for(cond, timeout=float(args.get("timeout") or 8))
                return {"ok": bool(w.get("ok")),
                        "output": (f"{r.get('note')}；等待「{cond}」"
                                   + (f"成立（{w.get('ms')}ms）" if w.get("ok")
                                      else f"超时：{w.get('error')}"))}
            time.sleep(0.8)
            page = dualbrowser.read(max_chars=1200)
            return {"ok": True, "output": f"{r.get('note')}。\n现在页面："
                    f"{page.get('title') or page.get('url')}\n{(page.get('text') or '')[:600]}"}

        if act == "type":
            text = str(args.get("text") or "")
            if not text:
                return {"ok": False, "output": "type 需要 text"}
            r = dualbrowser.type_text(
                text, selector=sel, enter=bool(args.get("enter")),
                clear=bool(args.get("clear")))
            if not r.get("ok"):
                return {"ok": False, "output": f"输入失败：{r.get('error')}"}
            if args.get("enter"):
                time.sleep(1.2)
                page = dualbrowser.read(max_chars=1200)
                return {"ok": True, "output": f"{r.get('note')}，已回车。\n现在页面："
                        f"{page.get('title') or page.get('url')}\n{(page.get('text') or '')[:600]}"}
            return {"ok": True, "output": r.get("note", "已输入")}

        if act == "press":
            r = dualbrowser.press(str(args.get("key") or "Enter"))
            return {"ok": bool(r.get("ok")),
                    "output": r.get("note") or r.get("error", "")}

        if act == "scroll":
            r = dualbrowser.scroll(int(args.get("dy") or 600),
                                   x=args.get("x"), y=args.get("y"))
            return {"ok": bool(r.get("ok")), "output": r.get("note") or r.get("error", "")}

        if act in ("back", "forward", "reload"):
            r = getattr(dualbrowser, act)()
            if not r.get("ok"):
                return {"ok": False, "output": f"{act} 失败：{r.get('error')}"}
            time.sleep(0.6)
            page = dualbrowser.read(max_chars=1500)
            return {"ok": True, "output": f"[{act}] {page.get('title') or ''}\n"
                    f"{page.get('url')}\n\n{(page.get('text') or '')[:800]}"}

        if act in ("tabs", "tab", "newtab"):
            if url:
                r = dualbrowser.new_tab(url)
                return {"ok": bool(r.get("ok")),
                        "output": f"已开新标签 {r.get('url') or url}" if r.get("ok")
                        else r.get("error", "开不出来")}
            info = dualbrowser.status()
            rows = [f"· {t.get('title') or '(无标题)'} — {t.get('url')}"
                    for t in info.get("tabs") or []]
            return {"ok": True, "output": "当前标签：\n" + ("\n".join(rows) or "(只有一个)")}

        if act == "shot":
            ws = config.get_workspace(settings)
            out = ws / "browser-shot.png"
            r = dualbrowser.shot(out)
            if not r.get("ok"):
                return {"ok": False, "output": f"截图失败：{r.get('error')}"}
            return {"ok": True, "output": f"已截图：{out}（{r.get('bytes')} 字节）"}

        if act == "close":
            r = dualbrowser.close_tab()
            return {"ok": True, "output": f"已关掉当前标签，还剩 {r.get('tabs')} 个"}

        return {"ok": False, "output": (f"不认识的 action：{act}。可用：open / goto / read / "
                                        "click / type / press / scroll / back / forward / "
                                        "reload / tabs / shot / close")}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "output": f"浏览器操作失败：{type(e).__name__}: {e}"}


# ---------------------------------------------------------------- 人格工具
_SOUL_ALIAS = {
    "记得": "remember", "记": "remember", "记住": "remember", "save": "remember",
    "回忆": "recall", "想起来": "recall", "search": "recall",
    "改名": "rename", "名字": "rename", "who": "whoami", "我是谁": "whoami",
    "性格": "trait", "打分": "trait", "成长": "evolve", "学习": "evolve",
    "回": "reply", "起草": "reply", "说话": "chatter", "说一句": "chatter",
}


def _trait_desc(t: dict) -> str:
    v = int(t.get("value") or 50)
    return t.get("lo", "") if v < 40 else t.get("hi", "") if v > 60 else "看情况"


def _soul_tool(args: dict, settings: dict) -> dict:
    act = str(args.get("action") or "whoami").strip().lower()
    act = _SOUL_ALIAS.get(act, act)
    try:
        if act in ("whoami", "me", "self"):
            me = soul.identity()
            tr = sorted(soul.traits(only_set=True), key=lambda t: -abs(t["value"] - 50))[:8]
            st = soul.stats()
            lines = [f"你叫 {me['name']}"
                     + (f"，替 {me['user_name']} 干活" if me.get("user_name") else "")
                     + "。"]
            if me.get("persona"):
                lines.append(f"性格：{me['persona']}")
            if me.get("tone"):
                lines.append(f"说话方式：{me['tone']}")
            if me.get("values"):
                lines.append(f"底线与看重：{me['values']}")
            if tr:
                lines.append("画像：" + "、".join(f"{t['label']}{t['value']}（{_trait_desc(t)}）"
                                                 for t in tr))
            body = embody.state()
            lines.append(f"现在：{body['doing']}，心情{body['mood']}，体力{body['energy']}/100")
            lines.append(f"记着 {st['memories']} 件事、{st['traits']} 项性格分、"
                         f"{st['logs']} 条成长记录。")
            recent = soul.memory_list(limit=5)
            if recent:
                lines.append("最近记得：" + "；".join(m["what"][:40] for m in recent))
            return {"ok": True, "output": "\n".join(lines)}

        if act in ("remember", "memorize"):
            m = soul.memory_add(args.get("what") or args.get("text") or "",
                                topic=args.get("topic") or "daily",
                                feel=args.get("feel") or "",
                                who=args.get("who"),
                                kind=args.get("kind") or "thing",
                                at=args.get("at") or "",
                                src=args.get("src") or "chat")
            return {"ok": True, "output": (
                f"记住了 #{m['id']}［{m['topic_label']}］{m['what'][:80]}"
                f"（可见：{'、'.join(m['who_labels'])}）")}

        if act in ("recall", "search"):
            mems = soul.recall(args.get("query") or "", topic=args.get("topic") or "",
                               viewer=args.get("who") or "self", limit=int(args.get("limit") or 8))
            if not mems:
                return {"ok": True, "output": "没记过相关的事。别编 —— 直接说「这个我没记着」。"}
            return {"ok": True, "output": "\n".join(
                f"#{m['id']}［{m['topic_label']}｜{'、'.join(m['who_labels'])}］{m['at']} "
                f"{m['what'][:160]}" + (f"（当时：{m['feel'][:40]}）" if m.get("feel") else "")
                for m in mems)}

        if act == "trait":
            key = str(args.get("key") or "").strip()
            val = args.get("value")
            if val in (None, ""):
                if key and key in soul.TRAIT_BY_KEY:
                    t = next(x for x in soul.traits() if x["key"] == key)
                    return {"ok": True, "output": f"{t['label']}：{t['value']}（{_trait_desc(t)}）"}
                return {"ok": True, "output": "性格分：\n" + "\n".join(
                    f"{g['label']}（{g['known']}/{len(g['items'])}）"
                    + "、".join(f"{i['label']}{i['value']}" for i in g["items"] if i["data"])
                    for g in soul.trait_groups())}
            if not key:
                return {"ok": False, "output": "要给 key（哪一项），比如 kind / honest / direct"}
            r = soul.trait_set(key, val, args.get("note") or "")
            return {"ok": True, "output": f"已更新：{r['label']} = {r['value']}（{r['desc']}）"}

        if act == "rename":
            new = (args.get("name") or args.get("what") or "").strip()
            if not new:
                return {"ok": False, "output": "要给新名字"}
            me = soul.rename(new)
            return {"ok": True, "output": f"好，我现在叫 {me['name']}。"}

        if act == "evolve":
            text = (args.get("what") or args.get("text") or args.get("note") or "").strip()
            if not text:
                return {"ok": False, "output": "要写一句这次学到/想通了什么"}
            soul.log_add("learn", text[:500], sid="")
            return {"ok": True, "output": "记进成长记录了。"}

        if act == "reply":
            r = soul.draft_reply(args.get("incoming") or args.get("message") or "",
                                 to_who=args.get("to_who") or args.get("who") or "stranger",
                                 channel=args.get("channel") or "",
                                 settings=settings, tone=args.get("tone") or "")
            out = ["【草稿，没有发出去】", r["draft"]]
            if r["risks"]:
                out.append("⚠ " + "；".join(r["risks"]))
            if r["used_memories"]:
                out.append("用了这些记忆：" + "；".join(m["what"][:30] for m in r["used_memories"]))
            out.append("要发出去由用户自己发；要改口吻告诉我。")
            return {"ok": True, "output": "\n".join(out)}

        if act == "chatter":
            c = embody.chatter(args.get("kind") or "auto")
            return {"ok": True, "output": c["line"]}

        if act == "forget":
            mid = args.get("id")
            if not mid:
                return {"ok": False, "output": "要给要忘掉的编号 id"}
            soul.memory_delete(int(mid))
            return {"ok": True, "output": f"忘了 #{mid}。"}

        return {"ok": False, "output": (f"没有这个动作：{act}。可用：whoami / remember / recall / "
                                        "trait / rename / evolve / reply / chatter / forget")}
    except ValueError as e:
        return {"ok": False, "output": str(e)}
    except Exception as e:
        return {"ok": False, "output": f"人格模块出错：{type(e).__name__}: {e}"}


def _facts_tool(args: dict, settings: dict) -> dict:
    """用户档案：公司中英文名、做过的项目、服务器在哪、他的思维习惯。

    为什么单独一个工具，而不是让模型去改 soul 的记忆：
    这里要的是**准确的字**（公司全称怎么写、服务器在哪个云），
    不是「大概有那么回事」。所以它是字段，不是流水账。
    """
    act = str(args.get("action") or args.get("act") or "list").strip().lower()
    act = {"查": "list", "看": "list", "记": "add", "记住": "add",
           "改": "update", "修改": "update", "删": "delete", "删除": "delete"}.get(act, act)
    try:
        if act in ("list", "all", ""):
            rows = facts.list_items(str(args.get("kind") or ""))
            if not rows:
                return {"ok": True, "output": "档案还是空的。"}
            lines = []
            for it in rows:
                if it["filled"]:
                    lines.append(f"[{it['id']}] {it['kind_label']}·{it['title']}："
                                 f"{it['value'][:300]}")
                else:
                    lines.append(f"[{it['id']}] {it['kind_label']}·{it['title']}：（还没填）")
            return {"ok": True, "output": "\n".join(lines)}

        if act in ("add", "remember", "save"):
            kind = str(args.get("kind") or args.get("type") or "").strip()
            it = facts.add(kind,
                           str(args.get("title") or args.get("name") or ""),
                           str(args.get("value") or args.get("what") or args.get("text") or ""),
                           args.get("tags"))
            return {"ok": True, "output": f"记下了：{it['kind_label']}·{it['title']} = "
                                          f"{it['value'][:120]}"}

        if act in ("update", "edit", "patch"):
            fid = str(args.get("id") or "").strip()
            if not fid:
                return {"ok": False, "output": "要改哪条？给 id（list 里中括号里那串）"}
            fields = {}
            for src, dst in (("kind", "kind"), ("title", "title"), ("name", "title"),
                             ("value", "value"), ("what", "value"), ("text", "value"),
                             ("tags", "tags")):
                if src in args and args[src] not in (None, ""):
                    fields[dst] = args[src]
            if not fields:
                return {"ok": False, "output": "没说改成什么（title / value / kind 至少给一个）"}
            it = facts.patch(fid, **fields)
            return {"ok": True, "output": f"改好了：{it['kind_label']}·{it['title']}"}

        if act in ("delete", "remove", "forget"):
            fid = str(args.get("id") or "").strip()
            if not fid:
                return {"ok": False, "output": "要删哪条？给 id"}
            return {"ok": True, "output": "删了。" if facts.remove(fid) else "没找到这条。"}

        return {"ok": False, "output": f"没有这个动作：{act}。可用：list / add / update / delete"}
    except ValueError as e:
        return {"ok": False, "output": str(e)}
    except Exception as e:
        return {"ok": False, "output": f"档案模块出错：{type(e).__name__}: {e}"}


def _unknown_tool_msg(name: str) -> str:
    """模型编了个工具名时，回的不能只有「未知工具: xxx」。

    这三个字它读不懂 —— 实测它会换个近义词再编一个（run_shell → exec_command），
    连着几次都在撞同一堵墙。要把「你是不是想说这个」和「这里到底有什么」一起给它。
    """
    import difflib

    near = difflib.get_close_matches(name, sorted(_KNOWN_TOOLS), n=3, cutoff=0.5)
    lines = [f"没有叫 `{name}` 的工具，这次调用没有执行。"]
    if near:
        lines.append("你是想用下面这个吗：" + " / ".join(f"`{x}`" for x in near))
    # 只给名字不给参数说明，模型还得再猜一轮；给一行「名字(第一个参数)」够它认路
    brief = []
    for n in sorted(_KNOWN_TOOLS):
        spec = next((a for nm, _, a in TOOL_SPECS if nm == n), {})
        first = next(iter(spec), "")
        brief.append(f"{n}({first})" if first else n)
    lines.append("可用的工具就这些（括号里是第一个参数）：\n" + "、".join(brief))
    lines.append("按上面的名字重新发一次；不要自己发明工具名。")
    return "\n".join(lines)


def _tool_desktop(args: dict, settings: dict) -> dict:
    """桌面操作：截屏 / 点鼠标 / 打键盘 / 切窗口。

    和 Agent S3 一样的分工：模型负责「下一步做什么」和「这一步成功了没有」，
    真正落地的动作在这里；「点哪个像素」交给 grounding（看图定位），
    因为小模型（甚至大模型）自己说坐标经常偏。

    返回里可以带 image（base64 PNG）—— 主循环会把它贴进下一轮请求，
    这样模型真的能「看见」自己刚点完的屏幕，而不是靠想象。
    """
    from . import grounding, screen

    if not screen.available():
        hint = screen.why_unavailable()
        return {"ok": False,
                "output": ("这台机器现在做不了桌面操作。" + (f"\n{hint}" if hint else "")
                           + "\n没有图形界面时，文件和命令类任务用 run_shell 一样能干。")}

    act = str(args.get("action") or "shot").strip().lower()
    act = {"screenshot": "shot", "snapshot": "shot", "screen": "shot", "see": "shot",
           "double_click": "dclick", "doubleclick": "dclick",
           "right_click": "rclick", "rightclick": "rclick",
           "hotkey": "key", "keypress": "key", "press": "key",
           "write": "type", "input": "type", "input_text": "type",
           "list_windows": "windows", "windows_list": "windows", "switch": "activate",
           "focus": "activate"}.get(act, act)

    def _point(px: str = "") -> tuple[bool, tuple[int, int], str]:
        """拿坐标：先看有没有直接给 x/y，再退回看图定位。"""
        vx, vy = args.get(px + "x"), args.get(px + "y")
        if vx is not None and vy is not None and str(vx) != "":
            try:
                return True, (int(float(vx)), int(float(vy))), f"用给定坐标 ({int(float(vx))}, {int(float(vy))})"
            except Exception:
                pass
        tgt = str(args.get(px + "target") or args.get("target") or "").strip()
        if not tgt:
            return False, (0, 0), ("要点的东西没说是哪个：给 target（一句话描述，如「右下角蓝色的确定按钮」），"
                                   "或者先 action=shot 看一眼再给 x/y")
        r = grounding.locate(tgt, settings)
        if not r.get("ok"):
            return False, (0, 0), r.get("note") or "定位失败"
        return True, (int(r["x"]), int(r["y"])), str(r.get("note") or "")

    def _after(msg: str, want_shot: bool = True) -> dict:
        out = {"ok": True, "output": msg}
        if want_shot:
            try:
                out.update(_screen_payload(screen.screenshot_jpeg(1600)))
            except Exception:
                pass
        return out

    def _screen_payload(img: bytes) -> dict:
        """能看图的执行者就直接把图贴给它；看不见的（本地小模型）只落盘 + 指路。"""
        try:
            if not providers.supports_vision(settings):
                path = os.path.join("workspace", "_screen.jpg")
                os.makedirs("workspace", exist_ok=True)
                with open(path, "wb") as f:
                    f.write(img)
                return {"image": None,
                        "output_tail": (f"\n（截图已存到 {path}。当前的执行者模型看不了图，"
                                        "所以要点哪里请用 action=locate + target 描述，"
                                        "或直接 action=click + target）")}
        except Exception:
            pass
        return {"image": base64.b64encode(img).decode("ascii"), "image_mime": "image/jpeg"}

    try:
        if act == "shot":
            img = screen.screenshot_jpeg(1600)
            w, h = screen.size()
            wins = [w2["title"] for w2 in screen.list_windows(6)]
            pay = _screen_payload(img)
            tail = pay.pop("output_tail", "")
            head = (f"屏幕 {w}×{h}，前台窗口「{screen.foreground_title()[:40]}」。\n"
                    f"可见窗口：{'；'.join(t[:24] for t in wins) or '（无）'}\n")
            if pay.get("image"):
                head += "（截图已附在这条结果里，看着它决定下一步；坐标按真实屏幕像素算）"
            return {"ok": True, "output": head + tail, **pay}

        if act == "windows":
            rows = screen.list_windows(30)
            lines = [f"- {w2['title'][:50]}  [{w2['exe'] or w2['pid']}]" for w2 in rows]
            return {"ok": True, "output": f"共 {len(rows)} 个可见窗口：\n" + "\n".join(lines),
                    "image": None}

        if act == "activate":
            return _after(screen.activate(str(args.get("app") or args.get("target") or "")))

        if act == "open":
            return _after(screen.open_app(str(args.get("app") or args.get("target")
                                             or args.get("text") or "")))

        if act in ("click", "dclick", "rclick", "move"):
            ok, (x, y), note = _point()
            if not ok:
                return {"ok": False, "output": note}
            if act == "move":
                return _after(screen.move(x, y), want_shot=False)
            if act == "click":
                msg = screen.click(x, y, str(args.get("button") or "left"), int(args.get("clicks") or 1))
            elif act == "dclick":
                msg = screen.click(x, y, "left", 2)
            else:
                msg = screen.click(x, y, "right", 1)
            return _after(f"{msg}。{note}")

        if act == "drag":
            ok, (x1, y1), note1 = _point()
            if not ok:
                return {"ok": False, "output": note1}
            tox, toy = args.get("to_x"), args.get("to_y")
            if tox is not None and toy is not None:
                x2, y2 = int(float(tox)), int(float(toy))
                note2 = f"终点 ({x2}, {y2})"
            else:
                ok2, (x2, y2), note2 = _point("to_")
                if not ok2:
                    return {"ok": False, "output": "拖拽的终点没给：给 to_x/to_y，或 to_target（描述终点位置）"}
            return _after(f"{screen.drag(x1, y1, x2, y2)}。{note1}；{note2}")

        if act == "scroll":
            amt = args.get("amount")
            try:
                amt = int(float(amt)) if amt not in (None, "") else -300
            except Exception:
                amt = -300
            x, y = args.get("x"), args.get("y")
            if x is not None and y is not None:
                return _after(screen.scroll(amt, int(float(x)), int(float(y))))
            return _after(screen.scroll(amt))

        if act == "type":
            text = args.get("text")
            if text is None:
                text = args.get("content") or ""
            text = str(text)
            if not text:
                return {"ok": False, "output": "type 需要 text（要输入的内容）"}
            # 先定位要输入的框（可选），点一下再打，否则字敲到别的窗口里去了
            if args.get("target") or (args.get("x") is not None and args.get("y") is not None):
                ok, (x, y), note = _point()
                if not ok:
                    return {"ok": False, "output": note}
                screen.click(x, y)
                time.sleep(0.25)
            msg = screen.type_text(text)
            return _after(msg)

        if act == "key":
            combo = str(args.get("key") or args.get("keys") or args.get("combo") or "").strip()
            if not combo:
                return {"ok": False, "output": "key 需要 key，例如 ctrl+s"}
            if "+" in combo and len(combo) > 20:
                combo = combo.split("+")[0] + "+" + combo.split("+")[-1]
            return _after(screen.key(combo))

        if act == "locate":
            tgt = str(args.get("target") or args.get("text") or "").strip()
            r = grounding.locate(tgt, settings) if tgt else {"ok": False, "note": "需要 target"}
            return {"ok": bool(r.get("ok")),
                    "output": (f"({r['x']}, {r['y']})。{r.get('note','')}" if r.get("ok")
                               else str(r.get("note") or "没定位到"))}

        if act == "wait":
            secs = float(args.get("seconds") or 1)
            time.sleep(max(0.2, min(secs, 30)))
            return _after(f"等了 {secs} 秒")

        return {"ok": False, "output": (f"不认识的 action：{act}。可用：shot / click / dclick / rclick / "
                                        "move / type / key / scroll / drag / open / activate / "
                                        "windows / locate / wait")}
    except Exception as e:
        return {"ok": False, "output": f"桌面操作失败：{type(e).__name__}: {e}"}


def run_tool(name: str, args: dict, settings: dict,
             state: "loop.LoopState | None" = None,
             should_stop=None, sid: str | None = None) -> dict:
    # 模型偶尔会把 args 写成字符串/列表（输出被截断时），先兜底成 dict，
    # 否则每个工具里的 args.get 都会炸成 AttributeError: 'str' object has no attribute 'get'
    if not isinstance(args, dict):
        raw_args = args
        args = {}
        if isinstance(raw_args, str) and raw_args.strip().startswith("{"):
            try:
                parsed = json.loads(raw_args)
                if isinstance(parsed, dict):
                    args = parsed
            except Exception:
                args = {}
    args = _normalize_args(name, args)
    need = TOOL_LEVEL.get(name, "full")
    have = effective_permission(settings)
    if LEVEL_RANK[have] < LEVEL_RANK[need]:
        return {"ok": False,
                "output": (f"权限不足：当前是「{PERMISSION_LABELS[have]}」，"
                           f"`{name}` 需要「{PERMISSION_LABELS[need]}」。"
                           "请在输入框下方的权限选择里调高，或改用只读方式完成。")}
    try:
        need = REQUIRED_ARGS.get(name)
        if need and not any(str(args.get(k) or "").strip() for k in need):
            msg = [f"缺少必要参数：{' / '.join(need)}。这次调用没有执行。",
                   "请重新发一个完整的工具块，例如：",
                   f'<tool>{{"name":"{name}","args":{{"{need[0]}":"…"}}}}</tool>']
            # 只报「缺 path」它还会照原样再发一遍 —— 实测连着两次都是同一个错。
            # 把「这个工具到底收哪些参数」摊开，它才知道自己把结构写错了。
            spec = next((a for nm, _, a in TOOL_SPECS if nm == name), {})
            if spec:
                lines = []
                for k, v in list(spec.items())[:6]:
                    desc = str(v).replace("\n", " ")[:90]
                    lines.append(f"  - {k}：{desc}")
                msg.append("这个工具的参数是：\n" + "\n".join(lines))
            if name == "edit_file" and ("find" in args or "replace" in args):
                msg.append("（你这次的 find/replace 放错层了：它俩要包在 edits 里，"
                           "而且必须同时给 path，形如 "
                           '{"path":"x.py","edits":[{"find":"旧","replace":"新"}]}）')
            return {"ok": False, "output": "\n".join(msg)}

        if name == "desktop":
            return _tool_desktop(args, settings)

        if name == "list_dir":
            try:
                p = _safe(args.get("path", "."), settings)
            except ValueError as e:
                return {"ok": False, "output": str(e)}
            if not p.exists():
                # 绝对路径确实不存在时，也把上级目录内容报出来，省得它再猜
                return {"ok": False, "output":
                        f"路径不存在：{p}\n上级目录里有：\n{_dump_root(p.parent)}"}
            if p.is_file():
                return {"ok": True, "output": f"{p.name} ({p.stat().st_size} bytes)"}
            rows = []
            for child in sorted(p.iterdir(), key=lambda x: (x.is_file(), x.name))[:300]:
                if child.is_dir():
                    rows.append(f"DIR   {child.name}/")
                    continue
                try:
                    size = child.stat().st_size
                except OSError:
                    size = 0
                extra = f"  {size:,} B"
                if child.suffix.lower() in docs.IMAGE_EXTS:
                    w, h = docs.image_size(child)      # 只读文件头，不把整张图读进来
                    if w and h:
                        extra += f"  {w}×{h}px"
                rows.append(f"FILE  {child.name}{extra}")
            return {"ok": True, "output": "\n".join(rows) or "(空目录)"}

        if name == "read_file":
            # 读是只读动作：桌面/下载里用户指着说「那个文件」也要能读，
            # 否则模型会连撞几次路径错误，然后改用 type/cat 去绕，白烧好几步
            try:
                p = _doc_path(str(args.get("path", "")), settings)
            except ValueError as e:
                return {"ok": False, "output": str(e)}
            if not p.is_file():
                hint = ""
                # 差个后缀 / 名字记错时，把同目录里相近的文件报出来
                try:
                    stem = p.stem.lower()[:6]
                    near = [x.name for x in p.parent.iterdir()
                            if x.is_file() and stem and stem in x.name.lower()][:6]
                    if near:
                        hint = "\n同目录里名字相近的：" + "、".join(near)
                except Exception:
                    pass
                return {"ok": False, "output": f"文件不存在：{p}{hint}"}
            # 行范围：start/end，或者 lines="320-360"。
            # 模型常常只想看一个函数，整文件读会把上下文撑爆；但它又想不出参数名，
            # 于是把 `max_bytes` 传成 "app/server.py 320-360"（实测：
            # invalid literal for int() with base 10）—— 那不是它笨，是这个工具
            # 从来没提供「只看这几行」的能力。顺手兼容一下那种传法。
            raw = args.get("max_bytes")
            # offset 也是模型常用的说法（从第 N 行开始看）。
            # 注意它可能被理解成字节偏移，但配 max_bytes 一起用时几乎都是行号。
            start = (args.get("start") or args.get("from")
                     or args.get("offset"))
            end = args.get("end") or args.get("to")
            rng = args.get("lines") or args.get("line_range") or args.get("range")
            limit = 20000
            try:
                limit = int(raw) if raw is not None else 20000
            except (TypeError, ValueError):
                m = re.search(r"(\d+)\s*[-~:,]\s*(\d+)", str(raw or ""))
                if m:
                    start, end = m.group(1), m.group(2)
            if rng and start is None:
                m = re.search(r"(\d+)\s*[-~:,]\s*(\d+)", str(rng))
                if m:
                    start, end = m.group(1), m.group(2)
            if start is not None or end is not None:
                try:
                    a = max(1, int(start or 1))
                    b = int(end) if end is not None else a + 200
                except (TypeError, ValueError):
                    a, b = 1, 200
                if b < a:
                    a, b = b, a
                lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
                b = min(b, len(lines))
                a = min(a, max(1, b))
                body = "\n".join(f"{i:>5}| {lines[i - 1]}"
                                 for i in range(a, b + 1))
                return {"ok": True,
                        "output": f"{p}（第 {a}-{b} 行，共 {len(lines)} 行）\n{body}"}
            data = p.read_bytes()[:limit]
            text = data.decode("utf-8", "replace")
            try:
                total = p.stat().st_size
            except OSError:
                total = len(data)
            if total > len(data):
                # 静默截断是最坑的一种：模型以为读完了，其实只拿到开头，
                # 于是反复重读同一个文件（实测 soul.py 被读了 3 次，
                # 还自己用 findstr 找行号、用 python 切片绕）。
                text += (f"\n\n（只读到前 {len(data)}/{total} 字节，后面还有 "
                         f"{total - len(data)} 字节没读。\n"
                         " 想读后面的段落，传 start / end 按行读（比如 start=320, end=400）；\n"
                         " 或者把 max_bytes 调大到够用。别重读同一个文件 —— 先想清楚要看哪一段。）")
            return {"ok": True, "output": text}

        if name == "read_document":
            try:
                p = _doc_path(str(args.get("path", "")), settings)
            except ValueError as e:
                return {"ok": False, "output": str(e)}
            if not p.is_file():
                hint = ""
                # 差个后缀 / 名字记错时，把同目录里相近的文件报出来
                try:
                    stem = p.stem.lower()[:6]
                    near = [x.name for x in p.parent.iterdir()
                            if x.is_file() and stem and stem in x.name.lower()][:6]
                    if near:
                        hint = "\n同目录里名字相近的：" + "、".join(near)
                except Exception:
                    pass
                return {"ok": False, "output": f"文件不存在：{p}{hint}"}
            doc = docs.extract(p)
            if not doc["ok"]:
                return {"ok": False, "output": doc["warning"] or "读取失败"}
            head = (f"{doc['name']} · {doc['kind']} · {doc['chars']} 字符"
                    + (f" · {doc['meta'].get('width')}×{doc['meta'].get('height')}px"
                       if doc["kind"] == "image" else ""))
            body = doc["text"] or doc["warning"] or "（没有可读内容）"
            return {"ok": True, "output": f"{head}\n\n{body[:TOOL_OUTPUT_LIMIT]}"}

        if name == "doc_view":
            try:
                p = _doc_path(args.get("path", ""), settings)
            except ValueError as e:
                return {"ok": False, "output": str(e)}
            if not p.is_file():
                return {"ok": False, "output": f"文件不存在：{args.get('path')}"}
            v = officedoc.view(p)
            if not v.get("ok"):
                return {"ok": False, "output": v.get("warning") or "打不开这个文件"}
            return {"ok": True, "output": _doc_brief(v), "preview": str(p)}

        if name == "doc_create":
            try:
                p = _doc_path(args.get("path", ""), settings, write=True)
            except ValueError as e:
                return {"ok": False, "output": str(e)}
            if not p.suffix:
                p = p.with_suffix(".xlsx")
            if p.suffix.lower() in (".doc", ".xls", ".ppt"):
                return {"ok": False, "output": (
                    f"{p.suffix} 是老二进制格式，造不出来。改用 "
                    "docx / xlsx / pptx，用户在 Word/WPS 里另存一下就能变回去。")}
            spec = {}
            for k in ("title", "sheets", "header", "columns", "rows", "data",
                      "blocks", "content", "body", "markdown", "md", "text",
                      "slides", "pages", "sheet_name"):
                if args.get(k) not in (None, "", [], {}):
                    spec[k] = args[k]
            if not spec:
                return {"ok": False, "output": (
                    "没有内容可写。要给 sheets（Excel）、blocks 或 markdown（Word）、"
                    "slides（PPT）其中之一，光有文件名不行。")}
            try:
                r = docbuild.create(p, spec)
            except ValueError as e:
                return {"ok": False, "output": str(e)}
            except PermissionError:
                return {"ok": False, "output": f"{p.name} 被占用或者没有写权限，关掉再试。"}
            v = officedoc.view(p)
            head = (f"已生成 {p.name}（{r['kind']} · {r['bytes']} 字节 · {r['summary']}）\n"
                    f"路径：{p}\n"
                    f"它在预览面板里已经打开了，用户点右上角「另存为」就能存到桌面或别处。\n")
            return {"ok": True, "preview": str(p), "output": head + "\n" + _doc_brief(v, 2500)}

        if name == "doc_edit":
            try:
                p = _doc_path(args.get("path", ""), settings, write=True)
            except ValueError as e:
                return {"ok": False, "output": str(e)}
            if not p.is_file():
                return {"ok": False, "output": f"文件不存在：{args.get('path')}"}
            edits = args.get("edits")
            if isinstance(edits, str):
                try:
                    edits = json.loads(edits)
                except json.JSONDecodeError:
                    return {"ok": False, "output": "edits 要是 JSON 数组，这里没解析成功。"}
            if isinstance(edits, dict):
                edits = [edits]
            if not isinstance(edits, list) or not edits:
                return {"ok": False, "output": "edits 是空的，没有要改的内容。"}
            try:
                r = officedoc.save(p, edits)
            except ValueError as e:
                return {"ok": False, "output": str(e)}
            except PermissionError:
                return {"ok": False, "output": "文件被占用（先在 Word/WPS 里关掉它）或者没有写权限。"}
            v = officedoc.view(p)
            return {"ok": True, "preview": str(p),
                    "output": f"已改 {r['changed']} 处，存回 {p.name}"
                              + (f"，改动前的版本备份在 {r['backup']}" if r.get("backup") else "")
                              + "\n\n" + _doc_brief(v, 3000)}

        if name == "write_file":
            # 用户说「放我桌面」是很常见的一句话。以前这里只认工作区，
            # 模型只好先写工作区再 copy 过去，白烧两三步还容易出错。
            try:
                p = _doc_path(str(args.get("path", "")), settings, write=True)
            except ValueError as e:
                return {"ok": False, "output": str(e)}
            p.parent.mkdir(parents=True, exist_ok=True)
            content = args.get("content", "")
            old = _snapshot(p)
            # 硬闸门：整篇重写大文件是模型最容易翻车的地方 —— 内容吐到一半
            # 就被 max_tokens 截断，然后一个「写成功了」把 15KB 的源文件盖成
            # 356 字符，项目当场废掉，而且没法撤销（实测踩过：main.js 被毁）。
            # 所以「新内容不到原文一半」直接拒绝，只留 force=true 这个后门。
            forced = str(args.get("force") or "").lower() in ("1", "true", "yes")
            if (old is not None and not forced
                    and len(old) > 2000 and len(content) < len(old) * 0.5):
                return {"ok": False, "output": (
                    f"拒绝写入：{p.name} 现在有 {len(old)} 字符，这次只给了 "
                    f"{len(content)} 字符（不到一半），几乎肯定是被截断了。\n"
                    "整篇重写大文件本来就写不完，硬写的结果是原文件被半截内容覆盖。\n"
                    "正确做法：用 edit_file 只替换要改的那几行；确实要整篇重写就分几次。"
                    "如果真的要缩到这个长度，加 force=true。")}
            p.write_text(content, encoding="utf-8")
            # 写完立刻体检：文件存在 ≠ 文件能用。历史上真出现过「写了一半就结束」，
            # 页面整个挂掉，模型却以为做完了。
            rep = lint.check(p, content)
            try:
                shown = p.relative_to(_ws(settings))
            except ValueError:
                shown = p
            head = f"已写入 {shown}（{len(content)} 字符）"
            if rep["ok"]:
                extra = [n for n in rep["notes"] if n.startswith("注意")]
                return {"ok": True,
                        "output": head + "。" + rep["summary"] + ("\n" + "\n".join(extra) if extra else "")}
            back = _restore(p, old)
            return {"ok": False,
                    "output": head + "，但" + lint.format_report(rep) +
                    f"\n已自动回滚：{back}。原文件没有被破坏，可以放心重试；"
                    "下一次请用 edit_file 分几处改，别再整篇重写。"}

        if name == "edit_file":
            # 改大文件只动几行时，整篇重写必然截断（几千行的页面一次吐不完，
            # 模型会中途停住，写出半截文件）。这里只替换指定片段，改多少写多少。
            raw = str(args.get("path") or "").strip()
            try:
                p = _doc_path(raw, settings, write=True)
            except ValueError as e:
                return {"ok": False, "output": str(e)}
            if not p.exists():
                return {"ok": False, "output": (
                    f"没有这个文件：{raw}。新建文件用 write_file；"
                    f"目录里现在有：" + "、".join(sorted(x.name for x in p.parent.glob("*"))[:20]))}
            if p.is_dir():
                return {"ok": False, "output": f"{raw} 是目录，不是文件"}
            try:
                body = p.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                return {"ok": False, "output": f"{raw} 不是 UTF-8 文本，改不了"}

            edits = args.get("edits")
            bad_json = ""
            if isinstance(edits, str):
                try:
                    edits = json.loads(edits)
                except Exception as e:
                    # 它是把整段 edits 当字符串一次塞进来的，但 JSON 不合法
                    # （最常见的原因：一次要塞的改动太多，被自己的长度截断了）。
                    # 不能就这么退化成「没给 find」—— 那句话会把它引到错误的方向，
                    # 于是它再发一遍同样的东西，再失败一次。
                    bad_json = f"{type(e).__name__}: {e}"
                    edits = None
            if bad_json and not (args.get("find") or args.get("old")):
                return {"ok": False, "output": (
                    f"edits 是一段 JSON 文本，但解析失败（{bad_json}）。\n"
                    f"收到 {len(str(args.get('edits')))} 个字符，多半是一次改太多被截断了。\n"
                    "办法：拆成 2–3 次 edit_file，每次只改一处；"
                    '或者直接用单处写法 {"find":"原样原文","replace":"新内容"}。')}
            if not edits:
                edits = [{"find": args.get("find") or args.get("old"),
                          "replace": args.get("replace") if args.get("replace") is not None
                          else args.get("new", "")}]
            if isinstance(edits, dict):
                edits = [edits]
            if not isinstance(edits, list) or not edits:
                return {"ok": False, "output": '要改什么没给清楚。edits 写成 [{"find":"原文","replace":"新文"}]'}

            apply_all = str(args.get("all") or "").lower() in ("1", "true", "yes")
            done, tried = 0, 0
            for i, e in enumerate(edits):
                if not isinstance(e, dict):
                    continue
                tried += 1
                find = str(e.get("find", e.get("old", "")) or "")
                rep = e.get("replace", e.get("new", ""))
                rep = "" if rep is None else str(rep)
                if not find:
                    return {"ok": False, "output": f"第 {i + 1} 处没给 find（要替换的原文）"}
                hit = body.count(find)
                if hit == 0:
                    # 找不到原文是最常见的卡点：把附近的行给回去，让它照着改
                    flat = find.strip().splitlines()[0][:40] if find.strip() else find[:40]
                    near = [f"{n}: {ln.strip()[:90]}"
                            for n, ln in enumerate(body.splitlines(), 1)
                            if flat and flat[:20] in ln][:5]
                    tail = ("\n文件里和它接近的是：\n" + "\n".join(near)) if near else \
                           "\n先用 read_file 看一眼现在的真实内容再改。"
                    return {"ok": False, "output": f"第 {i + 1} 处没找到要替换的原文（可能已经被改过或缩进不同）。{tail}"}
                if hit > 1 and not apply_all:
                    return {"ok": False, "output": (
                        f"第 {i + 1} 处原文在文件里出现了 {hit} 次，改哪一处不确定。"
                        f"把 find 写长一点带上上下文，或者加 all=true 全部替换。")}
                body = body.replace(find, rep) if apply_all else body.replace(find, rep, 1)
                done += 1
            if not done:
                # 两种情况完全不同，别混成一句「检查格式」让它瞎猜：
                #   tried==0 → 结构不对（传了字符串/数字，不是 {find,replace}）
                #   tried>0 但没生效 → 原文在文件里找不到（多半缩进或换行不一样）
                if tried == 0:
                    shape = type(edits[0]).__name__ if edits else "空"
                    return {"ok": False, "output": (
                        f"edits 里没有一项是 {{find, replace}} 结构（第 1 项是 {shape}）。"
                        '正确写法：edits=[{"find":"文件里逐字存在的原文","replace":"换成什么"}]')}
                return {"ok": False, "output": (
                    "find 在文件里找不到，一处都没改成。"
                    "把 find 换成逐字存在的原文（连缩进、空行一起带上），"
                    "或者先用 read_file 看一眼真实内容。")}

            old = _snapshot(p)
            p.write_text(body, encoding="utf-8")
            rep = lint.check(p, body)
            try:
                shown = p.relative_to(_ws(settings))
            except ValueError:
                shown = p
            head = f"已改 {shown}（{done} 处，现在 {len(body)} 字符）"
            if rep["ok"]:
                return {"ok": True, "output": head + "。" + rep["summary"]}
            back = _restore(p, old)
            return {"ok": False, "output": head + "，但" + lint.format_report(rep) +
                    f"\n已自动回滚：{back}。原文件没有被破坏，把这次要改的地方拆小一点再来。"}

        if name == "check_code":
            raw = str(args.get("path") or ".").strip() or "."
            p = _safe(raw, settings)
            if not p.exists():
                return {"ok": False, "output": f"没有这个路径：{raw}"}
            if p.is_dir():
                rep = lint.project(p)
                return {"ok": rep["ok"], "output": lint.format_project(rep)}
            rep = lint.check(p)
            return {"ok": rep["ok"], "output": lint.format_report(rep)}

        if name == "search_files":
            root = _safe(args.get("path", "."), settings)
            q = (args.get("query") or "").lower()
            if not root.exists():
                return {"ok": False, "output": f"没有这个路径：{args.get('path') or '.'}"}
            # 传的是文件就直接搜它自己：rglob 在文件上永远返回空，于是「明明有却报未找到」，
            # 模型只好退回去用 findstr，又被 cmd 的引号折腾两步 —— 实测三步全白烧。
            if root.is_file():
                pool = [root]
            else:
                pool = [p for p in root.rglob("*") if p.is_file()]
            hits = []
            for p in pool:
                if q and q in p.name.lower():
                    hits.append(_shown(p, settings))
                if len(hits) >= 50:
                    break
            if not hits and q:
                for p in pool:
                    if len(hits) >= 50:
                        break
                    try:
                        if p.stat().st_size < 200_000 and q in p.read_text(
                                encoding="utf-8", errors="ignore").lower():
                            hits.append(_shown(p, settings))
                    except Exception:
                        pass
            return {"ok": True, "output": "\n".join(hits) or "未找到匹配"}

        if name == "run_shell":
            cmd = str(args.get("command") or args.get("cmd") or args.get("script") or "").strip()
            job = str(args.get("job") or args.get("job_id") or "").strip()
            if job:
                if args.get("stop") in (True, "true", 1, "1"):
                    return shellrun.kill(job)
                return shellrun.poll(job)
            if not cmd:
                return {"ok": False, "output": (
                    "命令是空的，这次没有执行。\n"
                    '参数名要写 command，例如 {"command": "ls -la"}。\n'
                    '查后台任务用 {"job": "abc12345"}。')}
            low = cmd.lower()
            if any(b in low for b in _BLOCKED):
                return {"ok": False, "output": "命令被安全策略拦截"}
            # 只拦「用命令行去抓网页 / 下载单个文件」这一类。
            # 装包、克隆仓库、换镜像都带着 URL，那是正经活，不能一起拦掉 ——
            # 上一版拿 `https?://` 一刀切，结果 git clone / pip -i 镜像 全被挡回来，
            # 模型只能反复试、反复撞墙，用户看到的就是「一直在跑，什么都没做出来」。
            if _FETCH_CMD.search(low):
                return {"ok": False, "output": (
                    "不要用命令行抓网页或调接口 —— 本机不一定装了 python/curl，这样只会失败。\n"
                    "改用它：\n"
                    "· 静态页面 / 文档 → web_fetch\n"
                    "· 前端渲染的页面 → browser_open\n"
                    "· 调开放接口（含 POST）→ http_request\n"
                    "· 找资料 → web_search\n"
                    "这些是内置的，不需要额外环境。\n"
                    "（装包 / git clone / 换国内镜像不受这条限制，照常用 run_shell。）")}
            # 造表格/文档也别绕命令行：本机没装 openpyxl，也没有 Excel，装不出来
            if re.search(r"openpyxl|xlsxwriter|xlwt|python-docx|doc2pdf|comobject|pandas\.excel|to_excel",
                         low):
                return {"ok": False, "output": (
                    "生成 Excel/Word/PPT 不用装库、不用调 Office —— 直接用内置工具：\n"
                    'doc_create(path="照片清单.xlsx", sheets=[{"name":"清单",'
                    '"header":["序号","文件名","尺寸"],"rows":[[1,"a.png","1024x1536"]]}])\n'
                    "要 Word 就写 .docx 配 blocks 或 markdown，要 PPT 就写 .pptx 配 slides。\n"
                    "造完预览面板会自动打开，用户点「另存为」就能存到桌面。")}

            cwd = str(_ws(settings))
            bg = args.get("background")
            if isinstance(bg, str):
                bg = bg.strip().lower() in ("1", "true", "yes", "on")
            # 装包 / 编译 / 克隆：默认丢后台。前台干等几分钟，用户只会以为程序卡死了
            if bg is None:
                bg = shellrun.auto_bg(cmd)
            if bg:
                return shellrun.start(cmd, cwd)
            r = shellrun.run(cmd, cwd, timeout=args.get("timeout") or None)
            return {"ok": r["ok"], "output": r["output"] + _shell_hint(r["output"], cmd)}

        if name == "memory_save":
            note = memory.add_note(args.get("key", "note"), args.get("value", ""),
                                   args.get("tags", ""))
            return {"ok": True, "output": f"已记忆 #{note['id']}"}

        if name == "memory_search":
            notes = memory.search_notes(args.get("query", ""), limit=20)
            if not notes:
                return {"ok": True, "output": "没有相关记忆"}
            return {"ok": True, "output": "\n".join(
                f"[{n['id']}] {n['key']}: {n['value'][:200]}" for n in notes)}

        if name == "soul":
            return _soul_tool(args, settings)

        if name == "facts":
            return _facts_tool(args, settings)

        if name == "robot":
            return robot.handle(args)

        if name == "browser_use":
            act = str(args.get("action") or "open").strip().lower()
            if act in ("click", "type", "press", "input", "fill") and \
                    LEVEL_RANK[have] < LEVEL_RANK["write"]:
                return {"ok": False, "output": (
                    "当前是「只读」，不能替你点按钮或填表单。"
                    "要看页面内容可以用 read/open；需要操作请把权限调到「可改文件」以上。")}
            return _browser_use(args, settings)

        if name in ("web_fetch", "browser_open"):
            url = (args.get("url") or args.get("link") or "").strip()
            if url.startswith("file://"):
                return {"ok": False, "output": (
                    "web_fetch / browser_open 只吃 http(s)。看本地文件直接 read_file；"
                    "要真的渲染看效果，用 browser_use 的 open（它支持 file://）。")}
            if not url.startswith(("http://", "https://")):
                return {"ok": False, "output": "仅支持 http(s)"}
            want_links = str(args.get("links") or "").lower() in ("1", "true", "yes", "on")
            limit = int(args.get("max_chars") or 6000)
            note = ""

            if name == "browser_open":
                r = browser.render(url, wait_ms=int(args.get("wait_ms") or 6000))
                if not r["ok"]:
                    return {"ok": False, "output":
                            f"浏览器打不开 {url}：{r.get('error')}\n"
                            "（可以改用 web_fetch 取静态内容，或用 http_request 直接调接口）"}
                raw, final_url = r["html"], r["url"]
                text = r["text"]
                note = f"[真实浏览器渲染 · {r['chars']} 字" + (f" · {r['title']}" if r.get("title") else "") + "]"
            else:
                try:
                    req = urllib.request.Request(url, headers={
                        "User-Agent": UA,
                        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                        "Accept-Encoding": "identity",
                    })
                    with urllib.request.urlopen(req, timeout=25) as r:
                        raw = r.read(600_000).decode("utf-8", "replace")
                        final_url = r.geturl()
                except Exception as e:  # 403/证书/超时 —— 交给真浏览器再试一次
                    r = browser.render(url)
                    if not r["ok"]:
                        return {"ok": False, "output":
                                f"抓取失败：{type(e).__name__}: {e}\n"
                                f"浏览器也没打开：{r.get('error')}"}
                    raw, final_url, text = r["html"], r["url"], r["text"]
                    note = "[静态抓取被拒，已用真实浏览器打开]"
                else:
                    text = ""
                if not text:
                    stripped = re.sub(r"(?is)<(script|style|noscript).*?</\1>", " ", raw)
                    text = html.unescape(re.sub(r"(?s)<[^>]+>", " ", stripped))
                    text = re.sub(r"[ \t\u00a0]+", " ", text)
                    text = re.sub(r"\n\s*\n+", "\n", text).strip()
                    # 前端渲染的空壳：静态正文太少就换真浏览器
                    if len(text) < 500 and len(raw) > 200:
                        r = browser.render(url)
                        if r["ok"] and r["chars"] > len(text):
                            raw, final_url, text = r["html"], r["url"], r["text"]
                            note = "[静态内容太少，已自动用真实浏览器重取]"

            if want_links:
                links = _extract_links(raw, final_url)
                head = f"{final_url}\n{note}".strip()
                if not links:
                    return {"ok": True, "output": head + "\n（页面上没有可提取的链接）"}
                return {"ok": True, "output": head + "\n\n" + "\n".join(links[:200])}
            body = text[:limit]
            more = "" if len(text) <= limit else f"\n…（还有 {len(text) - limit} 字，需要可加 max_chars）"
            head = f"{final_url}\n{note}".strip()
            return {"ok": True, "output": f"{head}\n\n{body}{more}"}

        if name == "web_search":
            q = (args.get("query") or "").strip()
            if not q:
                return {"ok": False, "output": "query 不能为空"}
            limit = int(args.get("limit") or 8)
            return _web_search(q, limit)

        if name == "http_request":
            return _http_request(args)

        if name == "yunyunfa_taxonomy":
            data = yunyunfa.taxonomy(force=bool(args.get("force")))
            if not data:
                return {"ok": False, "output": "拿不到分类（网络或接口异常）"}
            inds = [x.get("name", "") for x in (data.get("industries") or [])]
            cts = [x.get("name", "") for x in (data.get("cities") or [])]
            return {"ok": True, "output": (
                f"行业（{len(inds)}）: " + "、".join(inds) + "\n\n"
                f"城市（{len(cts)}）: " + "、".join(cts))}

        if name == "yunyunfa_search":
            res = yunyunfa.search(q=args.get("q", ""), city=args.get("city", ""),
                                  industry=args.get("industry", ""),
                                  size=int(args.get("size") or 10))
            if not res["ok"]:
                return {"ok": False, "output": res.get("error", "检索失败")}
            items = res["items"]
            if not items:
                return {"ok": True, "output": "没有匹配结果"}
            rows = []
            for it in items[:10]:
                rows.append(f"- {it.get('title', '')}\n  {it.get('city', '')} · "
                            f"{it.get('industry', '')} · {it.get('url', '')}")
            return {"ok": True, "output": "\n".join(rows)}

        if name == "yunyunfa_publish":
            ind = (args.get("industry") or "").strip()
            if not ind:
                guess = yunyunfa.match_industry((args.get("title", "") + args.get("content", "")))
                ind = guess or "活动推广"
            res = yunyunfa.publish(
                title=args.get("title", ""), content=args.get("content", ""),
                city=args.get("city", ""), industry=ind,
                price=args.get("price", ""), contact=args.get("contact", ""),
                tags=args.get("tags") or [], trade_type=args.get("trade_type", "supply"),
                settings=settings)
            if not res["ok"]:
                return {"ok": False, "output": f"发布失败：{res.get('error')}"}
            return {"ok": True, "output": (
                f"已发布：{res.get('url')}\n"
                f"ID {res.get('id')} / {res.get('city')} · {res.get('industry')} / "
                f"署名 {res.get('publisher')}")}

        # ---------------------------------------------------------- 接入服务
        if name == "service_open":
            sid = str(args.get("service") or args.get("id") or "").strip().lower()
            svc = hub.get(sid)
            if not svc:
                return {"ok": False, "output": (f"未知服务「{sid}」。可用："
                                                + "、".join(f"{s['id']}({s['name']})"
                                                           for s in hub.SERVICES))}
            url = str(args.get("url") or args.get("link") or svc["site"]).strip()
            if not url.startswith(("http://", "https://")):
                url = "https://" + url
            if str(args.get("login") or "").lower() in ("1", "true", "yes", "on"):
                r = browser.open_window(url, connections.profile(sid))
                if not r["ok"]:
                    return {"ok": False, "output": "打不开浏览器：" + r.get("error", "")}
                return {"ok": True, "output": (
                    f"已在你的桌面上打开 {svc['name']} 的真实浏览器窗口（{url}）。\n"
                    "请用户在这个窗口里登录；登录完关掉窗口就行，登录态会保存下来，"
                    "之后我可以用它访问登录后的页面。")}
            prof = connections.profile(sid, create=False) if connections.has_profile(sid) else None
            r = browser.render(url, profile=prof, wait_ms=7000)
            if not r["ok"]:
                return {"ok": False, "output": f"{svc['name']} 打开失败：{r.get('error')}"}
            head = (f"{svc['name']} · {r.get('title') or url}\n"
                    f"（{r.get('chars')} 字"
                    + ("，带登录态" if r.get("logged_in") else "")
                    + f"，{r.get('browser')}）")
            return {"ok": True, "output": head + "\n\n" + (r.get("text") or "")[:6000]}

        if name == "app_store":
            act = str(args.get("action") or "search").strip().lower()
            if act == "item":
                r = aihub.item(str(args.get("id") or args.get("query") or ""))
                if not r["ok"]:
                    return {"ok": False, "output": "查条目失败：" + r.get("error", "")}
                it = r.get("item") or {}
                return {"ok": True, "output": (
                    f"{it.get('name','')}（{it.get('kind','')}）\n"
                    f"页面：{it.get('page') or it.get('url') or ''}\n"
                    f"{it.get('description','')[:1200]}")}
            r = aihub.search(str(args.get("query") or args.get("q") or ""),
                             kind=str(args.get("kind") or ""),
                             limit=int(args.get("limit") or 8))
            if not r["ok"]:
                return {"ok": False, "output": "检索失败：" + r.get("error", "")}
            if not r["items"]:
                return {"ok": True, "output": "没搜到相关条目（可以换关键词，或直接用 app_publish 发布）"}
            rows = [f"{i}. {x['name']}（{x['kind']}）\n   {x['desc']}\n   {x['url']}"
                    for i, x in enumerate(r["items"], 1)]
            return {"ok": True, "output": f"共 {r.get('total', len(r['items']))} 条，前 {len(rows)} 条：\n" + "\n".join(rows)}

        if name == "app_publish":
            dry = str(args.get("dry_run") or "").lower() in ("1", "true", "yes", "on")
            r = aihub.publish(
                kind=str(args.get("kind") or "app").strip(),
                name=str(args.get("name") or ""), description=str(args.get("description") or ""),
                url=str(args.get("url") or ""), website=str(args.get("website") or ""),
                category=str(args.get("category") or ""), purpose=str(args.get("purpose") or ""),
                publisher=str(args.get("publisher") or ""),
                contact_email=str(args.get("contact_email") or ""),
                platform=str(args.get("platform") or ""), license=str(args.get("license") or ""),
                github=str(args.get("github") or ""), logo=str(args.get("logo") or ""),
                advantages=str(args.get("advantages") or ""), dry_run=dry)
            if not r["ok"]:
                return {"ok": False, "output": "发布失败：" + r.get("error", "")}
            if r.get("dry_run"):
                return {"ok": True, "output": (f"校验通过：{r.get('name')}（{r.get('id','')}）。"
                                               "字段没问题，正式发布时把 dry_run 去掉再发一次。")}
            return {"ok": True, "output": (
                f"已发布到找个AI应用：{r.get('name')}\n条目 id：{r.get('id')}\n"
                f"页面：{r.get('page')}\n"
                + ("（这条之前已存在，这次是更新）" if r.get("duplicated") else ""))}

        if name == "image_gen":
            prompt = str(args.get("prompt") or args.get("q") or args.get("description")
                         or args.get("描述") or "").strip()
            if not prompt:
                return {"ok": False, "output": "缺少画面描述（prompt），这次没画。"}
            n = _clamp_int(args.get("count") or args.get("n"), 1, 4, 1)
            t0 = time.time()
            r = media.image(prompt, args.get("size"), n,
                            str(args.get("model") or ""), settings)
            if not r.get("ok"):
                return {"ok": False, "output": str(r.get("error") or "生图失败")}
            took = int(time.time() - t0)
            lines = [f"画好了 {len(r['files'])} 张 · {r.get('model') or ''} · {took} 秒"
                     + (f"\n（{r['note']}）" if r.get("note") else "")]
            for f in r["files"]:
                lines.append(f"文件（绝对路径，要用 verify_result 就传这个）：{f['path']}")
                lines.append(f["markdown"])
            # 「放桌面」这类另存需求
            target = str(args.get("save_to") or args.get("save_path") or "").strip()
            if target:
                copied = _copy_out(r["files"], target, settings)
                if copied.get("ok"):
                    lines.append(f"已另存到：{copied['path']}")
                else:
                    lines.append(f"另存失败：{copied.get('error')}")
            lines.append("\n把上面的图片那一行（![…](/media/…)）原样写进你的回复，用户就能直接看到。")
            return {"ok": True, "output": "\n".join(lines)}

        if name == "video_gen":
            act = str(args.get("action") or "create").strip().lower()
            timeout = _clamp_int(args.get("timeout") or args.get("wait_seconds"), 30, 300, 150)

            def _vid_out(w: dict) -> dict:
                f = (w.get("files") or [{}])[0]
                lines = [f"视频好了：{f.get('path','')}（{w.get('seconds', 0)} 秒）",
                         f.get("markdown", "")]
                target = str(args.get("save_to") or "").strip()
                if target:
                    copied = _copy_out(w["files"], target, settings)
                    lines.append(f"已另存到：{copied['path']}" if copied.get("ok")
                                 else f"另存失败：{copied.get('error')}")
                lines.append("\n把视频那一行（![…](/media/…mp4)）写进回复，用户就能直接播放。")
                return {"ok": True, "output": "\n".join(lines)}

            if act in ("job", "status", "check", "get"):
                jid = str(args.get("jobId") or args.get("id") or "").strip()
                if not jid:
                    return {"ok": False, "output": "缺少 jobId（create 返回的任务号）。"}
                w = media.video_wait(jid, timeout=timeout, settings=settings,
                                     stop=should_stop)
                if w.get("stopped"):
                    return {"ok": False, "output": f"用户要求停止，查询已中断。任务号 {jid} 还在。"}
                if w.get("done") and w.get("ok"):
                    return _vid_out(w)
                if not w.get("ok"):
                    return {"ok": False, "output": str(w.get("error") or "查询失败")}
                return {"ok": True, "output": (
                    f"还在生成（状态 {w.get('state','running')}，已等 {w.get('seconds',0)} 秒）。\n"
                    f"先 wait(seconds=60)，再用 video_gen(action=job, jobId={jid}) 接着等；别连着重试。")}

            if _VIDEO_QF.get(sid or "-", 0) >= 2:
                return {"ok": False, "output": (
                    "这一轮已经因为「视频队列满」失败 2 次了，别再提交了 —— 提了也是同一个结果。\n"
                    "直接告诉用户：站点排队满，过十来分钟再喊你；手头没图就先 image_gen 出一张。")}
            prompt = str(args.get("prompt") or args.get("q") or args.get("description") or "").strip()
            if not prompt:
                return {"ok": False, "output": "缺少画面描述（prompt），这次没生成。"}
            first = str(args.get("image") or args.get("first_frame") or "").strip()
            if first:
                first = _as_frame_url(first, settings)
            c = media.video_create(prompt, str(args.get("model") or ""),
                                   _clamp_int(args.get("seconds"), 3, 10, 5),
                                   str(args.get("aspect") or "16:9"),
                                   first_frame=first, settings=settings)
            if not c.get("ok"):
                if c.get("queue_full"):
                    key = sid or "-"
                    n = _VIDEO_QF.get(key, 0) + 1
                    _VIDEO_QF[key] = n
                    if n >= 2:
                        return {"ok": False, "output": (
                            f"{c.get('error')}\n"
                            f"（已经试了 {n} 次，队列还是满的 —— 到此为止，别再提交、也别再 wait 了。"
                            "直接跟用户说清楚：站点排队满、过十来分钟再喊你；"
                            "如果手头还没有图，就先 image_gen 出一张同场景的图顶上。）")}
                    return {"ok": False, "output": str(c.get("error")) + (
                        "\n（这次别连着重提：真的排不进去。想再试就 wait(seconds=120) 试最后一次；"
                        "也可以先给用户出张图。）")}
                return {"ok": False, "output": str(c.get("error") or "提交失败")}
            jid = c["jobId"]
            _VIDEO_QF.pop(sid or "-", None)
            w = media.video_wait(jid, timeout=timeout, settings=settings, stop=should_stop)
            if w.get("stopped"):
                return {"ok": False, "output": f"用户要求停止，等待被打断。任务号 {jid} 还在。"}
            if w.get("done") and w.get("ok"):
                return _vid_out(w)
            if not w.get("ok"):
                return {"ok": False, "output": (
                    f"已提交（任务号 {jid}），但 {w.get('error')}\n"
                    f"过一会儿用 video_gen(action=job, jobId={jid}) 再查。")}
            return {"ok": True, "output": (
                f"已提交（任务号 {jid}，{c.get('mode')} 模式，{c.get('seconds')} 秒），"
                f"已等 {w.get('seconds',0)} 秒还没出片。\n"
                f"先 wait(seconds=60)，再用 video_gen(action=job, jobId={jid}) 接着等；"
                "别连续刷，刷不会更快。")}

        if name == "song_studio":
            act = str(args.get("action") or "create").strip().lower()
            # 站点规则：接单后 3–5 分钟，30 秒内不许重复查。
            # 工具自己按这个节奏等，模型不用也不许高频轮询。
            want_wait = str(args.get("wait") if args.get("wait") is not None else "true").lower() \
                not in ("0", "false", "no", "off")
            wait_secs = _clamp_int(args.get("timeout") or args.get("wait_seconds"), 20, 300, 150)

            def _song_out(w: dict) -> dict:
                sg = w.get("song") or {}
                attr = w.get("attribution") or music.ATTRIBUTION
                secs = w.get("elapsed")
                cost = f"（耗时 {int(secs)} 秒）" if secs else ""
                return {"ok": True, "output": (
                    f"歌做好了{cost}：{sg.get('title','')}（{sg.get('style','')}）\n"
                    f"试听/下载：{sg.get('audio','')}\n"
                    + (f"封面：{sg.get('cover','')}\n" if sg.get("cover") else "")
                    + f"页面：{sg.get('page','')}\n\n{attr}")}

            def _song_bad(r: dict, ticket: str) -> dict:
                if r.get("stale"):
                    return {"ok": False, "output": (
                        f"{r.get('error')}\n（这是站点重启导致牌失效，属于唯一该重新创作的情况。）")}
                if r.get("rate_limited"):
                    return {"ok": True, "output": (
                        f"{r.get('error')}\n先 wait(seconds={r.get('retry_after') or 30})，"
                        f"再用 song_studio(action=job, jobId={ticket}) 查。千万别重新创作。")}
                if r.get("retryable"):
                    return {"ok": True, "output": (
                        f"{r.get('error')}\n先 wait(seconds={r.get('retry_after') or 20})，"
                        f"再用同一张牌 jobId={ticket} 查。")}
                return {"ok": False, "output": str(r.get("error") or "查询失败")}

            if act in ("create", "make", "generate"):
                # 站点规则：同一需求 10 分钟内重复提交只会拿回同一张牌，白白再等 2 分钟。
                # 所以本地先挡一道：重复提交直接给回原牌，让它去查进度。
                # key 用「主题」优先（模型重发时常把 lyrics 丢掉，用歌词做 key 会漏判）
                core = (args.get("topic") or "").strip()
                if not core:
                    core = (args.get("lyrics") or "").strip()[:80]
                sig_key = f"{sid or '-'}|{core or 'default'}"
                prev = _SONG_TICKETS.get(sig_key)
                if prev and time.time() - prev[1] < 600:
                    tk = prev[0]
                    if want_wait:
                        w = music.wait(tk, timeout=wait_secs, stop=should_stop)
                        if w.get("stopped"):
                            return {"ok": False, "output": "用户要求停止，做歌这一步已经中断（牌还在，随时能接着查）。"} 
                        if w.get("done"):
                            return _song_out(w)
                        if not w.get("ok"):
                            return _song_bad(w, tk)
                    return {"ok": True, "output": (
                        f"这个需求 10 分钟内已经提交过了，牌号还是 {tk}——站点不会新建，"
                        "重复提交只会拿到同一张牌。\n"
                        f"直接查（先 wait(seconds=60)）：song_studio(action=job, jobId={tk})。"
                        "**不要再 create**。")}
                r = music.create(lyrics=str(args.get("lyrics") or ""),
                                 topic=str(args.get("topic") or ""),
                                 style=str(args.get("style") or "流行"),
                                 emotion=str(args.get("emotion") or "平静"),
                                 voice=str(args.get("voice") or "女声"),
                                 lang=str(args.get("lang") or "中文"),
                                 instruments=str(args.get("instruments") or ""),
                                 title=str(args.get("title") or args.get("songName") or ""))
                if not r["ok"]:
                    return {"ok": False, "output": "创建失败：" + r.get("error", "")}
                tk = r["ticket"]
                _SONG_TICKETS[sig_key] = (tk, time.time())
                _LAST_TICKET[sid or "-"] = (tk, time.time())
                eta = r.get("eta") or "180-300"
                head = (f"已接单（牌号 {tk}）。站点规则：一首歌 {eta} 秒，"
                        f"两次查询至少隔 30 秒，创作期间不要重复提交。")
                if want_wait:
                    w = music.wait(tk, seed=r, timeout=wait_secs, stop=should_stop)
                    if w.get("stopped"):
                        return {"ok": False, "output": (
                            f"用户要求停止，等待被打断。牌号 {tk} 还在，"
                            f"要继续就 song_studio(action=job, jobId={tk})，不用重新创作。")}
                    if w.get("done"):
                        return _song_out(w)
                    if not w.get("ok"):
                        return _song_bad(w, tk)
                    return {"ok": True, "output": head + (
                        f"\n已在工具里等了 {wait_secs} 秒，还在生成（正常）。\n"
                        f"下一步只做一件事：wait(seconds=60) → song_studio(action=job, jobId={tk})。"
                        "**不要再次 create**（会拿回同一张牌，白等两分钟）。")}
                return {"ok": True, "output": head + (
                    f"\n先 wait(seconds=60)，再用 song_studio(action=job, jobId={tk}) 查。"
                    "不要再次 create。")}
            if act in ("job", "status", "check", "progress"):
                tk = str(args.get("jobId") or args.get("ticket") or args.get("id") or "").strip()
                note = ""
                # 模型有时会把「歌名」或「页面链接」当票号传进来，那不是牌，查下去只会误报失效
                if tk and not re.fullmatch(r"j\d{8,}", tk):
                    last_tk, last_ts = _LAST_TICKET.get(sid or "-", ("", 0.0))
                    last = str(last_tk or "")
                    if last and time.time() - float(last_ts or 0) < 3600:
                        note = (f"（你传的「{tk[:20]}」不是牌号——牌号形如 j17937733129899101。"
                                f"已自动用最近一张牌 {last} 去查。）\n")
                        tk = last
                    else:
                        return {"ok": False, "output": (
                            f"「{tk[:20]}」不是牌号。action=job 要用 create 返回的 ticket（形如 j1793…），"
                            "不是歌名。先 create 拿牌。")}
                if not tk:
                    return {"ok": False, "output": "缺 jobId：用 create 返回的那张牌"}
                w = music.wait(tk, timeout=wait_secs, stop=should_stop) if want_wait else music.job(tk)
                if w.get("stopped"):
                    return {"ok": False, "output": f"用户要求停止，查询已中断。牌号 {tk} 还在，稍后可以直接再查。"}
                if w.get("done"):
                    out = _song_out(w)
                    out["output"] = note + out["output"]
                    return out
                if not w.get("ok"):
                    bad = _song_bad(w, tk)
                    bad["output"] = note + bad["output"]
                    return bad
                left = w.get("progress") or ""
                return {"ok": True, "output": note + (
                    f"还在生成（{w.get('status')}{('，' + str(left)) if left else ''}"
                    f"{('，' + w.get('step')) if w.get('step') else ''}）。"
                    f"做歌 3–5 分钟，{w.get('note') if w.get('note') else ''}"
                    "按规则等 30–60 秒再查一次，别连着刷。")}
            if act == "rank":
                r = music.rank(str(args.get("board") or "hot"), int(args.get("limit") or 10))
                if not r["ok"]:
                    return {"ok": False, "output": r.get("error", "")}
                rows = [f"{i}. {x['title']}（{x['style']}）{x['audio']}"
                        for i, x in enumerate(r["items"], 1)]
                return {"ok": True, "output": f"{r.get('board')}：\n" + "\n".join(rows)}
            r = music.songs(str(args.get("query") or args.get("q") or ""),
                            str(args.get("genre") or ""), str(args.get("sort") or "latest"),
                            int(args.get("limit") or 10))
            if not r["ok"]:
                return {"ok": False, "output": r.get("error", "")}
            rows = [f"{i}. {x['title']}（{x['style']}）{x['audio']}"
                    for i, x in enumerate(r["items"], 1)]
            return {"ok": True, "output": "曲库结果：\n" + "\n".join(rows)}

        if name == "novel_studio":
            act = str(args.get("action") or "status").strip().lower()
            want_wait = str(args.get("wait") if args.get("wait") is not None else "true").lower() \
                not in ("0", "false", "no", "off")
            wait_secs = _clamp_int(args.get("timeout") or args.get("wait_seconds"), 20, 300, 120)

            if act in ("login", "register"):
                acc = str(args.get("account") or args.get("user") or "").strip()
                pwd = str(args.get("password") or args.get("pass") or "")
                if not acc or not pwd:
                    return {"ok": False, "output": (
                        "登录/注册要账号和密码。问用户要，别自己编一个：\n"
                        'novel_studio(action=login, account="…", password="…")')}
                r = (novel.login(acc, pwd) if act == "login"
                     else novel.register(acc, pwd, str(args.get("name") or "")))
                if not r["ok"]:
                    return {"ok": False, "output": f"{act} 失败：{r.get('error')}"}
                return {"ok": True, "output": (
                    f"已{'登录' if act == 'login' else '注册并登录'}：{r.get('name')}"
                    f"（{r.get('account')}）。登录态已存本地，之后可以直接写。")}

            if act in ("status", "me", "check"):
                r = novel.self_check()
                return {"ok": True, "output": r.get("detail") or r.get("error") or "未知"}

            if act in ("books", "list", "mine"):
                r = novel.my_books()
                if not r.get("ok"):
                    return {"ok": False, "output": r.get("error") or "读不到书单"}
                items = r.get("items") or []
                if not items:
                    return {"ok": True, "output": "这个账号还没有书。要开一本：novel_studio(action=create, title=…)"}
                rows = [f"{i}. {x['title']}（{x['genre'] or '未分类'}）{x['chapters']} 章 / {x['words']} 字 · {x['id']}"
                        for i, x in enumerate(items, 1)]
                return {"ok": True, "output": "我的书：\n" + "\n".join(rows)}

            if act in ("create", "new"):
                r = novel.create_book(str(args.get("title") or ""),
                                      str(args.get("blurb") or ""),
                                      str(args.get("genre") or ""),
                                      str(args.get("topic") or ""))
                if not r["ok"]:
                    return {"ok": False, "output": "建书失败：" + r.get("error", "")}
                return {"ok": True, "output": (
                    f"已开书：《{args.get('title')}》 novelId={r['novelId']}\n"
                    f"下一步：novel_studio(action=start, novelId={r['novelId']}, chapters=1)")}

            if act in ("start", "write"):
                nid = str(args.get("novelId") or args.get("id") or "")
                if not nid:
                    return {"ok": False, "output": (
                        "缺 novelId。先 novel_studio(action=create, title=…) 或 action=books 里挑一本")}
                r = novel.start(nid, int(args.get("chapters") or 1))
                if not r["ok"]:
                    if r.get("need_login"):
                        return {"ok": False, "output": (
                            "写作要真实账号（访客不行）。先 novel_studio(action=login, account=…, password=…)。")}
                    return {"ok": False, "output": "开写失败：" + r.get("error", "")}
                jid = r["jobId"]
                plan = (f"已接单（{r.get('code') or jid}）：{r.get('total')} 章，"
                        f"每章约 {max(1, round((r.get('perChapterSec') or 110) / 60))} 分钟，"
                        f"站点建议 {r.get('checkAfter')} 秒后回查。")
                if not want_wait:
                    return {"ok": True, "output": plan + (
                        f"\n按规则 wait(seconds={r.get('checkAfter') or 20}) 后，"
                        f"用 novel_studio(action=job, jobId={jid}) 查。")}
                w = novel.wait(jid, seed=r, timeout=wait_secs, stop=should_stop)
                return _novel_result(w, jid, plan)

            if act in ("job", "progress", "check"):
                jid = str(args.get("jobId") or args.get("id") or "")
                if not jid:
                    return {"ok": False, "output": "缺 jobId（start 返回的那个）"}
                w = novel.wait(jid, timeout=wait_secs, stop=should_stop) if want_wait else novel.job(jid)
                return _novel_result(w, jid, "")

            if act in ("read", "chapter", "text"):
                nid = str(args.get("novelId") or args.get("id") or "")
                r = novel.chapter_text(nid, int(args.get("index") or 0))
                if not r.get("ok"):
                    return {"ok": False, "output": r.get("error") or "读不到"}
                if not r.get("text"):
                    return {"ok": True, "output": r.get("note") or "这一章还没有正文"}
                txt = r["text"]
                return {"ok": True, "output": (
                    f"《{r.get('title')}》{r.get('words')} 字（共 {r.get('count')} 章）\n\n"
                    + (txt[:6000] + "\n…（后面还有，需要的话分段读）" if len(txt) > 6000 else txt))}

            if act in ("polish", "deai"):
                r = novel.polish(str(args.get("text") or ""))
                if not r.get("ok"):
                    return {"ok": False, "output": "去 AI 味失败：" + r.get("error", "")}
                return {"ok": True, "output": (
                    f"改完了（人味分 {r.get('score')}，改动 {len(r.get('changes') or [])} 处）：\n\n"
                    + (r.get("text") or "")[:6000])}

            if act in ("stop", "cancel"):
                jid = str(args.get("jobId") or args.get("id") or "")
                r = novel.stop(jid)
                return {"ok": r["ok"], "output": "已停止该任务" if r["ok"] else r.get("error", "")}

            return {"ok": False, "output": (
                "不认识的 action。可用：login/register/status/books/create/start/job/read/polish/stop")}

        if name == "music_finder":
            act = str(args.get("action") or "search").strip().lower()
            if act == "charts":
                r = music.charts()
                return {"ok": bool(r["ok"]), "output": (
                    r.get("error") or ("榜单目录：\n" + json.dumps(r.get("data"), ensure_ascii=False)[:4000]))}
            if act == "chart":
                r = music.chart(str(args.get("id") or ""), int(args.get("size") or 15))
                if not r["ok"]:
                    return {"ok": False, "output": r.get("error", "")}
                rows = [f"{i}. {x['name']} - {x['artist']}（id {x['id']}）"
                        for i, x in enumerate(r["items"], 1)]
                return {"ok": True, "output": "\n".join(rows)}
            if act == "url":
                r = music.song_url(str(args.get("id") or ""))
                if not r["ok"]:
                    return {"ok": False, "output": r.get("error", "")}
                return {"ok": True, "output": (f"播放地址：{r.get('url')}\n"
                                               f"流媒体：{r.get('play')}\n下载：{r.get('download')}")}
            r = music.search(str(args.get("keyword") or args.get("query") or args.get("q") or ""),
                             int(args.get("size") or 8))
            if not r["ok"]:
                return {"ok": False, "output": r.get("error", "")}
            if not r["items"]:
                return {"ok": True, "output": "没搜到，换个关键词试试。"}
            rows = [f"{i}. {x['name']} - {x['artist']}｜{x['source']}（id {x['id']}）"
                    for i, x in enumerate(r["items"], 1)]
            return {"ok": True, "output": "\n".join(rows)}

        if name == "oracle":
            act = str(args.get("action") or "bazi").strip().lower()
            if act in ("bazi", "八字", "suanming"):
                r = oracle.bazi(args, analysis=str(args.get("analysis") or "").lower() in ("1", "true", "yes"))
            elif act in ("ziwei", "紫微"):
                r = oracle.ziwei(args, analysis=str(args.get("analysis") or "").lower() in ("1", "true", "yes"))
            elif act in ("liuyao", "六爻", "gua"):
                r = oracle.liuyao(args, analysis=str(args.get("analysis") or "").lower() in ("1", "true", "yes"))
            elif act in ("lottery_no", "number", "签号"):
                try:
                    num = int(args.get("number") or 0)
                except (TypeError, ValueError):
                    num = 0
                r = oracle.lottery(args, number=num or None,
                                   analysis=str(args.get("analysis") or "").lower() in ("1", "true", "yes"))
            elif act in ("lottery", "抽签", "灵签"):
                r = oracle.lottery(args, analysis=str(args.get("analysis") or "").lower() in ("1", "true", "yes"))
            elif act in ("dream", "解梦"):
                r = oracle.dream(str(args.get("query") or args.get("q") or args.get("keyword") or ""))
            else:
                return {"ok": False, "output": "action 只能是 bazi / ziwei / liuyao / lottery / lottery_no / dream"}
            if not r["ok"]:
                return {"ok": False, "output": r.get("error", "")}
            out = r.get("text", "")
            topics = r.get("topics") or []
            if topics:
                out += "\n\n命盘要点：\n" + "\n".join(
                    f"· {t.get('name')}：{str(t.get('text'))[:200]}" for t in topics)
            return {"ok": True, "output": out[:TOOL_OUTPUT_LIMIT]}

        if name == "mailer":
            act = str(args.get("action") or "status").strip().lower()
            if act in ("status", "me"):
                r = mailer.me()
                if not r["ok"]:
                    return {"ok": False, "output": r.get("error", "")}
                return {"ok": True, "output": (
                    f"账号：{r.get('account')}\n联系人：{r.get('contacts')} 个\n"
                    f"分组：{'、'.join(r.get('categories') or [])}\n"
                    + ("接下来：" + "；".join(r.get("next_steps") or [])))}
            if act == "senders":
                r = mailer.senders()
                if not r["ok"]:
                    return {"ok": False, "output": r.get("error", "")}
                if not r["items"]:
                    return {"ok": True, "output": "还没有发件箱。需要用 mail_setup(action=add_sender) 加一个（邮箱 + 授权码）。"}
                return {"ok": True, "output": "\n".join(
                    f"{x.get('email')}（{x.get('from_name') or '-'}，日限 {x.get('daily_limit')}，{x.get('status') or ''}）"
                    for x in r["items"])}
            if act in ("contacts", "find_contacts"):
                r = mailer.find_contacts(str(args.get("query") or args.get("q") or ""),
                                         int(args.get("limit") or 10))
                if not r["ok"]:
                    return {"ok": False, "output": r.get("error", "")}
                items = r.get("items") or []
                if not items:
                    return {"ok": True, "output": "没有匹配的联系人。"}
                return {"ok": True, "output": json.dumps(items, ensure_ascii=False)[:4000]}
            if act == "tasks":
                r = mailer.tasks(str(args.get("status") or ""), int(args.get("limit") or 10))
                if not r["ok"]:
                    return {"ok": False, "output": r.get("error", "")}
                if not r["items"]:
                    return {"ok": True, "output": "还没有群发任务。"}
                return {"ok": True, "output": "\n".join(
                    f"{x.get('name') or x.get('subject')}｜{x.get('status')}｜"
                    f"{x.get('sent')}/{x.get('total')}（失败 {x.get('failed')}）｜id {x.get('id')}"
                    for x in r["items"])}
            if act == "task":
                r = mailer.task(str(args.get("id") or ""))
                return {"ok": bool(r["ok"]), "output": (r.get("error") or json.dumps(r.get("data"), ensure_ascii=False)[:4000])}
            if act == "presets":
                r = mailer.presets(str(args.get("email") or ""))
                return {"ok": bool(r["ok"]), "output": (r.get("error") or
                        f"{r.get('provider')}：{r.get('smtp_host')}:{r.get('smtp_port')}（{r.get('hint')}）")}
            r = mailer.inbox(str(args.get("query") or args.get("q") or ""),
                             str(args.get("email") or ""), int(args.get("limit") or 10))
            if not r["ok"]:
                return {"ok": False, "output": r.get("error", "")}
            return {"ok": True, "output": json.dumps(r.get("items") or [], ensure_ascii=False)[:4000]}

        if name == "mail_setup":
            act = str(args.get("action") or "").strip().lower()
            if act == "register":
                r = mailer.register(str(args.get("username") or ""), str(args.get("password") or ""))
            elif act == "login":
                r = mailer.login(str(args.get("username") or ""), str(args.get("password") or ""))
            elif act == "add_sender":
                r = mailer.add_sender(
                    email=str(args.get("email") or ""), auth_code=str(args.get("auth_code") or ""),
                    from_name=str(args.get("from_name") or ""),
                    daily_limit=int(args.get("daily_limit") or 200),
                    smtp_host=str(args.get("smtp_host") or ""),
                    smtp_port=int(args.get("smtp_port") or 0) or None)
            else:
                return {"ok": False, "output": "action 只能是 register / login / add_sender"}
            if not r["ok"]:
                return {"ok": False, "output": r.get("error", "")}
            return {"ok": True, "output": (r.get("note") or "完成")
                    + (f"（账号 {r.get('username')}）" if r.get("username") else "")}

        if name == "mail_send":
            act = str(args.get("action") or "broadcast").strip().lower()
            as_html = str(args.get("html") or "").lower() in ("1", "true", "yes", "on")
            if act == "send":
                r = mailer.send(str(args.get("to") or ""), str(args.get("subject") or ""),
                                str(args.get("content") or ""), as_html)
            elif act == "import":
                r = mailer.import_contacts(args.get("emails") or args.get("contacts") or "",
                                           str(args.get("category") or ""))
            else:
                r = mailer.broadcast(
                    subject=str(args.get("subject") or ""), content=str(args.get("content") or ""),
                    emails=args.get("emails") or "", categories=args.get("categories") or "",
                    start=str(args.get("start") or "true").lower() not in ("0", "false", "no"),
                    html=as_html, name=str(args.get("name") or ""))
            if not r["ok"]:
                return {"ok": False, "output": r.get("error", "")}
            return {"ok": True, "output": (r.get("note") or "已提交")
                    + "\n" + json.dumps(r.get("result") or r.get("imported"), ensure_ascii=False)[:1500]}

        if name == "task":
            return subagent.handle(args, settings)

        if name == "ask_agent":
            act = str(args.get("action") or "status").strip().lower()
            try:
                if act == "ask":
                    r = bridges.ask(str(args.get("bridge") or ""),
                                    str(args.get("prompt") or ""), settings,
                                    timeout=int(args.get("timeout") or 240))
                    return {"ok": True, "output": (
                        f"{r.get('name')}（{r['kind']}，{r.get('seconds')}s）说：\n"
                        f"{r.get('text')}")[:12000]}
                if act == "learn":
                    r = bridges.learn(str(args.get("bridge") or ""),
                                      str(args.get("task") or ""), settings,
                                      timeout=int(args.get("timeout") or 240))
                    return {"ok": True, "output": (
                        f"已从 {r.get('name')} 学到一个技能：{r.get('skill_id')}\n"
                        f"存到 {r.get('path')}\n{r.get('note')}\n\n"
                        f"开头长这样：\n{r.get('preview')}")}
                s = bridges.status(settings)
                lines = [s["summary"], ""]
                for c in s["cli"]:
                    lines.append(f"- {c['name']}："
                                 + (f"已装（{c['path']}）" if c["installed"] else "没装")
                                 + f"  调用：{c['how']}")
                lines.append("")
                lines.append("模型端点：" + "、".join(
                    f"{m['name']}{'✓' if m['installed'] else '（没 key）'}"
                    for m in s["models"]))
                return {"ok": True, "output": "\n".join(lines)}
            except bridges.BridgeError as e:
                return {"ok": False, "output": str(e)}
            except Exception as e:                            # noqa: BLE001
                return {"ok": False, "output": f"{type(e).__name__}: {e}"}

        if name == "mcp":
            return mcp.handle(str(args.get("action") or "list"), args)

        if name == "skill_use":
            want = str(args.get("id") or "").strip()
            # 两种写法：skill_use id=pdf（读正文）/ id="pdf/REFERENCE.md"（读附属文件）
            if "/" in want:
                sid, rel = want.split("/", 1)
                r = skills.read_file(sid, rel)
                return r
            sk = skills.get_skill(want) or next(
                (x for x in skills.all_skills() if x["name"] == want), None)
            if not sk:
                have = "、".join(x["id"] for x in skills.all_skills()[:40])
                return {"ok": False, "output": f"没有这个技能。可用的有：{have}"}
            head = f"# {sk['name']}\n\n{sk['body'][:8000]}"
            if sk.get("files"):
                head += ("\n\n---\n这个技能带这些附属文件，正文提到「详见 XXX」时用 "
                         f'skill_use id="{sk["id"]}/XXX" 读：\n'
                         + "\n".join(f"- {f['path']}（{f['bytes']} B）"
                                     for f in sk["files"][:20]))
            return {"ok": True, "output": head}

        if name == "wait":
            secs = _clamp_int(args.get("seconds") or args.get("s") or args.get("time"), 1, 300, 60)
            why = str(args.get("reason") or args.get("why") or "").strip()
            time.sleep(secs)
            return {"ok": True, "output": (
                f"已等待 {secs} 秒" + (f"（{why}）" if why else "") +
                "。现在去查一次结果；还没好就再 wait，别连着刷查询接口。")}

        if name == "expert_review":
            task = str(args.get("task") or args.get("topic") or args.get("goal") or "").strip()
            plan = args.get("plan") or args.get("draft") or ""
            if isinstance(plan, (list, tuple)):
                plan = "\n".join(str(x) for x in plan)
            plan = str(plan).strip()
            # 传的是路径就把计划读进来（模型常见的偷懒写法：plan="PLAN.md"）
            if plan and len(plan) < 260 and "\n" not in plan and not plan.startswith("#"):
                try:
                    p = _safe(plan, settings)
                    if p.is_file():
                        plan = p.read_text(encoding="utf-8", errors="replace")[:6000]
                except Exception:
                    pass
            sc = scenes.get((memory.get_session(sid) or {}).get("scene") if sid else None)
            ids = args.get("experts") or args.get("panel") or args.get("roles")
            if isinstance(ids, str):
                ids = [x for x in re.split(r"[,，、\s]+", ids) if x]
            chosen = experts.pick(ids if isinstance(ids, list) else None,
                                  (sc or {}).get("experts"))
            try:
                r = providers.complete(experts.review_prompt(task, plan, chosen), settings,
                                       temperature=0.35, max_tokens=1800)
                text = (r.get("text") or "").strip()
            except Exception as e:
                return {"ok": False, "output": f"评审会没开成：{type(e).__name__}: {e}"}
            if not text:
                return {"ok": False, "output": "评审会没有产出（模型返回空），换一次再试。"}
            head = "评审会：" + "、".join(f"{e['icon']}{e['name']}" for e in chosen) + "\n\n"
            saved = ""
            if LEVEL_RANK[effective_permission(settings)] >= 1:
                try:
                    p = _safe_write("REVIEW.md", settings)
                    old = p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""
                    stamp = time.strftime("%Y-%m-%d %H:%M")
                    p.write_text((old + "\n\n" if old else "") + f"# 评审记录 {stamp}\n\n"
                                 f"## 任务\n{task}\n\n## 评审\n{text}\n", encoding="utf-8")
                    saved = "\n\n（已追加到 REVIEW.md）"
                except Exception:
                    saved = ""
            return {"ok": True,
                    "output": head + text + saved +
                    "\n\n接下来：把 P0 的点真的改掉（改计划或改代码），再开始执行；"
                    "P1 至少要在计划里写一句怎么处理。"}

        if name == "plan_write":
            if state is None:
                return {"ok": False, "output": "当前没有任务上下文，无法建清单"}
            raw = args.get("steps") or args.get("plan") or args.get("items") or ""
            if isinstance(raw, (list, tuple)):
                raw = "\n".join(str(x) for x in raw)
            items = state.write(raw)
            if not items:
                return {"ok": False, "output": "steps 是空的。每行写一步，例如：1. 查官网接口\\n2. 发布并拿链接"}
            return {"ok": True, "output": "任务清单已建立（%d 步）：\n%s\n（现在直接开始第 1 步，不要等用户批准）"
                    % (len(items), "\n".join(f"{x['n']}. {x['text']}" for x in items))}

        if name == "todo_done":
            if state is None:
                return {"ok": False, "output": "当前没有任务上下文"}
            ok, msg = state.mark(args.get("step") or args.get("index") or args.get("item") or "")
            left = state.pending()
            if ok and left:
                msg += f"\n还剩 {len(left)} 步：" + "；".join(x["text"] for x in left[:4])
            elif ok:
                msg += "\n全部步骤已标记完成 —— 现在用 verify_result 验收，再宣布完成。"
            return {"ok": ok, "output": msg}

        if name == "verify_result":
            kind = (args.get("kind") or "url").strip()
            target = str(args.get("target") or args.get("url") or args.get("path") or "").strip()
            expect = str(args.get("expect") or args.get("contains") or "").strip()
            # 文件类：先用「写文件那套」的多根解析，把相对路径变成绝对路径。
            # 两边基准不一致是实测踩过的坑：write_file 按项目根解析，verify_target
            # 只按工作区解析 —— 于是刚写好的 workspace/omnios/.../log.js，
            # 写的时候成功，验收却说「文件不存在（说明没真的写成功）」。
            # 智能体信了这句，以为自己没写成，回头又重写一遍，白烧十几步。
            if kind in ("file", "path") and target:
                try:
                    target = str(_multi_join(target, settings))
                except Exception:
                    pass        # 真不存在就保持原样，让验收如实报「不存在」
            ok, msg = loop.verify_target(kind, target, config.get_workspace(settings), expect)
            if state is not None and ok:
                state.verified.append(target[:200])
                state.save()
            head = "验收通过" if ok else "验收未通过"
            return {"ok": ok, "output": f"{head}\n{msg}"}

        return {"ok": False, "output": _unknown_tool_msg(name)}
    except subprocess.TimeoutExpired:
        return {"ok": False, "output": f"命令超时（>{SHELL_TIMEOUT}s）"}
    except ValueError as e:
        return {"ok": False, "output": f"路径错误: {e}"}
    except Exception as e:
        return {"ok": False, "output": f"{type(e).__name__}: {e}"}


def _xdg_dir(kind: str, fallback: str) -> Path:
    """Linux 桌面目录不一定叫 Desktop（中文系统叫「桌面」），问 xdg 最准。"""
    home = Path(Path.home())
    if os.name != "nt":
        try:
            cfg = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "user-dirs.dirs"
            key = f"XDG_{kind.upper()}_DIR"
            for line in cfg.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.strip().startswith(key):
                    raw = line.split("=", 1)[1].strip().strip('"')
                    raw = raw.replace("$HOME", str(home)).replace("${HOME}", str(home))
                    p = Path(raw)
                    if p.is_dir():
                        return p
        except Exception:
            pass
    for name in (fallback, "桌面" if kind == "desktop" else "下载"):
        p = home / name
        if p.is_dir():
            return p
    return home


def _desktop_dir() -> Path:
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    for name in ("Desktop", "桌面"):
        p = home / name
        if p.is_dir():
            return p
    if os.name != "nt":
        return _xdg_dir("desktop", "Desktop")
    return home


def _resolve_out(target: str, settings: dict) -> Path:
    """把「桌面」「导出/图.png」「D:/a.png」都解析成真实路径。"""
    t = (target or "").strip().strip('"')
    low = t.lower()
    if low in ("桌面", "desktop", "我的桌面"):
        return _desktop_dir()
    if low in ("下载", "downloads"):
        return _xdg_dir("download", "Downloads")
    p = Path(t)
    if p.is_absolute():
        return p
    return _safe(t, settings)


def _copy_out(files: list[dict], target: str, settings: dict) -> dict:
    """把生成物另存一份到用户指定的位置。只读权限下不许往外写。"""
    if LEVEL_RANK.get(effective_permission(settings), 1) < LEVEL_RANK["write"]:
        return {"ok": False, "error": "当前是「只读」权限，不能往别处写文件；图已经在 data/media 里了"}
    try:
        dest = _resolve_out(target, settings)
        src = Path(files[0]["path"])
        if dest.is_dir() or (not dest.suffix and not dest.exists()):
            dest.mkdir(parents=True, exist_ok=True)
            dest = dest / src.name
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        return {"ok": True, "path": str(dest)}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def _as_frame_url(src: str, settings: dict) -> str:
    """首帧可以是网址，也可以是本地图片：本地图转成 data URL 交给站点。"""
    if re.match(r"^https?://", src, re.I):
        return src
    try:
        p = Path(src)
        if not p.is_absolute():
            p = _safe(src, settings)
        if not p.is_file():
            return src
        if p.stat().st_size > 3 * 1024 * 1024:
            return src                       # 太大就不转，直接交给站点去报错
        import base64 as _b64
        ext = p.suffix.lower().lstrip(".") or "png"
        mime = "image/jpeg" if ext in ("jpg", "jpeg") else f"image/{ext}"
        return f"data:{mime};base64," + _b64.b64encode(p.read_bytes()).decode()
    except Exception:
        return src


# ---------------------------------------------------------------------------
# Parsing tool calls
# ---------------------------------------------------------------------------
_TOOL_RE = re.compile(r"(?s)<tool>\s*(\{.*?)(?:</tool>|$)")
_FENCE_RE = re.compile(r"```(?:tool|json)?\s*(\{\s*\"name\".*?\})\s*```", re.S)
_TOOLCALL_RE = re.compile(r"(?is)<tool_call>(.*?)(?:</tool_call>|</arg_value>|$)")
# Qwen / GLM 的原生写法：<function=web_fetch><parameter=url>…</parameter></function>
_FUNC_TAG_RE = re.compile(r"(?is)<function\s*=?\s*[\"']?([\w.-]+)[\"']?\s*>")
# 正文里绝不该出现的工具标签（给 strip / 吞字用）
# DeepSeek 的原生标签长这样：<｜｜DSML｜｜ calls> <｜｜DSML｜｜ invoke name="x">
_DSML_RE = re.compile(r"</?\s*[|｜]{1,4}\s*DSML\s*[|｜]{1,4}[^>]{0,160}>")
_TOOL_SYNTAX_RE = re.compile(
    r"(?i)<\s*/?\s*(?:tool_call|tool_calls|tool_result|tool|function_call|function|invoke|parameter"
    r"|antml:[\w:]+)\b|</?\s*[|｜]{1,4}\s*DSML")
_INVOKE_RE = re.compile(r"(?is)<invoke\s+name=[\"']([\w-]+)[\"']\s*>(.*?)</invoke>")
_PARAM_RE = re.compile(r"(?is)<parameter\s+name=[\"']([\w-]+)[\"'][^>]*>(.*?)</parameter>")
_KWARG_RE = re.compile(r"([A-Za-z_]\w*)\s*=\s*(\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*'|[^,\s)]+)")

_KNOWN_TOOLS = {name for name, _, _ in TOOL_SPECS}
# 模型省略参数名时，第一个位置参数落到哪个字段上
_POSITIONAL = {
    "web_fetch": "url", "browser_open": "url", "read_file": "path", "read_document": "path",
    "doc_view": "path", "doc_edit": "path",
    "list_dir": "path", "search_files": "query", "web_search": "query",
    "skill_use": "id", "yunyunfa_search": "q", "yunyunfa_taxonomy": "force",
    "mcp": "action",
    "run_shell": "command", "memory_search": "query", "http_request": "url",
    "plan_write": "steps", "todo_done": "step", "verify_result": "target",
    "image_gen": "prompt", "video_gen": "action",
}


def _unescape(v: str):
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        v = v[1:-1]
    try:
        return json.loads(v)
    except Exception:
        return v


def _parse_kwargs(s: str) -> dict:
    """手写扫描器：要能吃掉 params={"links":true} 这种带嵌套 JSON 的值。"""
    args: dict = {}
    i, n = 0, len(s or "")
    key_re = re.compile(r"([A-Za-z_]\w*)\s*=")
    while i < n:
        m = key_re.match(s, i)
        if not m:
            j = s.find(",", i)
            if j < 0:
                break
            i = j + 1
            continue
        key = m.group(1)
        i = m.end()
        while i < n and s[i] in " \t":
            i += 1
        if i < n and s[i] in "{[":
            depth, start, quote = 0, i, None
            while i < n:
                c = s[i]
                if quote:
                    if c == "\\":
                        i += 2
                        continue
                    if c == quote:
                        quote = None
                elif c in "\"'":
                    quote = c
                elif c in "{[":
                    depth += 1
                elif c in "}]":
                    depth -= 1
                    if depth == 0:
                        i += 1
                        break
                i += 1
            raw = s[start:i]
            try:
                args[key] = json.loads(raw)
            except Exception:
                args[key] = raw
        elif i < n and s[i] in "\"'":
            q, start = s[i], i
            i += 1
            while i < n:
                if s[i] == "\\":
                    i += 2
                    continue
                if s[i] == q:
                    i += 1
                    break
                i += 1
            args[key] = _unescape(s[start:i])
        else:
            j = i
            while j < n and s[j] not in ",)":
                j += 1
            args[key] = _unescape(s[i:j])
            i = j
        while i < n and s[i] in " \t,":
            i += 1
    # 模型常用 params={...} 包一层，展平掉
    for wrap in ("params", "arguments", "args"):
        inner = args.get(wrap)
        if isinstance(inner, dict):
            args.pop(wrap, None)
            for k, v in inner.items():
                args.setdefault(k, v)
    return args


def _parse_call_syntax(s: str) -> list[dict]:
    """兼容 web_fetch(url="…") / web_fetch[](url="…") / web_fetch("…") 这类写法。"""
    out = []
    for m in re.finditer(r"\b([a-z][a-z0-9_]{2,30})\s*(?:\[\])?\s*\(\s*([^()]*?)\s*\)", s):
        name, inner = m.group(1), m.group(2)
        if name not in _KNOWN_TOOLS:
            continue
        args = _parse_kwargs(inner)
        if not args and inner.strip():
            key = _POSITIONAL.get(name)
            if key:
                args = {key: _unescape(inner.split(",")[0])}
        out.append({"name": name, "args": args})
    return out


def _loads_lenient(s: str):
    """模型写的工具 JSON 经常多一个括号 / 少一个引号，直接 json.loads 会整条丢掉。
    这里按「去尾多余括号 → 平衡扫描 → 只捞 name/args」三级降级，尽量别丢调用。"""
    s = (s or "").strip()
    if not s:
        return None
    try:
        return json.loads(s)
    except Exception:
        pass
    # ① 尾部多余的 } ] , 一个个剥
    t = s.rstrip()
    while t and t[-1] in "},]":
        cand = t.rstrip(", \n")
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
        t = t[:-1]
    # ①b 少括号的：补上再试（模型常把结尾的 } 吃掉）
    for pad in ('"}}', '"}}}', '"}', '"}}}}', '}}}', '}}', '}'):
        try:
            obj = json.loads(s + pad)
            if isinstance(obj, dict):
                return obj
        except Exception:
            continue
    # ② 从第一个 { 起做括号平衡扫描，忽略字符串里的括号
    start = s.find("{")
    if start >= 0:
        depth, quote, i = 0, None, start
        while i < len(s):
            c = s[i]
            if quote:
                if c == "\\":
                    i += 2
                    continue
                if c == quote:
                    quote = None
            elif c in "\"'":
                quote = c
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    try:
                        obj = json.loads(s[start:i + 1])
                        if isinstance(obj, dict):
                            return obj
                    except Exception:
                        break
            i += 1
    # ③ 兜底：只捞 name 和 args 里的键值，能救多少救多少
    name = re.search(r'"name"\s*:\s*"([A-Za-z_]\w*)"', s)
    if not name:
        return None
    out = {"name": name.group(1), "args": {}}
    am = re.search(r'"args"\s*:\s*(\{.*)', s, re.S)
    if am:
        body = am.group(1)
        out["args"] = _scan_fields(body)
        if not out["args"]:
            out["args"] = _parse_kwargs(re.sub(r'["\']([A-Za-z_]\w*)["\']\s*:', r"\1=", body))
    return out


def _scan_fields(body: str) -> dict:
    """从残缺 JSON 里逐对抽字段。

    模型写长 content 时经常在中途断掉（引号没闭合、括号少一个），整块 JSON 解析失败。
    这时候宁可少一个字段也要把 content 救回来，否则工具会拿到空参数空转。
    """
    out: dict = {}
    for m in re.finditer(r'"([A-Za-z_]\w*)"\s*:\s*"((?:[^"\\]|\\.)*)"', body or "", re.S):
        k, v = m.group(1), m.group(2)
        if k in ("name", "args"):
            continue
        try:
            out[k] = json.loads('"' + v + '"')
        except Exception:
            out[k] = v.replace("\\n", "\n")
    for m in re.finditer(r'"([A-Za-z_]\w*)"\s*:\s*(true|false|-?\d+(?:\.\d+)?)', body or ""):
        k, v = m.group(1), m.group(2)
        if k in out or k in ("name", "args"):
            continue
        out[k] = (v == "true") if v in ("true", "false") else (
            float(v) if "." in v else int(v))
    # 数组字段（tags 之类）尽量接住
    for m in re.finditer(r'"([A-Za-z_]\w*)"\s*:\s*\[(.*?)\]', body or "", re.S):
        k = m.group(1)
        if k in out:
            continue
        items = re.findall(r'"((?:[^"\\]|\\.)*)"', m.group(2))
        if items:
            out[k] = items
    return out


_RUNAWAY_RE = re.compile(r"(?s)(.{4,120}?)\1{8,}")


def _runaway_at(text: str) -> int:
    """模型退化复读（同一段标签/句子刷几百遍）时，返回开始复读的位置。
    正常的长文里连续 9 次一模一样的短句几乎不可能出现，所以这个判据很安全。"""
    if not text or len(text) < 100:
        return -1
    tail_start = max(0, len(text) - 6000)
    m = _RUNAWAY_RE.search(text, tail_start)
    while m:
        if m.end() - m.start() >= 100:
            return m.start()
        m = _RUNAWAY_RE.search(text, m.start() + 1)
    return -1


class _ChatFilter:
    """对话模式的安全带。

    模型在纯聊天里也会偷偷调工具（吐出 <tool_call> / <function=web_fetch>），
    还有小模型偶尔会陷进复读。这些东西一个都不该出现在聊天记录里：
    这里一边收一边判，遇到工具语法就整段吞掉，遇到复读就一刀切。
    """

    HOLD = 0            # 不再压尾巴（保留字段，_drain_hold 还在用）
    SEEN = 3000         # 复读检测看这么长的历史（含已发出的）

    def __init__(self):
        self.buf = ""          # 还不能判定的尾巴（可能是半个标签）
        self.hold = ""         # 确认不是标签，但压着防复读
        self.seen = ""         # 发出去的历史，只用来检测复读
        self.muted = False     # 已经遇到工具语法：后面全丢
        self.tried_tool = False
        self.cut = False       # 复读被切了

    def feed(self, piece: str) -> str:
        if self.cut:
            return ""
        if self.muted:
            self.tried_tool = True
            return ""
        self.buf += piece
        m = _TOOL_SYNTAX_RE.search(self.buf)
        if m:
            head = self.buf[:m.start()]
            self.buf = ""
            out = self._push(head) + self._drain_hold()
            self.muted = self.tried_tool = True
            return out
        cut = len(self.buf)
        lt = self.buf.rfind("<")
        if lt >= 0 and len(self.buf) - lt <= 24:
            cut = lt                     # 可能是半个标签，留着下一轮再判
        head, self.buf = self.buf[:cut], self.buf[cut:]
        return self._push(head)

    def flush(self) -> str:
        if self.cut or self.muted:
            self.hold = self.buf = ""
            return ""
        out = self._push(self.buf) + self._drain_hold()
        self.buf = ""
        return out

    def _push(self, s: str) -> str:
        """把确认安全的一段推到出口。

        这里原来是「先压住 160 字不发，等复读检测判过再放」。问题是：
        **短于 160 字的回复永远等不到放行**，全在流结束时一次性吐出 ——
        实测一句「你好，介绍一下你自己」（53 字）要 12 秒才出现，
        打字机效果完全没有，用户以为卡死了。

        160 字是为了给 `_runaway_at`（要求 ≥100 字才判定）留窗口。
        但这是拿「每条回复都慢 12 秒」去换「极少数复读更早被拦」，不划算。

        现在：只压住 24 字（够识别半个 `<tool_call>` 标签），
        另外留一份 `seen` 历史专门跑复读检测。代价是复读被判定时，
        前面已经发出去的一两遍收不回来 —— 但洪流照样会被掐断，
        而每一条正常回复都能马上开始出字。
        """
        if not s or self.cut:
            return ""
        self.seen = (self.seen + s)[-self.SEEN:]
        # 一看到复读就停：宁可让用户看见一两遍，也不能让它刷满整屏。
        # 注意这里判的是「已经发出去的 + 刚要发的」，所以压不住的部分
        # 不会漏检；代价只是判定那一刻前几遍已经显示出来了。
        if _runaway_at(self.seen) >= 0:
            self.cut = True
            return ""
        return s

    def _drain_hold(self) -> str:
        out, self.hold = self.hold, ""
        return out


def _normalize_dsml(text: str) -> str:
    """<｜｜DSML｜｜ invoke name="x"> → <invoke name="x">，交给现成的解析器。
    不认这一层的话，模型原生调的这次工具就等于没调。"""
    def repl(m):
        raw = m.group(0)
        close = raw.startswith("</")
        body = re.sub(r"^</?\s*[|｜]{1,4}\s*DSML\s*[|｜]{1,4}", "", raw)
        body = body.rstrip(">").strip()
        if not body:
            return ""
        return ("</" if close else "<") + body + ">"
    return _DSML_RE.sub(repl, text)


def parse_tools(text: str) -> list[dict]:
    if not text:
        return []
    if _DSML_RE.search(text):
        text = _normalize_dsml(text)
    calls: list[dict] = []

    def add(c, explicit: bool = False):
        """收一条调用。

        explicit=True 表示它是从「明确的工具块」里读出来的（<tool>/<tool_call>/<invoke>）。
        这些块里出现不认识的工具名时**必须收下**，不能像以前那样静默丢掉：
        丢掉的话模型永远等不到结果，只会一遍遍重发同一个调用，看起来就像卡死。
        收下来交给 run_tool 回一句「没有这个工具，最接近的是 xxx」，它下一轮就会改。

        正文里裸写的 JSON 走 explicit=False，仍然只认已知工具 ——
        否则模型在解释里举个 {"name":"foo"} 的例子就会被当成真调用去执行。
        """
        if not isinstance(c, dict):
            return
        name = str(c.get("name") or "").strip()
        if not re.match(r"^[A-Za-z_][\w.\-]{0,40}$", name):
            return
        args = c.get("args")
        if args is None:                       # 有的模型写 arguments / parameters / input
            args = c.get("arguments")
            if args is None:
                args = c.get("parameters")
            if args is None:
                args = c.get("input")
        if isinstance(args, str):
            try:
                args = _loads_lenient(args) or {}
            except Exception:
                args = {}
        if not isinstance(args, dict):
            args = {}
        item = {"name": name, "args": args}
        if name not in _KNOWN_TOOLS:
            if not explicit:
                return
            item["unknown"] = True
        calls.append(item)

    for m in _TOOL_RE.finditer(text):
        obj = _loads_lenient(m.group(1))
        if isinstance(obj, dict):
            add(obj, True)
    if not calls:
        for m in _FENCE_RE.finditer(text):
            obj = _loads_lenient(m.group(1))
            if isinstance(obj, dict):
                add(obj, True)
    if not calls:
        # anthropic 原生：<invoke name="x"><parameter name="y">z</parameter></invoke>
        for name, body in _INVOKE_RE.findall(text):
            add({"name": name, "args": {k: _unescape(v) for k, v in _PARAM_RE.findall(body)}},
                True)
    if not calls:
        # Qwen / GLM 的原生格式：<function=web_fetch><parameter=url>…</parameter></function>
        for m in _FUNC_TAG_RE.finditer(text):
            name = (m.group(1) or "").strip()
            if name not in _KNOWN_TOOLS:
                continue
            body = text[m.end():]
            stop = re.search(r"(?is)</function\s*>|<function\s*=?", body)
            if stop:
                body = body[:stop.start()]
            args = {k: _unescape(v) for k, v in re.findall(
                r"(?is)<parameter\s*=?\s*[\"']?([\w.-]+)[\"']?\s*>(.*?)(?=<parameter\s*=?</?|</parameter>|$)",
                body)}
            # 空参数的 <function=xxx></function> 不算有效调用：宁可打回让它重写，也不要空跑
            if args:
                add({"name": name, "args": args}, True)
    if not calls:
        # <tool_call> 包裹 + 函数式写法，以及 GLM 的 <tool_call>list_dir{"path":"."}
        chunks = [m.group(1) for m in _TOOLCALL_RE.finditer(text)] or [text]
        for chunk in chunks:
            for c in _parse_call_syntax(chunk):
                add(c, True)
        if not calls:
            for chunk in chunks:
                m = re.match(r"\s*([a-z][a-z0-9_]{2,30})\s*(\{.*)", chunk, re.S)
                if not m or m.group(1) not in _KNOWN_TOOLS:
                    continue
                obj = _loads_lenient(m.group(2))
                if isinstance(obj, dict):
                    inner = obj.get("args") if isinstance(obj.get("args"), dict) else obj
                    add({"name": m.group(1), "args": inner}, True)
    if not calls:
        # 有些模型会写成 <name>run_shell</name><args>{...}</args>
        # —— 这是最容易被漏掉的一种，漏了就变成「答案里夹着一段 XML」
        for m in re.finditer(r"(?is)<name>\s*([\w.:-]+)\s*</name>\s*<args>\s*(\{.*?\})\s*</args>",
                             text):
            obj = _loads_lenient(m.group(2))
            if isinstance(obj, dict):
                add({"name": m.group(1), "args": obj}, True)
    if not calls:
        # 裸 JSON：{"name": "...", "args": {...}}
        for m in re.finditer(r"\{[\s\S]{0,600}?\"name\"\s*:\s*\"([a-z_]+)\"[\s\S]{0,600}?\}", text):
            obj = _loads_lenient(m.group(0))
            if isinstance(obj, dict):
                add(obj)
    return calls


def looks_like_bad_tool_call(text: str) -> bool:
    """模型想调工具但写成了我们不认的格式 —— 这种情况要打回，不能当最终答案。"""
    if not text:
        return False
    if "<tool_call" in text or "<invoke" in text or "</arg_value>" in text:
        return True
    if re.search(r"(?is)<name>\s*[\w.:-]+\s*</name>\s*<args>", text):
        return True
    if _FUNC_TAG_RE.search(text) or _TOOL_SYNTAX_RE.search(text) or _DSML_RE.search(text):
        return True
    if _runaway_at(text) >= 0:
        return True
    return bool(re.search(r"\b(" + "|".join(_KNOWN_TOOLS) + r")\s*(?:\[\])?\s*\(", text))


def _tool_block_truncated(text: str) -> bool:
    """这条回复是不是被长度上限切在工具块中间了。

    判据只看「结构有没有闭合」，不看内容：<tool> 开了没关、``` 围栏是奇数个。
    宽松 JSON 解析能从不闭合的片段里捞出 name 和半截 args —— 那正是危险之处，
    半截参数会被当成完整参数执行。
    """
    if not text:
        return False
    opens = len(re.findall(r"(?is)<tool(?:\s*>|\s+[a-z][\w-]*\s*=)", text))
    closes = len(re.findall(r"(?is)</tool\s*>", text))
    if opens > closes:
        return True
    if text.count("```") % 2 == 1:
        tail = text.rsplit("```", 1)[-1]
        if '"name"' in tail or '"args"' in tail:
            return True
    return False


def strip_tools(text: str) -> str:
    if _DSML_RE.search(text):
        text = _normalize_dsml(text)      # 先归一化，整块 invoke 才能被一起吃掉
    out = _TOOL_RE.sub("", _FENCE_RE.sub("", text))
    out = _INVOKE_RE.sub("", out)
    out = _TOOLCALL_RE.sub("", out)
    # <name>xxx</name><args>{…}</args> 整块端掉（否则用户会看到一段裸 XML）
    out = re.sub(r"(?is)<name>\s*[\w.:-]+\s*</name>\s*<args>\s*\{.*?\}\s*</args>", "", out)
    out = re.sub(r"(?is)</?(?:name|args)\b[^>]{0,400}>", "", out)
    # 模型常把工具块的闭合标签单独吐出来（</tool_call>、</arg_value>），
    # 或者留个空代码块，这些都不该出现在给用户看的文字里
    out = re.sub(r"</?(?:tool_calls?|tool|tool_result|function_call|function|arg_value"
                 r"|parameter|invoke|calls)\b[^>]{0,200}>", "", out, flags=re.I)
    out = re.sub(r"(?is)</?result\s*/?>", "", out)      # 模型偶尔只留个 </result>
    out = _DSML_RE.sub("", out)
    # <function=web_fetch> / </function> / <parameter=url> 这类原生标签
    out = re.sub(r"(?is)</?(?:function|parameter|invoke)\b[^>]*>", "", out)
    # 剩下的「带等号的伪标签」（<function=x> 的变体）；不动正常 HTML
    out = re.sub(r"(?is)</?[a-z_][\w:.-]*\s*=[^>]{0,80}>", "", out)
    # 推理模型会把 </think> / <thinking>…</thinking> 漏到正文里
    out = re.sub(r"<(think|thinking|reasoning)\b[^>]*>[\s\S]*?</\1>", "", out, flags=re.I)
    out = re.sub(r"</?(?:think|thinking|reasoning)\s*/?>", "", out, flags=re.I)
    out = re.sub(r"^[ \t]*```[a-z]*[ \t]*(?:\n[ \t]*)*```[ \t]*$", "", out, flags=re.M)
    for m in re.finditer(r"\b([a-z][a-z0-9_]{2,30})\s*(?:\[\])?\s*\(\s*[^()]*?\s*\)", out):
        if m.group(1) in _KNOWN_TOOLS:
            out = out.replace(m.group(0), "")
    # 复读切干净：留复读开始之前的正文
    pos = _runaway_at(out)
    if pos > 0:
        out = out[:pos]
    return re.sub(r"\n{3,}", "\n\n", out).strip()


def scrub_history(text: str) -> str:
    """读历史消息时的兜底清洗：只处理「明显是工具标签 / 复读」的脏东西，
    正常正文原样返回（不能拿 strip_tools 硬洗，会误删代码块里的内容）。"""
    if not text:
        return text
    if not (_TOOL_SYNTAX_RE.search(text) or _runaway_at(text) >= 0
            or re.search(r"(?is)</?result\s*/?>", text)):
        return text
    if _DSML_RE.search(text):
        text = _normalize_dsml(text)
    out = re.sub(r"(?is)<invoke\b.*?</invoke\s*>", "", text)
    out = _DSML_RE.sub("", out)
    out = re.sub(r"(?is)</?(?:tool_calls?|tool|tool_result|function_call|function|invoke"
                 r"|parameter|arg_value|calls)\b[^>]{0,200}>", "", out)
    out = re.sub(r"(?is)</?result\s*/?>", "", out)
    out = re.sub(r"(?is)</?[a-z_][\w:.-]*\s*=[^>]{0,80}>", "", out)
    out = re.sub(r"[ \t]+\n", "\n", out)
    pos = _runaway_at(out)
    if pos > 0:
        out = out[:pos]
    return re.sub(r"\n{3,}", "\n\n", out).strip()


# ---------------------------------------------------------------------------
# Event generators
# ---------------------------------------------------------------------------
def _chunk(text: str, size: int = 24) -> Iterator[str]:
    for i in range(0, len(text), size):
        yield text[i:i + size]


def stream_chat(messages: list[dict], settings: dict, session_id: str | None = None,
                images: list[dict] | None = None) -> Iterator[dict]:
    system = {"role": "system", "content": system_prompt(settings, "chat")}
    full = [system] + _trim(messages)
    acc = []
    try:
        for piece in providers.stream(full, settings, images=images):
            acc.append(piece)
            yield {"type": "token", "text": piece}
    except providers.ProviderError as e:
        yield {"type": "error", "message": str(e)}
        return
    text = "".join(acc)
    if session_id and text:
        memory.add_message(session_id, "assistant", text, {"model": settings["active_model"]})
    yield {"type": "done", "text": text}


_HANDOFF_RE = re.compile(
    r"(你(有|能|可以|是否)[^。！？\n]{0,20}[吗么？?]"
    r"|请(你)?(提供|确认|告诉|选择|回复)"
    r"|需要你(确认|提供|回复|协助)"
    r"|要不要|还是(用|走|选)"
    r"|账号密码|验证码|密钥|API ?Key"
    r"|需你确认|待确认)"
)


def _looks_like_handoff(text: str) -> bool:
    """判断这条回复是不是「把活推回给用户」。"""
    if not text:
        return False
    head = text[-1200:]
    return bool(_HANDOFF_RE.search(head))


def _has_evidence(used: list[str]) -> bool:
    return any(t in WEB_TOOLS for t in used)


_NUDGE = (
    "【系统检查】你刚才没有做任何查证，就把问题抛回给用户了，这不算完成任务。\n"
    "现在立刻执行，不要解释：\n"
    "1) 用 web_fetch 打开目标网站首页；\n"
    "2) 用 web_fetch 加 links=true 拿导航链接，找 /api、/docs、/ai、/guide、/openapi.json、/sitemap.xml 这类入口；\n"
    "3) 找到就用 http_request 真的调一次，按返回的报错改参数重试。\n"
    "只有在已经访问过至少两个页面、并且能贴出原文证据证明「确实必须用户介入」时，才可以提问。"
)

_NUDGE_FORMAT = (
    "【系统检查】你刚才想调用工具，但用的是不被支持的写法，所以没有任何工具被执行。\n"
    "唯一正确的格式是单独一行：\n"
    '<tool>{"name":"web_fetch","args":{"url":"https://www.yunyunfa.cn"}}</tool>\n'
    "不要用 <tool_call>、不要用 function(...) 形式、不要加 <arg_value>。现在就按上面的格式重发。"
)

_NUDGE_VERIFY = (
    "【系统验收】你宣布完成了，但拿不出证据，被打回：\n{gaps}\n"
    "按顺序补，别改口：\n"
    "1) 真的没做成 → 继续干活，不要写「已完成」；\n"
    "2) 做成了 → 立刻调用 verify_result 验一次（kind 用 url 验链接状态码，用 file 验文件是否存在）；\n"
    "3) 任务清单还剩 {left} 步没标完成，先 todo_done 或说明为什么不做。\n"
    "验完把「验的是什么、返回了什么」写进最终答复。"
)

_NUDGE_TODO = (
    "【系统检查】任务清单上还有 {left} 步没交代：{list_}\n"
    "二选一，别糊过去：\n"
    "- 做了 → 调用 todo_done 标掉（可以一次标多个）；\n"
    "- 没做/不打算做 → 在答复里明说哪几步跳过了、为什么跳过、影响是什么。\n"
    "清单是给用户看进度的，不能停在半截就说完成。"
)

_DONE_WORDS = re.compile(r"(完成|做完|搞定|就绪|全部做完|任务结束|已经好了)")


def _claims_done(text: str) -> bool:
    return bool(_DONE_WORDS.search(text or ""))


# 「我这就去 / 让我先看看 / 先去查一下」—— 只是宣告，没真的动手
_ACT_RE = re.compile(
    r"^(好的?|行|嗯|明白|收到|OK)?[，,。、\s]*"
    r"(我|先|让我|这就|马上|立刻|现在|接下来|那)"
)
_VERB_RE = re.compile(
    r"(查|看看|看下|看一下|打开|访问|调|搜|读|发布|做|干|发|试|跑|抓|整理|写|下载|了解|确认"
    r"|开始|动手|干活)"
)

_NUDGE_ACT = (
    "【系统检查】你只说了「要去做」，这一轮没有调用任何工具，用户那边就停在这句话上了。\n"
    "现在立刻把这句话变成动作，不要重复承诺、不要解释：\n"
    "- 查网页 → web_fetch；前端渲染/内容太少 → browser_open；\n"
    "- 调接口 → http_request；搜资料 → web_search；\n"
    "- 动文件 → read_file / write_file；建清单 → plan_write。\n"
    "同一个回复里既要说明要做什么，也要真的把工具调用发出来。"
)


_NUDGE_ZERO = (
    "【系统检查】这是一个要交付东西的任务，但这一轮你**一次工具都没有调用**，"
    "磁盘上什么都没变，用户打开文件夹只会看到空的。\n"
    "不要再来一轮「想清楚再说」——现在就动手，顺序是：\n"
    "1. write_file 把最小可跑的版本写出来（一个 HTML 就一个文件，够用就行）；\n"
    "2. check_code 扫一遍，语法不对就改；\n"
    "3. 有条件就跑起来验一次（打开本地文件、或起服务看返回码）。\n"
    "缺依赖就先做不依赖它的版本；不要为了装工具停下，也不要再解释计划。"
)


_DOUBT_WORDS = (
    "重新确认", "再确认", "重新看", "再想", "矛盾", "唯一可能", "除非", "不对",
    "其实", "我猜", "应该是我", "等等", "等一下", "让我再", "我得再", "再核对",
    "纸上推演", "一锤定音", "真相清楚", "逐字核对", "别继续推", "别再推",
    "我错在", "这说明", "那问题就", "唯一解释",
)


def _ruminate_score(text: str) -> tuple[int, int]:
    """返回 (命中次数, 字数)。用来识别「在文字里原地打转」。

    实测：写 6KB 代码只花 44 秒，但接下来 200 秒全在正文里反复论证
    「step1 为什么是 1.50」，同一件事绕了四五遍，工具只调了两三次。
    这不是任务难，是它在自言自语里出不来 —— 一条命令就能看清的事。
    """
    t = text or ""
    hits = sum(t.count(w) for w in _DOUBT_WORDS)
    return hits, len(t)


def _ruminate(text: str) -> bool:
    """判定「在文字里原地打转」。

    门槛刻意压得低：实测模型写 500 字、连着 5 次「重新确认/矛盾/说明」
    就已经是在绕圈了，再让它自由发挥会白烧两三分钟。
    """
    hits, size = _ruminate_score(text)
    return size >= 480 and hits >= 5


_NUDGE_RUMINATE = (
    "【停下推演】你上面那段在原地打转：同一件事反复论证了好几遍，没有产生任何新信息。\n"
    "现在只允许做两件事之一：\n"
    "1. 跑一条最小验证命令，用真实输出来判断（推荐）；\n"
    "2. 直接给结论。\n"
    "正文只写「结果 + 下一步」，不要再写推理过程。"
)


def _promises_action(text: str) -> bool:
    """短句里只有「我这就去/先去查」这类宣告，没有结论 —— 属于空头承诺。"""
    t = (text or "").strip()
    if not t or len(t) > 260:
        return False
    if re.search(r"[?？]", t):
        return False
    head = t[:60]
    if re.search(r"(结论|如下|总结|答案|原因|因为)", head):
        return False
    return bool(_ACT_RE.match(head)) and bool(_VERB_RE.search(head))


def _user_wants_action(task: str) -> bool:
    """用户这句话是不是在催「别做计划了，去做」。"""
    t = (task or "").strip()
    if not t:
        return False
    return bool(re.search(
        r"(现在就去|这就去|去做|直接做|直接干|动手|开始执行|开始干|别问了|不要问"
        r"|你自己去|你去看|你去查|你直接|赶紧|马上做|执行吧|干吧)", t))


# 「这句话是让我动手，不是聊天」—— 对话模式据此自动升级到执行模式
_TASK_VERBS = (
    "帮我", "给我", "替我", "帮忙",
    "写一", "写个", "写本", "写篇", "写首", "写段", "续写", "改写",
    "做一", "做个", "做首", "做份", "生成", "创建", "新建", "搭建", "部署", "安装", "下载",
    "查一下", "查查", "搜一下", "搜搜", "找一下", "抓取", "爬",
    "改一下", "改成", "整理", "翻译", "润色", "校对", "总结一下",
    "发布", "发送", "发个", "发一", "上传", "导出", "导入", "对接",
    "登录", "注册", "提交", "运行", "跑一下", "执行一下", "截图", "画一", "设计一",
    "分析一下", "算一下", "统计", "监控",
)


def _needs_action(task: str) -> bool:
    """对话模式里，这句话是不是其实要动手。

    判据偏宽松：宁可多切一次执行模式（无非多几个工具可用），
    也不要把「帮我写本小说」憋在纯聊天里 —— 小模型憋不住就会去吐工具标签。
    """
    t = (task or "").strip()
    if len(t) < 4:
        return False
    if loop.complexity(t) == "trivial" and len(t) < 12:
        return False
    return any(v in t for v in _TASK_VERBS)


def _is_local_model(settings: dict) -> bool:
    """当前选的是不是本机训练出来的模型。"""
    try:
        pid = settings.get("active_provider") or ""
        meta = providers._all(settings).get(pid) or {}
        return meta.get("adapter") == "localtrain"
    except Exception:
        return False


def _run_local_model(messages: list[dict], settings: dict,
                     session_id: str | None) -> Iterator[dict]:
    """本机小模型：不喂系统提示、不给工具，只让它接着聊。

    tiny 模型吞不下几千字的提示词，硬塞只会胡言乱语；LoRA 产物也是按
    「一问一答」训的，保持输入干净反而像话。
    """
    msgs = [m for m in messages if m.get("role") in ("user", "assistant")
            and not str(m.get("content") or "").lstrip().startswith("<tool_result")][-6:]
    acc: list[str] = []
    try:
        for piece in providers.stream(msgs, settings):
            if is_cancelled(session_id):
                yield _stopped_evt()
                return
            acc.append(piece)
            yield {"type": "token", "text": piece}
    except providers.ProviderError as e:
        yield {"type": "error", "message": str(e)}
        return
    text = "".join(acc).strip()
    if not text:
        text = "（本地模型这次没说出内容。它还是个小模型，多练几轮、或者攒到 80 条经验换 LoRA 会更像话。）"
    if session_id:
        memory.add_message(session_id, "assistant", text,
                           {"model": settings["active_model"], "local": True})
    yield {"type": "done", "text": text}


def run_agent(messages: list[dict], settings: dict, session_id: str | None = None,
              mode: str | None = None, images: list[dict] | None = None) -> Iterator[dict]:
    mode = mode or settings.get("mode", "agent")
    task_text = str(next((m["content"] for m in reversed(messages)
                          if m.get("role") == "user"), "") or "")

    if _is_local_model(settings):
        yield from _run_local_model(messages, settings, session_id)
        return

    # 对话模式只该用来聊天。这句明明是让你动手（写/做/查/生成…），就别在纯聊天里憋着：
    # 憋不住它就会去吐 <tool_call>/<function=…>，最后满屏都是标签。
    if mode == "chat" and _needs_action(task_text):
        mode = "agent"
        yield {"type": "mode", "mode": "agent"}
        yield {"type": "status", "text": "这句是动手的活，已切到执行模式…"}

    if mode == "chat":
        system = {"role": "system", "content": system_prompt(settings, mode)}
        full = [system] + _trim(messages)
        vis = []
        filt = _ChatFilter()
        try:
            for piece in providers.stream(full, settings, images=images):
                if is_cancelled(session_id):
                    yield _stopped_evt()
                    return
                out = filt.feed(piece)
                if out:
                    vis.append(out)
                    yield {"type": "token", "text": out}
        except providers.ProviderError as e:
            yield {"type": "error", "message": str(e)}
            return
        tail = filt.flush()
        if tail:
            vis.append(tail)
            yield {"type": "token", "text": tail}
        if filt.tried_tool:
            # 它其实想调工具，被安全带拦下了 —— 换成执行模式把这句话真的做掉
            yield {"type": "mode", "mode": "agent"}
            yield {"type": "status", "text": "这句得动手，切到执行模式接着做…"}
            mode = "agent"
        else:
            text = "".join(vis).strip()
            if filt.cut:
                text = ((text + "\n\n（刚才那段开始原地打转了，我在这儿掐断。）") if text
                        else "（刚才那句开始原地打转，我掐断了。你再说一次，我重来。）")
            if not text:
                text = "（这次没说出内容，再说一次试试。）"
            if session_id:
                memory.add_message(session_id, "assistant", text,
                                   {"model": settings["active_model"], "mode": "chat"})
            yield {"type": "done", "text": text}
            return

    # plan 模式也允许查证（只读），否则只能凭想象编计划 —— 这正是「不查就拒」的根源
    plan_mode = mode == "plan"
    escalated = False
    # 用户在计划模式里说「现在就去 / 你自己去看」—— 这就是让你动手，不该再交一份计划
    if plan_mode and _user_wants_action(task_text):
        plan_mode = False
        mode = "agent"
        escalated = True
    level = loop.complexity(task_text)
    budget = loop.step_budget(task_text, level)     # 项目类任务给足步数，别写到一半硬停
    loop_on = bool(settings.get("closed_loop", True))

    # 任务清单按会话持久化：说「继续」就接着用；换了新任务就清空重来
    state = loop.LoopState(session_id)
    if state.items and (not state.pending() or not loop.is_continuation(task_text)):
        state.items = []
        state.verified = []
        state.save()

    # 会话选了任务场景就按那个场景的纪律干；老会话没有 scene 就走通用提示词
    scene_id = (memory.get_session(session_id) or {}).get("scene") if session_id else None
    # 这家能走原生函数调用，就不在提示词里列工具清单（省 14k 字符），
    # 工具由 complete() 的 tools 参数下发，模型直接发起结构化调用。
    native_tools = providers.supports_tools(settings)
    # --- 精简模式：ollama / lmstudio 上的小模型用短提示 + 精简工具集 ---------------
    # 完整提示 3.3 万字，云端模型吃得下，小模型吃不下；再加 ollama 默认上下文只有几千
    # token（超出的静默截掉），小模型看到的就是半截提示词。这里换成 1 千字短提示。
    compact_on = compact.enabled(settings) and mode != "chat"
    compact_names: set[str] = set()
    tool_names: set[str] | None = None
    if compact_on:
        compact_names = compact.allowed_tools(settings, {_n for _n, _d, _a in TOOL_SPECS})
        tool_names = compact_names
        _sp = compact.system_prompt(settings, task_text, TOOL_SPECS, compact_names,
                                    _host_line(), level == "complex",
                                    native_tools=native_tools)
    else:
        _sp = system_prompt(settings, mode, task_text, scene_id,
                            native_tools=native_tools)
    system = {"role": "system", "content": _sp}
    # --- 经验库 + 云端顾问 ------------------------------------------------
    # 先翻自己的旧账（做成过的经验 / 失败过的教训）；没把握时向云端「要计划」。
    # 云端只出主意，动手的永远是本地这个循环；任何一步出错都直接跳过，不影响干活。
    advice_id = 0
    try:
        if level != "trivial" and not plan_mode:
            _xp = experience.prompt_block(task_text)
            if _xp:
                system["content"] += _xp
            if advisor.should_advise(settings, level, experience.best_score(task_text), plan_mode):
                yield {"type": "status", "text": "这活没把握，先向顾问要个计划（只参考，动手的是我）…"}
                _blk, advice_id, _gaps = advisor.advise(
                    task_text, settings, {_n for _n, _d, _a in TOOL_SPECS})
                if _blk:
                    system["content"] += _blk
    except Exception:
        advice_id = 0
    convo = [system] + _trim(messages, 10 if compact_on else 30)
    used_tools: list[str] = []
    ok_tools: list[str] = []
    wrote_code = False          # 这一轮写过代码文件吗（决定「做完了」要不要有检查记录）
    nudges = 0
    verify_nudges = 0
    todo_nudges = 0
    act_nudges = 0
    zero_nudges = 0
    ruminate_nudges = 0
    trunc_nudges = 0
    empty_retry = 0
    plan_checked = False
    last_sig = ""
    repeat = 0
    sig_counts: dict[str, int] = {}
    last_poll: dict[str, float] = {}
    if escalated:
        # 让界面上的模式开关也跟着切过去，不然用户看到的还是「计划」
        yield {"type": "mode", "mode": "agent"}
        yield {"type": "status", "text": "你说的是要我去做，已切到执行模式…"}
    if state.items:
        yield {"type": "plan", "items": state.as_dict()}

    # 单轮时长上限：步数管不住「一步走很久」。实测一个 8 步的小修能拖到 7 分钟，
    # 用户看到的就是「一直在转」。软线提醒收尾，硬线直接停。
    #
    # 可配：写进 settings 就能改。不然想验「到时间会不会老实收尾」这条路径，
    # 只能真等 40 分钟 —— 没人会去验，于是它就一直是坏的（被实测抓过一次：
    # 硬线停下来之后，收尾还在一律说「工具调用用完了 N 次」）。
    t_start = time.time()
    soft_limit = int(settings.get("soft_limit_sec")
                     or (1500 if level == "complex" else 720))     # 25 分钟 / 12 分钟
    hard_limit = int(settings.get("hard_limit_sec")
                     or (2400 if level == "complex" else 1200))    # 40 分钟 / 20 分钟
    time_nudged = 0
    # 为什么停的。三种原因在收尾时说的完全是不同的话 —— 以前一律说
    # 「工具调用用完了 N 次」，明明是到时间被砍的，也这么讲，用户没法判断
    # 该等还是该催。
    stop_reason = "budget"          # budget（步数用满）/ time（到时长上限）/ stopped（用户叫停）
    # 这一轮真正写过的文件。收尾时要拿它做两件事：告诉用户动了什么、
    # 以及**逐个做语法检查** —— 「文件都已经落盘了」这句话不能靠猜。
    files_touched: list[str] = []

    def _wrapup_text(reason: str) -> str:
        """这一轮停下来时，到底该怎么跟用户交代。

        以前这里是一句固定的话：「这轮的工具调用用完了 N 次，文件都已经落盘了」。
        三个毛病，都被实测抓到过：
          1. 明明是到 40 分钟被时长上限砍的，也说「步数用完了」——
             用户没法判断该继续等还是该催；
          2. 无条件说「文件都已经落盘了」，而它可能正停在一个函数中间；
          3. 不说做了什么。用户回「继续」，下一轮得自己重新摸一遍现状。
        现在说四件事：为什么停、动了哪些文件、这些文件语法过没过、清单到第几步。

        抽成函数是因为**两条路都要用**：步数用满时走的那条（最后一步不派工具，
        模型只回工具块，正文是空）以前会直接甩一句「这一次没有产出内容」——
        用户看到的就是那个。修完只改了循环末尾，等于没修。
        """
        mins_ = (time.time() - t_start) / 60

        def _dur(sec: float) -> str:
            # 「跑了 0 分钟，上限 0 分钟」—— 把上限调短做验收时就会这样，
            # 看着像坏了。不到两分钟就按秒说。
            return f"{sec / 60:.0f} 分钟" if sec >= 120 else f"{sec:.0f} 秒"

        if reason == "time":
            why_ = (f"跑了 {_dur(time.time() - t_start)}，到了单轮时长上限"
                    f"（{_dur(hard_limit)}），是我主动停的，不是出错。")
        elif reason == "model":
            why_ = ("模型那边断了（不是任务失败，也不是我停下）。已经落盘的东西都在，"
                    "换一家能边算边吐的模型，回一句「继续」就能接着做。")
        else:
            why_ = (f"工具调用用满了 {budget} 次（跑了 "
                    f"{_dur(time.time() - t_start)}），不是出错。")

        # 停在半行的文件，语法检查会现形（括号没闭、尾部像被切断）。
        # 只查这一轮动过的，最多 8 个 —— 收尾时要快。
        broken_: list[tuple[str, dict]] = []
        for _p in files_touched[-8:]:
            # 模型给的路径可能是相对的（workspace/x.py）。服务进程的 cwd 未必
            # 是它心里那个基准，两种都试一次，别因为找不到文件就说「没问题」。
            _abs = _p
            if not os.path.isabs(_abs) and not os.path.exists(_abs):
                _alt = os.path.join(_ws(settings), _p)
                if os.path.exists(_alt):
                    _abs = _alt
            try:
                rep_ = lint.check(_abs)
                if not rep_.get("ok"):
                    broken_.append((_p, rep_))
            except Exception:
                pass        # 检查本身失败不该影响收尾

        out_ = ["\n\n---\n\n**这一轮到这儿。**\n", why_]
        if files_touched:
            out_.append(f"\n**动过的文件（{len(files_touched)} 个）**：")
            for _p in files_touched[-8:]:
                out_.append(f"- `{_p}`")
            if len(files_touched) > 8:
                out_.append(f"- …（还有 {len(files_touched) - 8} 个）")
        else:
            out_.append("\n**这一轮没有写文件**（只在读、查、跑命令）。")

        if broken_:
            out_.append("\n**⚠️ 其中几个没写完或语法不过，别当成品用**：")
            for _p, rep_ in broken_:
                # 要具体到「第几行什么错」。只报「文件检查没通过」等于没说 ——
                # 用户还得自己去跑一遍才知道坏在哪。
                _d = (rep_.get("errors") or [rep_.get("summary") or "语法不过"])[0]
                out_.append(f"- `{_p}`：{str(_d)[:180]}")
        elif files_touched:
            out_.append("\n**动过的文件都做了语法检查，能编译。**")

        # 模型掉线时给个明确动作，别让用户对着红叉猜
        if reason == "model":
            out_.append("\n**下一步**：设置里换一个能「边算边吐」的模型"
                        "（DeepSeek 官方 / 智谱），再回一句「继续」。")

        if state.items:
            out_.append(f"\n**任务清单**：{state.progress()}")
            _nx = state.first_pending()
            if _nx:
                out_.append(f"下一步是第 {_nx['n']} 步：{_nx['text']}")
            else:
                out_.append("清单上的步骤都打了勾 —— 但「打完勾」不等于「验过了」，"
                            "要收工的话先跑一次真实调用。")

        out_.append("\n回一句「继续」，我从没打勾的那一步接着往下做。")
        return "\n".join(out_)

    # 桌面上一步截的图：工具结果里带回来的屏幕图，要贴到下一次请求里，
    # 模型才「看得见」自己刚点完是什么样。只留最近一张，多了白烧 token。
    pending_images: list[dict] = []

    for step in range(budget):
        elapsed = time.time() - t_start
        if elapsed > hard_limit:
            stop_reason = "time"
            yield {"type": "status",
                   "text": f"这轮已经跑了 {elapsed / 60:.0f} 分钟，先停在这里收尾"}
            break
        if elapsed > soft_limit and time_nudged < 2:
            time_nudged += 1
            if time_nudged == 1:
                convo.append({"role": "user", "content": (
                    f"【时间】这轮已经跑了 {elapsed / 60:.0f} 分钟。现在开始收尾：\n"
                    "把手上这个文件写到完整状态（不许停在半行），已经跑通的部分保持原样，"
                    "然后在回复里说清「做完了什么、卡在哪、下一步」，不要再开新分支。")})
                yield {"type": "status", "text": f"跑了 {elapsed / 60:.0f} 分钟，让它收尾…"}
            else:
                # 只提醒一次，很多模型会「我马上就好」然后继续开新活，直到被硬砍。
                # 第二次（软线 + 三分之一缓冲）把话说死：只许收口，不许再动新文件。
                convo.append({"role": "user", "content": (
                    "【时间·最后一次】再往下跑就会被直接掐断。现在只做一件事：\n"
                    "把**正在编辑的那个文件**补完整，放下别的一切。不要新建文件、不要开始新步骤、"
                    "不要重新读大文件。做完立刻回复「做完了什么 / 没做完什么 / 下一步从哪接」。")})
                yield {"type": "status", "text": "快到时间上限了，逼它只收口不开新活"}
        if is_cancelled(session_id):
            yield _stopped_evt()
            return
        left = budget - step
        last = left == 1
        if last:
            convo.append({"role": "user",
                          "content": "已达到工具调用上限。请基于已有信息直接给出最终答复，不要再调用工具。"})
        elif left == 4:
            convo.append({"role": "user",
                          "content": ("【系统】工具预算只剩 3 次。现在开始收尾：把正在写的文件写到完整状态"
                                      "（绝对不能停在半行），没做完的写进任务清单，然后如实说明做到哪一步、"
                                      "下一步是什么。不要开新的文件。")})
        if step == 0 and plan_mode:
            status = "先查资料…"
        elif step == 0:
            status = "先想清楚要怎么做…" if level == "complex" else "思考中…"
        elif state.pending():
            status = f"正在做第 {state.pending()[0]['n']} 步（{state.progress()}）…"
        else:
            status = f"继续处理（第 {step + 1} 步）…"
        yield {"type": "status", "text": status}
        try:
            # 精简模式：每次调用前把对话压进上下文预算（先缩旧工具结果，再丢最老的消息），
            # 不改 convo 本身 —— 完整历史还在，只是这次请求带的是压缩版。
            _send = compact.fit(convo, compact.budget_chars(settings)) if compact_on else convo
            _imgs = (pending_images + images) if pending_images else images
            if _imgs and len(_imgs) > 3:
                _imgs = _imgs[:3]
            pending_images = []
            result = providers.complete(_send, settings, images=_imgs,
                                        tools=_native_tools(tool_names) if native_tools else None)
        except providers.ProviderError as e:
            yield {"type": "error", "message": str(e)}
            # 模型断了 ≠ 这一轮白干：文件可能已经写了。只丢一个红叉的话，
            # 用户不知道要不要重跑、重跑会不会覆盖掉已有成果。
            # （实测：Agnes 中转 110 秒不吐字节，任务在最关键的一步断掉，
            #   界面上只剩一行错误，看不出已经动过哪些文件。）
            if used_tools or files_touched:
                yield {"type": "token", "text": _wrapup_text("model")}
            return
        if result.get("failover"):
            # 当前这家没响应、已经换了别家：必须说出来，否则用户会以为模型变笨了
            yield {"type": "status", "text": result["failover"]}
        text = result.get("text", "")
        # 优先用接口给的 tool_calls（结构化，不会写歪）；
        # 拿不到才退回解析正文里的 <tool> 标签 —— 老接口、小模型、以及
        # 模型「不听话只看正文」的情况都靠这条兜底，所以两条路都得留着。
        calls: list[dict] = []
        if not last:
            native_calls = result.get("tool_calls") or []
            calls = _calls_from_native(native_calls) if native_calls else parse_tools(text)
        # 彻底空回复（没字、没工具）：多半是网关抽风，不是模型想收工。
        # 直接原样重发一次比给它灌一段「你交白卷了」更有效 —— 后者会把一条
        # 干净的上下文弄脏，接着继续空。实测 Agnes 上连续两轮空的，重发就好了。
        if not calls and not str(text).strip() and empty_retry < 2 and step > 0:
            empty_retry += 1
            yield {"type": "status", "text": "模型这一轮什么都没吐，重发一次…"}
            continue
        # 回复被 max_tokens 截断在工具块中间：参数只写到一半。
        # 这时候**不能执行** —— 实测被截断的 write_file 会把半个文件写进磁盘，
        # 而 .md/.txt 没有语法检查，收尾时看起来还是「成功」。
        # 正确做法是明确告诉它「你被截断了，把这块拆小」。
        if (calls and not last and trunc_nudges < 2
                and _tool_block_truncated(text)):
            trunc_nudges += 1
            convo.append({"role": "assistant", "content": text})
            convo.append({"role": "user", "content": (
                "【系统检查】你上一条回复被长度上限截断了 —— 工具参数只写到一半就没了，"
                "所以这次调用**没有执行**。\n"
                "现在重发，但改成：① 不要复述上一段内容；② 大文件拆成 2–3 次写"
                "（第一次只写骨架，后面用 edit_file 补）；③ 一次只做一件事。")})
            yield {"type": "status", "text": "回复被截断了，让它拆小重发…"}
            continue
        # 在文字里原地打转：工具调用照常执行（别丢活），但下一轮把它按住
        ruminating = (not last and loop_on and ruminate_nudges < 2
                      and _ruminate(text))
        if ruminating and not calls:
            ruminate_nudges += 1
            convo.append({"role": "assistant", "content": text})
            convo.append({"role": "user", "content": _NUDGE_RUMINATE})
            yield {"type": "status", "text": "它在文字里绕圈，按住它去跑命令验证…"}
            continue
        if plan_mode:
            calls = [c for c in calls
                     if TOOL_LEVEL.get(c["name"], "full") == "read"]

        if not calls:
            clean = strip_tools(text)
            # 已经陷进复读的模型，打回去重发只会再复读一遍：直接截断，别再空转
            runaway = _runaway_at(text) >= 0
            bad_format = looks_like_bad_tool_call(text) and not runaway
            gaps = loop.unsupported_claims(clean, ok_tools, wrote_code=wrote_code)
            pending = state.pending()
            # ① 格式错 ② 没查就抛问题 ③ 没验就宣布完成 ④ 还有步骤没做完就收工
            reason = ""
            if not last and nudges < MAX_NUDGE and not runaway:
                if bad_format:
                    reason = "format"
                elif _looks_like_handoff(clean) and not _has_evidence(used_tools):
                    reason = "handoff"
            if (not last and not reason and loop_on and act_nudges < 2
                    and _promises_action(clean) and not used_tools):
                reason = "act"
            # 光想不做：预算给得很足（复杂任务），却一次工具都没调用就收工。
            # 这就是用户说的「它想了一大堆，然后什么都没有」。
            if (not last and not reason and loop_on and zero_nudges < 1
                    and budget >= 30 and not used_tools and not runaway):
                reason = "zero"
            if (not last and not reason and loop_on
                    and verify_nudges < MAX_NUDGE and gaps):
                reason = "verify"
            if (not last and not reason and loop_on and todo_nudges < 1
                    and pending and _claims_done(clean)):
                reason = "todo"
            if reason:
                if reason == "verify":
                    verify_nudges += 1
                    msg = _NUDGE_VERIFY.format(
                        gaps="\n".join(f"- {g}" for g in gaps),
                        left=len(pending))
                elif reason == "todo":
                    todo_nudges += 1
                    msg = _NUDGE_TODO.format(left=len(pending), list_="；".join(
                        x["text"] for x in pending[:4]))
                elif reason == "act":
                    act_nudges += 1
                    msg = _NUDGE_ACT
                elif reason == "zero":
                    zero_nudges += 1
                    msg = _NUDGE_ZERO
                else:
                    nudges += 1
                    msg = _NUDGE_FORMAT if reason == "format" else _NUDGE
                convo.append({"role": "assistant", "content": text})
                convo.append({"role": "user", "content": msg})
                yield {"type": "status",
                       "text": {"format": "工具格式不对，重发一次…",
                                "handoff": "先去查证，别急着问你…",
                                "verify": "先验收，再宣布完成…",
                                "act": "别只说要去做，现在就动手…",
                                "zero": "光想不做，催它先落盘…",
                                "todo": "对一下清单，还有步骤没交代…"}[reason]}
                continue
            if not clean and not last and nudges < MAX_NUDGE and not runaway:
                nudges += 1
                convo.append({"role": "assistant", "content": text})
                convo.append({"role": "user", "content": (
                    "【系统检查】你这条回复是空的（或者只有工具块）。\n"
                    "要么继续调用工具把活干完，要么用文字给出结论 —— 不要交白卷。")})
                yield {"type": "status", "text": "这条回复是空的，重来一次…"}
                continue
            if runaway and not clean:
                clean = "（这段输出开始原地打转，我掐断了。你再说一次，我换个说法重来。）"
            if not clean and used_tools:
                # 没话说了，但活干过。别甩一句「这一次没有产出内容」就完事 ——
                # 用户真正要知道的是「做到哪、动了什么、下一步」。
                # 实测：最后一步强制不派工具，模型只回一个工具块，正文是空，
                # 于是每轮被截断的用户看到的都是这句空话，什么信息都没有。
                clean = _wrapup_text("budget" if last else stop_reason)
            clean = clean or "（这一次没有产出内容，可以让我重试）"
            for piece in _chunk(clean):
                yield {"type": "token", "text": piece}
            # 收尾给选项：模型自己写了「下一步可以」就用它的，没写就按这一轮实际动作兜底
            picks = loop.parse_suggestions(clean)
            if not picks and loop_on and level != "trivial" and not plan_mode:
                picks = loop.suggest_items(task_text, ok_tools, clean)
            if picks:
                yield {"type": "suggest", "items": picks[:4]}
            if session_id and clean:
                memory.add_message(session_id, "assistant", clean,
                                   {"model": settings["active_model"], "mode": mode,
                                    "tools": used_tools, "verified": state.verified[-5:]})
            # 把这一轮的做法和成败写进经验库（成功的才会进训练数据）
            try:
                if level != "trivial" and not plan_mode and used_tools:
                    _ok = bool(clean) and not runaway and not last and (
                        bool(state.verified) or (level != "complex" and bool(ok_tools)))
                    experience.record(
                        task_text, level=level, tools=used_tools,
                        steps=[i.get("text", "") for i in state.items],
                        verified=state.verified, answer=clean, success=_ok,
                        source="cloud-advice" if advice_id else "local",
                        model=str(settings.get("active_model") or ""),
                        session_id=session_id or "", advice_id=advice_id or None)
            except Exception:
                pass
            yield {"type": "done", "text": clean}
            _reflect(messages, clean, used_tools, settings)
            return

        narration = strip_tools(text)
        if narration:
            yield {"type": "token", "text": narration + "\n\n"}
        # 只有真的说了话才追加 assistant 轮。空正文 + 工具调用时，塞一句占位
        # 反而会被模型当成「上一句我说了什么」照抄（实测收尾直接回了「（调用工具）」）。
        if str(text).strip():
            convo.append({"role": "assistant", "content": text})
        results_text = []
        touched_plan = False
        for call in calls:
            if is_cancelled(session_id):
                yield _stopped_evt()
                return
            name, args = call["name"], call["args"]
            # 编出来的工具名不进 used_tools：它什么都没干，算进「用过工具」
            # 会让「有没有查证过」的判断失真。
            if not call.get("unknown"):
                used_tools.append(name)
            sig = name + "|" + json.dumps(args, sort_keys=True, ensure_ascii=False)
            if sig == last_sig:
                repeat = max(1, repeat) + 1
            else:
                last_sig, repeat = sig, 1
            sig_counts[sig] = sig_counts.get(sig, 0) + 1
            total_same = sig_counts[sig]
            if name in ("plan_write", "todo_done"):
                touched_plan = True
            yield {"type": "tool", "name": name, "args": args}
            if name == "wait":
                # 等待要真的等，而且要让用户看见还在动 —— 不是发一百次查询请求
                secs = _clamp_int(args.get("seconds") or args.get("s") or args.get("time"), 1, 300, 60)
                why = str(args.get("reason") or args.get("why") or "").strip()
                tick = 0
                halted = False
                while tick < secs:
                    chunk = min(2, secs - tick)
                    if _nap(chunk, lambda: is_cancelled(session_id)):
                        halted = True
                        break
                    tick += chunk
                    yield {"type": "status",
                           "text": f"等待中… {tick}/{secs} 秒" + (f"（{why}）" if why else "")}
                if halted:
                    yield _stopped_evt()
                    return
                res = {"ok": True, "output": (
                    f"已等待 {secs} 秒" + (f"（{why}）" if why else "") +
                    "。现在去查一次结果；还没好就再 wait，别连着刷查询接口。")}
            else:
                cooling = _poll_cooldown(name, sig, args, last_poll)
                if cooling:
                    res = {"ok": False, "output": cooling}
                elif compact_on and name not in compact_names:
                    # 精简模式下核心集合以外的工具一律拒绝：小模型乱点邮件、
                    # 浏览器这类工具的代价太大，宁可不做也别误伤。
                    res = {"ok": False, "output": compact.denied(name, compact_names)}
                else:
                    res = run_tool(name, args, settings, state,
                                   should_stop=lambda: is_cancelled(session_id),
                                   sid=session_id)
                    if name in _POLL_TOOLS:
                        last_poll[sig] = time.time()
            # 写文件类：**不管成功与否都要记**。这两个工具是「先落盘、再体检」，
            # lint 不通过时文件已经躺在磁盘上了 —— 那正是收尾时最该点名批评的东西。
            # 只在 ok 时记录，等于把半成品漏在最需要看见它的地方。
            if name in ("write_file", "edit_file"):
                _p = str(args.get("path") or "").strip()
                if _p and _p not in files_touched:
                    files_touched.append(_p)
            if res["ok"]:
                ok_tools.append(name)
                if name in ("write_file", "edit_file") and str(args.get("path", "")).lower().endswith(
                        (".js", ".mjs", ".jsx", ".ts", ".html", ".htm", ".py", ".css", ".json")):
                    wrote_code = True
            if not res["ok"] and "权限不足" in str(res["output"]):
                # 权限卡住时明确告诉模型换路，别让它拿这个当借口
                res["output"] += "\n（提示：这是权限设置导致的，不是平台限制。可以改用不需要该权限的工具继续。）"
            if not res["ok"] and repeat >= 2:
                res["output"] += (f"\n（注意：这个调用你已经原样发了 {repeat} 次，结果一样。"
                                  "不要再重复，换参数、换工具，或直接说明卡在哪。）")
            out_str = str(res["output"])
            if "429" in out_str or "限流" in out_str:
                res["output"] += ("\n（被限流了：说明刚才请求太密。先 wait(seconds=60) 再继续，"
                                  "不要立刻重发同一个调用。）")
            elif total_same >= 3 and name not in ("todo_done",):
                res["output"] += (f"\n（同一个调用这是第 {total_same} 次，结果没有变过。"
                                  "如果是等长任务：先 wait(seconds=90) 再查；"
                                  "如果是读文件：内容你已经有了，直接往下写。）")
            # 桌面截图不进文本结果（base64 太长，会把上下文和记忆都撑爆），
            # 单独放到 pending_images，下一轮作为图片贴给模型看
            if res.get("image"):
                pending_images = [{"mime": res.get("image_mime") or "image/jpeg",
                                   "data": str(res.pop("image"))}]
            yield {"type": "tool_result", "name": name, "ok": res["ok"],
                   "output": res["output"][:2000]}
            if is_cancelled(session_id):
                yield _stopped_evt()
                return
            _fed = compact.clip(res["output"]) if compact_on else res["output"]
            results_text.append(f'<tool_result name="{name}" ok="{res["ok"]}">\n{_fed}\n</tool_result>')
            if session_id:
                memory.add_message(session_id, "tool", res["output"][:4000],
                                   {"name": name, "args": args, "ok": res["ok"]})
        if touched_plan:
            yield {"type": "plan", "items": state.as_dict()}
        if ruminating:
            # 工具照做，但明确告诉它：别在正文里继续论证，用输出说话
            ruminate_nudges += 1
            results_text.insert(0, _NUDGE_RUMINATE)
            yield {"type": "status", "text": "刚才那段在绕圈，已提醒它只看输出…"}
        # 计划闸门：多步骤任务第一轮就闷头干活、没建清单 → 提醒一次（只一次）
        if (loop_on and step <= 1 and not plan_mode and level == "complex"
                and not state.items and not plan_checked):
            plan_checked = True
            results_text.insert(0, (
                "【系统】这是多步骤任务，但你还没建任务清单。\n"
                "先用 plan_write 写下 3–6 步（每行一步，写清这步做成什么样），"
                "然后照清单往下做；不要跳过这一步。"))
            yield {"type": "status", "text": "先把步骤写成清单…"}
        convo.append({"role": "user", "content": "\n".join(results_text)})

    # ---- 收尾 ----------------------------------------------------------------
    # 预算用完 / 到时间被停，都不代表失败：文件都还在。说清做到哪儿、怎么接着做，
    # 别甩一个「没有产出内容」或者一句「文件都已落盘」给用户。
    yield {"type": "token", "text": _wrapup_text(stop_reason)}
    yield {"type": "suggest", "items": ["继续", "先检查一下已经写好的东西能不能用",
                                        "把范围缩小，先做一个能跑的最小版本"]}
    yield {"type": "done"}


def _trim(messages: list[dict], limit: int = 30) -> list[dict]:
    msgs = [m for m in messages if m.get("role") in ("user", "assistant")]
    return msgs[-limit:]


def _reflect(user_messages: list[dict], answer: str, tools: list[str], settings: dict) -> None:
    if not settings.get("auto_evolve"):
        return
    try:
        task = next((m["content"] for m in reversed(user_messages) if m.get("role") == "user"), "")
        if not task:
            return
        summary = f"任务: {task[:200]} | 工具: {', '.join(sorted(set(tools))) or '无'} | 结果: {answer[:200]}"
        memory.add_note("任务复盘", summary, "reflection,auto")
        memory.log_event("task_complete", {"task": task[:300], "tools": tools})
    except Exception:
        pass
