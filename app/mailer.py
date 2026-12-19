"""以买邮 ManyMail（hzhigzho.cn）客户端：邮件营销与群发。

开放接口：https://api.hzhigzho.cn/api/v1
- 匿名可注册账号，拿到 token；
- 加发件箱需要邮箱 + 授权码（QQ/163 用授权码，不是登录密码）；
- 群发按分组或邮箱列表建任务，可立即启动。

token 存在 data/connections.json 的 mail 项里；界面上可以"退出登录"清掉。
"""
from __future__ import annotations

import re

from . import connections, net

BASE = "https://api.hzhigzho.cn/api/v1"
SITE = "https://www.hzhigzho.cn"
APP = "https://www.hzhigzho.cn/app/"


def _token() -> str:
    return (connections.get("mail") or {}).get("token") or ""


def _h() -> dict:
    t = _token()
    return {"Authorization": f"Bearer {t}"} if t else {}


def _call(method: str, path: str, body: dict | None = None,
          params: dict | None = None, timeout: int = 60) -> dict:
    r = net.request(method, BASE + path, body=body, params=params,
                    headers=_h(), timeout=timeout)
    d = r["data"] if isinstance(r["data"], dict) else {}
    if not r["ok"]:
        return {"ok": False, "error": r["error"] or "请求失败", "status": r["status"]}
    return {"ok": True, "data": d.get("data") if "data" in d else d,
            "msg": d.get("message") or d.get("msg") or ""}


def _need_login() -> dict | None:
    if not _token():
        return {"ok": False,
                "error": ("还没登录以买邮。先让用户在设置 → 接入服务里登录，"
                          "或者用 mailer(action=register) 注册一个；"
                          "有了账号再把邮箱和授权码加进发件箱。")}
    return None


# ---------------------------------------------------------------- 账号
def register(username: str = "", password: str = "") -> dict:
    if not username or not password:
        return {"ok": False, "error": "username 和 password 必填"}
    r = _call("POST", "/agent/register", {"username": username.strip(),
                                          "password": password})
    if not r["ok"]:
        return r
    d = r["data"] or {}
    tok = d.get("token") or ""
    if not tok:
        return {"ok": False, "error": "注册成功但没拿到 token"}
    connections.update("mail", {"token": tok, "username": username.strip(),
                                "account": username.strip()})
    return {"ok": True, "username": username.strip(),
            "note": "账号已建好并保存了登录状态；接下来加发件箱（邮箱 + 授权码）"}


def login(username: str = "", password: str = "") -> dict:
    if not username or not password:
        return {"ok": False, "error": "username 和 password 必填"}
    r = _call("POST", "/agent/login", {"username": username.strip(), "password": password})
    if not r["ok"]:
        return r
    d = r["data"] or {}
    tok = d.get("token") or ""
    if not tok:
        return {"ok": False, "error": "登录没拿到 token"}
    connections.update("mail", {"token": tok, "username": username.strip(),
                                "account": username.strip()})
    return {"ok": True, "username": username.strip()}


def logout() -> dict:
    connections.clear("mail")
    return {"ok": True, "note": "已退出以买邮（凭证和浏览器登录态都清了）"}


def presets(email: str = "") -> dict:
    if not email:
        return {"ok": False, "error": "email 必填"}
    r = _call("GET", "/agent/presets", params={"email": email.strip()})
    if not r["ok"]:
        return r
    d = r["data"] or {}
    p = d.get("preset") or {}
    return {"ok": True, "provider": p.get("provider", ""), "smtp_host": p.get("smtp_host", ""),
            "smtp_port": p.get("smtp_port"), "imap_host": p.get("imap_host", ""),
            "hint": p.get("hint", ""), "matched": p.get("matched")}


def me() -> dict:
    miss = _need_login()
    if miss:
        return miss
    r = _call("GET", "/agent/me")
    if not r["ok"]:
        return r
    d = r["data"] or {}
    return {"ok": True,
            "account": d.get("username") or d.get("email") or "",
            "senders": d.get("sender_total") or d.get("max_senders"),
            "contacts": d.get("contact_total"),
            "categories": [c.get("name") for c in (d.get("categories") or [])],
            "next_steps": d.get("next_steps") or []}


# ---------------------------------------------------------------- 发件箱
def senders() -> dict:
    miss = _need_login()
    if miss:
        return miss
    r = _call("GET", "/agent/senders")
    if not r["ok"]:
        return r
    d = r["data"] or {}
    items = d.get("items") or []
    return {"ok": True, "items": [
        {"email": x.get("email"), "id": x.get("id") or x.get("_id"),
         "from_name": x.get("from_name"), "daily_limit": x.get("daily_limit"),
         "status": x.get("status")} for x in items],
        "total": d.get("total") or len(items)}


def add_sender(email: str = "", auth_code: str = "", from_name: str = "",
               daily_limit: int = 200, password: str = "",
               smtp_host: str = "", smtp_port: int | None = None) -> dict:
    miss = _need_login()
    if miss:
        return miss
    if not email or not (auth_code or password):
        return {"ok": False,
                "error": ("email 和 auth_code 必填。auth_code 是邮箱的 SMTP 授权码"
                          "（QQ/163 在网页版设置里开启 SMTP 后生成），不是登录密码")}
    body = {"email": email.strip(), "auth_code": (auth_code or password).strip()}
    if from_name:
        body["from_name"] = from_name.strip()
    if daily_limit:
        body["daily_limit"] = int(daily_limit)
    if smtp_host:
        body["smtp_host"] = smtp_host
    if smtp_port:
        body["smtp_port"] = int(smtp_port)
    r = _call("POST", "/agent/senders", body)
    if not r["ok"]:
        return r
    connections.update("mail", {"email": email.strip(),
                                "account": email.strip()})
    return {"ok": True, "email": email.strip(),
            "note": "发件箱已添加；建议先发一封测试信给用户自己的邮箱"}


