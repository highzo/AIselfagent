# -*- coding: utf-8 -*-
"""技能市场前端验收：在真浏览器里走一遍「提交 → 出现 → 点赞 → 排行」。

断言只看 DOM 和像素，不听后端自述。跑完把测试条目删掉。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import dualbrowser as db, skillpub  # noqa: E402

ok_n = fail_n = 0
BASE = "http://127.0.0.1:8765"


def ok(cond, label, detail=""):
    global ok_n, fail_n
    if cond:
        ok_n += 1
        print(f"  ✓ {label}" + (f"  [{detail}]" if detail else ""))
    else:
        fail_n += 1
        print(f"  ✗ {label}" + (f"  [{detail}]" if detail else ""))
    return cond


def main() -> int:
    print("=== 1. 打开页面 ===")
    db.launch(BASE + "/skills", show=False)
    time.sleep(3)
    c = db._cdp()
    title = c.js("document.title")
    ok("技能市场" in (title or ""), "标题对", title)
    ok(c.js("!!document.querySelector('.tabs .tab')"), "排序标签渲染出来了")

    print("\n=== 2. 空状态给的是引导，不是一片白 ===")
    empty = c.js("(document.querySelector('.empty')||{}).innerText||''")
    ok("第一个" in (empty or ""), "空状态有引导语", (empty or "")[:40].replace("\n", " "))

    print("\n=== 3. 表单校验：乱填要被拦在本地 ===")
    c.js("document.getElementById('btnPublish').click()")
    time.sleep(0.4)
    ok(c.js("document.getElementById('mPub').classList.contains('on')"), "发布弹层打开了")
    c.js("document.getElementById('fName').value='测试';"
         "document.getElementById('fSummary').value='这是一段够长的简介内容用来过校验';"
         "document.getElementById('fRepo').value='http://wrong'" )
    c.js("document.getElementById('btnSubmit').click()")
    time.sleep(0.6)
    err = c.js("document.getElementById('pubErr').innerText")
    ok("https" in (err or ""), "http 地址被拦住，错误显示在按钮旁边", (err or "")[:50])

    print("\n=== 4. 正常提交 → 立刻出现在列表里 ===")
    c.js("document.getElementById('fRepo').value='https://github.com/aiselfagent/demo-pdf-table';"
         "document.getElementById('fAuthor').value='aiselfagent';"
         "document.getElementById('fTags').value='办公,PDF';")
    c.js("document.getElementById('btnSubmit').click()")
    time.sleep(2.2)
    names = c.js("Array.from(document.querySelectorAll('.card .name')).map(e=>e.innerText).join('|')")
    ok("测试" in (names or ""), "卡片已经出现在列表里", (names or "")[:60])
    ok(c.js("document.getElementById('mPub').classList.contains('on')") is False,
       "提交后弹层自动关闭")
    ok(c.js("!!document.querySelector('.card .host')"), "卡片上有仓库类型角标",
       c.js("(document.querySelector('.card .host')||{}).innerText"))

    print("\n=== 5. 点赞 ===")
    before = c.js("(document.querySelector('.card .like b')||{}).innerText")
    c.js("document.querySelector('.card .like').click()")
    time.sleep(1.0)
    after = c.js("(document.querySelector('.card .like b')||{}).innerText")
    on = c.js("document.querySelector('.card .like').classList.contains('on')")
    ok(on and after != before, "点赞后按钮变红、数字变了", f"{before} -> {after}")

    print("\n=== 6. 安装面板 ===")
    c.js("document.querySelector('.card [data-use]').click()")
    time.sleep(0.8)
    repo = c.js("document.getElementById('useRepo').innerText")
    ok("github.com/aiselfagent" in (repo or ""), "面板里给出的是作者仓库地址", (repo or "")[:50])
    ok(c.js("document.getElementById('mUse').classList.contains('on')"), "安装弹层打开")
    c.js("document.getElementById('mUse').classList.remove('on')")

    print("\n=== 7. 截图 ===")
    shot = ROOT / "logs" / "skills_page.jpg"
    print("     ", db.shot(str(shot)))
    ok(shot.exists() and shot.stat().st_size > 8000, "截图非空白", f"{shot.stat().st_size} 字节")

    # 清场
    with skillpub._conn() as conn:
        rows = conn.execute("SELECT id FROM pub_skill WHERE author='aiselfagent'").fetchall()
        for r in rows:
            for t in ("pub_skill", "pub_like", "pub_use"):
                conn.execute(f"DELETE FROM {t} WHERE {'id' if t == 'pub_skill' else 'skill_id'}=?",
                             (r[0],))
        conn.execute("DELETE FROM pub_event WHERE kind IN ('submit','like','use')")
        left = conn.execute("SELECT COUNT(*) FROM pub_skill").fetchone()[0]

    print(f"\n（已清理测试条目，剩 {left} 条）")
    print(f"\n{'=' * 46}\n通过 {ok_n} / {ok_n + fail_n}")
    return 0 if fail_n == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
