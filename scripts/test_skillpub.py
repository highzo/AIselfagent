# -*- coding: utf-8 -*-
"""技能市场后端验收。

公开、免审核、谁都能提交 —— 所以验的重点不是「能不能存」，
而是「别人乱来会怎样」：重复提交、假地址、本机地址、刷赞、刷使用量。

跑完会删掉自己造的测试数据。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config, skillpub  # noqa: E402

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


def expect_err(fn, want: str, label: str):
    try:
        fn()
    except skillpub.PubError as e:
        return ok(want in str(e), label, str(e)[:70])
    except Exception as e:                                    # noqa: BLE001
        return ok(False, label, f"抛了别的错 {type(e).__name__}: {e}")
    return ok(False, label, "居然成功了 —— 这类输入必须被拦住")


def main() -> int:
    ip = "10.9.9.9"
    who = skillpub.fingerprint(ip, "pytest-agent")
    who2 = skillpub.fingerprint(ip, "pytest-agent-2")

    print("=== 1. 正常提交：立刻能查到 ===")
    it = skillpub.submit({
        "name": "发票批量识别",
        "summary": "把一堆 PDF 发票读成一张表，自动核对金额和税号。",
        "repo": "https://github.com/demo/invoice-ocr-skill",
        "category": "data",
        "author": "demo",
        "tags": "办公, OCR,财务",
        "license": "MIT",
        "version": "1.0.0",
    }, ip=ip, who=who)
    CREATED.append(it["id"])
    ok(bool(it.get("id")), "拿到了条目", it["id"])
    ok(it["host"] == "GitHub", "认出了仓库类型", it["host"])
    ok(it["tag_list"] == ["办公", "OCR", "财务"], "标签拆好了", str(it["tag_list"]))

    print("\n=== 2. 「只记地址」这条规则真的生效 ===")
    ok(it["repo"] == "https://github.com/demo/invoice-ocr-skill", "仓库地址原样保存")
    ok("code" not in it and "content" not in it, "条目里没有任何代码字段")

    print("\n=== 3. 同一个仓库不能重复登记 ===")
    expect_err(lambda: skillpub.submit({
        "name": "发票识别（第二遍）",
        "summary": "重复提交同一个仓库，排行会被灌水。",
        "repo": "https://github.com/DEMO/Invoice-OCR-Skill.git",
        "category": "data",
    }, ip=ip, who=who), "已经登记过", "大小写 + .git 不同也算同一仓库")

    print("\n=== 4. 假地址一律拦住 ===")
    base = {"name": "测试技能", "summary": "这是一段足够长的简介用来过校验。",
            "category": "other"}
    expect_err(lambda: skillpub.submit({**base, "repo": ""}, ip=ip),
               "仓库地址必须填", "空地址")
    expect_err(lambda: skillpub.submit({**base, "repo": "http://github.com/a/b"}, ip=ip),
               "https", "http 地址")
    expect_err(lambda: skillpub.submit({**base, "repo": "https://127.0.0.1/a/b"}, ip=ip),
               "本机", "本机地址")
    expect_err(lambda: skillpub.submit({**base, "repo": "https://github.com/demo"}, ip=ip),
               "具体到", "只有个人主页，没有仓库")
    expect_err(lambda: skillpub.submit({**base, "repo": "javascript:alert(1)//x/y"}, ip=ip),
               "https://", "注入式协议")

    print("\n=== 5. 短名字 / 短简介 ===")
    expect_err(lambda: skillpub.submit({"name": "a", "summary": "够长的简介啊啊啊",
                                        "repo": "https://github.com/a/b"}, ip=ip),
               "至少 2 个字", "名字太短")
    expect_err(lambda: skillpub.submit({"name": "正常名字", "summary": "短",
                                        "repo": "https://github.com/a/b"}, ip=ip),
               "至少写 6 个字", "简介太短")

    print("\n=== 6. 点赞：能点、能取消、不叠加 ===")
    r1 = skillpub.toggle_like(it["id"], who, ip)
    ok(r1["liked"] is True and r1["likes"] == 1, "第一次点=赞", str(r1))
    r2 = skillpub.toggle_like(it["id"], who, ip)
    ok(r2["liked"] is False and r2["likes"] == 0, "再点一次=取消（不是又加一）", str(r2))
    skillpub.toggle_like(it["id"], who, ip)
    skillpub.toggle_like(it["id"], who2, ip)
    got = skillpub.get_item(it["id"])
    ok(got["likes"] == 2, "两个人点赞 = 2", str(got["likes"]))

    print("\n=== 7. 使用人数 vs 下载次数：是两个数 ===")
    u1 = skillpub.note_use(it["id"], who, ip)
    ok(u1["uses"] == 1 and u1["users"] == 1, "第一次用：各 1", str(u1))
    u2 = skillpub.note_use(it["id"], who, ip)
    ok(u2["uses"] == 2 and u2["users"] == 1, "同一个人再用：次数涨、人数不涨", str(u2))
    u3 = skillpub.note_use(it["id"], who2, ip)
    ok(u3["uses"] == 3 and u3["users"] == 2, "第二个人用：人数也涨", str(u3))

    print("\n=== 8. 排行：三种排序给出三种顺序 ===")
    second = skillpub.submit({
        "name": "周报生成器",
        "summary": "把这周的 git 提交和会议记录压成一页周报。",
        "repo": "https://gitee.com/demo/weekly-report-skill",
        "category": "writing",
        "author": "demo2", "tags": "办公",
    }, ip=ip, who=who)
    CREATED.append(second["id"])
    skillpub.toggle_like(second["id"], who, ip)
    for _ in range(5):
        skillpub.note_use(second["id"], who, ip)

    hot = skillpub.list_items("hot", "", 50, 0, who)
    new = skillpub.list_items("new", "", 50, 0, who)
    likes = skillpub.list_items("likes", "", 50, 0, who)
    ids_hot = [x["id"] for x in hot["items"]]

    # 一开始这里写的是「安装次数多的应该排前面」，跑出来是反的 —— 而那是对的：
    # 周报的 5 次安装全来自同一个人（users=1），发票有 2 个真人点赞 + 2 个真人在用。
    # 排行要是能被一个人狂点刷上去，这个榜第二天就没法看了。
    # 所以验的是这条性质：一个人刷量，赢不过两个真人。
    ok(ids_hot.index(it["id"]) < ids_hot.index(second["id"]),
       "一个人狂刷安装量，压不过两个真人点赞",
       f"发票 #{ids_hot.index(it['id']) + 1} / 周报 #{ids_hot.index(second['id']) + 1}")
    ok(new["items"][0]["id"] == second["id"], "最新的排第一")
    ok(likes["items"][0]["id"] == it["id"], "点赞多的排第一", str(likes["items"][0]["likes"]))

    print("\n=== 9. 搜索 ===")
    hit = skillpub.list_items("hot", "发票", 50, 0)
    ok(any(x["id"] == it["id"] for x in hit["items"]), "按名字搜得到", f"{hit['total']} 条")
    hit2 = skillpub.list_items("hot", "OCR", 50, 0)
    ok(any(x["id"] == it["id"] for x in hit2["items"]), "按标签搜得到")

    print("\n=== 10. 危险内容原样存、渲染时转义 ===")
    evil = skillpub.submit({
        "name": '<img src=x onerror=alert(1)>',
        "summary": '简介里带 <script>alert("x")</script> 也要能原样存下来。',
        "repo": "https://github.com/demo/xss-skill",
        "category": "other",
    }, ip=ip, who=who)
    CREATED.append(evil["id"])
    ok("<script>" in evil["summary"], "存的是原文（不偷偷改写用户内容）")

    print("\n=== 11. 限流 ===")
    bites = 0
    for _ in range(12):
        try:
            skillpub.submit({
                "name": f"灌水 {time.time()}",
                "summary": "一小时内连发十个以上，应该被拦住。",
                "repo": f"https://github.com/spam/s{time.time_ns()}",
                "category": "other",
            }, ip="1.2.3.4", who=who)
            CREATED.append(skillpub.list_items("new", "灌水", 1, 0)["items"][0]["id"])
            bites += 1
        except skillpub.PubError as e:
            if "频繁" in str(e):
                break
    ok(bites <= 10, "连发被限流拦住", f"成功 {bites} 次后停")

    print("\n=== 12. 统计 ===")
    st = skillpub.stats()
    ok(st["skills"] >= 2, "统计说得出有几个技能", str(st))

    # 清场：这些是测试数据，不能留在正式库里
    with skillpub._conn() as c:
        for sid in set(CREATED):
            c.execute("DELETE FROM pub_skill WHERE id=?", (sid,))
            c.execute("DELETE FROM pub_like WHERE skill_id=?", (sid,))
            c.execute("DELETE FROM pub_use WHERE skill_id=?", (sid,))
        c.execute("DELETE FROM pub_event WHERE ip IN ('10.9.9.9','1.2.3.4')")
        left = c.execute("SELECT COUNT(*) FROM pub_skill").fetchone()[0]
    print(f"\n（已清理测试数据，库里剩 {left} 条真实条目）")

    print(f"\n{'=' * 46}\n通过 {ok_n} / {ok_n + fail_n}")
    return 0 if fail_n == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
