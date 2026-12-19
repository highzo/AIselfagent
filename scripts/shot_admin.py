# -*- coding: utf-8 -*-
"""肉眼验收后台：登进去截图，确认不是「能返回 HTML 但一片白」。

跑完会把密码重置回默认（highzo/highzo123 + 强制改密），不影响你自己登录。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import admin, dualbrowser as db  # noqa: E402

BASE = "http://127.0.0.1:8765"
TMP_PASS = "ZhanZhang2026!"


def main() -> int:
    # 先摆一个「已改密」的状态，才能直接看到主界面
    admin.reset_to_default()
    admin.change_password("highzo123", TMP_PASS)

    print("打开 /admin …")
    db.launch(BASE + "/admin", show=False)
    time.sleep(2.5)
    c = db._cdp()
    print("  标题:", c.js("document.title"))
    print("  登录框可见:", c.js("!document.getElementById('loginForm').classList.contains('hidden')"))
    p1 = ROOT / "logs" / "admin-login.png"
    print("  ", db.shot(str(p1)))

    c.js("document.getElementById('lgPass').value='wrong-one'")
    c.js("document.getElementById('loginForm').dispatchEvent(new Event('submit',{cancelable:true}))")
    time.sleep(1.2)
    print("  错密码提示:", (c.js("document.getElementById('lgErr').innerText") or "")[:60])

    c.js("document.getElementById('lgPass').value='%s'" % TMP_PASS)
    c.js("document.getElementById('loginForm').dispatchEvent(new Event('submit',{cancelable:true}))")
    time.sleep(2.0)
    print("  进主界面:", c.js("!document.getElementById('shell').classList.contains('hidden')"))
    print("  KPI 数:", c.js("document.querySelectorAll('#kpis .kpi').length"))
    print("  机器信息行:", c.js("document.querySelectorAll('#ovMachine dt').length"))
    p2 = ROOT / "logs" / "admin-dash.png"
    print("  ", db.shot(str(p2)))

    # 新建一条测试条目，看表格和控制按钮长什么样
    import urllib.request
    import json as _json
    req = urllib.request.Request(BASE + "/api/skills/pub",
                                 data=_json.dumps({
                                     "name": "PDF 表格抽取",
                                     "summary": "把 PDF 里的表格还原成 xlsx，保持合并单元格。",
                                     "repo": "https://github.com/aiselfagent/pdf-table-demo",
                                     "category": "coding",
                                     "author": "aiselfagent", "tags": "办公,PDF"}).encode(),
                                 method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Forwarded-For", "203.0.113.200")
    urllib.request.urlopen(req, timeout=10).read()
    c.js("document.getElementById('btnReload').click()")
    time.sleep(1.5)
    print("  表格行数:", c.js("document.querySelectorAll('#skillRows tr').length"))
    p3 = ROOT / "logs" / "admin-skills.png"
    print("  ", db.shot(str(p3)))

    # 改密弹层
    c.js("document.getElementById('btnPw').click()")
    time.sleep(0.6)
    print("  改密弹层打开:", c.js("!document.getElementById('pwMask').classList.contains('hidden')"))
    p4 = ROOT / "logs" / "admin-pw.png"
    print("  ", db.shot(str(p4)))

    # 清场：删测试条目 + 密码回默认
    from app import skillpub
    with skillpub._conn() as conn:
        conn.execute("DELETE FROM pub_skill WHERE author='aiselfagent'")
        conn.execute("DELETE FROM pub_like WHERE skill_id NOT IN (SELECT id FROM pub_skill)")
    admin.reset_to_default()
    print("\n已清理测试数据，密码已回 highzo / highzo123（下次登录会要求改密）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
