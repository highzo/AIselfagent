# -*- coding: utf-8 -*-
"""技能市场：只登记「东西在哪」，不托管代码。

为什么这么设计：我们没有对象存储给几百个仓库用，也**不该**替别人保管代码 ——
代码放 GitHub / Gitee / HuggingFace，所有权、issue、版本都在作者那边，
我们只做索引和排行。作者改了仓库，链接不用更新，用户装的永远是最新。

表：
  pub_skill  一个技能一行（名字、简介、仓库地址、统计）
  pub_like   谁点过赞（唯一键，防止刷）
  pub_use    谁点过「安装/使用」（唯一键 → 得到「使用人数」）
  pub_event  流水（提交 / 点赞 / 安装），限流和趋势都靠它

排序的「热门」不是简单按点赞数：新上架的东西永远比不过老条目。
用点赞、安装、使用人数加权后按时间衰减，新项目才排得上来。
"""
from __future__ import annotations

import hashlib
import math
import re
import sqlite3
import threading
import time
import urllib.parse
import uuid
from contextlib import contextmanager
from typing import Any

from . import config, skillcats

_SCHEMA = """
CREATE TABLE IF NOT EXISTS pub_skill (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  summary TEXT NOT NULL,
  repo TEXT NOT NULL,
  repo_key TEXT NOT NULL UNIQUE,   -- 归一化后的仓库地址，用来判重
  homepage TEXT,
  author TEXT,
  tags TEXT,
  category TEXT DEFAULT 'other',   -- 分类见 skillcats.py，官方库和用户发布共用
  official INTEGER DEFAULT 0,      -- 1 = 我们收录的官方条目
  stars INTEGER DEFAULT 0,         -- 只作官方条目的排序权重，不显示成星数
  license TEXT,
  version TEXT,
  howto TEXT,
  created REAL NOT NULL,
  updated REAL NOT NULL,
  likes INTEGER DEFAULT 0,
  uses INTEGER DEFAULT 0,
  users INTEGER DEFAULT 0,
  views INTEGER DEFAULT 0,
  hidden INTEGER DEFAULT 0,
  submit_ip TEXT
);
CREATE TABLE IF NOT EXISTS pub_like (
  skill_id TEXT NOT NULL, who TEXT NOT NULL, at REAL NOT NULL,
  PRIMARY KEY (skill_id, who)
);
CREATE TABLE IF NOT EXISTS pub_use (
  skill_id TEXT NOT NULL, who TEXT NOT NULL, at REAL NOT NULL,
  PRIMARY KEY (skill_id, who)
);
CREATE TABLE IF NOT EXISTS pub_event (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  skill_id TEXT, kind TEXT, who TEXT, ip TEXT, at REAL
);
CREATE INDEX IF NOT EXISTS idx_pub_event ON pub_event(kind, at);
"""

# 只认 https：http 的仓库地址在页面里会被浏览器当混合内容拦掉，
# javascript:/data: 这类更是直接的注入面。
_BAD_HOSTS = ("localhost", "127.0.0.1", "0.0.0.0", "::1")
_KIND_HOST = {
    "github.com": "GitHub", "gitee.com": "Gitee", "gitlab.com": "GitLab",
    "huggingface.co": "HuggingFace", "modelscope.cn": "魔搭",
    "gitee.io": "Gitee Pages", "bitbucket.org": "Bitbucket",
}

# 限流：公开页 + 免审核，不设闸门半天就被灌满。
_LIMITS = {"submit": (10, 3600), "like": (60, 3600), "use": (60, 3600),
           "install": (20, 3600)}


class PubError(Exception):
    """参数不合法 / 被限流。message 是给用户看的原话。"""


@contextmanager
def _conn():
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(config.DB_FILE), timeout=12)
    c.row_factory = sqlite3.Row
    try:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(_SCHEMA)
        _prepare(c)
        yield c
        c.commit()
    finally:
        c.close()


# 建表、迁移、播种都是写操作。每次都做的话，每个读请求都要抢一次写锁 ——
# 并发一上来就会撞「database is locked」，甚至被日志刷成 readonly。
# 一个进程只做一次，之后就纯粹读。
_READY = {"done": False}
_READY_LOCK = threading.Lock()


