"""自观天机排盘（zgjtjsm.yunyunfa.cn）客户端。

八字 / 紫微 / 六爻 / 观音灵签 / 周公解梦，免登录 JSON 接口。
原始 JSON 很大（八字一次几十 KB），这里只挑模型真正用得上的字段拼成摘要，
避免把上下文撑爆。
"""
from __future__ import annotations

from . import net

BASE = "https://zgjtjsm.yunyunfa.cn/api"
SITE = "https://zgjtjsm.yunyunfa.cn"
DISCLAIMER = "（以上为传统命理文化娱乐参考，不构成医疗、投资、法律等任何决策建议。）"


def _post(path: str, body: dict) -> dict:
    r = net.request("POST", BASE + path, body=body, timeout=60)
    if not r["ok"]:
        return {"ok": False, "error": r["error"] or "排盘失败"}
    d = r["data"] or {}
    if d.get("code") not in (None, 200, "200", 0):
        return {"ok": False, "error": d.get("msg") or "排盘失败"}
    return {"ok": True, "data": d.get("data") or {}}


def _birth(args: dict) -> dict:
    """把模型给的出生信息规整成接口要的样子。"""
    out = {}
    for k in ("year", "month", "day", "hour", "minute"):
        v = args.get(k)
        if v in (None, ""):
            continue
        try:
            out[k] = int(v)
        except (TypeError, ValueError):
            pass
    g = args.get("gender")
    if isinstance(g, str):
        g = 1 if g.strip() in ("男", "male", "m", "1") else 0
    out["gender"] = 1 if g in (1, True) else 0
    for k in ("longitude",):
        if args.get(k) not in (None, ""):
            try:
                out[k] = float(args[k])
            except (TypeError, ValueError):
                pass
    cal = (args.get("calendar") or "solar").strip()
    if cal in ("lunar", "农历", "阴历"):
        out["calendar"] = "lunar"
        for src, dst in (("lunar_year", "lunarYear"), ("lunar_month", "lunarMonth"),
                         ("lunar_day", "lunarDay")):
            if args.get(src) not in (None, ""):
                try:
                    out[dst] = int(args[src])
                except (TypeError, ValueError):
                    pass
    elif cal in ("bazi", "四柱"):
        out["calendar"] = "bazi"
        for src, dst in (("year_gz", "yearGZ"), ("month_gz", "monthGZ"),
                         ("day_gz", "dayGZ"), ("time_gz", "timeGZ")):
            if args.get(src):
                out[dst] = str(args[src])
    return out


