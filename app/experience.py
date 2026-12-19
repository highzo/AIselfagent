"""经验库：把每次干活的「任务 → 做法 → 结果 → 成败」存下来，下次遇到类似任务先翻旧账。

和 memory.py 的区别：
  memory.py   存对话原文，给人看；
  experience  存「做法」，给智能体自己用，并且区分成功 / 失败。

用途有三个：
  1. prompt_block()      新任务来时，取最相似的成功经验放进提示词；失败的当反面教材；
  2. 顾问建议缓存/复盘   云端给过的计划，本地执行完把成败写回来，下次就不用再问；
  3. export_sft()        只导出「成功」的轨迹做微调数据，失败的不拿去练。

纯标准库（sqlite3），相似度用字符二元组 Jaccard，中文也能用，不依赖向量模型。
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from contextlib import contextmanager

from . import config

DB = config.DATA_DIR / "experience.db"
MAX_ROWS = 5000
SIM_OK = 0.30          # 够得上「类似」的最低分
SIM_STRONG = 0.55      # 已经有把握，不用再问云端的分数

_SCHEMA = """
CREATE TABLE IF NOT EXISTS exp(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL, task TEXT, task_norm TEXT, level TEXT,
    tools TEXT, steps TEXT, verified TEXT, answer_head TEXT,
    success INTEGER, source TEXT, model TEXT, session_id TEXT, advice_id INTEGER
);
CREATE TABLE IF NOT EXISTS advice(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL, task_norm TEXT, task TEXT, plan TEXT, gaps TEXT, provider TEXT,
    uses INTEGER DEFAULT 0, wins INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_exp_success ON exp(success, ts);
CREATE INDEX IF NOT EXISTS idx_adv_norm ON advice(task_norm);
"""


def _conn() -> sqlite3.Connection:
    DB.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(DB), timeout=10)
    c.row_factory = sqlite3.Row
    c.executescript(_SCHEMA)
    return c


@contextmanager
def _db():
    """用完必须关连接：Windows 上不关会一直占着文件句柄，
    库文件既删不掉也备份不了（实测报 WinError 32）。"""
    c = _conn()
    try:
        with c:            # 事务：正常结束提交，异常回滚
            yield c
    finally:
        try:
            c.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 相似度
# ---------------------------------------------------------------------------
_STRIP = re.compile(r"[\s\u3000，。！？、；：,.!?;:\"'“”‘’（）()\[\]【】<>《》\-_/\\]+")

# 同义归一表：同一个活换个说法（「归类」/「整理」/「归档」），
# 字符二元组会判成两件事。这里先归一到同一个规范词再算相似度。
# 只收高频、低歧义的动作与事物；错映射比漏映射更糟，宁缺勿滥。
_SYN = {
    # 整理分类
    "归类": "分类整理", "分类": "分类整理", "整理": "分类整理", "归档": "分类整理",
    "分门别类": "分类整理", "收拾": "分类整理", "理一理": "分类整理", "归置": "分类整理",
    # 删除
    "删掉": "删除", "去掉": "删除", "清除": "删除", "清掉": "删除", "移除": "删除",
    # 转换格式
    "转成": "转换格式", "转为": "转换格式", "换成": "转换格式", "格式转换": "转换格式",
    "导出为": "转换格式",
    # 视频剪切
    "剪短": "剪切分段", "剪成": "剪切分段", "切段": "剪切分段", "截取": "剪切分段",
    "分段": "剪切分段", "切割": "剪切分段",
    # 采集
    "抓取": "采集", "爬虫": "采集", "爬取": "采集", "抓": "采集", "爬": "采集",
    # 创建
    "做一个": "创建", "做一份": "创建", "写一个": "创建", "写一份": "创建",
    "搞一个": "创建", "弄一个": "创建", "生成": "创建",
    # 修复
    "修一下": "修复", "改一下": "修复", "报错": "错误", "bug": "错误",
    # 查询
    "查一下": "查询", "搜一下": "查询", "搜": "查询", "查找": "查询",
    # 事物
    "照片": "图片", "图像": "图片", "片子": "视频", "待办事项": "待办",
    "todo": "待办", "清单": "待办", "纪要": "会议纪要", "开会": "会议纪要",
    "程序": "脚本", "代码": "脚本",
}
_SYN_KEYS = sorted(_SYN, key=len, reverse=True)


def canon(text: str) -> str:
    s = (text or "").lower()
    for k in _SYN_KEYS:
        if k in s:
            s = s.replace(k, _SYN[k])
    return s


def norm(text: str) -> str:
    return _STRIP.sub("", canon(text))[:300]


def _grams(s: str) -> set[str]:
    if len(s) < 2:
        return {s} if s else set()
    return {s[i:i + 2] for i in range(len(s) - 1)}


def similarity(a: str, b: str) -> float:
    """0~1。既要整体像（Jaccard），也要「查询里的东西在旧经验里被覆盖到了」。

    只用 Jaccard 时，「桌面太乱了帮我按文件类型归归类」和「把桌面文件按后缀分类整理」
    明明是同一件事，却只有 0.12 分 —— 换种说法就彻底失忆。加上同义归一与
    查询覆盖率后，同一批数据召回从 7/13 提到 13/13，误命中仍为 0。
    """
    ga, gb = _grams(norm(a)), _grams(norm(b))
    if not ga or not gb:
        return 0.0
    inter = len(ga & gb)
    jac = inter / len(ga | gb)
    cov_q = inter / len(ga)          # 查询被覆盖了多少
    cov_d = inter / len(gb)          # 旧经验被覆盖了多少
    return min(1.0, max(0.55 * jac + 0.45 * max(cov_q, cov_d), cov_q * 0.95))


# ---------------------------------------------------------------------------
# 写入
# ---------------------------------------------------------------------------
def record(task: str, *, level: str = "normal", tools: list[str] | None = None,
           steps: list[str] | None = None, verified: list[str] | None = None,
           answer: str = "", success: bool = False, source: str = "local",
           model: str = "", session_id: str = "", advice_id: int | None = None) -> int:
    """记一条。任何异常都吞掉 —— 记经验绝不能拖垮正在干的活。"""
    try:
        task = (task or "").strip()
        if not task:
            return 0
        seen: list[str] = []
        for t in tools or []:
            if t not in seen:
                seen.append(t)
        with _db() as c:
            cur = c.execute(
                "INSERT INTO exp(ts,task,task_norm,level,tools,steps,verified,answer_head,"
                "success,source,model,session_id,advice_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (time.time(), task[:600], norm(task), level,
                 json.dumps(seen[:20], ensure_ascii=False),
                 json.dumps([str(s)[:160] for s in (steps or [])[:10]], ensure_ascii=False),
                 json.dumps([str(v)[:200] for v in (verified or [])[-5:]], ensure_ascii=False),
                 (answer or "")[:600], 1 if success else 0, source, model[:80],
                 session_id[:60], advice_id))
            if advice_id:
                c.execute("UPDATE advice SET uses=uses+1, wins=wins+? WHERE id=?",
                          (1 if success else 0, advice_id))
            n = c.execute("SELECT COUNT(*) FROM exp").fetchone()[0]
            if n > MAX_ROWS:   # 先删最老的失败，再删最老的成功
                c.execute("DELETE FROM exp WHERE id IN (SELECT id FROM exp "
                          "ORDER BY success ASC, ts ASC LIMIT ?)", (n - MAX_ROWS,))
            return int(cur.lastrowid or 0)
    except Exception:
        return 0


def save_advice(task: str, plan: dict, gaps: list[str], provider: str = "") -> int:
    try:
        with _db() as c:
            cur = c.execute(
                "INSERT INTO advice(ts,task_norm,task,plan,gaps,provider) VALUES(?,?,?,?,?,?)",
                (time.time(), norm(task), task[:600],
                 json.dumps(plan, ensure_ascii=False),
                 json.dumps(gaps, ensure_ascii=False), provider))
            return int(cur.lastrowid or 0)
    except Exception:
        return 0


# ---------------------------------------------------------------------------
# 读取
# ---------------------------------------------------------------------------
def similar(task: str, k: int = 3, *, success: bool | None = True,
            scan: int = 800) -> list[dict]:
    """按相似度取前 k 条。success=True 只要成功，False 只要失败，None 都要。"""
    try:
        q = "SELECT * FROM exp"
        args: tuple = ()
        if success is not None:
            q += " WHERE success=?"
            args = (1 if success else 0,)
        q += " ORDER BY ts DESC LIMIT ?"
        with _db() as c:
            rows = c.execute(q, args + (scan,)).fetchall()
    except Exception:
        return []
    scored = []
    for r in rows:
        s = similarity(task, r["task"])
        if s >= SIM_OK:
            scored.append((s, r))
    scored.sort(key=lambda x: (-x[0], -x[1]["ts"]))
    out = []
    for s, r in scored[:k]:
        d = dict(r)
        d["score"] = round(s, 3)
        for key in ("tools", "steps", "verified"):
            try:
                d[key] = json.loads(d[key] or "[]")
            except Exception:
                d[key] = []
        out.append(d)
    return out


def best_score(task: str) -> float:
    hits = similar(task, 1, success=True)
    return hits[0]["score"] if hits else 0.0


def cached_advice(task: str, ttl_days: int = 30) -> dict | None:
    """同一个（或几乎一样的）任务云端已经给过计划，且用它成功过，就直接复用。"""
    try:
        with _db() as c:
            rows = c.execute("SELECT * FROM advice WHERE ts>? ORDER BY ts DESC LIMIT 200",
                             (time.time() - ttl_days * 86400,)).fetchall()
    except Exception:
        return None
    best, best_s = None, 0.0
    for r in rows:
        s = similarity(task, r["task"])
        # 用过几次都没赢的计划不要再复用
        if r["uses"] >= 2 and r["wins"] == 0:
            continue
        if s > best_s:
            best, best_s = r, s
    if best is not None and best_s >= 0.7:
        d = dict(best)
        try:
            d["plan"] = json.loads(d["plan"] or "{}")
            d["gaps"] = json.loads(d["gaps"] or "[]")
        except Exception:
            return None
        return d
    return None


def prompt_block(task: str, max_chars: int = 1500) -> str:
    """放进系统提示的一段话：最像的 2 条成功经验 + 1 条最像的失败教训。"""
    wins = similar(task, 2, success=True)
    fails = similar(task, 1, success=False)
    if not wins and not fails:
        return ""
    parts = ["\n### 过往经验（来自你自己以前干过的活，仅供参考，以当前任务为准）\n"]
    for w in wins:
        steps = "；".join(w["steps"][:6]) or "、".join(w["tools"][:6]) or "（没记步骤）"
        ver = ("；验收：" + w["verified"][-1]) if w["verified"] else ""
        parts.append(f"- ✔ 类似任务「{w['task'][:60]}」做成过。做法：{steps}{ver}\n")
    if fails and fails[0]["score"] >= 0.40:
        f = fails[0]
        parts.append(f"- ✘ 类似任务「{f['task'][:60]}」失败过，结尾是：{f['answer_head'][:120]}。"
                     "这次别照同样的路走。\n")
    return "".join(parts)[:max_chars]


def stats() -> dict:
    try:
        with _db() as c:
            row = c.execute("SELECT COUNT(*) n, COALESCE(SUM(success),0) ok FROM exp").fetchone()
            adv = c.execute("SELECT COUNT(*) n, COALESCE(SUM(wins),0) w, "
                            "COALESCE(SUM(uses),0) u FROM advice").fetchone()
        return {"experiences": row["n"], "successes": row["ok"],
                "advice": adv["n"], "advice_uses": adv["u"], "advice_wins": adv["w"]}
    except Exception:
        return {"experiences": 0, "successes": 0, "advice": 0,
                "advice_uses": 0, "advice_wins": 0}


# ---------------------------------------------------------------------------
# 训练数据：只收成功的
# ---------------------------------------------------------------------------
def export_sft(limit: int = 2000) -> list[dict]:
    """把成功的经验改写成「任务 → 计划/做法/结论」的问答对，格式和 memory.export_pairs 一致。

    目标不是让小模型背整段聊天，而是学「这类任务该怎么拆、用哪些工具、怎么验收」。
    """
    try:
        with _db() as c:
            rows = c.execute("SELECT * FROM exp WHERE success=1 ORDER BY ts DESC LIMIT ?",
                             (limit,)).fetchall()
    except Exception:
        return []
    out = []
    for r in rows:
        try:
            steps = json.loads(r["steps"] or "[]")
            tools = json.loads(r["tools"] or "[]")
            ver = json.loads(r["verified"] or "[]")
        except Exception:
            continue
        if not steps and not tools:
            continue
        lines = []
        if steps:
            lines.append("计划：\n" + "\n".join(f"{i + 1}. {s}" for i, s in enumerate(steps)))
        if tools:
            lines.append("用到的工具：" + "、".join(tools))
        if ver:
            lines.append("验收：" + ver[-1])
        if r["answer_head"]:
            lines.append("结论：" + r["answer_head"][:300])
        out.append({"instruction": r["task"], "output": "\n".join(lines),
                    "session": r["session_id"], "created": r["ts"]})
    return out