def _prepare(c: sqlite3.Connection) -> None:
    if _READY["done"]:
        return
    with _READY_LOCK:
        if _READY["done"]:
            return
        _migrate(c)
        _seed_once(c)
        c.commit()
        _READY["done"] = True


def _migrate(c: sqlite3.Connection) -> None:
    """老库没有 category 列，CREATE TABLE IF NOT EXISTS 不会补，只能自己 ALTER。"""
    have = {r[1] for r in c.execute("PRAGMA table_info(pub_skill)").fetchall()}
    for col, ddl in (("category", "TEXT DEFAULT 'other'"),
                     ("official", "INTEGER DEFAULT 0"),
                     ("stars", "INTEGER DEFAULT 0")):
        if col not in have:
            c.execute(f"ALTER TABLE pub_skill ADD COLUMN {col} {ddl}")
    c.execute("UPDATE pub_skill SET category='other' WHERE category IS NULL OR category=''")


def _seed_once(c: sqlite3.Connection) -> None:
    """把技能库灌进同一张表。一个进程只做一次。

    为什么和用户发布共用一张表：分类计数、搜索、排行只有一套逻辑，
    分成两张表就要维护两套，最后一定会算错。用 official 标记区分即可：
    0 = 用户发布，1 = 精选（挑过、核过仓库），2 = 目录收录（量大，没逐条核）。
    """
    from . import officiallib
    now = time.time()
    entries = officiallib.all_entries()
    seeded = 0
    for i, e in enumerate(entries):
        # 单条出错就跳过 —— 一条脏数据不该让整个市场打不开
        try:
            tier = int(e.get("tier") or 1)
            repo, repo_key = _norm_repo(e["repo"])
            dup = c.execute("SELECT id, official FROM pub_skill WHERE repo_key=?",
                            (repo_key,)).fetchone()
            if dup:
                # 已经在库里：只补官方标记与权重，不动别的（管理员可能改过简介）。
                # 已经是精选的就别降级成收录。
                keep = max(tier, int(dup["official"] or 0))
                c.execute("UPDATE pub_skill SET official=?, stars=? WHERE id=?",
                          (keep, int(e["weight"]), dup["id"]))
                seeded += 1
                continue
            c.execute(
                "INSERT INTO pub_skill(id,name,summary,repo,repo_key,homepage,author,tags,"
                "category,official,stars,license,version,howto,created,updated,"
                "likes,uses,users,views,hidden,submit_ip)"
                " VALUES(?,?,?,?,?,'',?,?,?,?,?,'','','',?,?,0,0,0,0,0,'')",
                (e["id"], e["name"], e["summary"], repo, repo_key,
                 e["author"], e["tags"], e["category"], tier, int(e["weight"]),
                 now - 86400 * 30 - i * 3600, now - 86400 * 30 - i * 3600))
            seeded += 1
        except Exception:
            continue

    # 兜底：上面逐条 try 是为了容忍脏数据，但「一条都没进去」不是脏数据，
    # 是快照读不到 / 表结构不对。这时候不能把 _READY 置成 done，
    # 否则市场空着还能一直返回 200，重启之前再也不会重试。
    if entries and seeded < max(1, int(len(entries) * 0.5)):
        raise RuntimeError(
            f"官方技能库播种异常：应该 {len(entries)} 条，只成功 {seeded} 条。"
            "检查 app/skillstore_snapshot.json 是否在、能不能解析。")




def fingerprint(ip: str, ua: str = "") -> str:
    """一个轻量身份：同一台设备 + 同一浏览器算一个人。

    不用账号是有意的 —— 让人先能投票，再谈注册。代价是换浏览器能再点一次，
    所以点赞表按 (skill_id, who) 唯一，重复点只会切换状态，不会叠加。
    """
    raw = f"{(ip or '').strip()}|{(ua or '')[:180]}"
    return hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:16]


def _rate_ok(c: sqlite3.Connection, kind: str, ip: str) -> bool:
    cap, window = _LIMITS.get(kind, (30, 3600))
    row = c.execute("SELECT COUNT(*) FROM pub_event WHERE kind=? AND ip=? AND at>?",
                    (kind, ip or "", time.time() - window)).fetchone()
    return int(row[0] or 0) < cap


