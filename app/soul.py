"""人格（soul）：它是谁、记得什么、是个什么人、替谁说话。

这一块和「长期记忆 notes」不是一回事：
- notes 是**干活的经验**（怎么装依赖、这个接口要带什么头）；
- soul 是**这个人的事**（谁、什么时候、什么事、当时什么感觉、能给谁看）。

四张表：
  soul_id     只有一行：名字、用户叫什么、性格自述、说话方式、价值观、密码
  soul_mem    记得的事。每条都带 topic（类别）和 who（谁可以知道）
  soul_trait  48 项性格分（1~100），没设过的不占位置
  soul_log    自我进化日志：它自己做过什么、学到什么
  soul_reply  替我回的草稿（只存草稿，从不自动外发）

隐私是靠 `who` 白名单做的：一条记忆只有列了某个身份，那个身份问起才拿得到。
`draft_reply` 里调 `recall(viewer=对方身份)`，所以「替你跟同事说话」拿不到你只给自己看的那部分。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time

from . import config, memory, providers

# --------------------------------------------------------------- 常量表
SCOPES = [
    ("self", "只有我自己"),
    ("partner", "伴侣"),
    ("family", "家人"),
    ("friend", "朋友"),
    ("colleague", "同事"),
    ("stranger", "陌生人"),
]
SCOPE_LABEL = dict(SCOPES)

# 类别 = 一条记忆**默认给谁看**。用户不用每次想权限，选类别就带上了。
TOPICS = [
    ("daily", "日常生活", ["stranger"]),
    ("work", "工作", ["colleague"]),
    ("travel", "旅游出行", ["stranger"]),
    ("fun", "玩乐", ["friend"]),
    ("milestone", "人生大事", ["family"]),
    ("private", "私事", ["self"]),
    ("intimate", "亲密关系", ["partner"]),
]
TOPIC_LABEL = {k: v for k, v, _ in TOPICS}
TOPIC_WHO = {k: w for k, _, w in TOPICS}

KINDS = [("thing", "一件事"), ("person", "一个人"), ("pref", "我的喜好"),
         ("plan", "打算"), ("line", "我的底线")]

TRAIT_GROUPS = [
    ("being", "品性底色"), ("mind", "脑子与本事"), ("mood", "情绪与胆量"),
    ("social", "怎么和人处"), ("charm", "情调"), ("edge", "心术与狠劲"),
    ("style", "做派与野心"), ("order", "规矩与三观"),
]
# (key, 组, 名称, 低分的样子, 高分的样子)
TRAITS: list[tuple[str, str, str, str, str]] = [
    ("kind", "being", "善良", "冷一点，先想自己", "见不得别人难受"),
    ("honest", "being", "诚实", "会绕，会说场面话", "宁可难听也不骗人"),
    ("brave", "being", "勇敢", "先躲，怕惹事", "该顶的时候顶上去"),
    ("restrained", "being", "克制", "想要就要", "忍得住，不轻易上头"),
    ("grit", "being", "韧性", "一挫就散", "摔了还能爬起来"),
    ("duty", "being", "责任感", "事不关己", "答应了就扛到底"),
    ("learn", "mind", "学习力", "学得慢，得有人带", "上手快，自己找路"),
    ("judge", "mind", "判断力", "容易被带偏", "一眼看出轻重"),
    ("create", "mind", "创造力", "按老办法来", "总能想出别的招"),
    ("focus", "mind", "专注", "坐不住", "一钻能钻一天"),
    ("craft", "mind", "手上有活", "只会说不会做", "动手就成"),
    ("vision", "mind", "见识", "只看眼前", "见过世面，知道外面什么样"),
    ("stable", "mood", "情绪稳定", "起伏大", "泰山崩于前不改色"),
    ("temper", "mood", "脾气", "温和", "一点就着"),
    ("anxious", "mood", "焦虑", "心大", "总在担心出事"),
    ("nerve", "mood", "胆量", "怂", "敢赌一把"),
    ("optimist", "mood", "乐观", "先想最坏", "总觉得会好"),
    ("patience", "mood", "耐心", "急，要立刻见效", "能等，知道事情要时间"),
    ("tact", "social", "会来事", "直来直去", "知道什么话什么时候说"),
    ("empathy", "social", "共情", "不太在意别人感受", "能感到别人的难"),
    ("boundary", "social", "边界感", "容易越界或被人越界", "分寸清楚"),
    ("humor", "social", "幽默", "闷", "一句话把人逗笑"),
    ("lead", "social", "领导欲", "愿意跟着走", "习惯拍板"),
    ("compete", "social", "好胜", "不太争", "非要赢"),
    ("taste", "charm", "审美", "能看就行", "挑得很，讲究"),
    ("romance", "charm", "浪漫", "不会表达", "记得住小日子"),
    ("flirty", "charm", "暧昧", "界限清楚", "会撩，会留白"),
    ("mystery", "charm", "神秘感", "什么都往外说", "话留三分"),
    ("possess", "charm", "占有欲", "来去自由", "是我的就不许碰"),
    ("desire", "charm", "欲望", "淡", "盛，想要的多"),
    ("guile", "edge", "心机", "心里怎么想脸上怎么写", "想得深，不轻易露"),
    ("hard", "edge", "狠劲", "下不去手", "该断就断"),
    ("scheme", "edge", "算计", "不爱算", "每一步都算过"),
    ("revenge", "edge", "记仇", "过了就算了", "记着，等机会"),
    ("control", "edge", "控制欲", "放手", "什么都要抓在手里"),
    ("risk", "edge", "冒险", "稳字当头", "敢押上身家"),
    ("ambition", "style", "野心", "安稳就好", "要往上走"),
    ("dignity", "style", "体面", "不太在意", "场面必须撑住"),
    ("refine", "style", "讲究", "凑合", "细节不能将就"),
    ("exec", "style", "执行力", "拖着", "说干就干"),
    ("direct", "style", "说话直接", "绕一圈", "开门见山"),
    ("punctual", "style", "守时", "差不多就行", "说几点就几点"),
    ("rule", "order", "规矩", "灵活变通", "一板一眼"),
    ("discipline", "order", "纪律", "随心", "说到做到"),
    ("bottom", "order", "底线", "能松就松", "有些事死也不做"),
    ("faith", "order", "信仰", "只信自己", "心里有个更高的东西"),
    ("money", "order", "金钱观", "该花就花", "看得重，算得清"),
    ("family", "order", "家庭观", "各过各的", "家是第一位"),
]
TRAIT_BY_KEY = {t[0]: t for t in TRAITS}

DEFAULT_NAME = "AIselfagent"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS soul_id (
  id INTEGER PRIMARY KEY CHECK (id = 1),
  name TEXT, user_name TEXT, persona TEXT, tone TEXT, vals TEXT,
  pass_hash TEXT, created REAL, evolved REAL, turns INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS soul_mem (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT, topic TEXT, what TEXT, feel TEXT, who TEXT, at TEXT,
  src TEXT, pinned INTEGER DEFAULT 0, created REAL
);
CREATE TABLE IF NOT EXISTS soul_trait (
  key TEXT PRIMARY KEY, value INTEGER, note TEXT, updated REAL
);
CREATE TABLE IF NOT EXISTS soul_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at REAL, kind TEXT, text TEXT, sid TEXT
);
CREATE TABLE IF NOT EXISTS soul_reply (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at REAL, to_who TEXT, channel TEXT, incoming TEXT, draft TEXT,
  note TEXT, sent INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_soul_mem ON soul_mem(created);
"""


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
    _READY = True