# ---------------------------------------------------------------- 八字
def bazi(args: dict, analysis: bool = False) -> dict:
    birth = _birth(args)
    if birth.get("calendar") != "bazi":
        missing = [k for k in ("year", "month", "day") if not birth.get(k)]
        if birth.get("calendar") == "lunar":
            missing = [k for k in ("lunarYear", "lunarMonth", "lunarDay") if not birth.get(k)]
        if missing:
            return {"ok": False, "error": "缺出生年月日：" + "、".join(missing)}
    path = "/bazi/analysis" if analysis else "/bazi/calc"
    r = _post(path, birth)
    if not r["ok"]:
        return r
    data = r["data"]
    c = data.get("chart") or data
    lines = []
    who = c.get("gender") or ("男" if birth.get("gender") == 1 else "女")
    lunar = " ".join(str(c.get("lunarText") or "").split())[:60]
    lines.append(f"公历 {c.get('solarDate','')} · 农历 {lunar} · {who} · "
                 f"生肖{c.get('shengXiao','')} · {c.get('xingZuo','')}")
    p = c.get("pillars") or {}
    for key, label in (("year", "年柱"), ("month", "月柱"), ("day", "日柱"), ("time", "时柱")):
        v = p.get(key) or {}
        if v:
            lines.append(f"{label}：{v.get('ganZhi','')}（{v.get('ganWuXing','')}{v.get('zhiWuXing','')}，"
                         f"十神 {v.get('shiShenGan','') or '日主'}，纳音 {v.get('naYin','')}，"
                         f"地势 {v.get('diShi','')}）")
    dm = c.get("dayMaster") or {}
    if dm:
        lines.append(f"日主：{dm.get('gan','')}（{dm.get('wuXing','')}，{dm.get('yinYang','')}）")
    wx = c.get("wuXing") or {}
    if wx.get("counts"):
        cnt = "、".join(f"{k}{v}" for k, v in (wx["counts"] or {}).items())
        miss = "、".join(wx.get("missing") or []) or "无"
        lines.append(f"五行：{cnt}｜缺：{miss}")
    qr = c.get("qiangRuo") or {}
    if qr:
        lines.append(f"强弱：{qr.get('level','')}" + (f"（{qr.get('tip','')}）" if qr.get("tip") else ""))
    gj = c.get("geJu") or {}
    if gj.get("name"):
        lines.append(f"格局：{gj.get('name','')}")
        if gj.get("career"):
            lines.append(f"  事业取向：{gj['career'][:220]}")
        if gj.get("rich"):
            lines.append(f"  财运提示：{gj['rich'][:220]}")
    if c.get("yunStartDesc"):
        lines.append("起运：" + str(c["yunStartDesc"]))
    cd = c.get("currentDaYun") or {}
    if cd:
        lines.append(f"当前大运：{cd.get('ganZhi','')}（{cd.get('startAge','')}–{cd.get('endAge','')} 岁，"
                     f"{cd.get('startYear','')}–{cd.get('endYear','')}，十神 {cd.get('shiShen','')}）")
    ln = [x for x in (c.get("liuNian") or []) if x.get("year")]
    cur = [x for x in ln if x.get("year") == _this_year()]
    if cur:
        x = cur[0]
        rel = "；".join(r.get("label") or r.get("type") for r in (x.get("relations") or [])[:3])
        lines.append(f"今年流年：{x.get('ganZhi','')}（{x.get('shiShen','')}，{x.get('diShi','')}）"
                     + (f"｜{rel}" if rel else ""))
    ss = c.get("shenSha") or []
    if ss:
        good = [x["name"] for x in ss if x.get("category") == "吉"][:5]
        bad = [x["name"] for x in ss if x.get("category") == "凶"][:5]
        lines.append("神煞：" + "；".join(filter(None, [
            "吉 " + "、".join(good) if good else "", "凶 " + "、".join(bad) if bad else ""])))
    sp = c.get("special") or {}
    for n in (sp.get("notes") or [])[:2]:
        lines.append(f"特殊组合：{n.get('title','')} —— {(n.get('detail') or '')[:200]}")
    if analysis:
        ai = data.get("analysis") or data.get("ai") or data.get("interpretation")
        if isinstance(ai, str) and ai.strip():
            lines.append("\nAI 解读：\n" + ai.strip()[:2500])
        elif isinstance(ai, dict):
            lines.append("\nAI 解读：\n" + str(ai)[:2000])
    text = "\n".join(lines) + "\n" + DISCLAIMER
    return {"ok": True, "text": text, "raw": c,
            "topics": [{"name": x.get("name"), "text": x.get("text")}
                       for x in (c.get("lifeTopics") or [])][:8]}


def _this_year() -> int:
    import time
    return int(time.strftime("%Y"))


