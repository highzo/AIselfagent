"""记住的事：用户公司/项目的固定档案，干活的 AI 每轮都会读到。

为什么要单独一份，而不是塞进 soul 的记忆里：
soul 记的是「人和事」—— 谁、什么时候、什么感觉，是流水账；
这里记的是**字段** —— 公司中英文全称、服务器在哪、做过哪些项目，
是填表要用的档案。混在一起的结果就是「它记得有这么回事，但拿不出准确的名字」。

这套东西存在的唯一理由：**模型是云端调的，它自己不记事**。
每次调用都是一张白纸，你不主动把事实塞进提示词，它就会自己编一个听起来很像的
公司名、一个大概的服务器地址。所以这里做两件事：
  1. 存成结构化字段，用户能在面板里改、删、加；
  2. 每轮拼进 system prompt，让它照着填，没写的宁可不填。

边界：只在本地存在（`data/facts.json`，600 权限）。云端那台是公开站点，
不能把公司的名字、服务器位置、思维方式存在上面。
"""
from __future__ import annotations

import json
import re
import secrets
import threading
import time
from pathlib import Path

from . import config

FACTS_FILE = config.DATA_DIR / "facts.json"

# 顺序就是面板里的分组顺序，也是拼进提示词的顺序：公司 → 项目 → 用途 → 服务器 → 习惯
KINDS: dict[str, dict] = {
    "company": {
        "label": "公司",
        "hint": "中文全称、英文全称、常用简称。合同、报价、官网页脚都用得上，写全一点。",
        "seed": "公司中英文名",
    },
    "project": {
        "label": "项目",
        "hint": "项目名 + 一句话说清它是干什么的。做过几个就分几条记，别合成一条。",
        "seed": "做过的项目",
    },
    "usage": {
        "label": "用途",
        "hint": "你主要拿这套东西做什么活：写标书、做巡检系统、整理客户资料、跑数据分析……",
        "seed": "主要拿来做什么",
    },
    "server": {
        "label": "服务器",
        "hint": "服务器在哪：云厂商 / 地域 / 域名 / 谁在管。**不要写密码和密钥**。",
        "seed": "服务器在哪里",
    },
    "thinking": {
        "label": "思维习惯",
        "hint": "你习惯怎么想问题：先看结论还是先看细节、讨厌什么说法、喜欢什么格式。",
        "seed": "思维习惯",
    },
    "other": {"label": "其他", "hint": "别的任何不该被瞎编的事实。", "seed": ""},
}
KIND_ORDER = list(KINDS)

MAX_TITLE = 80
MAX_VALUE = 4000
_LOCK = threading.RLock()

# 云端实例不许存这些：这是要人自己电脑上的东西，不是公开站点该有的
CLOUD_REFUSAL = ("记住的事只存在你自己的电脑（本机）上 —— 里面是公司名、服务器位置这些，"
                 "不能放在公开的云端站点。请在本地打开 http://127.0.0.1:8765。")


class FactError(ValueError):
    pass


def _local_only() -> None:
    if config.CATALOG_ONLY:
        raise FactError(CLOUD_REFUSAL)


# --------------------------------------------------------------------------- 存取
def _blank() -> dict:
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    items = []
    for i, kind in enumerate(KIND_ORDER):
        meta = KINDS[kind]
        if not meta["seed"]:
            continue
        items.append({
            "id": "f-" + secrets.token_hex(4),
            "kind": kind,
            "title": meta["seed"],
            "value": "",
            "tags": [],
            "order": i,
            "created": now,
            "updated": now,
        })
    return {"version": 1, "updated": now, "items": items}


def _load() -> dict:
    if not FACTS_FILE.exists():
        data = _blank()
        _save(data)
        return data
    try:
        data = json.loads(FACTS_FILE.read_text(encoding="utf-8"))
    except Exception:
        # 文件坏了不要紧：这些是用户自己填的几行字，重来一遍成本很低。
        # 但要留个备份，别把人写的东西悄悄抹掉。
        try:
            FACTS_FILE.replace(FACTS_FILE.with_suffix(".broken.json"))
        except Exception:
            pass
        data = _blank()
        _save(data)
        return data
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        data = _blank()
        _save(data)
    for it in data["items"]:
        it.setdefault("tags", [])
        it.setdefault("created", it.get("updated") or "")
        it.setdefault("order", KIND_ORDER.index(it.get("kind"))
                      if it.get("kind") in KINDS else 99)
    return data