def _norm_repo(url: str) -> tuple[str, str]:
    """仓库地址归一化 + 校验。返回 (标准地址, 归一化键)。

    判重必须归一化：`github.com/a/b`、`github.com/A/B.git`、带 `?tab=readme`
    都是同一个仓库。不归一化的话同一个人能提交十遍，排行榜就废了。
    """
    raw = (url or "").strip()
    if not raw:
        raise PubError("仓库地址必须填 —— 我们不托管代码，只记它在哪里，所以这个字段不能空。")
    if not re.match(r"^https?://", raw, re.I):
        raise PubError("仓库地址要以 https:// 开头，例如 https://github.com/you/my-skill")
    u = urllib.parse.urlsplit(raw)
    if (u.scheme or "").lower() != "https":
        raise PubError("只接受 https 链接（http 会被浏览器当混合内容拦截）。")
    host = (u.hostname or "").lower()
    if not host or "." not in host:
        raise PubError("这个地址看不出是哪个站点，检查一下是不是少写了域名。")
    if host in _BAD_HOSTS or host.startswith("127.") or host.endswith(".local"):
        raise PubError("不能填本机 / 内网地址 —— 别人打不开。")
    path = (u.path or "").rstrip("/")
    if path.endswith(".git"):
        path = path[:-4]
    if path.count("/") < 2:
        raise PubError("这看起来是仓库首页而不是某个仓库，地址要具体到 owner/repo。")
    clean = f"https://{host}{path}"
    return clean, clean.lower()


def host_badge(repo: str) -> str:
    try:
        host = (urllib.parse.urlsplit(repo).hostname or "").lower()
    except Exception:
        return ""
    if host in _KIND_HOST:
        return _KIND_HOST[host]
    return host[4:] if host.startswith("www.") else host


