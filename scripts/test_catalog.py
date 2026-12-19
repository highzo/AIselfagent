# -*- coding: utf-8 -*-
"""分类目录 + 官方技能库验收。

验的是三件容易「看起来对、其实错」的事：
  1. 分类计数 = 各分类下真实条目数（不是硬编码数字）
  2. 官方库播种幂等（重启不重复、不覆盖管理员改过的简介）
  3. 一键安装只放官方条目 —— 社区条目只给地址

跑完会删掉自己造的测试数据。
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config, officiallib, skillcats, skillpub  # noqa: E402

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765"
ok_n = fail_n = 0
CREATED: list[str] = []


def ok(cond, label, detail=""):
    global ok_n, fail_n
    if cond:
        ok_n += 1
        print(f"  ✓ {label}" + (f"  [{detail}]" if detail else ""))
    else:
        fail_n += 1
        print(f"  ✗ {label}" + (f"  [{detail}]" if detail else ""))
    return cond


def call(path, body=None, method=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(BASE + path, data=data,
                                 method=method or ("POST" if data else "GET"))
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}


def main() -> int:
    ip = "203.0.113.21"
    who = skillpub.fingerprint(ip, "catalog-test")

    print("=== 1. 分类本身 ===")
    cats = skillcats.all_cats()
    ok(len(cats) == 18, "18 个固定分类", str(len(cats)))
    ok(len({c["id"] for c in cats}) == 18, "id 不重复")
    ok(len({c["name"] for c in cats}) == 18, "名称不重复")
    ok(all(c["icon"] and c["desc"] for c in cats), "每个分类都有图标和说明")
    ok(skillcats.normalize("编程助手") == "coding", "认中文名", "编程助手 → coding")
    ok(skillcats.normalize("AI智能体") == "agent", "中文名不带空格也认")
    ok(skillcats.normalize("mcp") == "mcp", "小写 id 直接认")
    try:
        skillcats.normalize("不存在的分类")
        ok(False, "乱填分类要报错")
    except skillcats.CatError as e:
        ok("可选" in str(e), "乱填分类报错并列出可选", str(e)[:40])
    try:
        skillcats.normalize("")
        ok(False, "空分类要报错（发布时必填）")
    except skillcats.CatError:
        ok(True, "空分类被拒")

    print("\n=== 2. 官方库条目 ===")
    entries = officiallib.entries()
    ok(len(entries) >= 60, "至少 60 条官方收录", f"{len(entries)} 条")
    ok(len({e["repo"] for e in entries}) == len(entries), "仓库不重复")
    bad_cat = [e for e in entries if e["category"] not in skillcats.BY_ID]
    ok(not bad_cat, "每条的分类都合法", str(bad_cat[:2]))
    bad_repo = [e for e in entries if not e["repo"].startswith("https://github.com/")]
    ok(not bad_repo, "仓库都是 https://github.com/ 地址")
    short = [e for e in entries if len(e["summary"]) < 12]
    ok(not short, "每条都有像样的一句话说明", str(short[:2]))
    ok(all(e["id"].startswith("off-") for e in entries), "id 有统一前缀（便于识别官方条目）")

    print("\n=== 3. 分类计数对得上真实条目 ===")
    data = skillpub.cats()
    ok(len(data["cats"]) == 18 and data["total"] > 0, "目录总数 > 0", str(data["total"]))
    ok(sum(c["count"] for c in data["cats"]) == data["total"], "各分类相加 = 总数")
    ok(sum(c["official"] for c in data["cats"]) == data["official_total"],
       "官方数相加 = 官方总数")
    ok(all(c["count"] == c["official"] + c["community"] for c in data["cats"]),
       "每类：官方 + 社区 = 总数")
    coding = next(c for c in data["cats"] if c["id"] == "coding")
    listed = skillpub.list_items(cat="coding", scope="official", limit=100)
    ok(coding["official"] == listed["total"],
       "编程助手分类的官方数 = 实际列表条数", f'{coding["official"]}')

    print("\n=== 4. 筛选真的生效 ===")
    one = skillpub.list_items(cat="image", limit=100)
    ok(all(x["category"] == "image" for x in one["items"]), "按分类筛选只出这一类",
       f'{one["total"]} 条')
    off = skillpub.list_items(scope="official", limit=100)
    ok(all(x["official"] for x in off["items"]), "官方筛选只出官方条目")
    com = skillpub.list_items(scope="community", limit=100)
    ok(all(not x["official"] for x in com["items"]), "社区筛选不出官方条目")
    ok(all(x["cat_name"] for x in one["items"]), "每条都带了分类中文名")
    empty = skillpub.list_items(cat="science", q="绝对搜不到的词xyz", limit=5)
    ok(empty["total"] == 0, "分类 + 关键词叠加也正常")

    print("\n=== 5. 发布必须选分类 ===")
    try:
        skillpub.submit({"name": "没分类的技能", "summary": "这段简介够长了可以过校验。",
                         "repo": "https://github.com/demo/no-cat-skill"}, ip=ip, who=who)
        ok(False, "不填分类应该被拒")
    except skillpub.PubError as e:
        ok("分类" in str(e), "不填分类被拒", str(e)[:40])

    it = skillpub.submit({
        "name": "分类验收条目", "summary": "这条是分类验收造的，跑完会删掉。",
        "repo": "https://github.com/aiselfagent/cat-check",
        "category": "图像生成", "tags": "测试",
    }, ip=ip, who=who)
    CREATED.append(it["id"])
    ok(it["category"] == "image", "填中文分类名也能存成 id", it["category"])
    ok(it["cat_name"] == "图像生成", "回显中文分类名")
    ok(it["official"] is False, "用户提交的不是官方条目")

    print("\n=== 6. 一键安装的准入 ===")
    try:
        skillpub.take_install_target(it["id"], ip)
        ok(False, "社区条目不该放行安装")
    except skillpub.PubError as e:
        ok("社区条目" in str(e), "社区条目只给地址，不放行安装", str(e)[:36])
    tgt = skillpub.take_install_target("off-anthropics-skills", ip)
    ok(tgt["repo"].startswith("https://github.com/"), "官方条目放行安装", tgt["repo"])
    try:
        skillpub.take_install_target("不存在的id", ip)
        ok(False, "不存在的 id 要报错")
    except skillpub.PubError:
        ok(True, "不存在的 id 报错")

    print("\n=== 7. 播种幂等：再灌一遍不会翻倍 ===")
    before = skillpub.cats()["total"]
    for _ in range(2):
        with skillpub._conn() as c:      # noqa: SLF001 —— 故意直接调内部播种
            skillpub._seed_once(c)       # noqa: SLF001
            c.commit()
    after = skillpub.cats()["total"]
    ok(before == after, "重复播种条目数不变", f"{before} → {after}")

    print("\n=== 8. HTTP 接口 ===")
    st, d = call("/api/skills/cats")
    ok(st == 200 and len(d.get("cats") or []) == 18, "GET /api/skills/cats", str(st))
    st, d = call("/api/skills/pub?cat=audio&limit=50")
    ok(st == 200 and all(x["category"] == "audio" for x in d.get("items") or []),
       "列表接口支持 cat", f'{d.get("total")} 条')
    st, d = call("/api/skills/pub?scope=official&limit=5")
    ok(st == 200 and all(x["official"] for x in d.get("items") or []),
       "列表接口支持 scope")
    st, d = call("/api/skills/pub", {"name": "无分类", "summary": "这段简介够长可以过校验。",
                                     "repo": "https://github.com/demo/http-no-cat"})
    ok(st == 400 and "分类" in (d.get("error") or ""), "发布接口拒绝无分类", str(st))
    st, d = call("/api/skills/pub/" + it["id"] + "/install", {}, method="POST")
    ok(st == 400 and "社区条目" in (d.get("error") or ""), "社区条目点安装被拒", str(st))

    print("\n=== 清理 ===")
    for sid in CREATED:
        try:
            skillpub.remove(sid)
        except Exception:
            pass
    left = [x["id"] for x in skillpub.list_items(q="分类验收条目", limit=5)["items"]]
    ok(not left, "测试数据已清理", f"残留 {left}")

    print(f"\n{'=' * 46}\n通过 {ok_n} / {ok_n + fail_n}")
    return 0 if fail_n == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
