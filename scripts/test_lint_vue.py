"""lint 的 Vue 检查自测：好文件不能误报，坏文件必须抓住。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import lint

APP = Path(r"C:\Users\Administrator\Desktop\视频剪影解说-App")

cases = []
for rel in ("src/pages/work/work.vue", "src/pages/publish/publish.vue",
            "src/pages/ad/ad.vue", "src/pages/settings/settings.vue"):
    p = APP / rel
    if p.exists():
        r = lint.check(p)
        cases.append((rel, r["ok"], r["summary"]))

print("=== 已经验收过的四个页面（都应该 ok=True）===")
for name, ok, s in cases:
    print(f"{'PASS' if ok else 'FAIL'}  {name}\n      {s}")

bad = APP / ".lint-probe"
bad.mkdir(exist_ok=True)
(bad / "broken.vue").write_text(
    """<template>
  <view class="wrap">
    <view class="card fake-class-not-in-css">
      <text class="title">标题</text>
    </view>
  </view>
</template>

<script setup>
import { boot } from '../../common/nope.js'
const a = {
</script>

<style>
.x { color: red;
</style>
""", encoding="utf-8")

r = lint.check(bad / "broken.vue")
print("\n=== 故意写坏的 broken.vue（应该 ok=False 并逐条指出）===")
print("ok =", r["ok"])
for e in r["errors"]:
    print("  -", e)

(bad / "trunc.vue").write_text(
    """<template>
  <view class="wrap">
    <view class="card">
      <text class="title">标题</text>
</template>
""", encoding="utf-8")
r2 = lint.check(bad / "trunc.vue")
print("\n=== 模板少一个闭合标签的 trunc.vue（应该 ok=False）===")
print("ok =", r2["ok"])
for e in r2["errors"]:
    print("  -", e)