def _save(data: dict) -> None:
    data["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    FACTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FACTS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(FACTS_FILE)
    try:
        if not config.CATALOG_ONLY:
            FACTS_FILE.chmod(0o600)
    except Exception:
        pass


def _clean_kind(kind: str) -> str:
    k = (kind or "").strip()
    if k in KINDS:
        return k
    for key, meta in KINDS.items():            # 也接受中文「公司」「服务器」这种写法
        if k and (k == meta["label"] or k in meta["label"]):
            return key
    raise FactError(f"不认识这一类：{kind}。可选：{'、'.join(KINDS)}")


def _clean_text(value, limit: int) -> str:
    return re.sub(r"\s+$", "", str(value or "")).strip()[:limit]


def _filled(it: dict) -> bool:
    return bool((it.get("value") or "").strip())


# --------------------------------------------------------------------------- 对外
def list_items(kind: str = "", include_empty: bool = True) -> list[dict]:
    """按类别、再按更新时间排。空槽位也返回（面板要显示「还没填」）。"""
    _local_only()
    with _LOCK:
        data = _load()
    want = ""
    if kind:
        try:
            want = _clean_kind(kind)
        except FactError:
            want = ""
    rows = [it for it in data["items"] if not want or it.get("kind") == want]
    if not include_empty:
        rows = [it for it in rows if _filled(it)]
    rows.sort(key=lambda it: (it.get("order", 99), it.get("kind", ""),
                              -_ts(it.get("updated"))))
    for it in rows:
        it["filled"] = _filled(it)
        it["kind_label"] = KINDS.get(it.get("kind"), {}).get("label", "其他")
    return rows


def get(fid: str) -> dict | None:
    _local_only()
    with _LOCK:
        data = _load()
    for it in data["items"]:
        if it.get("id") == fid:
            it = dict(it)
            it["filled"] = _filled(it)
            it["kind_label"] = KINDS.get(it.get("kind"), {}).get("label", "其他")
            return it
    return None


def add(kind: str, title: str, value: str = "", tags=None) -> dict:
    _local_only()
    k = _clean_kind(kind)
    t = _clean_text(title, MAX_TITLE) or KINDS[k]["label"]
    v = _clean_text(value, MAX_VALUE)
    if not v:
        raise FactError("内容不能是空的 —— 空的一条记了也没用")
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    it = {"id": "f-" + secrets.token_hex(4), "kind": k, "title": t, "value": v,
          "tags": _tags(tags), "order": KIND_ORDER.index(k), "created": now, "updated": now}
    with _LOCK:
        data = _load()
        data["items"].append(it)
        _save(data)
    return get(it["id"]) or it


def patch(fid: str, **fields) -> dict:
    """改一条。只改传进来的字段 —— 面板里改一个字段不该把别的字段清空。"""
    _local_only()
    with _LOCK:
        data = _load()
        for it in data["items"]:
            if it.get("id") != fid:
                continue
            if "kind" in fields and fields["kind"]:
                k = _clean_kind(fields["kind"])
                it["kind"] = k
                it["order"] = KIND_ORDER.index(k)
            if "title" in fields:
                it["title"] = _clean_text(fields["title"], MAX_TITLE) or it.get("title", "")
            if "value" in fields:
                it["value"] = _clean_text(fields["value"], MAX_VALUE)
            if "tags" in fields:
                it["tags"] = _tags(fields["tags"])
            it["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
            _save(data)
            break
        else:
            raise FactError("没有这一条（可能已经被删了）")
    return get(fid) or {}


def remove(fid: str) -> bool:
    _local_only()
    with _LOCK:
        data = _load()
        before = len(data["items"])
        data["items"] = [it for it in data["items"] if it.get("id") != fid]
        if len(data["items"]) == before:
            return False
        _save(data)
    return True


def _tags(raw) -> list[str]:
    if isinstance(raw, list):
        parts = raw
    else:
        parts = re.split(r"[,，\s]+", str(raw or ""))
    return [p.strip()[:24] for p in parts if p and p.strip()][:8]


def _ts(text: str) -> float:
    try:
        return time.mktime(time.strptime(str(text), "%Y-%m-%d %H:%M:%S"))
    except Exception:
        return 0.0


def stats() -> dict:
    _local_only()
    with _LOCK:
        data = _load()
    items = data.get("items") or []
    filled = [it for it in items if _filled(it)]
    per = {k: sum(1 for it in filled if it.get("kind") == k) for k in KIND_ORDER}
    return {"total": len(items), "filled": len(filled), "per_kind": per,
            "updated": data.get("updated", ""),
            "kinds": [{"id": k, "label": KINDS[k]["label"], "hint": KINDS[k]["hint"]}
                      for k in KIND_ORDER]}


# --------------------------------------------------------------------------- 给提示词
def brief(max_items: int = 12, max_chars: int = 1500) -> str:
    """拼进 system prompt 的那一段。

    短是硬要求：这段每轮都要付费，而且太长会把真正的任务挤出去。
    所以只给**填过的**条目，超过 max_items 就按类别挑前几条，
    剩下的告诉它「还有 N 条，用 facts 工具查」—— 它会查，只要知道有。
    """
    try:
        rows = list_items(include_empty=False)
    except Exception:
        # 云端读不到（那是故意的）：**返回空串而不是抛错**。
        # 拼提示词这条路不能因为「这台机器不该有档案」而整个挂掉 ——
        # 崩在这儿，用户连聊天都发不出去，还看不懂为什么。
        return ""
    if not rows:
        return ""
    # 每类先来一条，保证公司名、服务器这种最硬的字段一定在场
    picked, seen = [], set()
    for it in rows:
        if it["kind"] not in seen:
            seen.add(it["kind"])
            picked.append(it)
    for it in rows:
        if len(picked) >= max_items:
            break
        if it not in picked:
            picked.append(it)

    lines = ["", "## 记住的事（用户自己填的，不是猜的）",
             "写文档、填表、起名字、写部署说明时**直接用这里的**；这里没有的，先问，不要编。"
             "编一个错的公司名，比留空难看得多。"]
    used = 0
    for it in picked:
        val = re.sub(r"\s*\n\s*", " / ", it["value"]).strip()
        line = f"- {it['kind_label']}·{it['title']}：{val}"
        if used + len(line) > max_chars:
            break
        lines.append(line[:400])
        used += len(line)
    rest = len(rows) - len(picked)
    if rest > 0:
        lines.append(f"- （还有 {rest} 条，用 facts 工具 action=list 查完整的）")
    lines.append("")
    return "\n".join(lines)


def cloud_blocked() -> bool:
    return bool(config.CATALOG_ONLY)
