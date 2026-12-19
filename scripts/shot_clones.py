# -*- coding: utf-8 -*-
"""分身面板视觉验收：真浏览器打开，点侧栏「分身」，截图 + 读 DOM 断言。

为什么不能只 curl 接口：接口 200 只说明数据有，不说明这屏「看得见」——
上一轮技能库就是接口全绿、CSS 把内容区挤成 40% 高。这里量三件事：
入口点得开、卡片渲染出来、内容区横向占满。

跑法：先 `python run.py --port 8791`，再 `python scripts/shot_clones.py`。
"""
import sys
import time

sys.path.insert(0, ".")
from app import dualbrowser as db  # noqa: E402

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8791"


def main():
    db.launch(BASE + "/", show=False)
    time.sleep(3.0)
    c = db._cdp()

    def click(js):
        return c.js(f"(function(){{var b={js}; if(b) b.click(); return !!b;}})()")

    print("点侧栏「分身」:", click("document.querySelector('[data-panel=clones]')"))
    time.sleep(2.4)
    print("面板标题:", c.js("document.querySelector('#panelTitle').textContent"))
    print("面板副标题:", c.js("document.querySelector('#panelSub').textContent"))
    print("凭据 chip 数:", c.js("document.querySelectorAll('#ckList .ck-chip').length"))
    print("分身卡片数:", c.js("document.querySelectorAll('#cloneList .clone-card').length"))
    print("卡片里的名字:", c.js(
        "[...document.querySelectorAll('#cloneList .cc-head b')].map(x=>x.textContent).join(',')"))
    print("派活按钮数:", c.js("document.querySelectorAll('#cloneList [data-act=run]').length"))
    print("新建表单 presence:", c.js("!!document.querySelector('#cloneMake') || "
                                     "!!document.querySelector('#clMake')"))
    print("面板宽度占屏:", c.js(
        "(function(){var p=document.querySelector('#panelMask .panel')||document.querySelector('.panel');"
        "if(!p) return 'no-panel';return (p.getBoundingClientRect().width/window.innerWidth*100).toFixed(0)+'%';})()"))

    # 展开第一个分身的任务历史，确认真的读得到东西（不是空壳）
    print("展开历史:", click("document.querySelector('#cloneList [data-act=tasks]')"))
    time.sleep(1.6)
    print("历史条目数:", c.js("document.querySelectorAll('#cloneList .cc-task-row').length"))
    print("历史第一行:", c.js(
        "(document.querySelector('#cloneList .cc-tr-h')||{}).textContent||''"))

    print(db.shot("logs/panel-clones.png"))

    # 凭据真的要打得通：这按钮背后是三把 key 各打一次最小请求
    print("点「验一下」:", click("document.querySelector('#ckVerify')"))
    rows = []
    for _ in range(80):                      # 最多等 120s：三把串着打，每把 5–20s
        time.sleep(1.5)
        rows = c.js("document.querySelectorAll('#ckOut .ck-row').length")
        if rows:
            break
    print("验凭据结果行数:", rows)
    print("验凭据结果:", c.js(
        "[...document.querySelectorAll('#ckOut .ck-row')].map(x=>x.textContent.trim()).join(' | ')"))

    print(db.shot("logs/panel-clones-keys.png"))

    # 再验一次「点得动」：在派活框里打字，确认草稿不被轮询冲掉
    c.js("(function(){var t=document.querySelector('#cloneList textarea');"
         "if(!t) return 0; t.value='草稿保留测试'; t.dispatchEvent(new Event('input')); return 1;})()")
    time.sleep(4.0)          # 跨过一次轮询周期
    print("轮询后草稿还在:", c.js("(document.querySelector('#cloneList textarea')||{}).value||''"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
