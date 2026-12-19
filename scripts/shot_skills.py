# -*- coding: utf-8 -*-
"""技能页视觉验收：截图 + 点一个分类再截一张。

人工看图的活不能省 —— DOM 里元素都在，也可能挤成一团。
"""
import sys
import time

sys.path.insert(0, ".")
from app import dualbrowser as db  # noqa: E402

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765"


def main():
    db.launch(BASE + "/skills", show=False)
    time.sleep(3.2)
    c = db._cdp()
    print("标题:", c.js("document.title"))
    print("分类卡片数:", c.js("document.querySelectorAll('[data-cat]').length"))
    print("列表卡片数:", c.js("document.querySelectorAll('#list .card').length"))
    print("目录头:", c.js("document.getElementById('libN').textContent"))
    print(db.shot("logs/skills-top.png"))

    # 点「图像生成」分类，看筛选是否生效
    ok = c.js("""(function(){
      var b=document.querySelector('[data-cat="image"]');
      if(b) b.click();
      return !!b;
    })()""")
    time.sleep(1.6)
    print("点到分类:", ok)
    print("筛选后卡片数:", c.js("document.querySelectorAll('#list .card').length"))
    print("筛选条:", c.js("document.getElementById('nowText').textContent"))
    print("计数:", c.js("document.getElementById('cnt').textContent"))
    print(db.shot("logs/skills-cat.png"))

    # 点第一张卡片的安装，看弹层
    c.js("""(function(){
      var b=document.querySelector('#list [data-use]');
      if(b) b.click();
      return !!b;
    })()""")
    time.sleep(1.2)
    print("弹层可见:", c.js("document.getElementById('mUse').classList.contains('on')"))
    print("官方块可见:", c.js("!document.getElementById('useOfficial').classList.contains('hidden')"))
    print(db.shot("logs/skills-install.png"))


if __name__ == "__main__":
    main()