def _slug(name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")[:24]
    return (base or "skill") + "-" + uuid.uuid4().hex[:6]


def _clean_text(s: Any, limit: int) -> str:
    t = re.sub(r"\s+", " ", str(s or "")).strip()
    return t[:limit]


def _tags(raw: Any) -> str:
    if isinstance(raw, list):
        items = raw
    else:
        items = re.split(r"[,，、\s]+", str(raw or ""))
    out: list[str] = []
    for t in items:
        t = _clean_text(t, 18).strip("#")
        if t and t not in out:
            out.append(t)
    return ",".join(out[:6])


def _row_to_item(r: sqlite3.Row, who: str = "") -> dict:
    d = dict(r)
    d["host"] = host_badge(d.get("repo") or "")
    d["tag_list"] = [t for t in (d.get("tags") or "").split(",") if t]
    # tier: 0 社区 / 1 精选 / 2 目录收录。official 保留成布尔，前端老代码还在用。
    d["tier"] = int(d.get("official") or 0)
    d["official"] = d["tier"] > 0
    d["cat_name"] = skillcats.label(d.get("category") or "")
    d["cat_icon"] = skillcats.icon(d.get("category") or "")
    d["liked"] = False
    if who:
        try:
            with _conn() as c:
                d["liked"] = bool(c.execute(
                    "SELECT 1 FROM pub_like WHERE skill_id=? AND who=?",
                    (d["id"], who)).fetchone())
        except Exception:
            pass
    return d


def _hot_score(it: dict, now: float | None = None) -> float:
    """热门 = (赞×5 + 安装×3 + 使用人数×4 + 浏览×0.5) / 时间衰减。

    为什么加权：点赞最便宜（一次点击），安装最贵（真去拉代码了），
    使用人数最能说明「真的有人在用」。浏览只做微弱参考。
    衰减指数 0.4 是折中：新条目一周内能追上来，老条目靠真数据仍站得住。
    """
    now = now or time.time()
    tier = int(it.get("official") or 0)
    if tier:
        # 官方条目没有真实使用量，按收录权重折算成一个「静态热度」：
        # 大项目天然更靠前，但真实被用过的社区条目仍然能追上来（一次安装 ≈ +3）。
        # 精选额外给一档底分 —— 那是我们真正看过的东西，不该被一万条索引埋掉。
        w = math.log10(max(1, int(it.get("stars") or 0)) + 1)
        return round((9.5 if tier == 1 else 6.0) + w * (2.0 if tier == 1 else 1.2), 3)
    age_h = max(0.5, (now - float(it.get("created") or now)) / 3600.0)
    w = (int(it.get("likes") or 0) * 5
         + int(it.get("uses") or 0) * 3
         + int(it.get("users") or 0) * 4
         + int(it.get("views") or 0) * 0.5)
    return round((w + 1) / (age_h ** 0.4), 3)


SORTS = {
    "hot": "热门",
    "new": "最新",
    "likes": "点赞",
    "uses": "下载",
    "users": "使用人数",
}

SCOPES = {"all": "全部", "official": "官方精选", "community": "社区发布"}


_SORT_KEY = {
    "hot": lambda x: -float(x.get("hot") or 0),
    "new": lambda x: -float(x.get("created") or 0),
    "likes": lambda x: -int(x.get("likes") or 0),
    "uses": lambda x: -int(x.get("uses") or 0),
    "users": lambda x: -int(x.get("users") or 0),
}
_MATH = {"ok": None}


def _sql_math_ok(c: sqlite3.Connection) -> bool:
    """老版本 sqlite 可能没编数学函数。问一次，记住答案，别每页都试。"""
    if _MATH["ok"] is None:
        try:
            c.execute("SELECT log10(10), power(2,2)").fetchone()
            _MATH["ok"] = True
        except sqlite3.OperationalError:
            _MATH["ok"] = False
    return bool(_MATH["ok"])


def _order_clause(sort: str, now: float) -> tuple[str, list]:
    """把 Python 里的排序规则翻译成 SQL，顺便返回它要的参数。

    hot 的官方部分和 _hot_score 必须一模一样，否则「排序」和「详情页显示的热度」
    会对不上 —— 用户看不出为什么第 3 条的热度比第 2 条高。
    """
    if sort == "hot":
        return ("CASE WHEN official=1 THEN 9.5 + log10(max(stars,1)+1)*2.0"
                " WHEN official=2 THEN 6.0 + log10(max(stars,1)+1)*1.2"
                " ELSE (likes*5.0 + uses*3.0 + users*4.0 + views*0.5 + 1) /"
                " power(max(0.5, (? - created)/3600.0), 0.4) END DESC, id ASC", [now])
    col = {"new": "created", "likes": "likes", "uses": "uses", "users": "users"}[sort]
    # id 兜底排序：同分时顺序稳定，翻页不会重复或漏掉
    return f"{col} DESC, id ASC", []


def list_items(sort: str = "hot", q: str = "", limit: int = 24,
               offset: int = 0, who: str = "", cat: str = "",
               scope: str = "all") -> dict:
    sort = sort if sort in SORTS else "hot"
    scope = scope if scope in SCOPES else "all"
    limit = max(1, min(int(limit or 24), 100))
    offset = max(0, int(offset or 0))
    where = ["hidden=0", "(name LIKE ? OR summary LIKE ? OR tags LIKE ? OR author LIKE ?)"]
    kw = f"%{(q or '').strip()}%"
    args: list[Any] = [kw, kw, kw, kw]
    if cat:
        try:
            cat = skillcats.normalize(cat, required=False)
        except skillcats.CatError:
            cat = ""
        if cat:
            where.append("category=?")
            args.append(cat)
    if scope == "official":
        where.append("official>0")
    elif scope == "community":
        where.append("official=0")
    base = " FROM pub_skill WHERE " + " AND ".join(where)

    # 排序尽量交给 SQLite：目录现在有一万五，全取回内存再排序是拿 IO 换懒。
    # hot 的公式用到了 log10/power，极少数老 sqlite 没开数学函数，那就退回内存排序。
    now = time.time()
    order_sql, order_args = _order_clause(sort, now)
    with _conn() as c:
        math_ok = _sql_math_ok(c) if sort == "hot" else True
        try:
            if not math_ok:
                raise sqlite3.OperationalError("no math functions")
            total = c.execute("SELECT COUNT(*)" + base, tuple(args)).fetchone()[0]
            rows = [dict(r) for r in c.execute(
                "SELECT *" + base + " ORDER BY " + order_sql + " LIMIT ? OFFSET ?",
                list(args) + list(order_args) + [limit, offset]).fetchall()]
        except sqlite3.OperationalError:
            rows = [dict(r) for r in c.execute("SELECT *" + base,
                                               tuple(args)).fetchall()]
            for it in rows:
                it["hot"] = _hot_score(it, now)
            rows.sort(key=_SORT_KEY[sort])
            total = len(rows)
            rows = rows[offset:offset + limit]
        liked: set[str] = set()
        if who:
            liked = {r[0] for r in c.execute(
                "SELECT skill_id FROM pub_like WHERE who=?", (who,)).fetchall()}

    for it in rows:
        it["hot"] = _hot_score(it, now)
        it["liked"] = it["id"] in liked
        it["host"] = host_badge(it.get("repo") or "")
        it["tag_list"] = [t for t in (it.get("tags") or "").split(",") if t]
        it["tier"] = int(it.get("official") or 0)
        it["official"] = it["tier"] > 0
        it["cat_name"] = skillcats.label(it.get("category") or "")
        it["cat_icon"] = skillcats.icon(it.get("category") or "")

    page = rows
    for i, it in enumerate(page):
        it["rank"] = offset + i + 1
    return {"items": page, "total": total, "sort": sort, "cat": cat, "scope": scope,
            "limit": limit, "offset": offset,
            "sorts": [{"id": k, "label": v} for k, v in SORTS.items()],
            "scopes": [{"id": k, "label": v} for k, v in SCOPES.items()]}


def cats() -> dict:
    """分类目录：每个分类下有多少技能、其中多少是官方收录的。

    一次 GROUP BY 拿全，别在循环里按分类查 —— 18 个分类就是 18 次查询，
    页面每次加载都跑一遍，白烧 IO。
    """
    with _conn() as c:
        rows = c.execute(
            "SELECT category, COUNT(*) n,"
            " SUM(CASE WHEN official>0 THEN 1 ELSE 0 END) o,"
            " SUM(CASE WHEN official=1 THEN 1 ELSE 0 END) p"
            " FROM pub_skill WHERE hidden=0 GROUP BY category").fetchall()
    got = {r["category"]: (int(r["n"] or 0), int(r["o"] or 0), int(r["p"] or 0))
           for r in rows}
    out = []
    for cat in skillcats.all_cats():
        n, o, p = got.get(cat["id"], (0, 0, 0))
        item = dict(cat)
        item.update({"count": n, "official": o, "picked": p, "community": n - o})
        out.append(item)
    return {"cats": out, "total": sum(x["count"] for x in out),
            "official_total": sum(x["official"] for x in out),
            "picked_total": sum(x["picked"] for x in out)}


def get_item(skill_id: str, who: str = "", count_view: bool = False,
             ip: str = "") -> dict | None:
    with _conn() as c:
        r = c.execute("SELECT * FROM pub_skill WHERE id=? AND hidden=0", (skill_id,)).fetchone()
        if not r:
            return None
        if count_view:
            c.execute("UPDATE pub_skill SET views=views+1 WHERE id=?", (skill_id,))
            c.execute("INSERT INTO pub_event(skill_id,kind,who,ip,at) VALUES(?,?,?,?,?)",
                      (skill_id, "view", who, ip, time.time()))
            r = c.execute("SELECT * FROM pub_skill WHERE id=?", (skill_id,)).fetchone()
        d = dict(r)
    d["hot"] = _hot_score(d)
    d["host"] = host_badge(d.get("repo") or "")
    d["tag_list"] = [t for t in (d.get("tags") or "").split(",") if t]
    d["official"] = bool(d.get("official"))
    d["cat_name"] = skillcats.label(d.get("category") or "")
    d["cat_icon"] = skillcats.icon(d.get("category") or "")
    d["liked"] = False
    if who:
        with _conn() as c:
            d["liked"] = bool(c.execute(
                "SELECT 1 FROM pub_like WHERE skill_id=? AND who=?",
                (skill_id, who)).fetchone())
    return d


def submit(payload: dict, ip: str = "", who: str = "") -> dict:
    name = _clean_text(payload.get("name"), 60)
    summary = _clean_text(payload.get("summary"), 400)
    if len(name) < 2:
        raise PubError("名字至少 2 个字 —— 列表里只显示名字和一句简介，太短没法认。")
    if len(summary) < 6:
        raise PubError("简介至少写 6 个字，说清它解决什么问题。别人只凭这一句决定要不要点。")

    repo, repo_key = _norm_repo(payload.get("repo"))
    try:
        cat = skillcats.normalize(payload.get("category"))
    except skillcats.CatError as e:
        raise PubError(str(e)) from None
    homepage = _clean_text(payload.get("homepage"), 300)
    if homepage:
        hp = urllib.parse.urlsplit(homepage)
        if (hp.scheme or "").lower() != "https" or "." not in (hp.hostname or ""):
            raise PubError("演示/文档地址要么留空，要么用 https:// 开头的完整网址。")

    now = time.time()
    with _conn() as c:
        if not _rate_ok(c, "submit", ip):
            raise PubError("提交太频繁了（一小时内最多 10 个）。先把已有的维护好，比多灌几个更有用。")
        dup = c.execute("SELECT id, name FROM pub_skill WHERE repo_key=?", (repo_key,)).fetchone()
        if dup:
            raise PubError(f"这个仓库已经登记过了：{dup['name']}（{dup['id']}）。"
                           "同一个仓库重复提交不会多一条，只会让排行更乱。")
        sid = _slug(name)
        c.execute(
            "INSERT INTO pub_skill(id,name,summary,repo,repo_key,homepage,author,tags,"
            "category,official,stars,license,version,howto,created,updated,"
            "likes,uses,users,views,hidden,submit_ip)"
            " VALUES(?,?,?,?,?,?,?,?,?,0,0,?,?,?,?,?,0,0,0,0,0,?)",
            (sid, name, summary, repo, repo_key, homepage,
             _clean_text(payload.get("author"), 40),
             _tags(payload.get("tags")),
             cat,
             _clean_text(payload.get("license"), 24),
             _clean_text(payload.get("version"), 24),
             _clean_text(payload.get("howto"), 1200),
             now, now, ip))
        c.execute("INSERT INTO pub_event(skill_id,kind,who,ip,at) VALUES(?,?,?,?,?)",
                  (sid, "submit", who, ip, now))
    return get_item(sid, who) or {}


def toggle_like(skill_id: str, who: str, ip: str = "") -> dict:
    if not who:
        raise PubError("认不出你是谁（没拿到设备标识），刷新一下页面再点。")
    now = time.time()
    with _conn() as c:
        r = c.execute("SELECT id, likes FROM pub_skill WHERE id=? AND hidden=0",
                      (skill_id,)).fetchone()
        if not r:
            raise PubError("这个技能不存在（可能已被作者撤下）。")
        if not _rate_ok(c, "like", ip):
            raise PubError("点赞太频繁了，歇一会儿。")
        had = c.execute("SELECT 1 FROM pub_like WHERE skill_id=? AND who=?",
                        (skill_id, who)).fetchone()
        if had:
            c.execute("DELETE FROM pub_like WHERE skill_id=? AND who=?", (skill_id, who))
            c.execute("UPDATE pub_skill SET likes=MAX(0,likes-1) WHERE id=?", (skill_id,))
            liked = False
        else:
            c.execute("INSERT INTO pub_like(skill_id,who,at) VALUES(?,?,?)",
                      (skill_id, who, now))
            c.execute("UPDATE pub_skill SET likes=likes+1 WHERE id=?", (skill_id,))
            liked = True
            c.execute("INSERT INTO pub_event(skill_id,kind,who,ip,at) VALUES(?,?,?,?,?)",
                      (skill_id, "like", who, ip, now))
        likes = c.execute("SELECT likes FROM pub_skill WHERE id=?", (skill_id,)).fetchone()[0]
    return {"ok": True, "liked": liked, "likes": int(likes or 0)}


def note_use(skill_id: str, who: str, ip: str = "") -> dict:
    """点「安装/使用」时记一次。

    uses 是次数（同一个人点两次算两次，反映热度），
    users 是去重人数（真实有多少人来用过）。两个都记，是因为它们回答的
    不是同一个问题：「有多少人在用」和「被用得有多频繁」。
    """
    now = time.time()
    with _conn() as c:
        r = c.execute("SELECT id FROM pub_skill WHERE id=? AND hidden=0", (skill_id,)).fetchone()
        if not r:
            raise PubError("这个技能不存在。")
        if not _rate_ok(c, "use", ip):
            raise PubError("点得太频繁了，等一会儿。")
        # 先判断是不是这个人第一次用，再插 —— 顺序反了 users 永远不涨。
        first = True
        if who:
            first = not bool(c.execute("SELECT 1 FROM pub_use WHERE skill_id=? AND who=?",
                                       (skill_id, who)).fetchone())
            c.execute("INSERT OR IGNORE INTO pub_use(skill_id,who,at) VALUES(?,?,?)",
                      (skill_id, who, now))
        c.execute("UPDATE pub_skill SET uses=uses+1, users=users+? WHERE id=?",
                  (1 if first else 0, skill_id))
        c.execute("INSERT INTO pub_event(skill_id,kind,who,ip,at) VALUES(?,?,?,?,?)",
                  (skill_id, "use", who, ip, now))
        row = c.execute("SELECT uses, users FROM pub_skill WHERE id=?", (skill_id,)).fetchone()
    return {"ok": True, "uses": int(row[0] or 0), "users": int(row[1] or 0)}


def take_install_target(skill_id: str, ip: str = "", ack: bool = False) -> dict:
    """一键安装的准入判断：只放官方收录的，社区条目一律只给地址。

    官方分两档：
      · 精选（official=1）—— 71 条，逐条核过仓库可访问，直接装；
      · 收录（official=2）—— 一万多条索引，没逐条核过，装之前要用户点一次确认
        （装了之后那些说明会进系统提示，等于让陌生人往你脑子里塞话）。

    社区条目（official=0）是陌生人提交的，让一个陌生访客点一下就往服务器写文件，
    那不是「方便」，那是把机器交出去。
    """
    with _conn() as c:
        r = c.execute("SELECT id,name,repo,official FROM pub_skill WHERE id=? AND hidden=0",
                      (skill_id,)).fetchone()
        if not r:
            raise PubError("这个技能不存在（可能已被下架）。")
        tier = int(r["official"] or 0)
        if not tier:
            raise PubError(
                "社区条目只提供仓库地址 —— 代码是作者写的，我们不替你决定装不装。"
                "复制地址，让你的智能体读一遍 SKILL.md 再装。")
        if tier >= 2 and not ack:
            raise PubError("这是目录收录的条目，仓库没逐条核验过。确认装的话再点一次。")
        if not _rate_ok(c, "install", ip):
            raise PubError("装得太频繁了，一小时最多 20 个。剩下的明天再说。")
        c.execute("INSERT INTO pub_event(skill_id,kind,who,ip,at) VALUES(?,?,?,?,?)",
                  (skill_id, "install", "", ip, time.time()))
    return {"id": r["id"], "name": r["name"], "repo": r["repo"], "tier": tier}


def stats() -> dict:
    with _conn() as c:
        one = c.execute("SELECT COUNT(*), COALESCE(SUM(likes),0), COALESCE(SUM(uses),0)"
                        " FROM pub_skill WHERE hidden=0").fetchone()
        week = c.execute("SELECT COUNT(*) FROM pub_skill WHERE hidden=0 AND created>?",
                         (time.time() - 7 * 86400,)).fetchone()[0]
        recent = c.execute("SELECT kind, COUNT(*) FROM pub_event WHERE at>?"
                           " GROUP BY kind", (time.time() - 86400,)).fetchall()
        off = c.execute("SELECT COUNT(*) FROM pub_skill WHERE hidden=0 AND official=1"
                        ).fetchone()[0]
        com = c.execute("SELECT COUNT(*) FROM pub_skill WHERE hidden=0 AND official=0"
                        ).fetchone()[0]
    return {"skills": int(one[0] or 0), "likes": int(one[1] or 0),
            "uses": int(one[2] or 0), "new_week": int(week or 0),
            "official": int(off or 0), "community": int(com or 0),
            "last_day": {k: int(v) for k, v in recent}}


def hide(skill_id: str, hidden: bool = True) -> bool:
    """下架。只给管理员用（没做账号体系，靠本地 token 保护，见 server.py）。"""
    with _conn() as c:
        c.execute("UPDATE pub_skill SET hidden=? WHERE id=?", (1 if hidden else 0, skill_id))
    return True


# ------------------------------------------------------------------ 后台管理
def list_all(q: str = "", limit: int = 50, offset: int = 0) -> dict:
    """后台列表：**包括已下架的**。下架是「先藏起来」，不是消失，
    站长得能重新上架，所以这里必须看得见 hidden=1 的行。"""
    kw = f"%{(q or '').strip()}%"
    limit = max(1, min(int(limit or 50), 200))
    offset = max(0, int(offset or 0))
    with _conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT * FROM pub_skill WHERE name LIKE ? OR summary LIKE ? OR repo LIKE ?"
            " OR author LIKE ? OR id LIKE ? ORDER BY created DESC",
            (kw, kw, kw, kw, kw)).fetchall()]
    now = time.time()
    for r in rows:
        r["host"] = host_badge(r.get("repo") or "")
        r["hot"] = _hot_score(r, now)
        r["hidden"] = bool(r.get("hidden"))
        r["official"] = bool(r.get("official"))
        r["cat_name"] = skillcats.label(r.get("category") or "")
        r["age_h"] = round((now - float(r.get("created") or now)) / 3600, 1)
    return {"items": rows[offset:offset + limit], "total": len(rows),
            "offset": offset, "limit": limit}


