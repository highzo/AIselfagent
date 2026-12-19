# -*- coding: utf-8 -*-
"""验收：模型把 JSON 转义带进命令里时，执行器还能不能跑通。

真实事故：智能体写 `cd /d \"C:\...\omnios\" && python -m py_compile serve.py`，
反斜杠+引号是 JSON 转义漏进来的，cmd 不认，回「文件名、目录名或卷标语法不正确」。
它于是换写法重试，连烧三步 —— 不是模型笨，是执行器没兜住。

这个脚本拿**原始那几条坏命令**重放，要求全部跑通。

用法：python scripts/test_shell_quotes.py
"""
from __future__ import annotations

import sys

sys.path.insert(0, r"C:\Users\Administrator\Desktop\AIselfagent")

from app import shellrun  # noqa: E402

ROOT = r"C:\Users\Administrator\Desktop\AIselfagent"
PY = sys.executable

ok_n = fail_n = 0

# 注意：下面这些字符串里的 \" 是**真真实实两个字符**（反斜杠 + 引号），
# 就是模型当初发给我们的样子。别在源码里写成普通引号，否则测的就不是那个 bug 了。
BAD = [
    'cd /d \\"%s\\" && echo CD_OK' % ROOT,
    '"%s" -c "print(123)"' % PY.replace('\\', '\\\\'),
    '"%s" -m py_compile \\"%s\\workspace\\omnios\\serve.py\\" && echo COMPILE_OK'
    % (PY.replace('\\', '\\\\'), ROOT.replace('\\', '\\\\')),
]


def ok(cond: bool, label: str, detail: str = "") -> bool:
    global ok_n, fail_n
    if cond:
        ok_n += 1
        print(f"  OK   {label}" + (f"  ({detail})" if detail else ""))
    else:
        fail_n += 1
        print(f"  FAIL {label}" + (f"  ({detail})" if detail else ""))
    return cond


def main() -> int:
    print("=== 归一化结果（命令行本身）===")
    for c in BAD:
        fixed = shellrun.fix_cmd(c)
        print(f"  原: {c[:90]}")
        print(f"  改: {fixed[:90]}")
        ok('\\"' not in fixed, "反斜杠转义引号已清除", fixed[:60])

    print("\n=== 重放：真跑一遍 ===")
    for c in BAD:
        r = shellrun.run(c, ROOT, timeout=60)
        out = str(r.get("output") or "")[:160].replace("\n", " ")
        mark = "OK  " if r.get("ok") else "FAIL"
        print(f"  {mark} {c[:70]}")
        print(f"       -> {out}")
        ok(bool(r.get("ok")), "这条命令跑通了", f"code={r.get('code')}")

    print("\n=== 对照组：本来就没问题的命令不许被改坏 ===")
    plain = [
        'echo hello',
        'cd /d "%s" && echo CD_OK' % ROOT,           # 正常引号
        '"%s" -c "print(1+1)"' % PY,                 # 正常引号包程序
    ]
    for c in plain:
        fixed = shellrun.fix_cmd(c)
        r = shellrun.run(c, ROOT, timeout=60)
        ok(bool(r.get("ok")), "正常命令仍能跑", c[:60])
        ok(fixed == c or fixed.strip() == c.strip(), "没被误改", fixed[:60])

    print(f"\n{'=' * 46}\n通过 {ok_n} / {ok_n + fail_n}")
    return 0 if fail_n == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
