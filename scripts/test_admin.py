# -*- coding: utf-8 -*-
"""后台验收：对着**真在跑的服务**用 HTTP 走一遍。

为什么不用浏览器：后台的核心风险全在服务端（没登录能不能读、默认密码能不能改、
下架后公开列表还看不看得见），这些用 HTTP 就能断言得比点页面更死。
页面只额外验一条「/admin 能打开」。

跑法：先 `python run.py --port 8765`，再 `python scripts/test_admin.py`。
测试用的是独立 IP（X-Forwarded-For 伪造），不会把你自己锁在外面。
"""
from __future__ import annotations

import json
import random
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import admin as adm  # noqa: E402

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765"
# 每次跑换一个 IP：限流/锁定是记在服务进程内存里的，固定 IP 会让第二次跑
# 一上来就是 429，看起来像功能坏了，其实是上一轮的账。
IP = f"203.0.113.{random.randint(1, 254)}"      # TEST-NET-3，文档/测试专用
BAD_IP = f"198.51.100.{random.randint(1, 254)}"  # TEST-NET-2
ok_n = fail_n = 0


def ok(cond, label, detail=""):
    global ok_n, fail_n
    if cond:
        ok_n += 1
        print(f"  ✓ {label}" + (f"  [{detail}]" if detail else ""))
    else:
        fail_n += 1
        print(f"  ✗ {label}" + (f"  [{detail}]" if detail else ""))
    return cond


def call(path, body=None, cookie="", header_admin=True, ip=IP, method=None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=data,
                                 method=method or ("POST" if data is not None else "GET"))
    req.add_header("X-Forwarded-For", ip)
    req.add_header("User-Agent", "admin-test/1.0")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if header_admin:
        req.add_header("X-Admin", "1")
    if cookie:
        req.add_header("Cookie", cookie)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read().decode("utf-8", "replace")
            return r.status, json.loads(raw), r.headers
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw), e.headers
        except ValueError:
            return e.code, {"raw": raw[:200]}, e.headers


def cookie_of(headers) -> str:
    for k, v in headers.items():
        if k.lower() == "set-cookie" and v.startswith(adm.COOKIE + "="):
            return v.split(";")[0]
    return ""


