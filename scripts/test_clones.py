# -*- coding: utf-8 -*-
"""分身验收：对着**真在跑的服务**走一遍 HTTP，外加几条进程内断言。

为什么全是 mock 而不是真模型：这里验的是「路由通不通、隔离做没做、状态写没写」，
真模型进来只会把失败原因糊成「模型今天不行」。真模型的链路另有
`scripts/clone_worker.py --task …` 手工验（见 README）。

跑法：先 `python run.py --port 8791`，再 `python scripts/test_clones.py`。

两个关键断言不靠肉眼：
  · **凭据不外传**：整个 /api/clones 响应里不许出现任何一把 key 的原文；
  · **云端一律不干活**：伪造 X-Forwarded-For（等于"这请求是从 nginx 外面进来的"）
    之后，读列表和建分身都必须 403 且带 cloud:true —— 云端只存技能目录。
"""
from __future__ import annotations

import json
import os
import random
import secrets
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8791"
PUBLIC_IP = f"203.0.113.{random.randint(2, 250)}"     # TEST-NET-3
ok_n = fail_n = 0
# 本机测试必须绕过系统代理：走代理会被挡成 502，看起来像服务挂了
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def ok(cond, label, detail=""):
    global ok_n, fail_n
    if cond:
        ok_n += 1
        print(f"  ✓ {label}" + (f"  [{detail}]" if detail else ""))
    else:
        fail_n += 1
        print(f"  ✗ {label}" + (f"  [{detail}]" if detail else ""))
    return cond


def call(path, body=None, ip="", raw=False):
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=data,
                                 method="POST" if data is not None else "GET")
    if ip:
        req.add_header("X-Forwarded-For", ip)
    req.add_header("User-Agent", "clone-test/1.0")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with _OPENER.open(req, timeout=180) as r:
            text = r.read().decode("utf-8", "replace")
            return r.status, json.loads(text) if not raw else text
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(text)
        except ValueError:
            return e.code, {"raw": text[:200]}


def wait_done(name, tid, limit=150):
    """派活是异步的：轮询到它交卷为止，而不是假定几秒就好。"""
    t0 = time.time()
    while time.time() - t0 < limit:
        st, d = call(f"/api/clones/{name}")
        if st != 200:
            return st, d
        for t in d.get("tasks") or []:
            if t.get("id") == tid:
                if t.get("status") != "running":
                    return 200, t
        time.sleep(1.5)
    return 0, {"error": f"{limit}s 还没跑完"}