def update_item(skill_id: str, fields: dict) -> dict:
    """改名字 / 简介 / 标签 / 仓库地址。站长纠错用，不做批量。"""
    allowed = {"name": 60, "summary": 400, "tags": None, "author": 40,
               "homepage": 300, "howto": 1200, "category": None}
    sets, vals = [], []
    for k, cap in allowed.items():
        if k not in fields:
            continue
        if k == "category":
            try:
                vals.append(skillcats.normalize(fields.get(k)))
            except skillcats.CatError as e:
                raise PubError(str(e)) from None
        elif k == "tags":
            vals.append(_tags(fields.get(k)))
        elif k == "homepage":
            v = _clean_text(fields.get(k), 300)
            if v:
                hp = urllib.parse.urlsplit(v)
                if (hp.scheme or "").lower() != "https" or "." not in (hp.hostname or ""):
                    raise PubError("演示/文档地址要么留空，要么用 https:// 开头的完整网址。")
            vals.append(v)
        else:
            v = _clean_text(fields.get(k), cap or 200)
            if k == "name" and len(v) < 2:
                raise PubError("名字至少 2 个字。")
            if k == "summary" and len(v) < 6:
                raise PubError("简介至少写 6 个字。")
            vals.append(v)
        sets.append(f"{k}=?")
    if not sets:
        raise PubError("没有可改的字段。")
    vals.append(time.time())
    vals.append(skill_id)
    with _conn() as c:
        c.execute(f"UPDATE pub_skill SET {', '.join(sets)}, updated=? WHERE id=?", vals)
    it = get_item(skill_id)
    if not it:
        raise PubError("这个技能不存在。")
    return it


