# -*- coding: utf-8 -*-
"""验收：机器人「感官 + 工具」（雷达帧 / 摄像头帧 / 电弧联锁）。

不信它自己的 selftest —— 这个脚本只通过 HTTP 打 8770，
和用户/前端看到的是同一条路径。

测的是一条完整的作业流程：
  远处 → 走近 → 微调进合法带 → 起弧 → 温度上升 → 再贴死（粘丝保护）
  → 退刀 → 自动断弧 → 电流档位夹紧
每一步都断言真实数值，不认「看起来对」。
"""
from __future__ import annotations

import json
import sys
import urllib.request

BASE = "http://127.0.0.1:8770"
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


def get(path: str) -> dict:
    with OP.open(BASE + path, timeout=6) as r:
        return json.loads(r.read().decode("utf-8"))


def act(**body) -> dict:
    req = urllib.request.Request(
        BASE + "/api/action",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with OP.open(req, timeout=8) as r:
        return json.loads(r.read().decode("utf-8"))


def dist_cm() -> float:
    return act(type="weld_tick", dt=0.0)["state"]["weld"]["dist_to_workpiece_cm"]


def main() -> int:
    print("=== 1. 复位，看基线 ===")
    s = act(type="reset")["state"]
    ok(s["pos"] == [0.0, 0.0], "reset 回到原点", f"pos={s['pos']}")
    # 注意：reset 只把机器人送回原点，工件温度不会跟着掉 —— 这是对的。
    # 所以这里只断言「不低于室温」，不断言「等于室温」。
    t_start = s["weld"]["workpiece_temp_C"]
    ok(t_start >= 25.0, "工件温度不低于室温", f"{t_start}°C")
    if t_start > 40:
        print(f"       （工件还是上次焊热的 {t_start}°C，先让它自然冷却）")
        for _ in range(60):
            act(type="weld_tick", dt=1.0)
        t_cool = act(type="weld_tick", dt=0.0)["state"]["weld"]["workpiece_temp_C"]
        ok(t_cool < t_start, "未起弧时工件会自然冷却", f"{t_start}°C → {t_cool}°C")
    print(f"       起点到最近工件 {s['weld']['dist_to_workpiece_cm']} cm")

    print("\n=== 2. 雷达帧 ===")
    rf = s["radar_frame"]
    pts = rf.get("points") or []
    ok(len(pts) >= 12, "雷达有 ≥12 个方向", f"{len(pts)} 点")
    ok(any(p["distance"] < 90 for p in pts), "至少一个方向有命中",
       f"最近 {min(p['distance'] for p in pts):.2f}m")
    ok(all("angle" in p and "distance" in p for p in pts), "每点都有 angle+distance")
    ok(bool(rf.get("content_hash")), "帧带 content_hash（可自证画面未变）",
       str(rf.get("content_hash"))[:12])
    ok("frame_id" in rf, "帧带 frame_id（时间轴可追溯）", str(rf.get("frame_id")))

    print("\n=== 3. 摄像头帧 ===")
    cf = s["camera_frame"]
    ok(bool(cf), "camera_frame 非空", f"keys={list(cf.keys())[:6]}")
    ok("fov_deg" in cf, "带视场角", f"{cf.get('fov_deg')}°")
    ok(isinstance(cf.get("obstacles"), list), "有可见物列表",
       f"{len(cf.get('obstacles') or [])} 个")

    print("\n=== 4. 联锁：距离远时拒绝起弧 ===")
    act(type="weld", on=True, current_A=120)
    r = act(type="weld_arc")
    ok(r["ok"] is False, "远处起弧被拒绝", r.get("reason", "")[:46])
    ok("超过联锁" in (r.get("reason") or "") or "too_far" in json.dumps(r),
       "拒绝理由说清是距离问题")

    print("\n=== 5. 走近 + 微调进合法带 + 起弧 ===")
    for i in range(1, 7):
        st = act(type="walk", steps=1)["state"]
        d = st["weld"]["dist_to_workpiece_cm"]
        print(f"       第 {i} 步 pos={st['pos']} 距工件 {d} cm")
        if d <= 60:
            break
    for _ in range(20):
        if dist_cm() <= 22:
            break
        act(type="walk", steps=1, step_len=0.03)
    st = act(type="weld_tick", dt=0.01)["state"]
    d_now = st["weld"]["dist_to_workpiece_cm"]
    print(f"       微调后 pos={st['pos']} 距工件 {d_now} cm")
    ok(0.3 <= d_now <= 30, "停进了联锁合法区间（0.3~30cm）", f"{d_now}cm")

    r = act(type="weld_arc")
    ok(r["ok"] is True, "合法区间内起弧成功", r.get("reason", "")[:46])
    ok(r["state"]["weld"]["arc"] is True, "arc 状态为 True")
    ok(r["state"]["weld"]["arc_length_cm"] > 0, "弧长 > 0",
       f"{r['state']['weld']['arc_length_cm']}cm")

    print("\n=== 6. 温度真的上升 ===")
    t0 = act(type="weld_tick", dt=0.1)["state"]["weld"]["workpiece_temp_C"]
    for _ in range(20):
        act(type="weld_tick", dt=0.1)
    t1 = act(type="weld_tick", dt=0.1)["state"]["weld"]["workpiece_temp_C"]
    ok(t1 > t0, "焊接 20 tick 后温度上升", f"{t0}°C → {t1:.1f}°C")

    print("\n=== 7. 贴死工件：粘丝保护 ===")
    for _ in range(20):
        act(type="walk", steps=1, step_len=0.02)
        if dist_cm() <= 0.1:
            break
    d_touch = dist_cm()
    w = act(type="weld_tick", dt=0.1)["state"]["weld"]
    ok(w["arc"] is False, "贴死后电弧被切断（粘丝保护）", f"距 {d_touch}cm")
    r2 = act(type="weld_arc")
    ok(r2["ok"] is False, "贴死状态下拒绝再次起弧", r2.get("reason", "")[:40])
    ok("粘丝" in (r2.get("reason") or "") or "too_close" in json.dumps(r2),
       "拒绝理由说清是粘丝风险")

    print("\n=== 8. 退刀后自动断弧 ===")
    act(type="reset")
    after = act(type="weld_tick", dt=0.1)["state"]["weld"]
    ok(after["arc"] is False, "退刀后电弧处于断开状态",
       f"距 {after['dist_to_workpiece_cm']}cm > 上限 {after['max_arc_dist_cm']}cm")
    ev = get("/api/weld_events")
    evs = ev.get("events") if isinstance(ev, dict) else ev
    kinds = [e.get("event") for e in (evs or []) if isinstance(e, dict)]
    ok("arc_start" in kinds, "起弧有事件留痕")
    ok(any(k in ("arc_stuck_break", "arc_auto_break") for k in kinds),
       "断弧有事件留痕", str(kinds[-5:]))

    print("\n=== 9. 电流档位夹紧 ===")
    st = act(type="weld", on=True, current_A=137)["state"]
    ok(st["weld"]["current_A"] in (120.0, 160.0), "137A 被夹到合法档位",
       f"{st['weld']['current_A']}A")
    act(type="weld", on=False)
    act(type="reset")

    print(f"\n{'=' * 46}\n通过 {ok_n} / {ok_n + fail_n}")
    return 0 if fail_n == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