def main() -> int:
    print("=== 0. 清成「刚装好」的状态 ===")
    if adm._FILE.exists():
        adm._FILE.unlink()
    ok(not adm._FILE.exists(), "删掉旧的 admin.json（模拟首次部署）")

    print("\n=== 1. 页面能打开，接口不能裸读 ===")
    req = urllib.request.Request(BASE + "/admin", headers={"User-Agent": "admin-test"})
    with urllib.request.urlopen(req, timeout=10) as r:
        html = r.read().decode("utf-8", "replace")
    ok("管理台" in html and "admin.js" in html, "/admin 返回管理页", f"{len(html)} 字节")
    st, d, _ = call("/api/admin/overview")
    ok(st == 401 and d.get("login") is True, "没登录读概况 → 401 且提示去登录", str(st))
    st, d, _ = call("/api/admin/skills")
    ok(st == 401, "没登录读技能列表 → 401", str(st))
    st, d, _ = call("/api/admin/skill", {"id": "x", "action": "delete"})
    ok(st in (401, 403), "没登录删条目 → 被挡", str(st))

    print("\n=== 2. CSRF：没有自定义头的 POST 一律拒 ===")
    st, d, _ = call("/api/admin/login", {"user": "highzo", "password": "highzo123"},
                    header_admin=False)
    ok(st == 403, "缺 X-Admin 头 → 403", str(st))

    print("\n=== 3. 密码错要被计数 ===")
    st, d, _ = call("/api/admin/login", {"user": "highzo", "password": "wrong-pass"})
    ok(st == 401 and "还能试 4 次" in (d.get("error") or ""), "错一次，提示还剩几次",
       (d.get("error") or "")[:40])

    print("\n=== 4. 内置账号能进，但必须改密 ===")
    st, d, hd = call("/api/admin/login", {"user": "highzo", "password": "highzo123"})
    ok(st == 200 and d.get("ok") is True, "highzo / highzo123 能登录", str(st))
    ok(d.get("must_change") is True, "标记 must_change（不改不许用）")
    ck = cookie_of(hd)
    raw_ck = hd.get("Set-Cookie") or ""
    ok(bool(ck), "发下会话 cookie")
    ok("HttpOnly" in raw_ck and "SameSite=Lax" in raw_ck, "cookie 带 HttpOnly + SameSite",
       raw_ck[:70])
    st, d, _ = call("/api/admin/skills", cookie=ck)
    ok(st == 428 and d.get("must_change") is True, "改密前读技能列表 → 428", str(st))

    print("\n=== 5. 改密策略 ===")
    st, d, _ = call("/api/admin/password", {"old": "highzo123", "new": "12345678"}, cookie=ck)
    ok(st == 400 and "弱密码" in (d.get("error") or ""), "弱密码被拒", (d.get("error") or "")[:30])
    st, d, _ = call("/api/admin/password",
                    {"old": "highzo123", "new": "highzo98765"}, cookie=ck)
    ok(st == 400, "把账号名嵌进密码被拒", (d.get("error") or "")[:30])
    st, d, _ = call("/api/admin/password", {"old": "bad-old", "new": "TestPass2026!"}, cookie=ck)
    ok(st == 403, "原密码不对 → 403", str(st))
    st, d, hd2 = call("/api/admin/password",
                      {"old": "highzo123", "new": "TestPass2026!"}, cookie=ck)
    ok(st == 200 and d.get("must_change") is False, "改成强密码成功", str(st))
    ck2 = cookie_of(hd2)
    ok(ck2 and ck2 != ck, "换了一把新会话（旧 token 作废）")
    st, _, _ = call("/api/admin/skills", cookie=ck)
    ok(st == 401, "旧 cookie 已失效", str(st))
    st, d, _ = call("/api/admin/overview", cookie=ck2)
    ok(st == 200 and d.get("version"), "新 cookie 能读概况", str(st))

    print("\n=== 6. 市场上架 → 下架 → 上架 → 清零 → 改名 → 删除 ===")
    repo = f"https://github.com/aiselfagent/admin-test-{int(time.time())}"
    st, sub, _ = call("/api/skills/pub", {
        "name": "后台验收条目", "summary": "这条是后台验收造的，跑完会删掉，别当真。",
        "repo": repo, "author": "aiselfagent", "tags": "测试",
        "category": "tools"})
    sid = (sub.get("item") or {}).get("id") or ""
    ok(st == 201 and sid, "公开接口能提交（拿到 id）", sid)
    st, d, _ = call("/api/admin/skills?q=" + sid, cookie=ck2)
    ok(st == 200 and any(i["id"] == sid for i in d.get("items") or []),
       "后台列表看得见刚提交的")
    st, d, _ = call("/api/admin/skill", {"id": sid, "action": "hide"}, cookie=ck2)
    ok(st == 200, "下架成功", str(st))
    # 目录现在一万五千条，热门前 100 里当然不会有刚发的这条 —— 所以要看「社区 · 最新」，
    # 否则这个断言永远是绿的，下架有没有生效根本验不出来。
    pub_url = "/api/skills/pub?scope=community&sort=new&limit=100"
    st, pub, _ = call(pub_url)
    ok(not any(i["id"] == sid for i in pub.get("items") or []), "公开列表里已经看不到")
    st, d, _ = call("/api/admin/skills?q=" + sid, cookie=ck2)
    item = next((i for i in d.get("items") or [] if i["id"] == sid), {})
    ok(item.get("hidden") is True, "后台还能看见它（隐藏不是删除）")
    st, d, _ = call("/api/admin/skill", {"id": sid, "action": "show"}, cookie=ck2)
    ok(st == 200, "重新上架", str(st))
    st, pub, _ = call(pub_url)
    ok(any(i["id"] == sid for i in pub.get("items") or []), "公开列表又能看到")

    st, d, _ = call("/api/skills/pub/" + sid + "/like", {})
    ok(st == 200 and d.get("liked") is True, "先给它点个赞（制造待清的数据）", str(st))
    st, d, _ = call("/api/admin/skill", {"id": sid, "action": "reset"}, cookie=ck2)
    ok(st == 200, "清零成功", str(st))
    st, d, _ = call("/api/admin/skills?q=" + sid, cookie=ck2)
    item = next((i for i in d.get("items") or [] if i["id"] == sid), {})
    ok(item.get("likes") == 0 and item.get("uses") == 0 and item.get("users") == 0,
       "赞/装/人数都归零", f"likes={item.get('likes')} uses={item.get('uses')}")

    st, d, _ = call("/api/admin/skill",
                    {"id": sid, "action": "update", "fields": {"name": "改过名的条目"}},
                    cookie=ck2)
    ok(st == 200 and (d.get("item") or {}).get("name") == "改过名的条目", "改名成功")
    st, d, _ = call("/api/admin/skill",
                    {"id": sid, "action": "update", "fields": {"name": "x"}}, cookie=ck2)
    ok(st == 400, "改成 1 个字被拒", str(st))

    print("\n=== 7. 事件与操作日志 ===")
    st, d, _ = call("/api/admin/events?limit=50", cookie=ck2)
    kinds = {e.get("kind") for e in d.get("items") or [] if e.get("skill_id") == sid}
    ok(st == 200 and {"submit", "like"} <= kinds, "事件流水记下了这条的提交和点赞",
       ",".join(sorted(kinds)))
    st, d, _ = call("/api/admin/audit?limit=20", cookie=ck2)
    acts = [a.get("action") for a in d.get("items") or []]
    ok("login" in acts and "skill_hide" in acts, "操作日志记下了登录和操作", ",".join(acts[:5]))

    print("\n=== 8. 删除要连流水一起清 ===")
    st, d, _ = call("/api/admin/skill", {"id": sid, "action": "delete"}, cookie=ck2)
    ok(st == 200, "删除成功", str(st))
    st, d, _ = call("/api/admin/skills?q=" + sid, cookie=ck2)
    ok(not any(i["id"] == sid for i in d.get("items") or []), "后台列表也查不到了")
    st, d, _ = call("/api/admin/events?limit=50", cookie=ck2)
    ok(not any(e.get("skill_id") == sid for e in d.get("items") or []),
       "它的流水也没了（不留孤儿行）")
    st, d, _ = call("/api/skills/pub/" + sid)
    ok(st == 404, "公开详情 404", str(st))

    print("\n=== 9. 退出 ===")
    st, d, hd3 = call("/api/admin/logout", {}, cookie=ck2)
    ok(st == 200 and "Max-Age=0" in (hd3.get("Set-Cookie") or ""), "退出时清 cookie",
       (hd3.get("Set-Cookie") or "")[:50])
    st, _, _ = call("/api/admin/overview", cookie=ck2)
    ok(st == 401, "退出后旧 cookie 不能再读", str(st))

    print("\n=== 10. 撞门会被锁 ===")
    bad_ip = BAD_IP
    codes = []
    for _ in range(6):
        st, d, _ = call("/api/admin/login", {"user": "highzo", "password": "nope"}, ip=bad_ip)
        codes.append(st)
    ok(codes[:5] == [401] * 5 and codes[5] == 429, "连错 5 次后第 6 次 → 429（锁住）",
       str(codes))
    st, _, _ = call("/api/admin/login", {"user": "highzo", "password": "TestPass2026!"},
                    ip=IP)
    ok(st == 200, "别的 IP 不受影响（锁是按 IP 的）", str(st))

    print("\n=== 11. 收尾：回到「出厂状态 + 强制改密」 ===")
    adm.reset_to_default()
    st, d, _ = call("/api/admin/login", {"user": "highzo", "password": "highzo123"})
    ok(st == 200 and d.get("must_change") is True, "重置回 highzo / highzo123 且必须改密")

    print(f"\n{'=' * 46}\n通过 {ok_n} / {ok_n + fail_n}")
    return 0 if fail_n == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
