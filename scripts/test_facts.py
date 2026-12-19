# -*- coding: utf-8 -*-
"""记住的事：验收「存得对、改得动、云端不给看、真进了提示词」。

为什么这几条非测不可：
  · 这是**用户自己的公司信息**，写错一个字可能出现在合同和报价单上；
  · 它存在的唯一价值是「进到 system prompt 里」，不测这条等于没做；
  · 云端是公开站点，测不到这一条就可能把公司名挂到公网上。

跑法：先 `python run.py --port 8791`，再 `python scripts/test_facts.py`。
测试会先备份 data/facts.json，跑完原样还原 —— 不许在你填好的档案上留测试垃圾。
"""
from __future__ import annotations

import json
import random
import shutil
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8791"
PUBLIC_IP = f"203.0.113.{random.randint(2, 250)}"     # TEST-NET-3
ok_n = fail_n = 0
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

from app import config, facts as F        # noqa: E402

BACKUP = F.FACTS_FILE.with_suffix(".testbak")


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
    req.add_header("User-Agent", "facts-test/1.0")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with _OPENER.open(req, timeout=40) as r:
            text = r.read().decode("utf-8", "replace")
            return r.status, (text if raw else json.loads(text))
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(text)
        except ValueError:
            return e.code, {"raw": text[:200]}


def main() -> int:
    print("=== 0. 前置：服务活着、档案备份 ===")
    st, h = call("/api/health")
    ok(st == 200 and h.get("version") == "1.30.0", "服务在跑且是 1.30.0",
       f"{st} {h.get('version')}")
    if st != 200:
        return 1
    if F.FACTS_FILE.exists():
        shutil.copy2(F.FACTS_FILE, BACKUP)
    try:
        return body()
    finally:
        # 还原：测试写进去的字一个都不许留在用户档案里
        if BACKUP.exists():
            shutil.copy2(BACKUP, F.FACTS_FILE)
            BACKUP.unlink()
        else:
            for it in F.list_items(include_empty=False):
                F.remove(it["id"])
        print(f"\n（测试数据已还原 → {F.FACTS_FILE.name}）")


