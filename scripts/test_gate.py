"""验证「返工闸门」：把子智能体上一轮真实交出来的那种页面（自己编类名、
模板少个闭合标签）走一遍真实工具链，看它会不会被拦下。

这不是造个假场景 —— 下面这段就是上一轮 dev-a 交回来的形态：
56 个 class 里有 54 个在 app.css 里根本不存在。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import agent as A  # noqa: E402
from app import config, subagent  # noqa: E402

BAD = """<template>
  <view class="page-shell">
    <view class="hero-block">
      <text class="hero-title">制作</text>
      <text class="hero-sub">一步出片</text>
    </view>
    <view class="panel">
      <view class="panel-header"><text class="panel-title">选视频</text></view>
      <view class="upload-zone">
        <text class="upload-icon">＋</text>
        <text class="upload-tip">点这里上传</text>
      </view>
    </view>
  </view>
</template>

<script setup>
import { ref } from 'vue'
const busy = ref(false)
</script>
"""

TARGET = r"C:\Users\Administrator\Desktop\视频剪影解说-App\src\pages\help\zz-probe.vue"
settings = config.load_settings()

print("=== 1. 走 write_file 真实工具链（子智能体就是这样写的）===")
r = A.run_tool("write_file", {"path": TARGET, "content": BAD}, settings)
print("write_file ok =", r.get("ok"))
print(str(r.get("output"))[:700])

print("\n=== 2. 收工前的 _auto_check（模型说「做完了」时跑的那一步）===")
ok, rep = subagent._auto_check([TARGET], settings, A)
print("auto_check ok =", ok)
print(rep[:900])

print("\n=== 3. 同一份内容，模板再少一个闭合标签 ===")
BAD2 = BAD.replace("  </view>\n</template>", "</template>")
Path(TARGET).write_text(BAD2, encoding="utf-8")
ok2, rep2 = subagent._auto_check([TARGET], settings, A)
print("auto_check ok =", ok2)
print(rep2[:600])

Path(TARGET).unlink(missing_ok=True)
print("\n（探针文件已删除）")
