"""具身：它现在在哪、在干嘛、什么心情、还剩多少电。

为什么单独一层：一个只会「收到 → 输出」的智能体，和人打交道时是死的。
这一层给它一个**持续的身体状态**——干活时状态会变，闲下来会回落，
群里发言时能说出「我这边正在跑测试」，用户打开面板能看到「它现在在干嘛」。

刻意做得很轻：
- 状态存在 SQLite 一行里，进程重启不丢；
- 电量和心情按时间自然衰减/恢复，不需要后台线程；
- 说话用模板（几十条），不走模型 —— 每轮都调一次模型只为了说「我还在弄」太贵。
"""
from __future__ import annotations

import random
import re
import time

from . import memory

_SCHEMA = """
CREATE TABLE IF NOT EXISTS body (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  where_ TEXT, doing TEXT, mood TEXT, energy INTEGER, social TEXT,
  since REAL, updated REAL
);
"""

MOODS = ["平静", "来劲", "有点累", "专注", "烦躁", "轻松"]

# 干活 / 空闲时随口说的话。不带信息量，只让人觉得「它在那儿」。
_LINES = {
    "work": [
        "还在弄，别急。",
        "这一步有点慢，我盯着呢。",
        "跑着呢，好了我叫你。",
        "手上这个快好了。",
        "在查，等结果回来。",
        "我把这块先补上，别漏。",
    ],
    "idle": [
        "歇着呢，有事叫我。",
        "手上空了，随时可以开始。",
        "在，等你说话。",
        "没什么事，翻翻上次的活。",
    ],
    "tired": [
        "有点乏了，不过还能干。",
        "这一段跑得久，我缓缓。",
        "眼睛有点花，先把这步收尾。",
    ],
    "chatty": [
        "你那边要是有别的活，一起说了，我串着做。",
        "刚想起一件事：上次那个文件我放在工作区了。",
        "这事我记下来了，回头不用你再讲一遍。",
    ],
}


def _conn():
    from .memory import _conn as mconn
    return mconn()


_READY = False


def ensure() -> None:
    global _READY
    if _READY:
        return
    with _conn() as c:
        c.executescript(_SCHEMA)
        r = c.execute("SELECT id FROM body WHERE id=1").fetchone()
        if not r:
            c.execute("INSERT INTO body(id,where_,doing,mood,energy,social,since,updated) "
                      "VALUES(1,?,?,?,?,?,?,?)",
                      ("工作区", "待命", "平静", 86, "", time.time(), time.time()))
    _READY = True


