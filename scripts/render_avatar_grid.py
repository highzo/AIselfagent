# -*- coding: utf-8 -*-
"""把化身的全状态渲染成一张对照图：6 种表情 × 4 种姿态 × 4 个朝向。

为什么要这个：验收脚本只能断言「画布不是空白」「属性变了」，它不会告
诉你「嘴巴画到脸外面去了」。上一轮就是这样 —— 10/10 全过，可截图里
小人根本没长脸。所以得把每种状态都摊开来看一眼。

做法：在页面里自己 new 一个 OmniAvatar 挂到临时 canvas，用 setWorld()
直接喂帧（不走网络、不动唯一真相源），再拼成 3 列网格导出一张 PNG。

用法：python scripts/render_avatar_grid.py
产出：logs/avatar_grid.png
"""
from __future__ import annotations

import base64
import sys
import time
from pathlib import Path

ROOT = Path(r"C:\Users\Administrator\Desktop\AIselfagent")
sys.path.insert(0, str(ROOT))

from app import dualbrowser as db  # noqa: E402

JS_SETUP = r"""
(function(){
  var host = document.createElement('div');
  host.style.cssText = 'position:fixed;left:0;top:0;z-index:2147483647;background:#000';
  var cv = document.createElement('canvas');
  cv.width = 360; cv.height = 300;
  host.appendChild(cv); document.body.appendChild(host);
  var av = new window.OmniAvatar(cv, {baseUrl: ''});
  window.__gv = cv; window.__ga = av;
  return 1;
})()
"""

# 3 列网格。每格画一个状态 + 左上角小标签。
JS_GRID = r"""
(function(states){
  var cv = window.__gv, av = window.__ga;
  var cols = 3, rows = Math.ceil(states.length / cols);
  var W = 360, H = 300;
  var big = document.createElement('canvas');
  big.width = W * cols; big.height = H * rows;
  var bg = big.getContext('2d');
  bg.fillStyle = '#000'; bg.fillRect(0, 0, big.width, big.height);
  for (var i = 0; i < states.length; i++) {
    var st = states[i];
    av.setWorld({
      face: st.face, pose: st.pose,
      pos: [0, 1.0], heading: st.heading,
      doing: st.doing || '', social: !!st.social
    });
    var col = i % cols, row = Math.floor(i / cols);
    bg.drawImage(cv, col * W, row * H);
    bg.fillStyle = 'rgba(0,0,0,.6)';
    bg.fillRect(col * W, row * H, 150, 20);
    bg.fillStyle = '#7fd6ff';
    bg.font = '13px sans-serif';
    bg.fillText(st.label, col * W + 6, row * H + 15);
  }
  return big.toDataURL('image/png');
})([
  {label:'focus 专注',   face:'focus',   pose:'upright', heading:0},
  {label:'happy 来劲',   face:'happy',   pose:'upright', heading:0},
  {label:'tired 有点累', face:'tired',   pose:'leaning', heading:0},
  {label:'confused 烦躁',face:'confused',pose:'upright', heading:90},
  {label:'calm 平静',    face:'calm',    pose:'hunched', heading:0},
  {label:'neutral 待命', face:'neutral', pose:'upright', heading:0},
  {label:'heading 0° 北', face:'neutral', pose:'upright', heading:0},
  {label:'heading 90° 东',face:'neutral', pose:'upright', heading:90},
  {label:'heading 180° 南',face:'neutral',pose:'upright', heading:180},
  {label:'heading 270° 西',face:'neutral',pose:'upright', heading:270},
  {label:'crouch 蹲下(体力极低)', face:'tired', pose:'crouch', heading:0},
  {label:'长气泡 + social', face:'happy', pose:'upright', heading:0,
   doing:'正在给机器人装雷达和摄像头', social:true}
])
"""


def main() -> int:
    r = db.launch("http://127.0.0.1:8780/", show=False)
    if not r.get("ok"):
        print(f"打不开桌面：{r}")
        return 1
    time.sleep(3.0)
    c = db._cdp()

    c.js(JS_SETUP)
    time.sleep(0.5)
    url = c.js(JS_GRID)
    if not isinstance(url, str) or not url.startswith("data:image/png;base64,"):
        print(f"渲染失败：{str(url)[:300]}")
        return 1

    raw = base64.b64decode(url.split(",", 1)[1])
    out = ROOT / "logs" / "avatar_grid.png"
    out.write_bytes(raw)
    print(f"已存：{out}  ({len(raw)} 字节)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