# ------------------------------------------------------------------ 身份
def _row(c) -> dict:
    r = c.execute("SELECT * FROM soul_id WHERE id=1").fetchone()
    if r:
        return dict(r)
    s = config.load_settings()
    name = (s.get("ai_name") or DEFAULT_NAME).strip()[:24] or DEFAULT_NAME
    c.execute("INSERT INTO soul_id(id,name,user_name,persona,tone,vals,created,evolved,turns) "
              "VALUES(1,?,?,?,?,?,?,?,0)",
              (name, "", "", "", "", time.time(), time.time()))
    r = c.execute("SELECT * FROM soul_id WHERE id=1").fetchone()
    return dict(r)


def identity() -> dict:
    ensure()
    with _conn() as c:
        d = _row(c)
    d.pop("pass_hash", None)
    d["values"] = d.pop("vals", "") or ""      # 列名不能用 values（SQL 关键字）
    d["locked"] = bool(_pass_hash())
    d["name"] = d.get("name") or DEFAULT_NAME
    return d


def locked() -> bool:
    return bool(_pass_hash())


def _pass_hash() -> str:
    try:
        with _conn() as c:
            r = c.execute("SELECT pass_hash FROM soul_id WHERE id=1").fetchone()
        return (r["pass_hash"] or "") if r else ""
    except Exception:
        return ""


