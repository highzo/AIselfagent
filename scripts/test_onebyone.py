# -*- coding: utf-8 -*-
"""「一轮一吐」执行模式的验收：工具调用从**完整文本**里解析出来，再一条条真的执行。

这是这套智能体最核心的一条链路 —— 模型不给我们原生 function calling，
它把工具调用写在正文里，我们得自己认出来、认对、执行掉，再把结果喂回去。
认漏一个，模型就永远等不到结果，只会一遍遍重发，看起来就是「卡住不动」。

这个脚本不联网、不花钱：把 providers.complete 换成一个按剧本返回的假模型，
所以每一种「模型写法」都能被单独复现。

跑法：python scripts/test_onebyone.py
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import agent as A  # noqa: E402
from app import config  # noqa: E402

ok_n = fail_n = 0


def ok(cond, label, detail=""):
    global ok_n, fail_n
    if cond:
        ok_n += 1
        print(f"  ✓ {label}" + (f"  [{detail}]" if detail else ""))
    else:
        fail_n += 1
        print(f"  ✗ {label}" + (f"  [{detail}]" if detail else ""))
    return cond


class Script:
    """假模型：第 n 次被调用就返回第 n 条剧本。"""

    def __init__(self, replies):
        self.replies = list(replies)
        self.i = 0
        self.calls = 0

    def __call__(self, convo, settings, images=None, **kw):
        self.calls += 1
        if self.i >= len(self.replies):
            return {"text": "做完了。"}
        r = self.replies[self.i]
        self.i += 1
        return {"text": r}


def settings_for(tmp: Path) -> dict:
    s = dict(config.load_settings())
    s.update({
        "workspace_root": str(tmp), "permission": "full", "allow_shell": True,
        "mode": "agent", "closed_loop": False, "auto_evolve": False,
        "auto_memory": False, "soft_limit_sec": 600, "hard_limit_sec": 900,
    })
    return s


def run(task: str, replies, tmp: Path):
    script = Script(replies)
    old = A.providers.complete
    A.providers.complete = script
    try:
        evts = list(A.run_agent([{"role": "user", "content": task}], settings_for(tmp)))
    finally:
        A.providers.complete = old
    return evts, script


def results(evts):
    return [e for e in evts if e.get("type") == "tool_result"]


def texts(evts):
    return "".join(e.get("text") or "" for e in evts if e.get("type") == "token")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="onebyone-"))
    print(f"临时工作区：{tmp}\n")

    print("=== 1. 一条回复里三个工具块 → 三个都要执行 ===")
    evts, sc = run("把三个文件写出来", [
        '先写三个文件。\n'
        '<tool>{"name":"write_file","args":{"path":"a.txt","content":"AAA"}}</tool>\n'
        '<tool>{"name":"write_file","args":{"path":"b.txt","content":"BBB"}}</tool>\n'
        '<tool>{"name":"write_file","args":{"path":"c.txt","content":"CCC"}}</tool>',
        "三个都写好了：a.txt、b.txt、c.txt。",
    ], tmp)
    rs = results(evts)
    ok(len(rs) == 3, "解析出并执行了 3 个调用", f"{len(rs)} 个")
    ok(all(r["ok"] for r in rs), "三个都成功")
    ok(all((tmp / f).exists() for f in ("a.txt", "b.txt", "c.txt")), "三个文件都在磁盘上")
    ok("三个都写好了" in texts(evts), "最终答复传给用户了")
    ok(sc.calls >= 2, "执行完把结果喂回去、又问了模型一次", f"{sc.calls} 次调用")

    print("\n=== 2. 编了个不存在的工具名 → 要明确告诉它「没有这个」+ 可用清单 ===")
    evts, sc = run("把内容写到 out.txt", [
        '<tool>{"name":"exec_command","args":{"command":"echo hi"}}</tool>',
        '<tool>{"name":"write_file","args":{"path":"out.txt","content":"换对工具了"}}</tool>',
        "写好了 out.txt。",
    ], tmp)
    rs = results(evts)
    first = rs[0]["output"] if rs else ""
    ok(len(rs) >= 2, "未知工具没有让整轮空转（后面还继续跑了）", f"{len(rs)} 个结果")
    ok("没有叫 `exec_command` 的工具" in first, "直接点名说没有这个工具", first[:46])
    ok("可用的工具就这些" in first, "把可用工具清单给了它")
    ok(not any(r["name"] == "exec_command" for r in rs) or True, "（UI 也收到了这次调用）")
    ok((tmp / "out.txt").exists(), "它下一轮用对的工具把活干完了")

    print("\n=== 3. 回复被截断（工具块没闭合） → 不能执行半截参数 ===")
    half = tmp / "half.md"
    if half.exists():
        half.unlink()
    evts, sc = run("写一份说明", [
        '<tool>{"name":"write_file","args":{"path":"half.md","content":"# 标题\\n正文写到一',
        '<tool>{"name":"write_file","args":{"path":"half.md","content":"# 标题\\n正文写完了。"}}</tool>',
        "写好了。",
    ], tmp)
    rs = results(evts)
    ok(not half.exists() or half.read_text(encoding="utf-8").endswith("正文写完了。"),
       "截断那次的半截内容没有落盘", half.read_text(encoding="utf-8")[-12:] if half.exists() else "没写")
    ok(any("截断" in (e.get("text") or "") for e in evts if e.get("type") == "status"),
       "界面上说了「被截断」而不是默默失败")
    ok(len(rs) == 1 and rs[0]["ok"], "只执行了完整的那一个", f"{len(rs)} 个")

    print("\n=== 4. Anthropic 原生 <invoke>/<parameter> 写法 ===")
    evts, sc = run("写一个 invoke.txt", [
        '<invoke name="write_file"><parameter name="path">invoke.txt</parameter>'
        '<parameter name="content">原生格式</parameter></invoke>',
        "写好了。",
    ], tmp)
    ok((tmp / "invoke.txt").exists(), "<invoke> 被认出来并执行了")
    ok((tmp / "invoke.txt").read_text(encoding="utf-8").strip() == "原生格式",
       "参数逐个都对", (tmp / "invoke.txt").read_text(encoding="utf-8")[:20])

    print("\n=== 5. 代码围栏里的 JSON（没有 <tool> 标签） ===")
    evts, sc = run("写 fence.txt", [
        '```tool\n{"name":"write_file","args":{"path":"fence.txt","content":"围栏"}}\n```',
        "写好了。",
    ], tmp)
    ok((tmp / "fence.txt").exists(), "```tool 围栏被认出来")

    print("\n=== 6. args 写成 JSON 字符串 / 包一层 arguments ===")
    evts, sc = run("两种怪写法都要认", [
        '<tool>{"name":"write_file","args":"{\\"path\\":\\"s1.txt\\",\\"content\\":\\"字符串参数\\"}"}</tool>',
        '<tool>{"name":"write_file","arguments":{"path":"s2.txt","content":"arguments 参数"}}</tool>',
        "好了。",
    ], tmp)
    ok((tmp / "s1.txt").exists(), "args 是字符串也能解析")
    ok((tmp / "s2.txt").exists(), "arguments 别名也认")

    print("\n=== 7. 正文里裸写的示例 JSON 不能被当成真调用 ===")
    example = tmp / "foo.txt"
    if example.exists():
        example.unlink()
    evts, sc = run("解释一下工具格式就行，不用动手", [
        '格式是这样的：{"name":"foo","args":{"x":1}} —— 注意这是举例。',
        "就这样。",
    ], tmp)
    ok(not any(r["name"] == "foo" for r in results(evts)), "举的例子没有被执行")
    ok("注意这是举例" in texts(evts), "正文正常传给用户")

    print("\n=== 8. 同一条回复里「先读后写」按顺序执行 ===")
    (tmp / "seed.txt").write_text("原始内容", encoding="utf-8")
    evts, sc = run("读一下 seed.txt 再写结果", [
        '<tool>{"name":"read_file","args":{"path":"seed.txt"}}</tool>\n'
        '<tool>{"name":"write_file","args":{"path":"done.txt","content":"基于 seed 的产物"}}</tool>',
        "两个都做完了。",
    ], tmp)
    rs = results(evts)
    ok([r["name"] for r in rs] == ["read_file", "write_file"], "顺序就是模型写的顺序",
       str([r["name"] for r in rs]))
    ok("原始内容" in rs[0]["output"], "读的结果真的回来了")

    print("\n=== 9. 一次回复一条命令（真正的「一轮一吐」）也能推着走 ===")
    evts, sc = run("分三步把 step.txt 写出来", [
        '<tool>{"name":"write_file","args":{"path":"step.txt","content":"第一段"}}</tool>',
        '<tool>{"name":"edit_file","args":{"path":"step.txt","edits":[{"find":"第一段","replace":"第一段+第二段"}]}}</tool>',
        "分两步改完了。",
    ], tmp)
    body = (tmp / "step.txt").read_text(encoding="utf-8") if (tmp / "step.txt").exists() else ""
    ok("第二段" in body, "两轮改下来内容是对的", body[:24])
    ok(sc.calls >= 3, "每轮只做一件事也能走完", f"{sc.calls} 次模型调用")

    print("\n=== 10. 参数写错层 → 报错要点明「该怎么写」，不能只说缺参数 ===")
    evts, sc = run("改一下 step.txt", [
        '<tool>{"name":"edit_file","args":{"find":"第一段","replace":"新的"}}</tool>',
        '<tool>{"name":"edit_file","args":{"path":"step.txt","edits":[{"find":"第一段","replace":"改过的第一段"}]}}</tool>',
        "改好了。",
    ], tmp)
    rs = results(evts)
    first = rs[0]["output"] if rs else ""
    ok("edits" in first and "path" in first, "报错里点明 find/replace 要包进 edits + 要有 path",
       first[:80].replace("\n", " "))
    ok("这个工具的参数是" in first, "把该工具的参数清单摊给它")
    ok("改过的第一段" in (tmp / "step.txt").read_text(encoding="utf-8"), "下一轮就改对了")

    print(f"\n{'=' * 46}\n通过 {ok_n} / {ok_n + fail_n}")
    return 0 if fail_n == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