# ---------------------------------------------------------------- 紫微
def ziwei(args: dict, analysis: bool = False) -> dict:
    birth = _birth(args)
    if not all(birth.get(k) for k in ("year", "month", "day")):
        return {"ok": False, "error": "缺出生年月日"}
    r = _post("/ziwei/analysis" if analysis else "/ziwei/calc", birth)
    if not r["ok"]:
        return r
    data = r["data"]
    c = data.get("chart") or data
    lines = [f"紫微斗数：{c.get('solarDate','')} · {c.get('lunarDate','')} · "
             f"{c.get('chineseDate','')} · {c.get('time','')}"]
    if c.get("fiveElementsClass"):
        lines.append("五行局：" + str(c["fiveElementsClass"]))
    if c.get("soul") or c.get("body"):
        lines.append(f"命主：{c.get('soul','')}　身主：{c.get('body','')}")
    names = {"命宫", "财帛", "官禄", "夫妻", "迁移", "福德", "疾厄"}
    for pal in (c.get("palaces") or []):
        if pal.get("name") not in names:
            continue
        majors = "、".join(
            f"{s.get('name','')}" + (f"({s.get('brightness','')})" if s.get("brightness") else "")
            for s in (pal.get("majorStars") or []))
        minors = "、".join(s.get("name", "") for s in (pal.get("minorStars") or [])[:4])
        tag = "（身宫）" if pal.get("isBodyPalace") else ""
        lines.append(f"{pal.get('name','')}{tag}：{pal.get('heavenlyStem','')}{pal.get('earthlyBranch','')}"
                     f"｜主星 {majors or '无'}｜辅星 {minors or '无'}")
    if analysis:
        ai = data.get("analysis") or data.get("ai")
        if isinstance(ai, str) and ai.strip():
            lines.append("\nAI 解读：\n" + ai.strip()[:2500])
    return {"ok": True, "text": "\n".join(lines) + "\n" + DISCLAIMER, "raw": c}


# ---------------------------------------------------------------- 六爻
def liuyao(args: dict, analysis: bool = False) -> dict:
    method = (args.get("method") or "time").strip()
    alias = {"时间": "time", "铜钱": "coins", "大衍": "dayan", "梅花": "meihua"}
    method = alias.get(method, method)
    if method not in ("time", "coins", "dayan", "meihua"):
        return {"ok": False, "error": "method 只能是 time / coins / dayan / meihua"}
    body = {"method": method}
    for k in ("year", "month", "day", "hour", "minute", "second", "upper", "lower",
              "dong", "seed"):
        if args.get(k) not in (None, ""):
            try:
                body[k] = int(args[k])
            except (TypeError, ValueError):
                pass
    if args.get("question"):
        body["question"] = str(args["question"])[:200]
    if args.get("gender") is not None:
        body["gender"] = _birth({"gender": args["gender"]})["gender"]
    r = _post("/divination/analysis" if analysis else "/divination/calc", body)
    if not r["ok"]:
        return r
    d = r["data"] or {}
    ben = d.get("ben") or {}
    bian = d.get("bian") or {}
    lines = [f"起卦方式：{d.get('method', method)}　时间：{d.get('createdAt','')}"]
    if args.get("question"):
        lines.append("所问：" + str(args["question"])[:120])
    lines.append(f"本卦：{ben.get('name','')} {ben.get('symbol','')}"
                 + (f"（{ben.get('jiXiong','')}）" if ben.get("jiXiong") else ""))
    if ben.get("guaYi"):
        lines.append("卦意：" + str(ben["guaYi"])[:240])
    if bian:
        lines.append(f"变卦：{bian.get('name','')} {bian.get('symbol','')}"
                     + (f"（{bian.get('jiXiong','')}）" if bian.get("jiXiong") else ""))
    if d.get("hu"):
        lines.append("互卦：" + str((d.get("hu") or {}).get("name", "")))
    if d.get("dongYao"):
        lines.append(f"动爻：{d.get('dongYao')}")
    if d.get("dongYaoText"):
        lines.append("动爻辞：" + str(d["dongYaoText"])[:200])
    if d.get("jiXiongReason"):
        lines.append("吉凶理由：" + str(d["jiXiongReason"])[:240])
    for f in (d.get("fenXi") or [])[:5]:
        lines.append(f"  · {f.get('category','')}：{str(f.get('content',''))[:180]}（{f.get('jiXiong','')}）")
    jd = d.get("jieDu") or {}
    if jd:
        for k, label in (("coreImage", "核心意象"), ("shiYe", "事业"), ("aiQing", "感情")):
            if jd.get(k):
                lines.append(f"{label}：{str(jd[k])[:160]}")
    if analysis:
        ai = d.get("analysis") or d.get("ai")
        if isinstance(ai, str) and ai.strip():
            lines.append("\nAI 解卦：\n" + ai.strip()[:2500])
    return {"ok": True, "text": "\n".join(lines) + "\n" + DISCLAIMER, "raw": d}