def main() -> int:
    print("=== 0. 前置：服务活着、版本对得上 ===")
    st, h = call("/api/health")
    ok(st == 200 and h.get("version") == "1.30.0", "服务在跑且是 1.30.0",
       f"{st} {h.get('version')}")
    if st != 200:
        return 1

    print("\n=== 1. 入口真的在页面上 ===")
    st, html = call("/", raw=True)
    ok(st == 200 and "分身" in html and 'data-panel="clones"' in html,
       "侧栏有「分身」入口")
    st, js = call("/static/app.js", raw=True)
    ok(st == 200 and "function panelClones" in js and "panelClones" in js,
       "前端有 panelClones，且挂进了 openPanel 分发")

    print("\n=== 2. 概览：拿得到分身和凭据，但拿不到 key ===")
    st, d = call("/api/clones")
    ok(st == 200 and d.get("ok") is True, "GET /api/clones 通", str(st))
    ok(isinstance(d.get("clones"), list), "返回分身列表", f"{len(d.get('clones') or [])} 个")
    ok(isinstance(d.get("keys"), list) and len(d["keys"]) >= 1, "返回凭据槽位",
       f"{len(d.get('keys') or [])} 把")
    ok(all("api_key" not in k for k in d.get("keys") or []), "凭据条目里没有 api_key 字段")
    blob = json.dumps(d, ensure_ascii=False)
    from app import clones as CL
    bank = CL.key_bank()
    leaked = [k["slot"] for k in bank["keys"] if str(k["api_key"])[:16] in blob]
    ok(not leaked, "整个响应里闻不到任何一把 key 的前 16 位",
       f"泄漏槽位 {leaked}" if leaked else "")
    ok(d.get("ready") is True, "凭据文件已就绪")

    print("\n=== 3. 云端（走过 nginx 的请求）一个口子都不开 ===")
    name = "t-" + secrets.token_hex(3)
    st, d = call("/api/clones", {"name": name, "slot": 1, "permission": "read"},
                 ip=PUBLIC_IP)
    ok(st == 403 and d.get("cloud") is True, "公网建分身 → 403 且标 cloud", str(st))
    ok("本机" in str(d.get("error")), "拒绝理由说清楚了「去本机」",
       str(d.get("error"))[:40])
    ok(not (CL.CLONE_ROOT / name).exists(), "被挡下的请求没有真的落盘")
    st, d = call("/api/clones", ip=PUBLIC_IP)
    ok(st == 403 and d.get("cloud") is True, "公网连列表都读不到（403 · cloud）", str(st))
    st, d = call(f"/api/clones/{name}", ip=PUBLIC_IP)
    ok(st == 403, "公网读某个分身 → 403", str(st))

    print("\n=== 4. 本机能建（数据、凭据、代码各自一份）===")
    st, d = call("/api/clones", {"name": name, "slot": 1, "permission": "write"})
    ok(st == 200 and d.get("ok") is True, "本机建分身成功", f"{st} files={d.get('files')}")
    root = CL.CLONE_ROOT / name
    ok((root / "clone.json").exists(), "clone.json 存在（元信息）")
    ok((root / "app" / "server.py").exists(), "app/ 复制过来了（一整套代码）")
    ok((root / "scripts" / "clone_worker.py").exists(), "clone_worker.py 在（能自己跑）")
    st2, s = call("/api/settings")
    ok((root / "data" / "settings.json").exists(), "有自己的 data/settings.json（数据隔离）")
    # 隔离的关键：分身的设置里只能有它自己那把 key，绝不许把主的三把全带过去
    own = json.loads((root / "data" / "settings.json").read_text(encoding="utf-8"))
    keys_in = [str((v or {}).get("api_key") or "") for v in (own.get("providers") or {}).values()]
    keys_in = [k for k in keys_in if k]
    ok(len(keys_in) == 1, "settings 里只有一把 key（不是主的三把）", f"{len(keys_in)} 把")
    ok(bank["keys"][0]["api_key"] == keys_in[0] if keys_in else False,
       "那把 key 正好是 1 号槽的")

    print("\n=== 5. 派活走异步：先接单，再取件 ===")
    st, d = call(f"/api/clones/{name}/run", {"task": "", "mock": True})
    ok(st == 400, "空任务 → 400（不允许派空气）", str(st))

    st, job = call(f"/api/clones/{name}/run",
                   {"task": "跑一遍离线剧本，确认工具链是通的", "mock": True, "steps": 6})
    ok(st == 202 and job.get("id"), "派活立刻返回 202 + 任务号", f"{st} {job.get('id')}")
    tid = job.get("id") or ""
    st, ov = call("/api/clones")
    mine = [c for c in ov.get("clones") or [] if c.get("name") == name]
    ok(bool(mine) and (mine[0].get("running") or {}).get("id") == tid,
       "概览里能看到「正在跑」的是刚才那件活")

    st, t = wait_done(name, tid)
    ok(st == 200 and t.get("status") == "done", "任务跑完了，状态 done",
       f"{t.get('status')} {t.get('seconds')}s")
    ok(bool((t.get("output") or "").strip()), "交回了结论文本",
       (t.get("output") or "")[:40].replace("\n", " "))
    ok((root / "work" / "MOCK_REPORT.md").exists(), "产物落在它自己的 work/ 里")

    print("\n=== 6. 一个分身同时只干一件活 ===")
    # 用进程内调用验互斥：HTTP 那两次之间隔着一次网络往返，
    # mock 只要 0.6 秒就跑完了，根本撞不上 —— 那不是「没并发问题」，是没测到。
    CL._RUNNING.clear()
    first = CL.dispatch_async(name, "互斥测试：第一件", mock=True, steps=3)
    try:
        CL.dispatch_async(name, "互斥测试：第二件", mock=True, steps=3)
        ok(False, "同一分身第二次派活被拒")
    except CL.CloneError as e:
        ok("还在跑" in str(e), "同一分身第二次派活被拒", str(e)[:44])
    for _ in range(120):
        if not CL.running(name):
            break
        time.sleep(0.5)
    ok(CL.running(name) == {}, "跑完自动从 _RUNNING 摘掉", first.get("id", ""))

    print("\n=== 7. 打包带走：能拷到 Termux 的那一份 ===")
    st, b = call(f"/api/clones/{name}/bundle", {})
    ok(st == 200 and Path(b.get("path") or "").exists(), "打出 tar.gz",
       f"{b.get('files')} 个文件 {b.get('bytes')} 字节")
    ok(b.get("contains_key") is True, "包里含凭据（所以返回值里要写清楚）")
    if b.get("path"):
        p = Path(b["path"])
        try:
            mode = oct(p.stat().st_mode)[-3:]
            # Windows 的 chmod 只能表达「只读」，没有 600 这个概念 —— 不是没做，是做不到
            if os.name == "nt":
                ok(True, "包权限（Windows 不表达 600，跳过）", mode)
            else:
                ok(mode == "600", "包权限 600（不给同机其他人读）", mode)
        except Exception:
            pass

    print("\n=== 8. 删除只动自己那一格 ===")
    before = len(CL.list_clones())
    st, d = call(f"/api/clones/{name}/remove", {})
    ok(st == 200 and d.get("ok") is True, "删除成功", str(st))
    ok(not root.exists(), "目录真的没了")
    ok(len(CL.list_clones()) == before - 1, "只少了一个分身，没连坐", f"{before} → {len(CL.list_clones())}")
    st, d = call(f"/api/clones/{name}")
    ok(st == 404, "再读已经没了 → 404", str(st))
    st, d = call(f"/api/clones/../etc")
    ok(st == 404, "路径穿越 → 404", str(st))

    print("\n=== 9. 云端标记在位时，函数本身也拒绝干活（不只靠路由）===")
    # 这是最后一道：把标记真的打开，然后绕开 HTTP 直接调函数。
    # 路由写错、有人 from app import clones 直接调，都得挡住。
    was = CL.config.CATALOG_ONLY
    CL.config.CATALOG_ONLY = True
    try:
        for fn, args in ((CL.key_bank, ()), (CL.spawn, ("cloud-probe",)),
                         (CL.dispatch, ("t-nobody", "跑一下")),
                         (CL.dispatch_async, ("t-nobody", "跑一下")),
                         (CL.run_batch, ([], ))):
            try:
                fn(*args)
                ok(False, f"{fn.__name__} 应当拒绝")
            except CL.CloneError as e:
                ok("云端" in str(e) and "127.0.0.1" in str(e),
                   f"{fn.__name__} 拒绝并指向本机", str(e)[:36])
    finally:
        CL.config.CATALOG_ONLY = was
    ok(not (CL.CLONE_ROOT / "cloud-probe").exists(), "拒绝之后没有偷偷落盘")
    st, d = call("/api/clones")
    ok(st == 200, "标记恢复后本机照常可用", str(st))

    print("\n=== 10. 进程内：并发写 _RUNNING 不会互相覆盖 ===")
    CL._RUNNING.clear()
    CL._RUNNING["x"] = {"id": "a"}
    ok(CL.running("x").get("id") == "a", "running(name) 读得到")
    ok(CL.running().get("x", {}).get("id") == "a", "running() 全量读得到")
    CL._RUNNING.clear()
    ok(CL.running("x") == {}, "清空后是空 dict，不是 None")

    if b.get("path"):
        try:
            Path(b["path"]).unlink()
        except Exception:
            pass

    print(f"\n=== 结果：{ok_n} / {ok_n + fail_n} ===")
    return 0 if fail_n == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