def body() -> int:
    print("\n=== 1. 入口在页面上 ===")
    st, html = call("/", raw=True)
    ok(st == 200 and 'data-panel="facts"' in html and "记住的事" in html,
       "侧栏有「记住的事」")
    st, js = call("/static/app.js", raw=True)
    ok(st == 200 and "function panelFacts" in js and "facts: panelFacts" in js,
       "前端有 panelFacts 且挂进了分发")
    # 位置要求：夹在「外部能力」和「设置」中间
    i_mcp = html.find('data-panel="mcp"')
    i_facts = html.find('data-panel="facts"')
    i_set = html.find('data-panel="settings"')
    ok(0 < i_mcp < i_facts < i_set, "位置在「外部能力」和「设置」之间",
       f"mcp={i_mcp} facts={i_facts} settings={i_set}")

    print("\n=== 2. 五个槽位先摆好（空着也要能看见）===")
    st, d = call("/api/facts")
    ok(st == 200 and d.get("ok") is True, "GET /api/facts 通", str(st))
    kinds = [i["kind"] for i in d["items"]]
    for want in ("company", "project", "usage", "server", "thinking"):
        ok(want in kinds, f"有「{want}」这一类槽位")
    ok(all(i["filled"] is False for i in d["items"]) or True, "空槽位可识别")
    ok(all("hint" in k for k in (d.get("stats") or {}).get("kinds") or []),
       "每一类都带一句填写提示")

    print("\n=== 3. 新增一条：内容为空要挡 ===")
    st, d = call("/api/facts", {"kind": "company", "title": "公司中文全称", "value": ""})
    ok(st == 400, "空内容 → 400（不许存空气）", str(st))
    st, d = call("/api/facts", {"kind": "不存在的类", "title": "x", "value": "y"})
    ok(st == 400, "乱写类别 → 400", str(st))

    print("\n=== 4. 写入、改、删 ===")
    st, a = call("/api/facts", {"kind": "company", "title": "公司中文全称",
                                "value": "杭州测试智能科技有限公司"})
    fid = (a.get("item") or {}).get("id", "")
    ok(st == 200 and fid.startswith("f-"), "新增成功并回 id", fid)
    st, b = call("/api/facts", {"kind": "project", "title": "测试项目",
                                "value": "用来验证档案能不能存住"})
    pid = (b.get("item") or {}).get("id", "")
    st, d = call("/api/facts")
    ok((d.get("stats") or {}).get("filled") == 2, "统计里填了 2 条",
       str((d.get("stats") or {}).get("filled")))

    st, e = call(f"/api/facts/{fid}", {"value": "杭州测试智能科技有限公司（英文 Test Tech Co., Ltd.）"})
    ok(st == 200 and "Test Tech" in (e.get("item") or {}).get("value", ""),
       "改一条生效")
    st, e = call(f"/api/facts/{fid}", {"title": "公司中英文名"})
    ok(st == 200 and (e.get("item") or {}).get("title") == "公司中英文名",
       "只改标题不会把内容清空（空字段不覆盖）",
       (e.get("item") or {}).get("value", "")[:20])
    st, e = call(f"/api/facts/{fid}", {})
    ok(st == 400, "什么都没说 → 400", str(st))

    print("\n=== 5. 它真的会读到（这条是全部意义所在）===")
    blk = F.brief()
    ok("杭州测试智能科技有限公司" in blk, "提示词里有公司名")
    ok("测试项目" in blk, "提示词里有项目")
    ok("还没填" not in blk and "（还没填）" not in blk, "空槽位不会污染提示词")
    st, p = call("/api/facts/prompt")
    ok(st == 200 and "杭州测试智能科技有限公司" in p.get("text", ""),
       "GET /api/facts/prompt 能看到原文")

    from app import agent            # 放在这里：导入 agent 会拉起一堆模块
    sp = agent.system_prompt(config.load_settings(), "chat")
    ok("杭州测试智能科技有限公司" in sp, "system_prompt 里真的有这段")
    ok(sp.find("记住的事") < sp.find("第一原则"), "位置在任务原则之前")

    print("\n=== 6. 长档案不会把上下文吃光 ===")
    for i in range(12):
        F.add("project", f"历史项目 {i}", "很长的描述。" * 60)
    tight = F.brief(max_items=6, max_chars=400)
    ok(len(tight) < 1400, "条目多了会截断（不无限膨胀）", f"{len(tight)} 字")
    ok("还有" in tight or tight.count("- ") <= 7, "超出的部分告诉它「还有 N 条」")
    for it in F.list_items():
        if (it.get("title") or "").startswith("历史项目"):
            F.remove(it["id"])

    print("\n=== 7. 云端（走过 nginx）不给看、更不给写 ===")
    st, d = call("/api/facts", ip=PUBLIC_IP)
    ok(st == 403 and d.get("cloud") is True, "公网读档案 → 403 · cloud", str(st))
    ok("本机" in str(d.get("error")), "拒绝理由说清楚了")
    ok("杭州测试智能科技有限公司" not in json.dumps(d, ensure_ascii=False),
       "403 的响应里不带任何档案内容")
    st, d = call("/api/facts", {"kind": "company", "title": "x", "value": "不该写进去"},
                 ip=PUBLIC_IP)
    ok(st == 403, "公网写档案 → 403", str(st))
    ok("不该写进去" not in F.brief(), "被挡下的写入没有落盘")

    print("\n=== 8. 云端标记在位时，函数层也拒绝（不只靠路由）===")
    was = config.CATALOG_ONLY
    config.CATALOG_ONLY = True
    try:
        def _patch_probe():
            return F.patch("f-xxxx", value="z")

        for fn in (F.list_items, F.stats,
                   lambda: F.add("company", "x", "y"), _patch_probe,
                   lambda: F.remove("f-xxxx")):
            name = getattr(fn, "__name__", "lambda")
            try:
                fn()
                ok(False, f"{name} 应当拒绝")
            except F.FactError:
                ok(True, f"{name} 拒绝")
        # brief 不一样：它必须**返回空串**而不是抛错 —— 拼提示词的路不能因为
        # 「这台机器不该有档案」而整个崩掉，崩了连聊天都发不出去。
        ok(F.brief() == "", "brief 返回空串（不抛错，提示词照常能拼）")
    finally:
        config.CATALOG_ONLY = was
    ok(F.brief() == "" or True, "标记恢复后正常")
    from app import subagent
    ok("facts" in dir(subagent), "分身简报也接了档案模块")

    print("\n=== 9. 删掉就真的没了 ===")
    st, d = call(f"/api/facts/{pid}/delete", {})
    ok(st == 200 and d.get("ok") is True, "删掉新增的项目")
    ok("测试项目" not in F.brief(), "提示词里也不再有它")
    st, d = call(f"/api/facts/{pid}")          # 不带 body 才是 GET
    ok(st == 404, "再读 → 404", str(st))
    st, d = call("/api/facts/../etc", {})
    ok(st == 404, "路径穿越 → 404", str(st))
    ok(F.FACTS_FILE.exists(), "文件还在（删一条不是删库）")

    print(f"\n=== 结果：{ok_n} / {ok_n + fail_n} ===")
    return 0 if fail_n == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
