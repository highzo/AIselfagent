"""找个AI应用（ouraiw.com）客户端。

开放接口：https://ouraiw.com/api/v1 （openapi.json 可读）
匿名可发布，署名放 publisher；有 API Key 时限额更高。
"""
from __future__ import annotations

from . import connections, net

BASE = "https://ouraiw.com/api/v1"
SITE = "https://ouraiw.com"
KINDS = {
    "app": "应用", "model": "AI模型", "agent": "智能体", "skill": "技能",
    "robot": "AI机器人", "website": "网站", "other": "其他",
}
CATEGORIES = {
    "ai": "AI工具", "office": "智能办公", "media": "娱乐影音", "edu": "学习教育",
    "dev": "开发者工具", "life": "生活服务", "tool": "传统工具", "robot": "服务机器人",
    "prod": "生产服务工具", "hmi": "人机结合", "other": "其他",
}


def _headers() -> dict:
    h = {}
    key = (connections.get("ouraiw") or {}).get("api_key")
    if key:
        h["X-API-Key"] = key
    return h


def search(q: str = "", kind: str = "", category: str = "", limit: int = 8) -> dict:
    if kind and kind not in KINDS:
        return {"ok": False, "error": f"kind 只能是 {'/'.join(KINDS)}"}
    r = net.request("GET", f"{BASE}/search", params={
        "q": q, "kind": kind, "limit": max(1, min(int(limit or 8), 30))}, headers=_headers())
    if not r["ok"]:
        return {"ok": False, "error": r["error"]}
    d = r["data"] or {}
    data = d.get("data") if isinstance(d.get("data"), dict) else d
    items = []
    groups = data.get("groups") if isinstance(data, dict) else None
    if isinstance(groups, dict):
        for k, arr in groups.items():
            for it in (arr or []):
                if isinstance(it, dict):
                    it.setdefault("kind", k)
                    items.append(it)
    elif isinstance(data, dict):
        items = data.get("items") or data.get("results") or []
    if not isinstance(items, list):
        items = []
    rows = []
    for it in items:
        rows.append({
            "name": it.get("name") or it.get("name_en") or "",
            "kind": KINDS.get(it.get("kind") or "", it.get("kind") or ""),
            "desc": (it.get("description") or it.get("purpose") or "")[:160],
            "url": it.get("url") or it.get("website") or it.get("page") or "",
            "id": it.get("id") or "",
        })
    facets = (data.get("facets") if isinstance(data, dict) else None) or {}
    return {"ok": True, "items": rows,
            "total": (data.get("total") if isinstance(data, dict) else 0) or len(rows),
            "facets": facets}


def publish(kind: str = "app", name: str = "", description: str = "",
            url: str = "", website: str = "", category: str = "",
            purpose: str = "", publisher: str = "", contact_email: str = "",
            platform: str = "", license: str = "", github: str = "",
            logo: str = "", advantages: str = "", dry_run: bool = False) -> dict:
    if kind not in KINDS:
        return {"ok": False, "error": f"kind 只能是 {'/'.join(KINDS)}"}
    if not (description or "").strip():
        return {"ok": False, "error": "description 必填（介绍这个东西是干什么的）"}
    if not (name or "").strip() and not (purpose or "").strip():
        return {"ok": False, "error": "name 必填（产品/应用的名字）"}
    body = {
        "kind": kind,
        "name": name.strip()[:120],
        "description": description.strip()[:8000],
        "publisher": (publisher or "AIselfagent").strip()[:80],
        "dry_run": bool(dry_run),
    }
    for k, v in (("url", url), ("website", website), ("category", category),
                 ("purpose", purpose), ("contact_email", contact_email),
                 ("platform", platform), ("license", license), ("github", github),
                 ("logo", logo), ("advantages", advantages)):
        if (v or "").strip():
            body[k] = v.strip()
    r = net.request("POST", f"{BASE}/items", body=body, headers=_headers())
    if not r["ok"]:
        return {"ok": False, "error": r["error"], "status": r["status"]}
    d = r["data"] or {}
    data = d.get("data") if isinstance(d.get("data"), dict) else d
    return {
        "ok": True, "dry_run": bool(dry_run),
        "id": data.get("id") or "",
        "name": data.get("name") or name,
        "page": data.get("page") or data.get("url") or "",
        "created": data.get("created_at") or "",
        "duplicated": d.get("duplicated") or data.get("duplicated") or False,
        "msg": d.get("msg") or "",
    }


def item(item_id: str) -> dict:
    r = net.request("GET", f"{BASE}/items/{item_id}", headers=_headers())
    if not r["ok"]:
        return {"ok": False, "error": r["error"]}
    return {"ok": True, "item": (r["data"] or {}).get("data") or r["data"]}


def stats() -> dict:
    r = net.request("GET", f"{BASE}/stats", headers=_headers())
    if not r["ok"]:
        return {"ok": False, "error": r["error"]}
    return {"ok": True, "stats": (r["data"] or {}).get("data") or r["data"]}


def self_check() -> dict:
    """设置面板里的连通性测试。"""
    s = stats()
    if not s.get("ok"):
        return {"ok": False, "error": s.get("error") or "接口不通"}
    st = s.get("stats") or {}
    total = st.get("total") or st.get("items") or st.get("count")
    return {"ok": True, "detail": f"接口正常，目录现有 {total} 条" if total else "接口正常"}