# ---------------------------------------------------------------- 灵签
def lottery(args: dict, number: int | None = None, analysis: bool = False) -> dict:
    if number:
        r = net.request("GET", f"{BASE}/lottery/{int(number)}", timeout=30)
        if not r["ok"]:
            return {"ok": False, "error": r["error"]}
        d = (r["data"] or {}).get("data") or {}
        lot = d.get("lot") or d
    else:
        body = {}
        if args.get("question"):
            body["question"] = str(args["question"])[:200]
        seed = args.get("seed")
        if seed not in (None, ""):
            try:
                body["seed"] = int(seed)
            except (TypeError, ValueError):
                pass
        r = _post("/lottery/draw", body)
        if not r["ok"]:
            return r
        lot = (r["data"] or {}).get("lot") or r["data"]
    lines = [f"观音灵签 第 {lot.get('number','')} 签 · {lot.get('level','')}"]
    if lot.get("story"):
        lines.append("典故：" + str(lot["story"]))
    poem = lot.get("poem") or []
    if poem:
        lines.append("签诗：" + "／".join(str(x) for x in poem))
    if lot.get("interpretation"):
        lines.append("解签：" + str(lot["interpretation"])[:600])
    if lot.get("category"):
        lines.append("所问类别：" + str(lot["category"]))
    if analysis and lot.get("number"):
        r2 = _post("/lottery/analysis", {"number": lot["number"],
                                         "question": str(args.get("question") or "")[:200]})
        if r2.get("ok"):
            ai = (r2["data"] or {}).get("analysis") or (r2["data"] or {}).get("ai")
            if isinstance(ai, str) and ai.strip():
                lines.append("\nAI 解签：\n" + ai.strip()[:2000])
    return {"ok": True, "text": "\n".join(lines) + "\n" + DISCLAIMER, "raw": lot}


# ---------------------------------------------------------------- 解梦
def dream(q: str = "", entry_id: str = "") -> dict:
    if entry_id:
        r = net.request("GET", f"{BASE}/dream/{entry_id}", timeout=30)
        if not r["ok"]:
            return {"ok": False, "error": r["error"]}
        items = [(r["data"] or {}).get("data") or {}]
        items = [items[0].get("item") or items[0]]
    else:
        if not (q or "").strip():
            return {"ok": False, "error": "q 必填（梦里的关键事物，如 蛇 / 掉牙 / 水）"}
        r = net.request("GET", f"{BASE}/dream/search", params={"q": q.strip()}, timeout=30)
        if not r["ok"]:
            return {"ok": False, "error": r["error"]}
        items = ((r["data"] or {}).get("data") or {}).get("items") or []
    if not items:
        return {"ok": False, "error": f"没有找到「{q}」的解梦词条"}
    lines = []
    for it in items[:5]:
        lines.append(f"梦见{it.get('title','').replace('梦见','')}（{it.get('category','')}·{it.get('level','')}）")
        if it.get("symbol"):
            lines.append("  象征：" + str(it["symbol"])[:120])
        if it.get("traditional"):
            lines.append("  传统解：" + str(it["traditional"])[:400])
        if it.get("psychology"):
            lines.append("  心理学：" + str(it["psychology"])[:300])
    return {"ok": True, "text": "\n".join(lines) + "\n" + DISCLAIMER, "raw": items}


def self_check() -> dict:
    r = net.request("GET", f"{BASE}/health", timeout=15)
    if not r["ok"]:
        return {"ok": False, "error": r["error"] or "接口不通"}
    d = (r["data"] or {}).get("data") or {}
    return {"ok": True, "detail": f"接口正常（{d.get('service','')} {d.get('time','')}）"}
