# -*- coding: utf-8 -*-
"""面板视觉验收：技能库（官方目录）/ 外部能力（外部智能体）/ 模型与密钥（自部署）。"""
import sys
import time

sys.path.insert(0, ".")
from app import dualbrowser as db  # noqa: E402

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765"


def main():
    db.launch(BASE + "/", show=False)
    time.sleep(3.0)
    c = db._cdp()

    def click(js):
        return c.js(f"(function(){{var b={js}; if(b) b.click(); return !!b;}})()")

    # 技能库
    print("打开技能库:", click("document.querySelector('[data-panel=skills]')"))
    time.sleep(2.2)
    print("官方库分类数:", c.js("document.querySelectorAll('#libCats .lib-cat').length"))
    print("官方库条目数:", c.js("document.querySelectorAll('#libList .lib-row').length"))
    print(db.shot("logs/panel-skills.png"))

    # 点一个分类
    print("点分类:", click("document.querySelectorAll('#libCats .lib-cat')[6]"))
    time.sleep(1.5)
    print("筛选后条目:", c.js("document.querySelectorAll('#libList .lib-row').length"))
    print(db.shot("logs/panel-skills-cat.png"))

    # 外部能力 → 外部智能体
    c.js("document.getElementById('panelClose').click()")
    time.sleep(0.6)
    print("打开外部能力:", click("document.querySelector('[data-panel=mcp]')"))
    time.sleep(1.6)
    print("切到外部智能体:", click("document.querySelector('[data-ext=agents]')"))
    time.sleep(2.2)
    print("外部智能体卡片数:", c.js("document.querySelectorAll('.mcp-card').length"))
    print("分组数:", c.js("document.querySelectorAll('.mcp-sec-t').length"))
    print(db.shot("logs/panel-agents.png"))

    # 模型与密钥，滚到自部署那张卡
    c.js("document.getElementById('panelClose').click()")
    time.sleep(0.6)
    print("打开模型:", click("document.querySelector('[data-panel=models]')"))
    time.sleep(1.8)
    c.js("var b=document.getElementById('panelBody'); b.scrollTop=b.scrollHeight;")
    time.sleep(0.8)
    print("自部署卡:", c.js("document.body.innerText.indexOf('自己部署的模型') >= 0"))
    print(db.shot("logs/panel-models.png"))


if __name__ == "__main__":
    main()
