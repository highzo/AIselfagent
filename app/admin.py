# -*- coding: utf-8 -*-
"""站长后台：一个账号、一个密码，管技能市场，别的都不碰。

为什么不做多用户/权限体系：这台机器上只有一个人管（站长自己）。
多一层角色只会多一堆「谁能删什么」的坑，而收益是零。

几条硬规则（都是被真实事故逼出来的）：
  1. 密码只存 PBKDF2 派生值 + 随机盐，**不存明文**。文件权限 600。
  2. 内置 highzo/highzo123 只用于第一次进门，进门后**强制改密**——
     不改就调用不了任何管理接口（返回 428），不是弹个提示就算了。
  3. 登录失败按 IP 计数，连着错 5 次锁 10 分钟。公网上的扫描器一天能试几千次。
  4. 会话放内存里，12 小时过期，进程重启即失效。改密会踢掉所有旧会话。
  5. 管理接口拒绝 `Access-Control-Allow-Origin: *`，并要求自定义头
     `X-Admin: 1` —— 跨站表单带不上自定义头，等于免 CSRF token。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import shutil
import threading
import time
from pathlib import Path

from . import config

DEFAULT_USER = "highzo"
DEFAULT_PASS = "highzo123"
_FILE: Path = config.DATA_DIR / "admin.json"
_AUDIT: Path = config.DATA_DIR / "admin-audit.log"

_ROUNDS = 260_000
_SESSION_TTL = 12 * 3600
_MAX_FAIL = 5
_FAIL_WINDOW = 600
_LOCK_FOR = 600

_WEAK = {
    "12345678", "123456789", "1234567890", "password", "passw0rd", "qwertyui",
    "11111111", "88888888", "abc12345", "admin123", "highzo123", "aiselfagent",
}

_LOCK = threading.RLock()
_SESS: dict[str, dict] = {}
_FAILS: dict[str, list[float]] = {}

COOKIE = "aiself_admin"


class AdminError(Exception):
    """带 HTTP 状态码的错误。message 直接给用户看。"""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


# ------------------------------------------------------------------ 存储
def _hash(pwd: str, salt: str, rounds: int = _ROUNDS) -> str:
    return hashlib.pbkdf2_hmac("sha256", pwd.encode("utf-8"), bytes.fromhex(salt),
                               rounds).hex()


def _new_record(user: str, pwd: str) -> dict:
    salt = secrets.token_hex(16)
    return {"user": user, "salt": salt, "hash": _hash(pwd, salt), "rounds": _ROUNDS,
            "must_change": True, "updated": time.time(), "created": time.time()}


def _write(rec: dict) -> None:
    _FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = _FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, _FILE)
    try:
        os.chmod(_FILE, 0o600)
    except OSError:
        pass


def _read() -> dict:
    """读账号文件；第一次跑就用内置账号建出来。

    建的时候就把 must_change 置 true —— 「默认密码能用」这件事本身是风险，
    而不是便利。
    """
    try:
        rec = json.loads(_FILE.read_text(encoding="utf-8"))
        if rec.get("hash") and rec.get("salt"):
            return rec
    except (OSError, ValueError):
        pass
    rec = _new_record(DEFAULT_USER, DEFAULT_PASS)
    try:
        _write(rec)
    except OSError:
        pass
    return rec


def audit(action: str, detail: str = "", ip: str = "", who: str = "") -> None:
    """留痕：谁在什么时候删了什么。后台没有第二个管理员，日志就是唯一的交叉验证。"""
    line = json.dumps({"at": time.time(), "who": who, "ip": ip,
                       "action": action, "detail": detail[:400]}, ensure_ascii=False)
    try:
        _AUDIT.parent.mkdir(parents=True, exist_ok=True)
        with open(_AUDIT, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def recent_actions(limit: int = 40) -> list[dict]:
    try:
        lines = _AUDIT.read_text(encoding="utf-8", errors="replace").strip().splitlines()
    except OSError:
        return []
    out = []
    for ln in lines[-limit:][::-1]:
        try:
            out.append(json.loads(ln))
        except ValueError:
            continue
    return out


# ------------------------------------------------------------------ 登录
def _fail_state(ip: str) -> tuple[int, float]:
    now = time.time()
    with _LOCK:
        arr = [t for t in _FAILS.get(ip, []) if now - t < _FAIL_WINDOW]
        _FAILS[ip] = arr
        locked = 0.0
        if len(arr) >= _MAX_FAIL:
            locked = arr[-1] + _LOCK_FOR - now
    return len(arr), max(0.0, locked)


def _note_fail(ip: str) -> None:
    with _LOCK:
        _FAILS.setdefault(ip, []).append(time.time())


def _clear_fail(ip: str) -> None:
    with _LOCK:
        _FAILS.pop(ip, None)


def login(user: str, pwd: str, ip: str = "") -> dict:
    n, locked = _fail_state(ip)
    if locked > 0:
        raise AdminError(f"密码错了 {n} 次，锁 {int(locked // 60) + 1} 分钟。"
                         "如果是你自己在试，等一会儿；如果不像你，说明有人在撞门。", 429)
    rec = _read()
    u_ok = hmac.compare_digest((user or "").strip(), str(rec.get("user") or ""))
    # 用户不存在也要走一次派生，否则响应时间会泄露「这个名字存不存在」
    salt = str(rec.get("salt") or "")
    got = _hash((pwd or ""), salt, int(rec.get("rounds") or _ROUNDS))
    p_ok = hmac.compare_digest(got, str(rec.get("hash") or ""))
    if not (u_ok and p_ok):
        _note_fail(ip)
        left = max(0, _MAX_FAIL - _fail_state(ip)[0])
        audit("login_fail", f"user={user}", ip)
        raise AdminError(f"账号或密码不对（还能试 {left} 次）。", 401)
    _clear_fail(ip)
    tok = secrets.token_urlsafe(32)
    with _LOCK:
        _SESS[tok] = {"user": rec["user"], "exp": time.time() + _SESSION_TTL, "ip": ip}
    audit("login", rec["user"], ip, rec["user"])
    return {"token": tok, "user": rec["user"], "must_change": bool(rec.get("must_change")),
            "expires_in": _SESSION_TTL}


def logout(token: str = "", ip: str = "") -> None:
    with _LOCK:
        rec = _SESS.pop(token, None)
    if rec:
        audit("logout", rec.get("user", ""), ip, rec.get("user", ""))
    return None


def who(token: str) -> dict | None:
    if not token:
        return None
    now = time.time()
    with _LOCK:
        rec = _SESS.get(token)
        if not rec:
            return None
        if rec["exp"] < now:
            _SESS.pop(token, None)
            return None
        rec["exp"] = now + _SESSION_TTL          # 用一次续一次
    return {"user": rec["user"], "must_change": bool(_read().get("must_change"))}


def must_change() -> bool:
    return bool(_read().get("must_change"))


def _check_strength(user: str, pwd: str) -> None:
    p = pwd or ""
    if len(p) < 8:
        raise AdminError("新密码至少 8 位。后台能删别人的提交，太短的密码等于没锁。", 400)
    if p.lower() in _WEAK or p == DEFAULT_PASS:
        raise AdminError("这个密码在公开的弱密码表里，换个别的（别用 12345678、highzo123 这类）。", 400)
    if len(set(p)) < 4:
        raise AdminError("字符太单一了（比如 aaaaaaaa），换一个。", 400)
    if user and user.lower() in p.lower() and len(p) < 12:
        raise AdminError("别把账号名嵌进密码里，加长到 12 位以上再说。", 400)


def change_password(old: str, new: str, token: str = "", ip: str = "") -> dict:
    """改密。校验旧密码 → 写新派生值 → 踢掉所有会话（含当前这个）。"""
    rec = _read()
    got = _hash(old or "", rec["salt"], int(rec.get("rounds") or _ROUNDS))
    if not hmac.compare_digest(got, rec["hash"]):
        _note_fail(ip)
        audit("password_fail", "old password wrong", ip, rec.get("user", ""))
        raise AdminError("原密码不对。", 403)
    if hmac.compare_digest((new or ""), (old or "")):
        raise AdminError("新密码和旧的一样，等于没改。", 400)
    _check_strength(rec["user"], new)
    newrec = _new_record(rec["user"], new)
    newrec["must_change"] = False          # 密码是用户自己定的了，不再强制
    newrec["created"] = rec.get("created") or time.time()
    newrec["changed"] = time.time()
    _write(newrec)
    with _LOCK:
        _SESS.clear()                       # 旧 token 全部作废：防 session fixation
        tok = secrets.token_urlsafe(32)
        _SESS[tok] = {"user": newrec["user"], "exp": time.time() + _SESSION_TTL, "ip": ip}
    audit("password_change", "self", ip, newrec["user"])
    return {"token": tok, "user": newrec["user"], "must_change": False,
            "expires_in": _SESSION_TTL}


def reset_to_default() -> dict:
    """忘了密码时的最后手段：人已经在服务器上（能改文件）才用得上。

    手工删掉 data/admin.json 重启也可以，但那样还会留下旧会话，
    这个函数顺手清干净。
    """
    rec = _new_record(DEFAULT_USER, DEFAULT_PASS)
    _write(rec)
    with _LOCK:
        _SESS.clear()
    audit("password_reset", "back to built-in default", "", DEFAULT_USER)
    return {"ok": True, "user": DEFAULT_USER, "must_change": True}


# ------------------------------------------------------------------ 概览
_T0 = time.time()


def _dir_size(p: Path) -> int:
    total = 0
    try:
        for root, _dirs, files in os.walk(p):
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(root, f))
                except OSError:
                    pass
    except OSError:
        pass
    return total


def overview(settings: dict | None = None) -> dict:
    from . import providers, skillpub

    settings = settings or config.load_settings()
    try:
        s = skillpub.stats()
    except Exception as e:
        s = {"skills": 0, "likes": 0, "uses": 0, "new_week": 0,
             "error": f"{type(e).__name__}: {e}"}
    try:
        health = providers.health_report(settings)
        cooling = [h for h in health if h.get("cooling")]
        with_key = [h for h in health if h.get("has_key")]
    except Exception:
        health, cooling, with_key = [], [], []
    try:
        du = shutil.disk_usage(str(config.DATA_DIR))
        disk = {"total": du.total, "free": du.free, "used_pct": round(
            (du.used / du.total * 100) if du.total else 0, 1)}
    except OSError:
        disk = {}
    db = config.DB_FILE
    return {
        "ok": True,
        "version": config.app_info()["version"],
        "uptime": int(time.time() - _T0),
        "server_time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "skills": s,
        "db": {"path": str(db),
               "size": db.stat().st_size if db.exists() else 0},
        "data_size": _dir_size(config.DATA_DIR),
        "disk": disk,
        "providers": {"total": len(health), "with_key": len(with_key),
                      "active": {"id": settings.get("active_provider") or "",
                                 "model": settings.get("active_model") or ""},
                      "cooling": [{"name": h.get("name"), "reason": h.get("reason"),
                                   "left": h.get("cooldown_sec") or 0}
                                  for h in cooling]},
        "sessions": len(_SESS),
        "actions": recent_actions(20),
        "audit_file": str(_AUDIT),
    }