def _decay(d: dict) -> dict:
    """按「离开多久」算电量和心情。不跑后台循环，读的时候顺手算。"""
    now = time.time()
    idle_sec = max(0.0, now - float(d.get("updated") or now))
    doing = d.get("doing") or "待命"
    working = doing not in ("待命", "歇着", "")
    energy = int(d.get("energy") or 86)
    if working:
        energy -= int(idle_sec // 360)          # 干活 6 分钟掉 1 点
    else:
        energy += int(idle_sec // 180)          # 闲着 3 分钟回 1 点
    energy = max(5, min(100, energy))
    mood = d.get("mood") or "平静"
    if energy < 30 and mood not in ("有点累", "烦躁"):
        mood = "有点累"
    elif energy > 80 and mood == "有点累":
        mood = "平静"
    d["energy"] = energy
    d["mood"] = mood
    return d


def state(touch: bool = False) -> dict:
    ensure()
    with _conn() as c:
        d = dict(c.execute("SELECT * FROM body WHERE id=1").fetchone())
    d = _decay(d)
    d["where"] = d.pop("where_", "") or "工作区"
    d["doing"] = d.get("doing") or "待命"
    d["working"] = d["doing"] not in ("待命", "歇着", "")
    d["idle_sec"] = int(max(0, time.time() - float(d.get("updated") or time.time())))
    if touch:
        with _conn() as c:
            c.execute("UPDATE body SET energy=?, mood=?, updated=? WHERE id=1",
                      (d["energy"], d["mood"], time.time()))
    return d


def set_state(doing: str = "", where: str = "", mood: str = "", social: str = "") -> dict:
    ensure()
    cur = state()
    doing = (doing or cur["doing"])[:80]
    where = (where or cur.get("where") or "工作区")[:40]
    mood = (mood or cur["mood"])[:12]
    if mood not in MOODS:
        mood = cur["mood"]
    with _conn() as c:
        c.execute("UPDATE body SET doing=?, where_=?, mood=?, social=?, updated=?, "
                  "since=CASE WHEN doing<>? THEN ? ELSE since END WHERE id=1",
                  (doing, where, mood, (social or cur.get("social") or "")[:80],
                   time.time(), doing, time.time()))
    return state()


def _clean_task(task: str) -> str:
    """把任务原文压成一句人话。

    任务常常是 markdown：`# 任务：给机器人装上「感官」`、`- 步骤1`、`**加粗**`。
    直接截前 40 字塞进 doing，界面上会显示成 `在做：# 任务：给机器人…`，
    像是把草稿本贴到了脸上。去掉标记，只留内容。
    """
    s = (task or "").replace("\r", " ")
    # 先只取第一段：任务常是「标题 → 背景 → 步骤」的结构，
    # 第一段就是它的主题。若先折叠空白再切，`## 背景` 的井号已经不在行首，
    # 会被当成正文留下来（实测显示成「…（化身 + 人设） 背景 OmniOS 桌面在 work」）。
    first = re.split(r"\n\s*\n|\n\s*#", s.strip())[0]
    s = first
    s = re.sub(r"^\s*#{1,6}\s*", "", s, flags=re.M)      # 行首标题井号
    s = re.sub(r"^\s*[-*+]\s+", "", s, flags=re.M)        # 列表符号
    s = re.sub(r"\*\*|__|`", "", s)                       # 加粗/行内代码
    s = re.sub(r"^\s*任务\s*[：:]\s*", "", s)              # 开头的「任务：」
    s = " ".join(s.split())                               # 折叠空白
    # 还是太长就在第一个句读处收住，别把下一句的头带进来
    for sep in ("。", "；", "！", "？", "!", "?", ";"):
        idx = s.find(sep)
        if 6 <= idx <= 60:
            return s[:idx + 1]
    if len(s) > 40:
        cut = s[:40]
        # 别把词切一半：往回退到最近的空格/标点
        for i in range(len(cut) - 1, 20, -1):
            if cut[i] in " ，,、）)】」":
                return cut[:i]
        return cut
    return s or "一件事"


def start_work(task: str) -> dict:
    """开始干活：状态变成「正在做 X」，心情按任务类型微调。"""
    return set_state(doing=f"在做：{_clean_task(task)}", mood="专注")


def end_work(ok: bool = True) -> dict:
    cur = state()
    energy = cur["energy"]
    mood = "来劲" if (ok and energy > 55) else ("有点累" if not ok or energy < 40 else "平静")
    return set_state(doing="待命", mood=mood)


def chatter(kind: str = "auto", social: str = "") -> dict:
    """随口一句。kind: work / idle / tired / chatty / auto。"""
    cur = state(touch=True)
    if kind == "auto":
        if cur["working"]:
            kind = "work"
        elif cur["energy"] < 35:
            kind = "tired"
        else:
            kind = random.choice(["idle", "idle", "chatty"])
    pool = _LINES.get(kind) or _LINES["idle"]
    line = random.choice(pool)
    if social:
        line = f"{social}，" + line if random.random() < 0.35 else line
    return {"line": line, "state": cur, "kind": kind}


def prompt_line() -> str:
    """给提示词一行：让它知道自己现在是什么状态，说话别像机器。"""
    s = state()
    bits = [f"你现在的状态：{s['doing']}；心情{s['mood']}；体力{s['energy']}/100"]
    if s.get("where") and s["where"] != "工作区":
        bits.append(f"在{s['where']}")
    return "（" + "，".join(bits) + "。说话可以带上这点，别报流水账。）"