# ---------------------------------------------------------------- 联系人
def import_contacts(emails: list[str] | str = "", category: str = "",
                    group_size: int = 0) -> dict:
    miss = _need_login()
    if miss:
        return miss
    lst = emails if isinstance(emails, list) else re.split(r"[\s,;，；]+", str(emails or ""))
    lst = [e.strip() for e in lst if e and "@" in e]
    if not lst:
        return {"ok": False, "error": "没有有效的邮箱地址"}
    body = {"emails": lst[:5000]}
    if category:
        body["category"] = category
    if group_size:
        body["group_size"] = int(group_size)
    r = _call("POST", "/agent/contacts", body, timeout=120)
    if not r["ok"]:
        return r
    return {"ok": True, "imported": len(lst), "result": r["data"]}


def find_contacts(q: str = "", limit: int = 10) -> dict:
    miss = _need_login()
    if miss:
        return miss
    r = _call("GET", "/agent/contacts/search", params={"q": q, "limit": limit})
    if not r["ok"]:
        return r
    d = r["data"] or {}
    items = d.get("items") if isinstance(d, dict) else d
    return {"ok": True, "items": items or []}


# ---------------------------------------------------------------- 发信
def send(to: str = "", subject: str = "", content: str = "", html: bool = False) -> dict:
    miss = _need_login()
    if miss:
        return miss
    if not to or not subject or not content:
        return {"ok": False, "error": "to / subject / content 都要有"}
    r = _call("POST", "/agent/send", {"to": to.strip(), "subject": subject.strip(),
                                      "content": content, "html": bool(html)}, timeout=120)
    if not r["ok"]:
        return r
    return {"ok": True, "result": r["data"], "to": to.strip()}


def broadcast(subject: str = "", content: str = "", emails: list | str = "",
              categories: list | str = "", start: bool = True,
              html: bool = False, name: str = "", batch_size: int = 0,
              send_interval: int = 0) -> dict:
    miss = _need_login()
    if miss:
        return miss
    if not subject or not content:
        return {"ok": False, "error": "subject 和 content 必填"}
    body = {"subject": subject.strip(), "content": content, "html": bool(html),
            "start": bool(start)}
    if isinstance(emails, str):
        emails = [e.strip() for e in re.split(r"[\s,;，；]+", emails) if "@" in e]
    if emails:
        body["emails"] = emails[:5000]
    if categories:
        body["categories"] = [categories] if isinstance(categories, str) else categories
    for k, v in (("name", name), ("batch_size", batch_size), ("send_interval", send_interval)):
        if v:
            body[k] = v
    r = _call("POST", "/agent/broadcast", body, timeout=120)
    if not r["ok"]:
        return r
    return {"ok": True, "result": r["data"],
            "note": "任务已建" + ("并启动" if start else "（未启动）") + "；进度用 mailer(action=tasks) 查"}


def tasks(status: str = "", limit: int = 10) -> dict:
    miss = _need_login()
    if miss:
        return miss
    r = _call("GET", "/agent/tasks", params={"status": status, "limit": limit})
    if not r["ok"]:
        return r
    d = r["data"] or {}
    items = d.get("items") or []
    return {"ok": True, "items": [
        {"id": x.get("id") or x.get("_id"), "name": x.get("name"),
         "subject": x.get("subject"), "status": x.get("status"),
         "total": x.get("total"), "sent": x.get("sent") or x.get("sent_count"),
         "failed": x.get("failed") or x.get("failed_count"),
         "created": x.get("create_at") or x.get("created_at")}
        for x in items], "total": d.get("total") or len(items)}


def task(task_id: str = "") -> dict:
    miss = _need_login()
    if miss:
        return miss
    if not task_id:
        return {"ok": False, "error": "id 必填"}
    r = _call("GET", f"/agent/tasks/{task_id}")
    return r


def inbox(q: str = "", email: str = "", limit: int = 10) -> dict:
    miss = _need_login()
    if miss:
        return miss
    r = _call("GET", "/agent/messages/search", params={"q": q, "email": email, "limit": limit})
    if not r["ok"]:
        return r
    d = r["data"] or {}
    items = d.get("items") if isinstance(d, dict) else d
    return {"ok": True, "items": items or []}


def self_check() -> dict:
    """设置面板测连通：没登录就测公开的 presets。"""
    if _token():
        r = me()
        if r.get("ok"):
            return {"ok": True, "detail": f"已登录 {r.get('account') or ''}，"
                                          f"联系人 {r.get('contacts', 0)} 个"}
        return {"ok": False, "error": r.get("error") or "登录态失效"}
    p = presets("test@qq.com")
    if p.get("ok"):
        return {"ok": True, "detail": "接口正常（未登录，可匿名注册账号）"}
    return {"ok": False, "error": p.get("error") or "接口不通"}
