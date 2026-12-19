"""极简 HTTP 客户端（零依赖），给各站点客户端共用。"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

UA = "AIselfagent (+local agent; contact: user)"


def request(method: str, url: str, body: dict | list | None = None,
            params: dict | None = None, headers: dict | None = None,
            timeout: int = 45, limit: int = 600_000) -> dict:
    """返回 {ok, status, data, text, error}；data 是解析后的 JSON（解析不了为 None）。"""
    if params:
        clean = {k: v for k, v in params.items() if v not in (None, "", [], {})}
        if clean:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(clean)
    data = None
    h = {"Accept": "application/json, text/plain, */*", "User-Agent": UA}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        h["Content-Type"] = "application/json; charset=utf-8"
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read(limit).decode("utf-8", "replace")
            status = r.status
            final = r.geturl()
    except urllib.error.HTTPError as e:
        raw = e.read(limit).decode("utf-8", "replace")
        obj = _maybe_json(raw)
        return {"ok": False, "status": e.code, "data": obj, "text": raw,
                "error": _err_text(obj, raw, e.code), "url": url}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "status": 0, "data": None, "text": "",
                "error": f"{type(e).__name__}: {e}", "url": url}
    obj = _maybe_json(raw)
    ok = 200 <= status < 400
    # 站点常把错误塞进 200 响应里
    if isinstance(obj, dict):
        if obj.get("code") not in (None, 0, "0", 200, "200") and ("msg" in obj or "message" in obj):
            ok = False
        if obj.get("ok") is False or obj.get("success") is False:
            ok = False
    return {"ok": ok, "status": status, "data": obj, "text": raw,
            "error": "" if ok else _err_text(obj, raw, status), "url": final}


def _maybe_json(raw: str):
    try:
        return json.loads(raw)
    except Exception:
        return None


def _err_text(obj, raw: str, status: int) -> str:
    if isinstance(obj, dict):
        for k in ("msg", "message", "error", "detail"):
            v = obj.get(k)
            if isinstance(v, str) and v:
                return v[:400]
            if isinstance(v, dict):
                for kk in ("message", "msg", "code"):
                    if v.get(kk):
                        return str(v.get(kk))[:400]
    return (raw or f"HTTP {status}")[:400]