def _hash(pw: str) -> str:
    salt = (config.get_workspace().name or "soul").encode()
    return hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt, 120000).hex()


def set_pass(pw: str) -> dict:
    ensure()
    h = _hash(pw) if pw else ""
    with _conn() as c:
        _row(c)
        c.execute("UPDATE soul_id SET pass_hash=? WHERE id=1", (h,))
    log_add("lock", "设了专用密码" if h else "取消了专用密码")
    return {"locked": bool(h)}


def check_pass(pw: str) -> bool:
    h = _pass_hash()
    if not h:
        return True
    return _hash(pw or "") == h


def rename(name: str) -> dict:
    name = re.sub(r"\s+", " ", (name or "").strip())[:24]
    if not name:
        raise ValueError("名字不能为空")
    ensure()
    with _conn() as c:
        old = _row(c)["name"] or DEFAULT_NAME
        c.execute("UPDATE soul_id SET name=?, evolved=? WHERE id=1", (name, time.time()))
    # 这个名字同时是设置里的 ai_name：训练产物的署名、模型自称都跟着它
    config.update_settings({"ai_name": name})
    log_add("rename", f"我把名字从「{old}」改成了「{name}」")
    return identity()


def update_identity(patch: dict) -> dict:
    ensure()
    sets, args = [], []
    cols = {"user_name": "user_name", "persona": "persona",
            "tone": "tone", "values": "vals"}
    for k, col in cols.items():
        if patch.get(k) is not None:
            sets.append(f"{col}=?")
            args.append(str(patch[k]).strip()[:2000])
    if not sets:
        return identity()
    with _conn() as c:
        _row(c)
        c.execute(f"UPDATE soul_id SET {', '.join(sets)}, evolved=? WHERE id=1", (*args, time.time()))
    return identity()


# ------------------------------------------------------------------ 记忆
def _clean_who(who, topic: str) -> list[str]:
    if who is None:
        return list(TOPIC_WHO.get(topic, ["self"]))
    if isinstance(who, str):
        who = [w for w in re.split(r"[,，\s]+", who) if w]
    out = [w for w in (who or []) if w in SCOPE_LABEL]
    return out or ["self"]


def memory_add(what: str, topic: str = "daily", feel: str = "", who=None,
               kind: str = "thing", at: str = "", src: str = "user",
               pinned: int = 0) -> dict:
    what = (what or "").strip()[:2000]
    if not what:
        raise ValueError("要记什么？内容是空的")
    topic = topic if topic in TOPIC_LABEL else "daily"
    ensure()
    now = time.time()
    with _conn() as c:
        cur = c.execute(
            "INSERT INTO soul_mem(kind,topic,what,feel,who,at,src,pinned,created) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (kind if kind in dict(KINDS) else "thing", topic, what, feel[:600],
             json.dumps(_clean_who(who, topic), ensure_ascii=False),
             (at or time.strftime("%Y-%m-%d", time.localtime(now)))[:20],
             src, 1 if pinned else 0, now))
        mid = cur.lastrowid
    if src == "chat":
        log_add("mem", f"我从对话里记住了一件事：{what[:60]}")
    with _conn() as c:
        row = c.execute("SELECT * FROM soul_mem WHERE id=?", (mid,)).fetchone()
    return _mem_row(row)


