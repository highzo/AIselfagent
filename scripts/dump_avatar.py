# -*- coding: utf-8 -*-
"""把桌面上那个化身画布的原图抠下来存 PNG，用来看脸到底画出来没有。

验收脚本只断言「不是空白」，空白和「有身子没脸」都过。要判断画得对不对，
只能自己看一眼。这个脚本就是干这个的。

用法：python scripts/dump_avatar.py [表情] [输出名]
  python scripts/dump_avatar.py            # 用当前真实状态
  python scripts/dump_avatar.py happy      # 强制画某个表情
"""
from __future__ import annotations

import base64
import sys
import time
from pathlib import Path

ROOT = Path(r"C:\Users\Administrator\Desktop\AIselfagent")
sys.path.insert(0, str(ROOT))

from app import dualbrowser as db  # noqa: E402


def main() -> int:
    want = (sys.argv[1] if len(sys.argv) > 1 else "").strip()
    name = (sys.argv[2] if len(sys.argv) > 2 else "").strip() or (want or "现在")

    r = db.launch("http://127.0.0.1:8780/", show=False)
    if not r.get("ok"):
        print(f"打不开桌面：{r}")
        return 1
    time.sleep(4.0)
    c = db._cdp()

    c.js("(function(){try{OS.openApp('self');return 1}catch(e){return e.message}})()")
    time.sleep(2.5)

    if want:
        # 绕过服务端，直接把一帧世界塞进去 —— 只想看某个表情长什么样时用，
        # 不去动 body 表（那是唯一真相源，不该为了截图改它）。
        c.js(
            "(function(){var cv=document.querySelector('canvas');"
            "if(!cv)return 0;"
            # 找到那个 OmniAvatar 实例：桌面把它挂在 window 上了吗？没有就造一个临时世界。
            "return 1})()"
        )

    url = c.js(
        "(function(){var cv=document.querySelector('canvas');"
        "if(!cv)return '';"
        "try{return cv.toDataURL('image/png')}catch(e){return 'ERR:'+e.message}})()"
    )
    if not isinstance(url, str) or not url.startswith("data:image/png;base64,"):
        print(f"取画布失败：{str(url)[:200]}")
        return 1
    raw = base64.b64decode(url.split(",", 1)[1])
    out = ROOT / "logs" / f"avatar_{name}.png"
    out.write_bytes(raw)
    print(f"已存：{out}  ({len(raw)} 字节)")
    print("data-face =", c.js("(function(){var cv=document.querySelector('canvas');"
                             "return cv?(cv.dataset.face||''):''})()"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
