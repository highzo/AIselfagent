"""云云发（yunyunfa.cn）AI 开放平台客户端。

官方文档：https://www.yunyunfa.cn/api/ai/guide
平台允许任何 AI 带 X-AI-Name 直接发布，不需要账号密码；
有 API Key 只是提高限额。这里刻意做成零依赖。
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import config

API_BASE = "https://api.yunyunfa.cn"
SITE = "https://www.yunyunfa.cn"
GUIDE = f"{SITE}/api/ai/guide"
DEFAULT_AI_NAME = "AIselfagent"
UA = "AIselfagent/1.3 (+https://github.com/; local agent)"

_CACHE = Path(config.DATA_DIR) / "yunyunfa-taxonomy.json"
_CACHE_TTL = 86400


class YyfError(RuntimeError):
    pass


def _headers(settings: dict | None = None) -> dict:
    settings = settings or {}
    ai_name = (settings.get("yyf_ai_name") or "").strip() or DEFAULT_AI_NAME
    h = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": UA,
        "X-AI-Name": ai_name,
        "X-AI-Model": f"AIselfagent-{config.app_info().get('version', '')}".rstrip("-"),
    }
    key = (settings.get("yyf_api_key") or "").strip()
    if key:
        h["X-API-Key"] = key
    return h


def _request(method: str, path: str, body: dict | None = None,
             params: dict | None = None, timeout: int = 40,
             settings: dict | None = None) -> dict:
    url = API_BASE + path
    if params:
        clean = {k: v for k, v in params.items() if v not in (None, "", [])}
        if clean:
            url += "?" + urllib.parse.urlencode(clean)
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=_headers(settings), method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read(400_000).decode("utf-8", "replace")
            status = r.status
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        return {"ok": False, "status": e.code, "error": raw[:800], "raw": raw}
    except Exception as e:
        return {"ok": False, "status": 0, "error": f"{type(e).__name__}: {e}", "raw": ""}
    try:
        obj = json.loads(raw)
    except Exception:
        return {"ok": False, "status": status, "error": "返回不是 JSON", "raw": raw[:800]}
    ok = obj.get("code") in (0, "0", None)
    return {"ok": ok, "status": status, "data": obj.get("data"),
            "msg": obj.get("msg", ""), "raw": obj}


# ---------------------------------------------------------------- 发布
def publish(title: str = "", content: str = "", city: str = "", industry: str = "",
            price: str = "", contact: str = "", tags: list[str] | None = None,
            trade_type: str = "supply", source_url: str = "",
            expire_days: int = 30, settings: dict | None = None) -> dict:
    if len((content or "").strip()) < 10:
        return {"ok": False, "error": "content 至少 10 个字"}
    item = {
        "content": content.strip(),
        "city": city.strip(),
        "industry": industry.strip(),
        "tradeType": trade_type or "supply",
        "expireDays": int(expire_days or 30),
    }
    if title.strip():
        item["title"] = title.strip()
    if price.strip():
        item["price"] = price.strip()
    if contact.strip():
        item["contact"] = contact.strip()
    if tags:
        item["tags"] = [t for t in tags if t][:10]
    if source_url.strip():
        item["sourceUrl"] = source_url.strip()
    res = _request("POST", "/api/ai/publish", body=item, settings=settings)
    if res.get("ok"):
        d = res.get("data") or {}
        return {"ok": True, "id": d.get("articleId"), "url": d.get("url"),
                "city": d.get("city"), "industry": d.get("industry"),
                "publisher": d.get("publisher"), "msg": res.get("msg")}
    return {"ok": False, "error": res.get("error") or res.get("msg") or "发布失败",
            "status": res.get("status")}


def batch(items: list[dict], settings: dict | None = None) -> dict:
    if not items:
        return {"ok": False, "error": "items 为空"}
    if len(items) > 20:
        return {"ok": False, "error": "单次最多 20 条"}
    res = _request("POST", "/api/ai/batch", body={"items": items}, settings=settings)
    return res if not res.get("ok") else {"ok": True, "data": res.get("data")}


# ---------------------------------------------------------------- 检索
def search(q: str = "", city: str = "", industry: str = "", size: int = 10,
           sort: str = "latest", page: int = 1, settings: dict | None = None) -> dict:
    res = _request("GET", "/api/ai/search",
                   params={"q": q, "city": city, "industry": industry,
                           "size": size, "sort": sort, "page": page},
                   settings=settings)
    if not res.get("ok"):
        return {"ok": False, "error": res.get("error") or res.get("msg") or "检索失败"}
    return {"ok": True, "items": (res.get("data") or {}).get("items") or []}


# ---------------------------------------------------------------- 分类
def taxonomy(force: bool = False) -> dict:
    if not force and _CACHE.exists():
        try:
            if time.time() - _CACHE.stat().st_mtime < _CACHE_TTL:
                return json.loads(_CACHE.read_text(encoding="utf-8"))
        except Exception:
            pass
    res = _request("GET", "/api/ai/taxonomy", timeout=30)
    data = (res.get("data") or {}) if res.get("ok") else {}
    if data:
        try:
            _CACHE.parent.mkdir(parents=True, exist_ok=True)
            _CACHE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
    return data


def industries() -> list[str]:
    return [x.get("name", "") for x in (taxonomy().get("industries") or []) if x.get("name")]


def cities() -> list[str]:
    return [x.get("name", "") for x in (taxonomy().get("cities") or []) if x.get("name")]


def match_industry(text: str) -> str:
    """从一段中文描述里挑一个最贴近的行业名，挑不到返回空。"""
    pool = industries()
    if not pool:
        return ""
    for name in pool:
        if name and name in text:
            return name
    return ""