def _mem_row(r) -> dict:
    d = dict(r)
    try:
        d["who"] = json.loads(d.get("who") or "[]")
    except Exception:
        d["who"] = []
    d["topic_label"] = TOPIC_LABEL.get(d.get("topic") or "", "未分类")
    d["who_labels"] = [SCOPE_LABEL.get(w, w) for w in d["who"]]
    return d


def memory_list(topic: str = "", viewer: str = "self", limit: int = 200) -> list[dict]:
    ensure()
    with _conn() as c:
        if topic:
            rows = c.execute("SELECT * FROM soul_mem WHERE topic=? ORDER BY pinned DESC, created DESC "
                             "LIMIT ?", (topic, limit)).fetchall()
        else:
            rows = c.execute("SELECT * FROM soul_mem ORDER BY pinned DESC, created DESC LIMIT ?",
                             (limit,)).fetchall()
    out = [_mem_row(r) for r in rows]
    if viewer and viewer != "self":
        out = [m for m in out if viewer in m["who"]]
    return out


def memory_delete(mid: int) -> None:
    with _conn() as c:
        c.execute("DELETE FROM soul_mem WHERE id=?", (mid,))


def _tokens(s: str) -> set[str]:
    s = (s or "").lower()
    words = set(re.findall(r"[a-z0-9_./-]{2,}", s))
    han = re.sub(r"[^\u4e00-\u9fff]", " ", s)
    for chunk in han.split():
        for i in range(len(chunk) - 1):
            words.add(chunk[i:i + 2])
    return words


def recall(query: str = "", topic: str = "", viewer: str = "self",
           limit: int = 8) -> list[dict]:
    """按相关度取几条。没有 query 就按时间倒序 —— 不依赖模型，任何模型都能用。"""
    ensure()
    rows = memory_list(topic=topic, viewer=viewer, limit=400)
    if not query.strip():
        return rows[:limit]
    q = _tokens(query)
    now = time.time()
    scored = []
    for m in rows:
        text = f"{m.get('what','')} {m.get('feel','')} {m.get('topic_label','')}"
        hit = len(q & _tokens(text))
        if not hit:
            continue
        age_days = max(0.0, (now - (m.get("created") or now)) / 86400)
        score = hit * 3 + (2 if m.get("pinned") else 0) + max(0.0, 3 - age_days / 30)
        scored.append((score, m))
    scored.sort(key=lambda x: -x[0])
    return [m for _, m in scored[:limit]]


# ------------------------------------------------------------------ 性格分
def traits(only_set: bool = False) -> list[dict]:
    ensure()
    with _conn() as c:
        rows = {r["key"]: dict(r) for r in c.execute("SELECT * FROM soul_trait").fetchall()}
    out = []
    for key, group, label, lo, hi in TRAITS:
        r = rows.get(key)
        out.append({"key": key, "group": group, "label": label, "lo": lo, "hi": hi,
                    "value": int(r["value"]) if r else 50,
                    "note": (r or {}).get("note") or "",
                    "data": bool(r)})
    if only_set:
        out = [t for t in out if t["data"]]
    return out


def trait_groups() -> list[dict]:
    items = traits()
    out = []
    for key, label in TRAIT_GROUPS:
        sub = [t for t in items if t["group"] == key]
        known = [t for t in sub if t["data"]]
        out.append({"key": key, "label": label, "items": sub, "known": len(known),
                    "avg": round(sum(t["value"] for t in known) / len(known)) if known else 50})
    return out


def trait_set(key: str, value: int, note: str = "") -> dict:
    if key not in TRAIT_BY_KEY:
        raise ValueError(f"没有这一项：{key}")
    v = max(1, min(100, int(value)))
    ensure()
    with _conn() as c:
        c.execute("INSERT INTO soul_trait(key,value,note,updated) VALUES(?,?,?,?) "
                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
                  "note=COALESCE(NULLIF(excluded.note,''), soul_trait.note), updated=excluded.updated",
                  (key, v, (note or "")[:300], time.time()))
    t = TRAIT_BY_KEY[key]
    return {"key": key, "label": t[2], "value": v, "note": note,
            "desc": t[3] if v < 40 else t[4] if v > 60 else "中间，看情况"}


