# -*- coding: utf-8 -*-
"""验收：OmniOS 桌面上「我」这个化身到底画出来没有。

不看代码，只看渲染结果：用无头浏览器打开桌面，找到那个窗口，
断言 canvas 上真的画了东西，并且 data-face / data-pose 随主系统状态变化。

用法：python scripts/omnios_self_check.py
"""
from __future__ import annotations

import sys
import time

sys.path.insert(0, r"C:\Users\Administrator\Desktop\AIselfagent")

from app import dualbrowser as db  # noqa: E402
from app import embody            # noqa: E402

ok_n = fail_n = 0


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
    r = db.launch("http://127.0.0.1:8780/", show=False)
    if not ok(bool(r.get("ok")), "无头浏览器打开桌面"):
        return 1
    time.sleep(5.0)
    c = db._cdp()

    def js(expr: str):
        try:
            return c.js(expr)
        except Exception as e:                      # noqa: BLE001
            return f"ERR:{e}"

    print("\n=== 1. 接口 ===")
    status = js('fetch("/api/self").then(r=>r.status).catch(e=>"ERR")')
    ok(str(status) == "200", "/api/self 返回 200", str(status))
    raw = js('fetch("/api/self").then(r=>r.text())')
    ok("face" in str(raw) and "pose" in str(raw), "返回里有 face / pose",
       str(raw)[:120])

    print("\n=== 2. 桌面上有「我」这个应用 ===")
    apps = str(js('Object.keys(window.OS?OS.APPS:{}).join(",")'))
    print(f"       现有应用：{apps}")
    cand = None
    for name in str(apps).split(","):
        n = name.strip()
        if not n:
            continue
        if any(k in n.lower() for k in ("self", "me", "avatar", "ego", "life")):
            cand = n
            break
    ok(cand is not None, "找到化身应用（self/me/avatar 之类）", str(cand))
    if not cand:
        # 退一步：看有没有应用能画出 canvas
        win = js('(function(){var ks=Object.keys(OS.APPS);'
                 'for(var i=0;i<ks.length;i++){var w=OS.openApp(ks[i]);'
                 'if(w&&w.querySelector&&w.querySelector("canvas"))return ks[i]};'
                 'return ""})()')
        cand = str(win) or None
        ok(cand is not None, "退而求其次：某个应用里有 canvas", str(cand))
    if not cand:
        return 1

    print("\n=== 3. 打开它，看画布 ===")
    js(f"(function(){{try{{OS.openApp('{cand}');return 1}}catch(e){{return e.message}}}})()")
    time.sleep(3.0)
    n_canvas = js('document.querySelectorAll("canvas").length')
    ok(int(n_canvas or 0) >= 1, "窗口里有 canvas", str(n_canvas))

    # 画布不能是空白：取一次 toDataURL，长度太短说明纯色
    data_len = js('(function(){var cv=document.querySelector("canvas");'
                  'if(!cv)return -1;try{return cv.toDataURL().length}catch(e){return -2}})()')
    ok(isinstance(data_len, int) and data_len > 3000, "画布不是空白",
       f"toDataURL 长度 {data_len}")

    print("\n=== 4. 表情/姿态写在 DOM 上（可断言）===")
    face = js('(function(){var cv=document.querySelector("canvas");'
              'return cv?(cv.dataset.face||cv.getAttribute("data-face")||""):""})()')
    pose = js('(function(){var cv=document.querySelector("canvas");'
              'return cv?(cv.dataset.pose||cv.getAttribute("data-pose")||""):""})()')
    ok(bool(str(face).strip()), "canvas 上有 data-face", str(face))
    ok(bool(str(pose).strip()), "canvas 上有 data-pose", str(pose))

    print("\n=== 5. 改主系统状态，画布上的脸要跟着变 ===")
    # 先设一个明确的心情
    embody.set_state(mood="开心", doing="验收：看它笑不笑")
    time.sleep(5.0)
    f1 = js('(function(){var cv=document.querySelector("canvas");'
            'return cv?(cv.dataset.face||""):""})()')
    embody.set_state(mood="有点累", doing="验收：看它累不累")
    time.sleep(5.0)
    f2 = js('(function(){var cv=document.querySelector("canvas");'
            'return cv?(cv.dataset.face||""):""})()')
    ok(str(f1) != str(f2), "心情变了，脸上的表情也变了", f"{f1} → {f2}")

    print("\n=== 6. 体力低的时候姿态要塌下来 ===")
    with embody._conn() as conn:
        conn.execute("UPDATE body SET energy=8, mood='有点累', updated=? WHERE id=1",
                     (time.time(),))
    time.sleep(5.0)
    p_low = js('(function(){var cv=document.querySelector("canvas");'
               'return cv?(cv.dataset.pose||""):""})()')
    with embody._conn() as conn:
        conn.execute("UPDATE body SET energy=95, mood='来劲', updated=? WHERE id=1",
                     (time.time(),))
    time.sleep(5.0)
    p_high = js('(function(){var cv=document.querySelector("canvas");'
                'return cv?(cv.dataset.pose||""):""})()')
    ok(str(p_low) != str(p_high), "体力 8 和 95 的姿态不同",
       f"低={p_low} 高={p_high}")

    print("\n=== 7. 截图存档 ===")
    try:
        shot = db.shot(str(__import__("pathlib").Path(
            r"C:\Users\Administrator\Desktop\AIselfagent\logs\omnios_self.jpg")))
        print(f"       截图：{shot}")
    except Exception as e:                          # noqa: BLE001
        print(f"       截图失败（不影响结论）：{e}")

    print(f"\n{'=' * 46}\n通过 {ok_n} / {ok_n + fail_n}")
    return 0 if fail_n == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
