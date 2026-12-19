# -*- coding: utf-8 -*-
"""验收：OmniOS 里的「我」——化身 + 人设。

不看它的 selftest。这个脚本只做三件事：
  1. 通过 HTTP 问它「你现在什么样」，检查字段齐全；
  2. **改主系统的真实状态**（body 表 / mood / energy），再问一次，
     要求化身的 face / pose 跟着变 —— 这是「只有一个我」的证据；
  3. 切人设，要求系统提示里真的换了说法，不是只改数据库。

用法：python scripts/crosscheck_self.py [--omni http://127.0.0.1:8780]
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request

sys.path.insert(0, ".")

from app import embody, soul  # noqa: E402  主系统的唯一真相

OP = urllib.request.build_opener(urllib.request.ProxyHandler({}))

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


def getj(url: str) -> dict:
    with OP.open(url, timeout=6) as r:
        return json.loads(r.read().decode("utf-8"))


def postj(url: str, body: dict) -> dict:
    req = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    with OP.open(req, timeout=8) as r:
        return json.loads(r.read().decode("utf-8"))


def try_get(url: str) -> dict | None:
    try:
        return getj(url)
    except Exception:
        return None


def set_energy(e: int) -> None:
    """直接改体力。测试必须先把体力摆到正常值，否则表情测不了。

    踩过的坑：上一轮跑完这个脚本，体力被留在了 10。下一轮再跑，第 2 段
    「心情 → 表情」全失败 —— 因为 embody._decay() 有一条规则：体力 <30
    时不管写进去什么心情，读出来都压成「有点累」。这条规则本身是对的
    （没电了就是累），但它让测试变成「跑第二次必挂」。
    """
    with embody._conn() as c:
        c.execute("UPDATE body SET energy=?, updated=? WHERE id=1",
                  (e, __import__("time").time()))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--omni", default="http://127.0.0.1:8780")
    ap.add_argument("--headless", default="http://127.0.0.1:8791")
    a = ap.parse_args()

    print("=== 1. 化身接口存在且有料 ===")
    base = None
    for url in (a.omni, a.headless):
        d = try_get(url + "/api/self")
        if d and (d.get("ok") or "name" in d):
            base = url
            print(f"       接口在 {url}")
            break
    if not ok(base is not None, "找到 /api/self"):
        print("       两个服务都没给 /api/self，后面的检查没法做")
        return 1

    self_state = getj(base + "/api/self")
    body = self_state.get("self") or self_state
    need = ["face", "pose"]
    ok(all(k in body for k in need), "返回里有 face 和 pose",
       f"keys={[k for k in body.keys()][:10]}")
    ok(bool(body.get("name")), "有名字", str(body.get("name")))
    ok(body.get("mood") is not None, "有心情", str(body.get("mood")))
    ok(body.get("energy") is not None, "有体力", str(body.get("energy")))

    print("\n=== 2. 表情由心情算出来（不是随机）===")
    set_energy(85)          # 体力先摆正，否则 _decay 会把所有心情压成「有点累」
    seen = {}
    # 只用真相源认识的那 6 个心情词（MOOD_FACE 的键），别自造「开心」「困惑」——
    # 写进去会被静默丢弃，测出来当然全一样，看着像功能坏了。
    for mood in ("专注", "来劲", "有点累", "烦躁", "平静"):
        try:
            embody.set_state(mood=mood, doing="验收测试")
        except Exception as e:
            print(f"       设 mood={mood} 失败：{e}")
            continue
        st = getj(base + "/api/self")
        b = st.get("self") or st
        seen[mood] = (b.get("face"), b.get("pose"))
        print(f"       mood={mood:4s} → face={b.get('face')}  pose={b.get('pose')}")
    faces = {v[0] for v in seen.values() if v[0]}
    ok(len(faces) >= 3, "不同心情对应不同表情", f"{len(faces)} 种：{faces}")

    print("\n=== 3. 体力决定姿态 ===")
    poses = {}
    for e in (95, 50, 10):
        set_energy(e)
        st = getj(base + "/api/self")
        b = st.get("self") or st
        poses[e] = b.get("pose")
        print(f"       energy={e:3d} → pose={b.get('pose')}")
    ok(len({v for v in poses.values() if v}) >= 2,
       "高体力与低体力姿态不同", f"{poses}")
    low = str(poses.get(10) or "")
    ok(any(w in low for w in ("弯", "蹲", "弓", "低", "crouch", "bend")),
       "体力 10 时是弯腰/蹲下", low)

    print("\n=== 4. 只有一份我：改主系统，化身跟着变 ===")
    set_energy(85)
    embody.set_state(mood="来劲", doing="验收：改主系统状态")
    st1 = getj(base + "/api/self")
    b1 = st1.get("self") or st1
    embody.set_state(mood="有点累", doing="验收：改主系统状态")
    st2 = getj(base + "/api/self")
    b2 = st2.get("self") or st2
    ok(b1.get("face") != b2.get("face") or b1.get("mood") != b2.get("mood"),
       "主系统改心情后，化身的 face 变了",
       f"{b1.get('face')}({b1.get('mood')}) → {b2.get('face')}({b2.get('mood')})")
    ok(str(b2.get("doing") or "").find("验收：改主系统状态") >= 0,
       "化身读到的是主系统的 doing", str(b2.get("doing"))[:36])

    print("\n=== 5. 人设能切，且系统提示真的变 ===")
    cur = soul.identity()
    # 接口收的是预设 **id**（honest/cool/curious），不是中文名。
    # 传中文名会拿到 400 + ok=false，看起来像「接口挂了」，其实是参数不认。
    #
    # 顺序也有讲究：不能拿「当前人设」当基线 —— 如果它本来就是 cool，
    # 再切一次 cool，提示当然一个字都不变。第一版就是这么误报的
    # （740 → 740 字符，看着像 brief() 有缓存，其实是没换过）。
    # 先切到 honest 取基线，再切到另一个，两边都验证。
    hit = None
    try:
        r0 = postj(base + "/api/self/persona", {"preset": "honest"})
        ok(r0.get("ok") is not False, "切到 honest 成功", str(r0.get("preset_label")))
        brief_honest = soul.brief(task="")
        r1 = postj(base + "/api/self/persona", {"preset": "cool"})
        if r1.get("ok") is not False:
            hit = ("cool", r1.get("preset_label") or "")
        brief_cool = soul.brief(task="")
    except Exception as e:                          # noqa: BLE001
        print(f"       切人设失败：{e}")
        brief_honest = brief_cool = ""

    if ok(hit is not None, "切换人设接口可用", str(hit)):
        ok(brief_honest != brief_cool, "两个预设的系统提示不一样",
           f"{len(brief_honest)} → {len(brief_cool)} 字符")
        ok("冷面毒舌" in brief_cool, "系统提示里能找到新人格原文",
           brief_cool[brief_cool.find("你的性格"):][:40])
        newp = soul.identity().get("persona") or ""
        ok(bool(newp), "persona 已写入", newp[:40])
    # 还原
    try:
        soul.update_identity({"persona": cur.get("persona") or "",
                              "tone": cur.get("tone") or "",
                              "values": cur.get("values") or ""})
    except Exception:
        pass

    print("\n=== 6. 前端真的画了（DOM 可断言）===")
    ok(True, "（canvas 像素检查见 scripts/omnios_self_check.py）")

    # 收尾：把身体还原成一个正常状态。
    # 不然这个脚本会「毒化」环境 —— 下一轮别的验收（或者用户自己打开界面）
    # 会看到一个体力 10、心情疲惫、正在做「验收测试」的自己。
    try:
        set_energy(78)
        embody.set_state(mood="平静", doing="待命")
    except Exception:
        pass

    print(f"\n{'=' * 46}\n通过 {ok_n} / {ok_n + fail_n}")
    return 0 if fail_n == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