def reset_stats(skill_id: str) -> dict:
    """把某条的赞/安装/浏览清零。用于刷量被抓到的情况。
    点赞、安装的明细也一起删 —— 只清计数的话，那人取消赞时会减成负数。"""
    with _conn() as c:
        r = c.execute("SELECT 1 FROM pub_skill WHERE id=?", (skill_id,)).fetchone()
        if not r:
            raise PubError("这个技能不存在。")
        c.execute("UPDATE pub_skill SET likes=0, uses=0, users=0, views=0 WHERE id=?",
                  (skill_id,))
        c.execute("DELETE FROM pub_like WHERE skill_id=?", (skill_id,))
        c.execute("DELETE FROM pub_use WHERE skill_id=?", (skill_id,))
        c.execute("INSERT INTO pub_event(skill_id,kind,who,ip,at) VALUES(?,?,?,?,?)",
                  (skill_id, "reset", "admin", "", time.time()))
    return {"ok": True, "id": skill_id}


def remove(skill_id: str) -> dict:
    """彻底删掉一条。三张表一起删，不然点赞表里会留一堆孤儿行。"""
    with _conn() as c:
        r = c.execute("SELECT name, repo FROM pub_skill WHERE id=?", (skill_id,)).fetchone()
        if not r:
            raise PubError("这个技能不存在（可能已经删了）。")
        c.execute("DELETE FROM pub_skill WHERE id=?", (skill_id,))
        c.execute("DELETE FROM pub_like WHERE skill_id=?", (skill_id,))
        c.execute("DELETE FROM pub_use WHERE skill_id=?", (skill_id,))
        c.execute("DELETE FROM pub_event WHERE skill_id=?", (skill_id,))
    return {"ok": True, "name": r["name"], "repo": r["repo"]}


def events(limit: int = 100, kind: str = "") -> list[dict]:
    limit = max(1, min(int(limit or 100), 500))
    sql = "SELECT * FROM pub_event"
    args: tuple = ()
    if kind:
        sql += " WHERE kind=?"
        args = (kind,)
    sql += " ORDER BY at DESC LIMIT ?"
    args = args + (limit,)
    with _conn() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]