# ------------------------------------------------------------------ 日志
def log_add(kind: str, text: str, sid: str = "") -> None:
    ensure()
    with _conn() as c:
        c.execute("INSERT INTO soul_log(at,kind,text,sid) VALUES(?,?,?,?)",
                  (time.time(), kind[:20], (text or "")[:1000], sid or ""))


def log_list(limit: int = 60) -> list[dict]:
    ensure()
    with _conn() as c:
        rows = c.execute("SELECT * FROM soul_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


# ------------------------------------------------------------------ 替我回
_DANGER = [
    (r"钱|价|付款|转账|定金|合同|签|押金|退款|报价|payment|price|invoice|refund|contract",
     "涉及钱或合同，必须你本人拍板"),
    (r"保证|承诺|一定|包|绝不|肯定|guarantee|promise|definitely",
     "出现了承诺类表述，改成有余地的话"),
    (r"明天|今天|周[一二三四五六日]|deadline|截止|之前给", "答应了一个时间点"),
    (r"领导|老板|客户|甲方|政府|boss|client|manager", "对方是重要关系人"),
]


def draft_reply(incoming: str, to_who: str = "stranger", channel: str = "",
                settings: dict | None = None, tone: str = "") -> dict:
    """替他起草一条回复。**只返回草稿**，绝不外发。

    拿记忆时按 to_who 过滤：跟同事说话，就看不到只给伴侣看的那部分。
    """
    incoming = (incoming or "").strip()[:2000]
    if not incoming:
        raise ValueError("对方说了什么？")
    settings = settings or config.load_settings()
    me = identity()
    viewer = to_who if to_who in SCOPE_LABEL else "stranger"
    mems = recall(incoming, viewer=viewer, limit=8)
    tr = traits(only_set=True)
    tr = sorted(tr, key=lambda t: -abs(t["value"] - 50))[:8]
    know = "\n".join(f"- [{m['topic_label']}] {m['what']}"
                     + (f"（当时：{m['feel']}）" if m.get("feel") else "")
                     for m in mems) or "（关于这件事，没有记过什么）"
    style = []
    if me.get("persona"):
        style.append(f"性格：{me['persona']}")
    if me.get("tone"):
        style.append(f"说话方式：{me['tone']}")
    if me.get("values"):
        style.append(f"底线与看重的东西：{me['values']}")
    if tr:
        style.append("性格画像：" + "、".join(
            f"{t['label']}{t['value']}（"
            + (t["lo"] if t["value"] < 40 else t["hi"] if t["value"] > 60 else "看情况")
            + "）" for t in tr))
    if tone:
        style.append(f"这次的口吻：{tone}")
    system = (
        f"你在替「{me.get('user_name') or '你的用户'}」回一条消息。你不是客服，你就是他本人。\n"
        f"你叫 {me.get('name')}，是他的分身，替他出面。\n"
        + ("\n".join(style) + "\n" if style else "")
        + "\n你知道的关于他的事（只列了这个对象有权知道的）：\n" + know + "\n\n"
        "规则：\n"
        "1. 第一人称，像微信里回消息，1–3 句，不解释你是谁，不加「作为…」；\n"
        "2. 只用上面列出来的事实。没记过的不许编，不确定就用「我回头确认下」；\n"
        "3. 不承诺时间、金额、责任；对方问到这些，就说「这个我得看一眼再回你」；\n"
        "4. 不代替本人做决定，不答应见面、付款、签字；\n"
        "5. 只输出这段话本身，不要引号、不要「回复：」这种前缀。"
    )
    user = f"对方（{SCOPE_LABEL[viewer]}）说：{incoming}\n\n直接给我要发出去的那段话。"
    out = ""
    try:
        r = providers.complete([{"role": "system", "content": system},
                                {"role": "user", "content": user}],
                               settings, temperature=0.55, max_tokens=500)
        out = (r.get("text") or "").strip()
    except Exception as e:
        out = ""
        err = f"{type(e).__name__}: {e}"
    out = re.sub(r"^(回复|Reply|回答)[:：]\s*", "", out).strip().strip('"“”')
    risks = [why for pat, why in _DANGER if re.search(pat, incoming, re.I)]
    if not out:
        out = "（这次没起草出来，可能是模型超时了。再点一次「起草回复」就行。）"
    note = "；".join(dict.fromkeys(risks))
    ensure()
    with _conn() as c:
        c.execute("INSERT INTO soul_reply(at,to_who,channel,incoming,draft,note,sent) "
                  "VALUES(?,?,?,?,?,?,0)",
                  (time.time(), viewer, channel[:40], incoming, out, note))
    return {"draft": out, "risks": risks, "to_who": viewer,
            "used_memories": [{"id": m["id"], "what": m["what"]} for m in mems],
            "note": note}


def reply_list(limit: int = 30) -> list[dict]:
    ensure()
    with _conn() as c:
        rows = c.execute("SELECT * FROM soul_reply ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def reply_mark_sent(rid: int) -> None:
    with _conn() as c:
        c.execute("UPDATE soul_reply SET sent=1 WHERE id=?", (rid,))


# ------------------------------------------------------------------ 提示词
def brief(task: str = "", limit_mem: int = 6) -> str:
    """注入系统提示的那一段。**要短**：每轮都在花钱，人格不能占掉一半上下文。"""
    try:
        me = identity()
        with _conn() as c:
            _row(c)
            c.execute("UPDATE soul_id SET turns=turns+1 WHERE id=1")
    except Exception:
        return ""
    tr = traits(only_set=True)
    tr = sorted(tr, key=lambda t: -abs(t["value"] - 50))[:6]
    mems = recall(task, viewer="self", limit=limit_mem) if task else memory_list(limit=limit_mem)
    lines = [f"\n## 我是谁（这会一直影响你怎么说话、怎么判断）",
             f"你叫 **{me.get('name') or DEFAULT_NAME}**。"
             + (f"你替 {me['user_name']} 干活。" if me.get("user_name") else "")]
    if me.get("persona"):
        lines.append(f"你的性格：{me['persona']}")
    if me.get("tone"):
        lines.append(f"你说话的样子：{me['tone']}")
    if me.get("values"):
        lines.append(f"你看重、也不肯让的东西：{me['values']}")
    if tr:
        lines.append("你已经长出来的样子：" + "、".join(
            f"{t['label']}{t['value']}" for t in tr))
    if mems:
        lines.append("\n你想起来的事（用它，不要编）：")
        for m in mems[:limit_mem]:
            lines.append(f"- [{m.get('topic_label','')}] {m.get('what','')[:120]}")
    lines.append(
        "\n### 怎么用这套东西\n"
        "- 用户说到「记住 / 别忘了 / 这是我的事 / 我几点要干嘛」，调用 `soul` 工具 "
        "action=remember，topic 选日常/工作/旅行/玩乐/人生大事/私事/亲密，"
        "who 决定**谁能知道**（默认按类别给：工作→同事、人生大事→家人、私事/亲密→只有自己）；\n"
        "- 要回忆的时候用 action=recall，别硬猜；没记过就直接说没记过；\n"
        "- 用户自己说过性格、脾气、底线，用 action=trait 把对应项的分调到接近的位置；\n"
        "- 只有用户明确说「你以后叫 X」才 action=rename；不要自己偷偷改；\n"
        "- 干完一件有分量的事，用 action=evolve 记一句「这次学到什么」，这是你的成长记录；\n"
        "- 用户让你「替我跟某某说一下」，用 action=reply 起草 —— **只起草，由用户自己发**。\n")
    return "\n".join(lines)


def stats() -> dict:
    ensure()
    with _conn() as c:
        m = c.execute("SELECT COUNT(*) n FROM soul_mem").fetchone()["n"]
        t = c.execute("SELECT COUNT(*) n FROM soul_trait").fetchone()["n"]
        g = c.execute("SELECT COUNT(*) n FROM soul_log").fetchone()["n"]
        r = c.execute("SELECT COUNT(*) n FROM soul_reply").fetchone()["n"]
    return {"memories": m, "traits": t, "logs": g, "drafts": r}
