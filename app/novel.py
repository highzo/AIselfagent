"""找个AI写小说（story.highzo.top）客户端。

站点规则（2026-11 实测，写死在这里，别让模型自己猜）：

- 写作必须真实账号，访客账号调 /api/write/start 会 403 login_required；
- POST /api/write/start {novelId, chapters} 接单后立刻返回 job，
  里面有 checkAfter（建议多少秒后再查）、perChapterSec（每章约多少秒）、
  remainingSec（还剩多少秒）、finishAt、percent、step、msg；
- 一章约 2000 字、约 2 分钟；多章按章数线性叠加；
- 回查间隔就按 checkAfter 来，别自己定 3 秒一次 —— 站点会限流；
- 正文由站点引擎写（大纲 → 三段推进 → 去 AI 味七关 → 字数验收），
  本地不要再手写章节去「假装」完成了。
"""
from __future__ import annotations

import json
import pathlib
import time

from . import net

STORY = "https://story.highzo.top"
ROOT = pathlib.Path(__file__).resolve().parent.parent
SESSION_FILE = ROOT / "data" / "novel_session.json"

ERR_STALE = "牌不存在"


# ------------------------------------------------------------------ 会话
def _session() -> dict:
    try:
        return json.loads(SESSION_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save(tok: str, account: str = "", name: str = "") -> None:
    SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
    old = _session()
    SESSION_FILE.write_text(json.dumps({
        "token": tok,
        "account": account or old.get("account", ""),
        "name": name or old.get("name", ""),
        "saved_at": int(time.time()),
    }, ensure_ascii=False, indent=1), encoding="utf-8")


def token() -> str:
    return str(_session().get("token") or "")


def _hdr() -> dict:
    t = token()
    return {"Authorization": f"Bearer {t}"} if t else {}


def _req(method: str, path: str, body=None, params=None, timeout: int = 30, auth=True) -> dict:
    r = net.request(method, STORY + path, body=body, params=params,
                    headers=_hdr() if auth else None, timeout=timeout)
    # 站点把错误塞在 200/401 里：{"code":"login_required"} / {"code":"bad_credentials","error":"账号或密码不对"}
    d = r.get("data")
    if isinstance(d, dict) and d.get("error") \
            and not any(k in d for k in ("job", "novel", "novels", "token", "user", "prefs")):
        msg = str(d.get("error"))
        code = str(d.get("code") or "")
        if (code == "login_required" or "login required" in msg.lower()
                or msg.lower() == "unauthorized" or r.get("status") == 401):
            return {"ok": False, "need_login": True,
                    "error": "写作要真实账号（访客账号不行）。先 novel_studio(action=login, account=…, password=…)"}
        return {"ok": False, "error": msg}
    if r.get("status") == 401:
        return {"ok": False, "need_login": True,
                "error": "还没登录找小说站（写作必须真实账号）。先 novel_studio(action=login, account=…, password=…)"}
    return r


def login(account: str, password: str) -> dict:
    if not (account or "").strip() or not (password or "").strip():
        return {"ok": False, "error": "账号和密码都要填"}
    r = _req("POST", "/api/auth/login",
             body={"account": account.strip(), "password": password}, auth=False)
    if not r["ok"]:
        return {"ok": False, "error": r.get("error") or "登录失败"}
    d = r["data"] or {}
    tok = d.get("token")
    if not tok:
        return {"ok": False, "error": "登录没拿到 token"}
    u = d.get("user") or {}
    _save(tok, account.strip(), u.get("name", ""))
    return {"ok": True, "name": u.get("name", ""), "account": account.strip(),
            "prefs": d.get("prefs") or {}}


def register(account: str, password: str, name: str = "") -> dict:
    if not (account or "").strip():
        return {"ok": False, "error": "账号必填（4 个字符以上，不能有空格）"}
    if not (password or "").strip():
        return {"ok": False, "error": "密码必填"}
    r = _req("POST", "/api/auth/register",
             body={"account": account.strip(), "password": password,
                   "name": (name or account).strip()}, auth=False)
    if not r["ok"]:
        return {"ok": False, "error": r.get("error") or "注册失败"}
    d = r["data"] or {}
    tok = d.get("token")
    if not tok:
        return {"ok": False, "error": "注册没拿到 token"}
    u = d.get("user") or {}
    _save(tok, account.strip(), u.get("name", ""))
    return {"ok": True, "name": u.get("name", ""), "account": account.strip()}


def me() -> dict:
    r = _req("GET", "/api/me")
    if not r["ok"]:
        return r
    d = r["data"] or {}
    u = d.get("user") or {}
    return {"ok": True, "user": u, "prefs": d.get("prefs") or {}}


def logout() -> dict:
    try:
        SESSION_FILE.unlink(missing_ok=True)
    except Exception:
        pass
    return {"ok": True}


# ------------------------------------------------------------------ 书
def _book_row(n: dict) -> dict:
    prog = n.get("progress") or {}
    return {
        "id": n.get("id", ""),
        "title": n.get("title", ""),
        "genre": n.get("genre", ""),
        "blurb": (n.get("blurb") or "")[:120],
        "chapters": n.get("chapterCount", 0),
        "words": n.get("words", 0),
        "target": prog.get("targetWords", 0),
        "percent": prog.get("percent", 0),
        "status": n.get("status", ""),
        "url": f"{STORY}/book/{n.get('id','')}",
    }


def my_books() -> dict:
    r = _req("GET", "/api/mine")
    if not r["ok"]:
        return r
    d = r["data"] or {}
    return {"ok": True, "items": [_book_row(x) for x in (d.get("novels") or [])]}


def book(novel_id: str) -> dict:
    if not novel_id:
        return {"ok": False, "error": "novelId 必填"}
    r = _req("GET", f"/api/novels/{novel_id}", params={"full": "1"})
    if not r["ok"]:
        return r
    n = (r["data"] or {}).get("novel") or {}
    return {"ok": True, "novel": n, "row": _book_row(n)}


def create_book(title: str, blurb: str = "", genre: str = "", topic: str = "") -> dict:
    if not (title or "").strip():
        return {"ok": False, "error": "title 必填（书名叫什么）"}
    body = {"title": title.strip()}
    if (blurb or "").strip():
        body["blurb"] = blurb.strip()[:200]
    if (genre or "").strip():
        body["genre"] = genre.strip()
    if (topic or "").strip():
        body["topic"] = topic.strip()[:300]
    r = _req("POST", "/api/novels", body=body)
    if not r["ok"]:
        return {"ok": False, "error": r.get("error") or "建书失败"}
    n = (r["data"] or {}).get("novel") or {}
    if not n.get("id"):
        return {"ok": False, "error": "建书没拿到 novelId"}
    return {"ok": True, "novelId": n["id"], "row": _book_row(n)}


def delete_book(novel_id: str) -> dict:
    if not novel_id:
        return {"ok": False, "error": "novelId 必填"}
    r = _req("DELETE", f"/api/novels/{novel_id}")
    return {"ok": r["ok"], "error": "" if r["ok"] else (r.get("error") or "删除失败")}


# ------------------------------------------------------------------ 写
def _job(d: dict) -> dict:
    j = (d or {}).get("job") or d or {}
    state = (j.get("state") or "").lower()
    total = int(j.get("total") or 0)
    # 坑：站点里的 done 是「已完成章数」，不是布尔值。
    # 2 章的任务写到第 2 章时 done=1 但 state 还是 running，不能当完成。
    done_ch = int(j.get("done") or 0)
    finished = state in ("done", "finished", "complete", "completed") or \
               (total > 0 and done_ch >= total and state not in ("running", "queued", "pending"))
    return {
        "ok": True,
        "jobId": j.get("id", ""),
        "novelId": j.get("novelId", ""),
        "code": j.get("code", ""),
        "state": state,
        "done": finished,
        "doneChapters": done_ch,
        "step": j.get("step", ""),
        "percent": j.get("percent", 0),
        "msg": j.get("msg", ""),
        "chapterNow": j.get("chapterNow", 0),
        "total": total,
        "words": j.get("words", 0),
        "elapsedSec": j.get("elapsedSec", 0),
        "remainingSec": j.get("remainingSec", 0),
        "perChapterSec": j.get("perChapterSec", 0),
        # 站点给的建议回查间隔，别自己拍脑袋
        "checkAfter": j.get("checkAfter", 0),
        "finishAt": j.get("finishAt", 0),
        "model": j.get("model", ""),
        "error": j.get("error", ""),
    }


def start(novel_id: str, chapters: int = 1) -> dict:
    if not novel_id:
        return {"ok": False, "error": "novelId 必填（先 create 或在 books 里挑一本）"}
    try:
        n = max(1, min(int(chapters or 1), 20))
    except Exception:
        n = 1
    r = _req("POST", "/api/write/start",
             body={"novelId": novel_id, "chapters": n}, timeout=40)
    if not r["ok"]:
        msg = r.get("error") or "接单失败"
        if "novel not found" in msg.lower():
            msg = "找不到这本书（novelId 不对，或不是当前账号的书）"
        return {"ok": False, "error": msg, "need_login": r.get("need_login", False)}
    d = r["data"] or {}
    out = _job(d)
    out["message"] = d.get("message", "")
    return out


def job(job_id: str) -> dict:
    if not job_id:
        return {"ok": False, "error": "jobId 必填"}
    r = _req("GET", f"/api/write/job/{job_id}", timeout=25)
    if not r["ok"]:
        return {"ok": False, "error": r.get("error") or "查不到任务"}
    return _job(r["data"] or {})


def current() -> dict:
    r = _req("GET", "/api/write/current", timeout=20)
    if not r["ok"]:
        return r
    d = r["data"] or {}
    if not d.get("job"):
        return {"ok": True, "job": None}
    return _job(d)


def stop(job_id: str) -> dict:
    if not job_id:
        return {"ok": False, "error": "jobId 必填"}
    r = _req("POST", f"/api/write/stop/{job_id}", timeout=25)
    return {"ok": r["ok"], "error": "" if r["ok"] else (r.get("error") or "停止失败")}


def _sleep(seconds: float, stop=None) -> bool:
    left = float(seconds)
    while left > 0:
        if stop and stop():
            return True
        chunk = min(1.0, left)
        time.sleep(chunk)
        left -= chunk
    return bool(stop and stop())


def wait(job_id: str, seed: dict | None = None, timeout: int = 300, tick=None,
         stop=None) -> dict:
    """按站点给的 checkAfter 回查，等到写完或超时。

    tick(job, elapsed) 在每次真正查询之前调用，用来给界面推进度。
    不 tick 也不会多发请求；一次 wait 的请求数 ≈ timeout / checkAfter。
    """
    t0 = time.time()
    last = seed or {}
    left = timeout
    # 站点要求 start 后过 checkAfter 秒再查，先照着睡，别一接单就戳
    if last:
        gap = int(last.get("checkAfter") or 0) - int(last.get("elapsedSec") or 0)
        if gap > 0:
            if tick:
                tick(last, 0)
            if _sleep(min(gap, left), stop):
                return {"ok": False, "stopped": True, "jobId": job_id}
            left = timeout - (time.time() - t0)
    while True:
        cur = job(job_id)
        if not cur.get("ok"):
            return cur
        last = cur
        if cur.get("done"):
            return cur
        if (cur.get("state") or "") in ("error", "failed", "fail", "stopped"):
            return {"ok": False, "error": cur.get("error") or cur.get("msg") or "写作失败",
                    "jobId": job_id, "state": cur.get("state")}
        left = timeout - (time.time() - t0)
        if left <= 0:
            rest = max(0, int(cur.get("remainingSec") or 0))
            nxt = max(10, int(cur.get("checkAfter") or 20))
            return {**cur, "pending": True,
                    "note": f"还剩约 {rest} 秒；按站点规则等 {nxt} 秒再查一次就行"}
        step = max(5, min(int(cur.get("checkAfter") or 15), int(left)))
        if tick:
            tick(cur, int(time.time() - t0))
        if _sleep(step, stop):
            return {"ok": False, "stopped": True, "jobId": job_id,
                    "note": "用户要求停止，等待被打断。"}


# ------------------------------------------------------------------ 其他
def polish(text: str) -> dict:
    if not (text or "").strip():
        return {"ok": False, "error": "text 必填"}
    r = _req("POST", "/api/ai/polish", body={"text": text[:20000]}, timeout=260)
    if not r["ok"]:
        return {"ok": False, "error": r.get("error") or "去 AI 味失败"}
    d = r["data"] or {}
    return {"ok": True, "text": d.get("text") or d.get("polished") or "",
            "score": d.get("score"), "changes": d.get("changes")}


def chapter_text(novel_id: str, index: int = 0) -> dict:
    r = book(novel_id)
    if not r.get("ok"):
        return r
    chs = (r.get("novel") or {}).get("chapters") or []
    if not chs:
        return {"ok": True, "text": "", "note": "这本书还没有章节"}
    idx = max(0, min(int(index or 0), len(chs) - 1))
    c = chs[idx]
    return {"ok": True, "title": c.get("title", ""), "words": c.get("words", 0),
            "text": c.get("body") or c.get("bodyText") or "", "count": len(chs)}


def self_check() -> dict:
    r = net.request("GET", f"{STORY}/api/novels", params={"limit": 1}, timeout=20)
    if not r["ok"]:
        return {"ok": False, "error": r.get("error") or "站点不通"}
    tk = token()
    if not tk:
        return {"ok": True, "detail": "站点可访问；还没登录写作账号（写作要真实账号）"}
    m = me()
    if not m.get("ok"):
        return {"ok": True, "detail": "站点可访问；登录态已失效，需要重新登录"}
    u = m.get("user") or {}
    return {"ok": True, "detail": f"站点可访问；已登录 {u.get('name') or u.get('account')}；可写书"}
