"""Zero-dependency HTTP server + JSON API + SSE streaming."""
from __future__ import annotations

import json
import mimetypes
import os
import signal
import sys
import threading
import traceback
import re
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import (admin, agent, aihub, bridges, browser, clones, config, connections, docs, facts,
               dualbrowser,
               embody, experts, group, hardware, hub, i18n, learn, localtrain, loop,
               mailer, marketplace, mcp, memory, music, officedoc, oracle, portable,
               providers, scenes, setup_env, skillpub, skills, soul, training, uploads,
               workspace, yunyunfa)

MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}


def _true_name(view: dict, p: Path) -> dict:
    """上传的文件落地时叫 <id>.docx，面板上得显示用户原本的文件名。"""
    try:
        if p.parent.resolve() == config.UPLOAD_DIR.resolve():
            meta = p.with_suffix(".json")
            if meta.is_file():
                rec = json.loads(meta.read_text(encoding="utf-8"))
                if rec.get("name"):
                    view["name"] = rec["name"]
                    view["upload_name"] = rec["name"]
    except Exception:
        pass
    return view


_EXT_KIND = {
    **{e: "image" for e in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff")},
    **{e: "docx" for e in (".docx", ".doc")},
    **{e: "xlsx" for e in (".xlsx", ".xls")},
    **{e: "pptx" for e in (".pptx", ".ppt")},
    **{e: "csv" for e in (".csv", ".tsv")},
    ".pdf": "pdf",
    **{e: "text" for e in (".txt", ".md", ".json", ".log", ".yaml", ".yml", ".py", ".js",
                           ".ts", ".html", ".css", ".sh", ".bat", ".ini", ".toml")},
}


def _kind_of_ext(ext: str) -> str:
    return _EXT_KIND.get((ext or "").lower(), "binary")


def _dir_view(p: Path) -> dict:
    """文件夹也能像文件一样在面板里摊开看 —— 聊天里点目录就直接进来。"""
    try:
        raw = list(os.scandir(p))
    except OSError as e:
        return {"ok": False, "kind": "dir", "path": str(p), "name": p.name,
                "warning": f"这个文件夹读不了：{e.strerror or e}"}
    raw.sort(key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
    entries, total, truncated = [], 0, False
    for it in raw:
        if len(entries) >= 800:
            truncated = True
            break
        try:
            st = it.stat()
            is_dir = it.is_dir()
        except OSError:
            continue
        ext = "" if is_dir else Path(it.name).suffix.lower()
        size = 0 if is_dir else st.st_size
        total += size
        entries.append({
            "name": it.name, "path": it.path, "dir": is_dir, "ext": ext,
            "size": size, "mtime": st.st_mtime,
            "kind": "dir" if is_dir else _kind_of_ext(ext),
        })
    return {"ok": True, "kind": "dir", "path": str(p), "name": p.name or str(p),
            "parent": str(p.parent) if p.parent != p else "",
            "count": len(entries), "total": total, "entries": entries,
            "truncated": truncated}


def _open_external(p: Path) -> tuple[bool, str]:
    """用系统默认程序打开（Word/WPS 里接手继续改）。纯本地调用。"""
    import subprocess
    try:
        if os.name == "nt":
            os.startfile(str(p))                      # noqa: S606 - 用户主动点的
            return True, "已交给系统默认程序"
        if sys.platform == "darwin":
            subprocess.Popen(["open", str(p)])
            return True, "已交给系统默认程序"
        subprocess.Popen(["xdg-open", str(p)])
        return True, "已交给系统默认程序"
    except Exception as e:
        return False, f"打不开：{type(e).__name__}: {e}"


def _service_test(sid: str) -> dict:
    """设置面板的「测试」：真的打一次接口 / 打开一次页面。"""
    if sid not in hub.ids():
        return {"ok": False, "error": "未知服务"}
    try:
        if sid == "yunyunfa":
            tax = yunyunfa.taxonomy()
            n = len(tax.get("industries") or [])
            if not n:
                return {"ok": False, "error": "接口没有返回行业分类"}
            return {"ok": True, "detail": f"接口正常，行业分类 {n} 个"}
        if sid == "ouraiw":
            return aihub.self_check()
        if sid in ("czgq", "aisg"):
            return music.self_check()
        if sid == "oracle":
            return oracle.self_check()
        if sid == "mail":
            return mailer.self_check()
        # 只有网页的服务：真的渲染一次
        svc = hub.get(sid) or {}
        prof = connections.profile(sid, create=False) if connections.has_profile(sid) else None
        r = browser.render(svc.get("site", ""), profile=prof, wait_ms=6000)
        if not r.get("ok"):
            return {"ok": False, "error": r.get("error") or "页面打不开"}
        return {"ok": True, "detail": (f"页面正常：{r.get('title') or svc.get('site')}，"
                                       f"{r.get('chars')} 字"
                                       + ("，已登录" if r.get("logged_in") else "，未登录"))}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


PERM_DESC = {
    "read": "只能读文件和检索，不能改任何东西",
    "write": "可以在工作区里新建和修改文件，不能执行命令",
    "full": "可以执行命令，改动前会先说明",
}


def _perm_levels() -> list[dict]:
    return [{"id": k, "label": v, "desc": PERM_DESC.get(k, "")}
            for k, v in agent.PERMISSION_LABELS.items()]


def _int(raw, default: int) -> int:
    """查询参数转整数。前端传个空字符串或 `abc` 不该让整个接口 500。"""
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------- 分身（面板用）
# 一把 key 一个分身：这里只回 slot 和归属，绝不把 key 本身发到前端。
def _clone_keys() -> dict:
    try:
        bank = clones.key_bank()
    except clones.CloneError as e:
        return {"ok": False, "ready": False, "error": str(e), "keys": []}
    owners = {}
    for c in clones.list_clones():
        owners[str(c.get("slot"))] = c.get("name")
    keys = [{"slot": int(k.get("slot") or 0),
             "used_by": owners.get(str(int(k.get("slot") or 0)), "")}
            for k in bank["keys"]]
    return {"ok": True, "ready": True, "provider": bank["provider"],
            "model": bank["model"], "keys": keys}


def _clones_overview() -> dict:
    try:
        items = clones.list_clones()
    except clones.CloneError as e:
        return {"ok": False, "error": str(e), "clones": [], "keys": [], "running": {}}
    # 正在跑的那件活补进列表：前端轮询一个接口就够，不用自己配对
    run = clones.running()
    for c in items:
        c["running"] = run.get(c.get("name"), {})
    cv = _clone_keys()
    return {"ok": True, "clones": items, "running": run,
            "keys": cv.get("keys") or [], "model": cv.get("model") or "",
            "ready": cv.get("ready", False), "key_error": cv.get("error") or "",
            "root": str(clones.CLONE_ROOT),
            # 让人一眼确认「在哪台机器上干活」：同一套代码在 Windows 和 Linux 上
            # 都能跑，回头查问题时第一件事就是问这个。
            "host": {"platform": portable.os_tag(), "arch": portable.arch(),
                     "code_root": str(config.APP_ROOT), "pid": os.getpid()}}


def _clone_detail(name: str) -> dict:
    info = clones.clone_info(name)
    info["task_count"] = info.get("tasks", 0)
    info["running"] = clones.running(name)
    info["tasks"] = clones.tasks(name, 20)
    return info


def _clone_task(body: dict) -> dict:
    """POST /api/clones/<name>/run 的入参归一化。"""
    task = str(body.get("task") or "").strip()
    if not task:
        raise clones.CloneError("要干什么是空的：写一句话派给它")
    if len(task) > 4000:
        raise clones.CloneError("任务描述太长（>4000 字），拆成几件派")
    return {"task": task,
            "steps": max(2, min(40, _int(body.get("steps"), 14))),
            "timeout": max(30, min(1800, _int(body.get("timeout"), 600))),
            "mock": bool(body.get("mock")),
            "role": str(body.get("role") or "")[:200]}


def _mask_settings(settings: dict) -> dict:
    s = json.loads(json.dumps(settings))
    for cfg in (s.get("providers") or {}).values():
        if cfg.get("api_key"):
            cfg["api_key"] = ""
            cfg["has_key"] = True
        # 备用钥匙同样不能回显，只告诉前端「还有几把」
        extra = cfg.get("api_keys") or []
        if extra:
            cfg["has_keys"] = len(extra)
            cfg["api_keys"] = [""] * len(extra)
    if s.get("github_token"):
        s["github_token"] = ""
        s["has_github_token"] = True
    return s


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "AIselfagent/1.10.0"

    # ------------------------------------------------------------------ utils
    def log_message(self, fmt, *args):  # quieter console
        pass

    def _send(self, status: int, body: bytes, ctype: str,
              headers: list[tuple[str, str]] | None = None, cors: bool = True):
        try:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            # 后台接口不能开 "*"：那等于任何网页都能带着用户的 cookie 来读数据。
            # 其它接口保持原样（面板可能从 file:// 或本地端口打开）。
            if cors:
                self.send_header("Access-Control-Allow-Origin", "*")
            for k, v in (headers or []):
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionError, OSError):
            # 浏览器关窗口 / 刷新 / 中断请求时非常常见，不是服务器故障
            self.close_connection = True

    def _json(self, obj, status: int = 200, headers: list[tuple[str, str]] | None = None,
              cors: bool = True):
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8", headers=headers, cors=cors)

    def _error(self, msg: str, status: int = 500, **extra):
        self._json({"ok": False, "error": msg, **extra}, status)

    def _body(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0:
                return {}
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return {}

    def _query(self) -> dict:
        q = urllib.parse.urlparse(self.path).query
        return {k: v[0] for k, v in urllib.parse.parse_qs(q).items()}

    def _ip(self) -> str:
        """真实来访 IP。

        上线后会挂在 nginx 后面，那时 client_address 全是 127.0.0.1 ——
        限流和「使用人数」都会退化成一个值，等于没有。所以优先认
        X-Forwarded-For 的第一段（最左边的原始客户端）。
        """
        xff = (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
        if xff:
            return xff
        try:
            return self.client_address[0]
        except Exception:
            return ""

    def _who(self) -> str:
        """设备级身份：同一 IP + 同一浏览器算一个人。不要求登录。"""
        return skillpub.fingerprint(self._ip(), self.headers.get("User-Agent") or "")

    # ------------------------------------------------------------ 站长后台
    def _cookie(self, name: str) -> str:
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            k, _, v = part.strip().partition("=")
            if k == name:
                return v.strip()
        return ""

    def _admin_headers(self, token: str | None = None, clear: bool = False):
        """会话 cookie。HttpOnly：页面脚本偷不走。Secure 只在真 https 上加 ——
        本机 http 调试时加了 Secure，浏览器会直接把 cookie 丢掉，登录看起来「没反应」。"""
        val = f"{admin.COOKIE}={token or ''}"
        bits = [val, "Path=/", "HttpOnly", "SameSite=Lax",
                "Max-Age=0" if clear else f"Max-Age={admin._SESSION_TTL}"]
        if (self.headers.get("X-Forwarded-Proto") or "").lower() == "https":
            bits.append("Secure")
        return [("Set-Cookie", "; ".join(bits))]

    def _admin_deny(self, rec) -> bool:
        """没登录就回 401 并带 login:true，前端据此弹登录框而不是报错。"""
        if rec:
            return False
        self._json({"ok": False, "login": True,
                    "error": "没登录，或者会话到期了（12 小时）。重新登录一下。"},
                   401, cors=False)
        return True

    def _admin_gate(self):
        tok = self._cookie(admin.COOKIE)
        rec = admin.who(tok)
        if self._admin_deny(rec):
            return None
        return {**rec, "token": tok}

    def _is_local(self) -> bool:
        """是不是「就在这台机器的浏览器里」打开的。

        分身后台只能干这件事，判据必须硬：
        - 经过 nginx 的请求一定带 X-Forwarded-For（我们自己的 nginx 会写），
          带了这个就不是直连，一律不算本地；
        - 对端必须是回环地址。
        两条都过才算。别人伪造 XFF 只会让自己被拒，伪造不了「直连」。
        """
        if (self.headers.get("X-Forwarded-For") or "").strip():
            return False
        try:
            ip = self.client_address[0]
        except Exception:
            return False
        return ip in ("127.0.0.1", "::1")

    def _local_gate(self, error: str) -> bool:
        """只本机才给用。云端那台是公开站点，只放技能目录。

        两个用途共用这一道：分身（会执行命令）、用户档案（公司名、服务器位置）。
        都不是「权限等级」问题，是**这台机器该不该有这个东西**的问题 ——
        所以没有「登录就放行」这一档，从外面来的一律 403 并说清去哪儿用。
        """
        if self._is_local() and not config.CATALOG_ONLY:
            return False
        self._json({"ok": False, "cloud": True, "error": error}, 403, cors=False)
        return True

    def _clone_gate(self) -> bool:
        return self._local_gate(
            "分身只在你自己的电脑（本机）上跑。这台是云端，只存技能目录"
            "（名字、仓库地址、分类）。请在本地启动后打开 "
            "http://127.0.0.1:8765 使用分身。")

    def _facts_gate(self) -> bool:
        return self._local_gate(facts.CLOUD_REFUSAL)

    def _admin_must_change(self, rec) -> bool:
        if not rec.get("must_change"):
            return False
        self._json({"ok": False, "must_change": True,
                    "error": "还在用内置密码。先改密码，改完才能用后台 —— "
                             "这页能删别人的提交，默认密码等于没锁。"}, 428, cors=False)
        return True

    def _admin_login(self, body: dict):
        try:
            r = admin.login(body.get("user") or "", body.get("password") or "", self._ip())
        except admin.AdminError as e:
            return self._json({"ok": False, "error": e.message}, e.status, cors=False)
        return self._json({"ok": True, **r}, 200,
                          headers=self._admin_headers(r["token"]), cors=False)

    def _admin_password(self, body: dict):
        rec = self._admin_gate()
        if not rec:
            return
        try:
            r = admin.change_password(body.get("old") or "", body.get("new") or "",
                                      rec["token"], self._ip())
        except admin.AdminError as e:
            return self._json({"ok": False, "error": e.message}, e.status, cors=False)
        return self._json({"ok": True, **r, "note": "密码已改，其它设备上的登录都失效了。"},
                          200, headers=self._admin_headers(r["token"]), cors=False)

    def _admin_skills(self):
        q = self._query()
        return self._json({**skillpub.list_all(q.get("q") or "",
                                               _int(q.get("limit"), 50),
                                               _int(q.get("offset"), 0)),
                           "ok": True}, cors=False)

    def _admin_events(self):
        q = self._query()
        return self._json({"ok": True, "items": skillpub.events(_int(q.get("limit"), 100),
                                                               q.get("kind") or "")},
                          cors=False)

    def _admin_action(self, body: dict):
        rec = self._admin_gate()
        if not rec:
            return
        if self._admin_must_change(rec):
            return
        sid = (body.get("id") or "").strip()
        act = (body.get("action") or "").strip().lower()
        try:
            if act in ("hide", "show"):
                skillpub.hide(sid, act == "hide")
                out = {"ok": True, "hidden": act == "hide"}
            elif act == "delete":
                out = {"ok": True, **skillpub.remove(sid)}
            elif act == "reset":
                out = {**skillpub.reset_stats(sid), "ok": True}
            elif act == "update":
                fields = body.get("fields") or {}
                if not isinstance(fields, dict):
                    return self._json({"ok": False, "error": "fields 要是对象"}, 400, cors=False)
                out = {"ok": True, "item": skillpub.update_item(sid, fields)}
            else:
                return self._json({"ok": False, "error": f"没有这个动作：{act}"}, 400, cors=False)
        except skillpub.PubError as e:
            return self._json({"ok": False, "error": str(e)}, 400, cors=False)
        admin.audit(f"skill_{act}", f"{sid} {body.get('note') or ''}", self._ip(), rec["user"])
        return self._json(out, cors=False)

    # ---------------------------------------------------------------- routing
    def _browser_stream(self):
        """内置浏览器的画面流：一条长连接，内核渲染一帧就推一帧。

        比前端每 400ms 轮询截图快得多，也不会在滚动时一卡一卡的。
        """
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-transform")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
        except Exception:
            return
        self.close_connection = True
        try:
            for evt in dualbrowser.stream():
                data = "data: " + json.dumps(evt, ensure_ascii=False) + "\n\n"
                self.wfile.write(data.encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass                              # 前端关面板 / 刷新，正常现象
        except Exception:
            pass

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        try:
            if path in ("/", "/index.html"):
                return self._static("index.html")
            # 技能市场是公开页：可以不登录、直接发链接给别人看，所以单独一条。
            if path in ("/skills", "/skills.html"):
                return self._static("skills.html")
            # 站长后台：单账号 + 强制改密。页面本身是公开的（谁都能打开登录框），
            # 数据全在 /api/admin/* 后面挡着。
            if path in ("/admin", "/admin/", "/admin.html"):
                return self._static("admin.html")
            if path == "/api/admin/me":
                rec = admin.who(self._cookie(admin.COOKIE))
                if not rec:
                    return self._json({"ok": False, "login": True}, 401, cors=False)
                return self._json({"ok": True, **rec}, cors=False)
            if path == "/api/admin/overview":
                rec = self._admin_gate()
                if not rec:
                    return
                if self._admin_must_change(rec):
                    return
                return self._json(admin.overview(config.load_settings()), cors=False)
            if path == "/api/admin/skills":
                rec = self._admin_gate()
                if not rec:
                    return
                if self._admin_must_change(rec):
                    return
                return self._admin_skills()
            if path == "/api/admin/events":
                rec = self._admin_gate()
                if not rec:
                    return
                if self._admin_must_change(rec):
                    return
                return self._admin_events()
            if path == "/api/admin/audit":
                rec = self._admin_gate()
                if not rec:
                    return
                return self._json({"ok": True, "items": admin.recent_actions(
                    _int(self._query().get("limit"), 60))}, cors=False)
            if path.startswith("/static/"):
                return self._static(path[len("/static/"):])
            if path.startswith("/media/"):
                return self._media(path[len("/media/"):])
            if path == "/api/health":
                return self._json({"ok": True, "version": config.app_info()["version"],
                                   "platform": portable.os_tag(),
                                   "arch": portable.arch(),
                                   "board": portable.board_model()})
            if path == "/api/bootstrap":
                return self._bootstrap()
            if path == "/api/settings":
                return self._json(_mask_settings(config.load_settings()))
            if path == "/api/providers":
                return self._json({"providers": providers.provider_list(config.load_settings())})
            if path == "/api/providers/health":
                # 「刚才明明自动换家了，为什么这次又卡两分钟」——看得见才能回答。
                s = config.load_settings()
                return self._json({"health": providers.health_report(s),
                                   "strategy": s.get("routing_strategy") or "primary",
                                   "speed": providers.speed_report()})
            if path == "/api/bridges":
                return self._json(bridges.status(config.load_settings()))
            if path == "/api/hardware":
                return self._json(hardware.detect(force=True))
            if path == "/api/workspace":
                s = config.load_settings()
                return self._json({"path": workspace.current(s), "recent": workspace.recent(s),
                                   "drives": workspace.drives(),
                                   "fallback_from": workspace.fallback_from(s)})
            if path == "/api/workspace/browse":
                return self._json(workspace.browse(self._query().get("path", "")))
            if path == "/api/permissions":
                s = config.load_settings()
                return self._json({
                    "current": agent.effective_permission(s),
                    "raw": s.get("permission"),
                    "allow_shell": s.get("allow_shell", True),
                    "levels": [{"id": k, "label": v,
                                "desc": PERM_DESC.get(k, "")}
                               for k, v in agent.PERMISSION_LABELS.items()],
                })
            if path == "/api/services":
                return self._json({"services": hub.listing(),
                                   "browser": browser.info()})
            if path == "/api/browser/status":
                return self._json(dualbrowser.status())
            if path == "/api/browser/context":
                return self._json(dualbrowser.context())
            if path == "/api/browser/stream":
                return self._browser_stream()
            if path == "/api/attachments":
                return self._json({"items": uploads.recent(20), "supported": docs.supported()})
            if path.startswith("/api/attachments/"):
                rec = uploads.get(path.split("/")[-1])
                return self._json(rec) if rec else self._error("attachment not found", 404)
            if path == "/api/files/view":
                try:
                    p = self._file_path(self._query().get("path", ""))
                except ValueError as e:
                    return self._error(str(e), 403)
                if p.is_dir():
                    v = _dir_view(p)
                    v["external"] = self._is_external(p)
                    return self._json(v)
                v = _true_name(officedoc.view(p), p)
                writable = p.is_file()
                if writable:
                    try:
                        self._file_path(str(p), write=True)
                    except ValueError:
                        writable = False
                v["writable"] = writable
                if self._is_external(p):
                    v["external"] = True
                if not writable:
                    v["editable"] = False
                return self._json(v)
            if path == "/api/files/raw":
                return self._file_raw()
            if path == "/api/skills":
                s = config.load_settings()
                return self._json({"skills": skills.list_skills(s),
                                   "active": s.get("active_skills", [])})
            if path == "/api/skills/market":
                q = self._query().get("q", "")
                try:
                    return self._json({"results": marketplace.search(q, 8)})
                except marketplace.MarketError as e:
                    return self._error(str(e), 400)
            if path == "/api/skills/cats":
                return self._json(skillpub.cats())
            # ---- 技能市场（我们自己登记的索引，只存仓库地址）----
            if path == "/api/skills/pub":
                q = self._query()
                return self._json(skillpub.list_items(
                    sort=q.get("sort") or "hot", q=q.get("q") or "",
                    limit=_int(q.get("limit"), 24), offset=_int(q.get("offset"), 0),
                    who=self._who(), cat=q.get("cat") or "",
                    scope=q.get("scope") or "all"))
            if path == "/api/skills/pub/stats":
                return self._json(skillpub.stats())
            if path.startswith("/api/skills/pub/"):
                sid = path[len("/api/skills/pub/"):].strip("/")
                item = skillpub.get_item(sid, self._who(), count_view=True, ip=self._ip())
                return self._json(item) if item else self._error("skill not found", 404)
            if path.startswith("/api/skills/"):
                sid = path.split("/")[-1]
                sk = skills.get_skill(sid)
                return self._json(sk) if sk else self._error("skill not found", 404)
            # ------------------------------------------------------------ 分身
            # 只本机能读：云端那台即使残留过分身目录，也不该往外报
            if path == "/api/clones" or path.startswith("/api/clones/"):
                if self._clone_gate():
                    return
            if path == "/api/clones":
                return self._json(_clones_overview())
            if path == "/api/clones/keys":
                return self._json(_clone_keys())
            if path.startswith("/api/clones/"):
                rest = path[len("/api/clones/"):].strip("/")
                name, _, action = rest.partition("/")
                if action in ("", "tasks"):
                    try:
                        return self._json(_clone_detail(name))
                    except clones.CloneError as e:
                        return self._error(str(e), 404)
                return self._error("unknown action", 404)
            # ------------------------------------------------------------ 记住的事
            # 公司名、服务器位置这些只在本机；云端那台是公开站点，不存也不答
            if path == "/api/facts" or path.startswith("/api/facts/"):
                if self._facts_gate():
                    return
            if path == "/api/facts":
                return self._json({"ok": True, "items": facts.list_items(),
                                   "stats": facts.stats()})
            if path == "/api/facts/prompt":
                # 面板里「它现在到底看到什么」用：拼进提示词的原文
                return self._json({"ok": True, "text": facts.brief()})
            if path.startswith("/api/facts/"):
                it = facts.get(path[len("/api/facts/"):].strip("/"))
                return self._json({"ok": True, "item": it}) if it else self._error("没有这一条", 404)
            if path == "/api/scenes":
                return self._json({"scenes": scenes.list_scenes()})
            if path == "/api/experts":
                return self._json({"experts": experts.EXPERTS,
                                   "default": experts.DEFAULT_PANEL})
            if path == "/api/i18n":
                return self._json(i18n.ui_payload(config.load_settings(),
                                                  self.headers.get("Accept-Language") or ""))
            if path == "/api/soul":
                return self._soul_get()
            if path == "/api/embody":
                return self._json({"ok": True, "body": embody.state()})
            if path == "/api/mcp":
                return self._json({"servers": mcp.servers(),
                                   "tools": mcp.catalog(),
                                   "presets": mcp.PRESETS,
                                   "config": str(mcp.CONFIG_PATH)})
            if path == "/api/platform":
                return self._json({"ok": True, **portable.capabilities()})
            if path == "/api/groups":
                return self._json({"groups": memory.list_groups()})
            if path.startswith("/api/groups/"):
                gid = path.split("/")[-1]
                g = memory.get_group(gid)
                if not g:
                    return self._error("群聊不存在", 404)
                msgs = memory.get_messages("g:" + gid)
                for m in msgs:
                    if m.get("content"):
                        m["content"] = agent.scrub_history(m["content"])
                return self._json({"group": g, "messages": msgs})
            if path == "/api/sessions":
                return self._json({"sessions": memory.list_sessions(),
                                   "running": agent.running_sessions()})
            if path.startswith("/api/sessions/"):
                sid = path.split("/")[-1]
                sess = memory.get_session(sid)
                if not sess:
                    return self._error("session not found", 404)
                msgs = memory.get_messages(sid)
                # 老记录里可能有模型吐出来的工具标签（尤其对话模式那几轮），
                # 读的时候顺手洗干净，别让历史里一直躺着垃圾
                for m in msgs:
                    if m.get("role") in ("assistant", "user") and m.get("content"):
                        m["content"] = agent.scrub_history(m["content"])
                return self._json({"session": sess, "messages": msgs})
            if path == "/api/plan":
                sid = self._query().get("session_id", "")
                st = loop.LoopState(sid)
                return self._json({"ok": True, **st.as_dict()})
            if path == "/api/memory/notes":
                q = self._query().get("q", "")
                return self._json({"notes": memory.search_notes(q)})
            if path == "/api/memory/search":
                q = self._query().get("q", "")
                return self._json({"messages": memory.search_messages(q),
                                   "notes": memory.search_notes(q)})
            if path == "/api/training/env":
                return self._json(training.environment())
            if path == "/api/training/setup":
                return self._json(setup_env.status())
            if path == "/api/training/auto":
                return self._json(training.auto_train_state())
            if path == "/api/training/models":
                return self._json({"models": training.model_catalog()})
            if path == "/api/training/artifacts":
                return self._json(localtrain.status())
            if path == "/api/training/datasets":
                return self._json({"datasets": training.list_datasets()})
            if path == "/api/training/runs":
                return self._json({"runs": training.runs()})
            if path == "/api/training/status":
                rid = self._query().get("id", "")
                return self._json(training.run_status(rid))
            if path == "/api/stats":
                return self._json(memory.stats())
            return self._error("not found", 404)
        except Exception as e:
            traceback.print_exc()
            return self._error(f"{type(e).__name__}: {e}")

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        try:
            if path == "/api/chat/stream":
                return self._chat_stream()
            if path == "/api/chat/stop":
                sid = (self._body().get("session_id") or "").strip()
                if not sid:
                    return self._error("session_id required", 400)
                return self._json({"ok": True, "stopped": agent.stop_run(sid)})
            if path == "/api/attachments":
                return self._upload_attachment()
            body = self._body()
            if path.startswith("/api/admin/"):
                # 跨站带不上自定义头 → 不用额外发票 CSRF token 也能挡住跨站提交。
                if (self.headers.get("X-Admin") or "").strip() != "1":
                    return self._error("缺少 X-Admin 头（后台页面会自动带）", 403)
                if path == "/api/admin/login":
                    return self._admin_login(body)
                if path == "/api/admin/logout":
                    tok = self._cookie(admin.COOKIE)
                    admin.logout(tok, self._ip())
                    return self._json({"ok": True}, headers=self._admin_headers(clear=True),
                                      cors=False)
                if path == "/api/admin/password":
                    return self._admin_password(body)
                if path == "/api/admin/skill":
                    return self._admin_action(body)
                return self._error("no such admin endpoint", 404)
            if path == "/api/skills/pub":
                try:
                    item = skillpub.submit(body, ip=self._ip(), who=self._who())
                except skillpub.PubError as e:
                    return self._error(str(e), 400)
                return self._json({"ok": True, "item": item}, 201)
            if path.startswith("/api/skills/pub/"):
                rest = path[len("/api/skills/pub/"):].strip("/")
                sid, _, action = rest.partition("/")
                try:
                    if action == "like":
                        return self._json(skillpub.toggle_like(sid, self._who(), self._ip()))
                    if action in ("use", "download"):
                        return self._json(skillpub.note_use(sid, self._who(), self._ip()))
                    if action == "install":
                        # 只有官方收录的能一键装（社区条目只给地址，见 take_install_target）；
                        # 「目录收录」那一档要带 ack=1 才放行 —— 前端会让用户点一次确认。
                        tgt = skillpub.take_install_target(sid, self._ip(),
                                                           ack=bool(body.get("ack")))
                        try:
                            r = marketplace.install(tgt["repo"])
                        except marketplace.MarketError as e:
                            return self._error(str(e), 400)
                        return self._json({"ok": True, "name": tgt["name"], **r,
                                           "skills": skills.list_skills(
                                               config.load_settings())})
                except skillpub.PubError as e:
                    return self._error(str(e), 400)
                return self._error("unknown action", 404)
            if path == "/api/bridges/ask":
                try:
                    return self._json(bridges.ask(
                        body.get("bridge") or "", body.get("prompt") or "",
                        config.load_settings(), timeout=_int(body.get("timeout"), 240)))
                except bridges.BridgeError as e:
                    # 400 而不是 500：这不是服务器坏了，是「这么用不行」，并带上原因。
                    return self._error(str(e), 400)
            if path == "/api/bridges/learn":
                try:
                    return self._json(bridges.learn(
                        body.get("bridge") or "", body.get("task") or "",
                        config.load_settings(), timeout=_int(body.get("timeout"), 240)))
                except bridges.BridgeError as e:
                    return self._error(str(e), 400)
            if path == "/api/bridges/argv":
                # 各家 CLI 参数变得比文档快，允许直接改命令；改错了也只是这个外援用不了
                try:
                    cmd = body.get("command")
                    argv = ([str(x) for x in cmd] if isinstance(cmd, list)
                            else bridges.split_command(str(cmd or "")))
                    if not argv:
                        return self._error("命令行不能空。", 400)
                    if not any("{prompt}" in a for a in argv):
                        return self._error("命令行里要留一个 {prompt} 占位。", 400)
                    bridges.set_argv(body.get("bridge") or "", argv)
                    return self._json({"ok": True, "argv": argv})
                except bridges.BridgeError as e:
                    return self._error(str(e), 400)
            if path == "/api/bridges/custom":
                try:
                    act = body.get("action") or "add"
                    if act == "remove":
                        ok = bridges.remove_custom(body.get("id") or "")
                        return self._json({"ok": ok,
                                           "custom": bridges.custom_agents()})
                    item = bridges.add_custom(body)
                    return self._json({"ok": True, "item": item,
                                       "custom": bridges.custom_agents()})
                except bridges.BridgeError as e:
                    return self._error(str(e), 400)
            # ------------------------------------------------------------ 分身
            if path == "/api/clones" or path.startswith("/api/clones/"):
                if self._clone_gate():
                    return
                if path == "/api/clones":
                    name = str(body.get("name") or "").strip()
                    if not name:
                        return self._error("给分身起个名字（英文、数字、- _ .）", 400)
                    perm = body.get("permission") or "full"
                    if perm not in ("read", "write", "full"):
                        return self._error("permission 只能是 read / write / full", 400)
                    try:
                        r = clones.spawn(name, slot=_int(body.get("slot"), 1),
                                         model=str(body.get("model") or ""),
                                         permission=perm,
                                         with_skills=bool(body.get("skills", True)))
                    except clones.CloneError as e:
                        return self._error(str(e), 400)
                    admin.audit("clone.spawn", f"{r['name']} slot={r['slot']}", self._ip())
                    return self._json({"ok": True, **r})
                if path == "/api/clones/keys/verify":
                    try:
                        rows = clones.verify_keys(model=str(body.get("model") or ""))
                    except clones.CloneError as e:
                        return self._error(str(e), 400)
                    return self._json({"ok": True, "rows": rows})
                rest = path[len("/api/clones/"):].strip("/")
                name, _, action = rest.partition("/")
                if action == "run":
                    try:
                        job = _clone_task(body)
                        r = clones.dispatch_async(name, job["task"], timeout=job["timeout"],
                                                  steps=job["steps"], mock=job["mock"],
                                                  role=job["role"])
                    except clones.CloneError as e:
                        return self._error(str(e), 400)
                    admin.audit("clone.run", f"{name}: {job['task'][:60]}", self._ip())
                    return self._json({"ok": True, **r}, 202)
                if action == "sync":
                    # 主目录修完 bug 一键推到分身；不推的话分身手里的还是旧代码，
                    # 报出来的错因也可能是旧 bug 的假象
                    try:
                        r = clones.sync_code(name)
                    except clones.CloneError as e:
                        return self._error(str(e), 400)
                    admin.audit("clone.sync", f"{name} {r['files']} files", self._ip())
                    return self._json(r)
                if action == "bundle":
                    try:
                        r = clones.bundle(name)
                    except clones.CloneError as e:
                        return self._error(str(e), 400)
                    return self._json({"ok": True, **r})
                if action == "remove":
                    try:
                        ok = clones.remove(name)
                    except clones.CloneError as e:
                        return self._error(str(e), 400)
                    admin.audit("clone.remove", name, self._ip())
                    return self._json({"ok": ok, "name": name})
                return self._error("unknown action", 404)
            # ------------------------------------------------------------ 记住的事
            if path == "/api/facts" or path.startswith("/api/facts/"):
                if self._facts_gate():
                    return
                try:
                    if path == "/api/facts":
                        it = facts.add(str(body.get("kind") or ""),
                                       str(body.get("title") or ""),
                                       str(body.get("value") or ""),
                                       body.get("tags"))
                        return self._json({"ok": True, "item": it})
                    rest = path[len("/api/facts/"):].strip("/")
                    fid, _, action = rest.partition("/")
                    if action in ("", "update"):
                        fields = {k: body[k] for k in
                                  ("kind", "title", "value", "tags") if k in body}
                        if not fields:
                            return self._error("没说改成什么", 400)
                        return self._json({"ok": True, "item": facts.patch(fid, **fields)})
                    if action == "delete":
                        return self._json({"ok": facts.remove(fid), "id": fid})
                    return self._error("unknown action", 404)
                except facts.FactError as e:
                    return self._error(str(e), 400)
            if path == "/api/workspace":
                try:
                    return self._json(workspace.set_root(body.get("path", "")))
                except ValueError as e:
                    return self._error(str(e), 400)
            if path == "/api/permissions":
                lvl = body.get("permission")
                if lvl not in ("read", "write", "full"):
                    return self._error("permission 只能是 read / write / full", 400)
                patch = {"permission": lvl}
                if "allow_shell" in body:
                    patch["allow_shell"] = bool(body["allow_shell"])
                elif lvl != "full":
                    patch["allow_shell"] = False
                else:
                    patch["allow_shell"] = True
                s = config.update_settings(patch)
                return self._json({"ok": True, "current": agent.effective_permission(s)})
            if path == "/api/services/open":
                sid = (body.get("id") or body.get("service") or "").strip()
                svc = hub.get(sid)
                if not svc:
                    return self._error("未知服务", 400)
                url = (body.get("url") or svc["site"]).strip()
                r = browser.open_window(url, connections.profile(sid))
                return self._json(r if r.get("ok") else self._error(r.get("error", ""), 500))
            # ---------------------------------------------------- 人机共用浏览器
            if path == "/api/browser/open":
                url = (body.get("url") or "").strip()
                r = dualbrowser.launch(url) if url else dualbrowser.launch()
                return self._json(r if r.get("ok") else self._error(r.get("error", ""), 500))
            if path == "/api/browser/close":
                return self._json(dualbrowser.shutdown())
            if path == "/api/browser/reset":
                return self._json(dualbrowser.reset())
            if path == "/api/browser/nav":
                act = (body.get("action") or "goto").strip().lower()
                if act in ("back", "forward", "reload"):
                    return self._json(getattr(dualbrowser, act)())
                url = (body.get("url") or "").strip()
                if not url:
                    return self._error("url 不能为空", 400)
                r = dualbrowser.launch(url) if not dualbrowser.status().get("running") \
                    else dualbrowser.goto(url)
                return self._json(r if r.get("ok") else self._error(r.get("error", ""), 500))
            if path == "/api/browser/input":
                kind = (body.get("kind") or "").strip()
                if kind in ("click", "move", "down", "up", "wheel"):
                    r = dualbrowser.mouse(
                        kind, body.get("x"), body.get("y"),
                        button=body.get("button") or "left",
                        buttons=body.get("buttons"),
                        click_count=int(body.get("clickCount") or 1),
                        dx=int(body.get("dx") or 0), dy=int(body.get("dy") or 0))
                elif kind == "text":
                    r = dualbrowser.type_text(str(body.get("text") or ""))
                elif kind == "key":
                    r = dualbrowser.press(str(body.get("key") or "Enter"),
                                          body.get("modifiers") or ())
                elif kind == "selectall":
                    r = dualbrowser.press("a", ["ctrl"])
                else:
                    return self._error("kind 只能是 click / move / down / up / wheel / text / key", 400)
                return self._json(r)
            if path == "/api/browser/viewport":
                # 面板一变大小就调它：页面按面板真实像素重排，字才不糊
                try:
                    w = int(float(body.get("w") or 0))
                    h = int(float(body.get("h") or 0))
                    dpr = float(body.get("dpr") or 1.0)
                except Exception:
                    return self._error("w / h / dpr 要是数字", 400)
                if w < 200 or h < 150:
                    return self._json({"ok": True, "skipped": True})
                return self._json(dualbrowser.set_viewport(w, h, dpr))
            if path == "/api/browser/frame":
                if not dualbrowser.status().get("running"):
                    return self._json({"ok": False, "need_start": True})
                try:
                    since = int(body.get("v", -1))
                except Exception:
                    since = -1
                return self._json(dualbrowser.frame(since=since))
            if path == "/api/browser/shot":
                ws = config.get_workspace()
                out = ws / ("browser-" + time.strftime("%Y%m%d-%H%M%S") + ".png")
                r = dualbrowser.shot(out)
                return self._json(r if r.get("ok") else self._error(r.get("error", ""), 500))
            if path == "/api/services/logout":
                sid = (body.get("id") or "").strip()
                if sid not in hub.ids():
                    return self._error("未知服务", 400)
                connections.clear(sid)
                if sid == "mail":
                    mailer.logout()
                return self._json({"ok": True, "status": hub.status(sid)})
            if path == "/api/services/credential":
                sid = (body.get("id") or "").strip()
                if sid not in hub.ids():
                    return self._error("未知服务", 400)
                patch = {k: body.get(k) for k in ("email", "auth_code", "api_key", "username",
                                                  "password", "account") if body.get(k)}
                if patch:
                    connections.update(sid, patch)
                return self._json({"ok": True, "status": hub.status(sid)})
            if path == "/api/services/login":
                sid = (body.get("id") or "").strip()
                if sid != "mail":
                    return self._error("目前只有以买邮支持表单登录，其他服务请用浏览器登录", 400)
                r = mailer.login((body.get("username") or "").strip(),
                                 (body.get("password") or ""))
                if not r.get("ok"):
                    return self._error(r.get("error", "登录失败"), 400)
                return self._json({"ok": True, "status": hub.status(sid)})
            if path == "/api/services/test":
                return self._json(_service_test((body.get("id") or "").strip()))
            if path == "/api/attachments/delete":
                return self._json({"ok": uploads.delete(body.get("id", ""))})
            if path == "/api/attachments/from-path":
                try:
                    rec = uploads.save_from_path(body.get("path", ""))
                except ValueError as e:
                    return self._error(str(e), 400)
                return self._json({"ok": True, "attachment": rec})
            if path == "/api/files/save":
                try:
                    p = self._file_path(body.get("path", ""), write=True)
                    edits = body.get("edits") or []
                    if isinstance(edits, dict):
                        edits = [edits]
                    r = officedoc.save(p, edits)
                except ValueError as e:
                    return self._error(str(e), 400)
                except PermissionError:
                    return self._error("文件被占用或没有写权限（先关掉 Word/WPS 里打开的那一份）", 409)
                return self._json({**r, "view": _true_name(officedoc.view(p), p)})
            if path == "/api/files/probe":
                return self._probe_paths(body)
            if path == "/api/files/open-external":
                try:
                    p = self._file_path(body.get("path", ""))
                except ValueError as e:
                    return self._error(str(e), 403)
                ok, msg = _open_external(p)
                return self._json({"ok": ok, "message": msg})
            if path == "/api/settings":
                allowed = {k: v for k, v in body.items() if k != "providers"}
                replaced = config.update_settings(allowed)
                return self._json({"ok": True, "settings": _mask_settings(replaced)})
            if path == "/api/providers/key":
                return self._set_provider(body)
            if path == "/api/providers/test":
                return self._test_provider(body)
            if path == "/api/providers/custom":
                return self._add_custom(body)
            if path == "/api/providers/models":
                return self._set_models(body)
            if path == "/api/skills/install":
                try:
                    r = marketplace.install(body.get("repo", ""), body.get("subpath", "") or "")
                except marketplace.MarketError as e:
                    return self._error(str(e), 400)
                return self._json({"ok": True, **r,
                                   "skills": skills.list_skills(config.load_settings())})
            if path == "/api/skills/install-url":
                try:
                    r = marketplace.install_url(body.get("url", ""))
                except marketplace.MarketError as e:
                    return self._error(str(e), 400)
                return self._json({"ok": True, **r,
                                   "skills": skills.list_skills(config.load_settings())})
            if path == "/api/skills/preview-from-session":
                try:
                    return self._json(learn.preview(body.get("session_id", ""),
                                                    bool(body.get("use_model", True))))
                except ValueError as e:
                    return self._error(str(e), 400)
            if path == "/api/skills/from-session":
                try:
                    pv = learn.preview(body.get("session_id", ""), bool(body.get("use_model", True)))
                except ValueError as e:
                    return self._error(str(e), 400)
                sid = (body.get("id") or pv["suggested_id"]).strip()
                sk = skills.write_skill(sid, body.get("name") or pv["name"],
                                        body.get("description") or pv["description"],
                                        body.get("body") or pv["body"],
                                        tags="learned,auto", category="learned")
                st = config.load_settings()
                active = list(st.get("active_skills") or [])
                if body.get("activate", True) and sid not in active:
                    active.append(sid)
                    config.update_settings({"active_skills": active})
                return self._json({"ok": True, "skill": {k: v for k, v in sk.items() if k != "body"},
                                   "skills": skills.list_skills(config.load_settings())})
            if path == "/api/training/setup/start":
                return self._json({"ok": True, **setup_env.start(body.get("kind", "auto"))})
            if path == "/api/training/setup/stop":
                return self._json(setup_env.stop())
            if path == "/api/system/wsl-guide":
                return self._json(setup_env.install_wsl())
            if path == "/api/providers/fetch-models":
                return self._fetch_models(body)
            # ---------------------------------------------------------- 语言 / 人格
            if path == "/api/i18n/set":
                return self._set_lang(body)
            if path == "/api/soul/pass":
                return self._soul_pass(body)
            if path == "/api/soul/reply":
                return self._soul_reply(body)
            if path == "/api/soul":
                return self._soul_post(body)
            if path == "/api/mcp":
                act = str(body.get("action") or "list").strip().lower()
                if act == "add":
                    try:
                        r = mcp.handle("add", body)
                    except mcp.MCPError as e:
                        return self._json({"ok": False, "output": str(e)})
                    return self._json(r)
                if act == "remove":
                    return self._json(mcp.handle("remove", body))
                if act in ("connect", "list", "repair"):
                    return self._json(mcp.handle(act, body))
                return self._error("不支持的 action", 400)
            if path == "/api/embody":
                b = embody.set_state(doing=(body.get("doing") or "").strip()[:80],
                                     where=(body.get("where") or "").strip()[:40],
                                     mood=(body.get("mood") or "").strip()[:12],
                                     social=(body.get("social") or "").strip()[:80])
                return self._json({"ok": True, "body": b})
            if path == "/api/sessions":
                title = (body.get("title") or "新对话").strip()[:60]
                scene = (body.get("scene") or "").strip()
                s = config.load_settings()
                return self._json(memory.create_session(title, s["active_provider"],
                                                       s["active_model"], scene))
            if path.startswith("/api/sessions/") and path.endswith("/meta"):
                sid = path.split("/")[-2]
                if not memory.get_session(sid):
                    return self._error("session not found", 404)
                memory.set_session_meta(sid,
                                        alias=body.get("alias") if "alias" in body else None,
                                        scene=body.get("scene") if "scene" in body else None,
                                        pinned=body.get("pinned") if "pinned" in body else None)
                return self._json({"ok": True, "session": memory.get_session(sid)})
            # ---------------------------------------------------------- 群聊 / 圆桌
            if path == "/api/groups":
                members = []
                for m in (body.get("members") or [])[:group.MAX_MEMBERS]:
                    sid = (m.get("sid") or m.get("id") or "").strip()
                    sess = memory.get_session(sid)
                    if not sess:
                        continue
                    members.append({
                        "sid": sid,
                        "name": (m.get("name") or sess.get("alias") or sess.get("title")
                                 or "成员")[:24],
                        "role": (m.get("role") or "").strip()[:40],
                    })
                if len(members) < 2:
                    return self._error("至少要选 2 个会话才能拉群", 400)
                name = (body.get("name") or "未命名项目组").strip()[:40]
                topic = (body.get("topic") or "").strip()[:200]
                g = memory.create_group(name, topic, members)
                return self._json({"ok": True, "group": g})
            if path.startswith("/api/groups/") and path.endswith("/post"):
                return self._group_stream(path.split("/")[-2], body)
            if path.startswith("/api/groups/") and path.endswith("/members"):
                gid = path.split("/")[-2]
                patch = {}
                if "name" in body:
                    patch["name"] = body["name"]
                if "topic" in body:
                    patch["topic"] = body["topic"]
                if isinstance(body.get("members"), list):
                    clean = []
                    for m in body["members"][:group.MAX_MEMBERS]:
                        sid = (m.get("sid") or m.get("id") or "").strip()
                        sess = memory.get_session(sid)
                        if not sess:
                            continue
                        clean.append({"sid": sid,
                                      "name": (m.get("name") or sess.get("alias")
                                               or sess.get("title") or "成员")[:24],
                                      "role": (m.get("role") or "").strip()[:40]})
                    if len(clean) < 2:
                        return self._error("至少保留 2 个成员", 400)
                    patch["members"] = clean
                return self._json({"ok": True, "group": memory.update_group(gid, **patch)})
            if path.startswith("/api/sessions/") and path.endswith("/rename"):
                sid = path.split("/")[-2]
                memory.rename_session(sid, (body.get("title") or "对话")[:60])
                return self._json({"ok": True})
            if path == "/api/skills/toggle":
                return self._toggle_skill(body)
            if path == "/api/skills/save":
                return self._save_skill(body)
            if path == "/api/training/export":
                return self._json({"ok": True, **training.export_dataset()})
            if path == "/api/training/auto/run":
                return self._json(training.start_auto(manual=True))
            if path == "/api/training/start":
                return self._json(training.start_run(body.get("kind", "lora"),
                                                     body.get("params") or {}))
            if path == "/api/training/stop":
                return self._json(training.stop_run(body.get("id", "")))
            if path == "/api/memory/notes":
                note = memory.add_note(body.get("key", "note"), body.get("value", ""),
                                       body.get("tags", ""))
                return self._json({"ok": True, "note": note})
            return self._error("not found", 404)
        except Exception as e:
            traceback.print_exc()
            return self._error(f"{type(e).__name__}: {e}")

    def do_DELETE(self):
        path = urllib.parse.urlparse(self.path).path
        try:
            if path.startswith("/api/groups/"):
                memory.delete_group(path.split("/")[-1])
                return self._json({"ok": True})
            if path.startswith("/api/sessions/"):
                sid = path.split("/")[-1]
                agent.stop_run(sid)          # 删会话时先把它正在跑的任务刹住
                memory.delete_session(sid)
                return self._json({"ok": True})
            if path.startswith("/api/skills/"):
                return self._json({"ok": skills.delete_skill(path.split("/")[-1])})
            if path.startswith("/api/memory/notes/"):
                memory.delete_note(int(path.split("/")[-1]))
                return self._json({"ok": True})
            if path.startswith("/api/providers/custom/"):
                pid = path.split("/")[-1]
                s = config.load_settings()
                cps = [c for c in s.get("custom_providers", []) if c.get("id") != pid]
                config.update_settings({"custom_providers": cps})
                return self._json({"ok": True})
            return self._error("not found", 404)
        except Exception as e:
            return self._error(f"{type(e).__name__}: {e}")

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET,POST,DELETE,OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", "0")
        self.end_headers()

    # -------------------------------------------------------------- handlers
    def _bootstrap(self):
        s = config.load_settings()
        # 首屏不等网络：geo 只读缓存，语言先给默认，前端随后自己刷新一次
        try:
            lang = i18n.ui_payload(s, self.headers.get("Accept-Language") or "", net=False)
        except Exception:
            lang = {"code": i18n.DEFAULT, "catalog": {}, "locales": i18n.locales()}
        try:
            me = soul.identity()
            soul_info = {"identity": me, "body": embody.state(), "stats": soul.stats(),
                         "locked": soul.locked()}
        except Exception:
            soul_info = {"identity": {"name": s.get("ai_name") or "AIselfagent"},
                         "body": {}, "stats": {}, "locked": False}
        return self._json({
            "info": config.app_info(),
            "settings": _mask_settings(s),
            "providers": providers.provider_list(s),
            "skills": skills.list_skills(s),
            "scenes": scenes.list_scenes(),
            "experts": experts.EXPERTS,
            "groups": memory.list_groups(),
            "hardware": hardware.detect(),
            "stats": memory.stats(),
            "training_env": training.environment(),
            "sessions": memory.list_sessions(),
            "i18n": lang,
            "soul": soul_info,
            "workspace": {"path": workspace.current(s), "recent": workspace.recent(s),
                          "drives": workspace.drives(),
                          "fallback_from": workspace.fallback_from(s)},
            "permission": {"current": agent.effective_permission(s),
                           "levels": _perm_levels()},
            "docs": docs.supported(),
            "attachments": uploads.recent(8),
        })

    # ------------------------------------------------------- 语言 / 人格 / 具身
    def _set_lang(self, body: dict):
        want = (body.get("lang") or "auto").strip()
        if want.lower() != "auto":
            code = i18n.norm(want)
            if not code:
                return self._error(f"不支持的语言：{want}", 400)
            want = code
        else:
            want = "auto"
        config.update_settings({"lang": want})
        i18n._cat_cache.clear()          # 换语言要把旧目录丢掉
        payload = i18n.ui_payload(config.load_settings(),
                                  self.headers.get("Accept-Language") or "")
        return self._json({"ok": True, **payload})

    def _soul_snapshot(self, with_secrets: bool = True) -> dict:
        return {
            "identity": soul.identity(),
            "body": embody.state(),
            "stats": soul.stats(),
            "traits": soul.trait_groups(),
            "memories": soul.memory_list(limit=200),
            "topics": [{"key": k, "label": lb, "who": w} for k, lb, w in soul.TOPICS],
            "scopes": [{"key": k, "label": lb} for k, lb in soul.SCOPES],
            "kinds": [{"key": k, "label": lb} for k, lb in soul.KINDS],
            "logs": soul.log_list(80) if with_secrets else [],
            "replies": soul.reply_list(30) if with_secrets else [],
        }

    def _soul_get(self):
        pw = self._query().get("pass") or ""
        locked = soul.locked()
        if locked and not soul.check_pass(pw):
            return self._json({"ok": True, "locked": True, "identity": soul.identity(),
                               "body": embody.state()})
        try:
            data = self._soul_snapshot()
        except Exception as e:
            return self._error(f"{type(e).__name__}: {e}")
        return self._json({"ok": True, "locked": locked, **data})

    def _soul_guard(self, body: dict) -> bool:
        if not soul.locked():
            return True
        return soul.check_pass(body.get("pass") or "")

    def _soul_post(self, body: dict):
        act = (body.get("action") or "").strip().lower()
        if not self._soul_guard(body):
            return self._error("这一页锁着，先解锁（密码不对或没填）", 403)
        try:
            if act == "rename":
                soul.rename(body.get("name") or "")
            elif act == "identity":
                soul.update_identity({k: body.get(k) for k in
                                      ("user_name", "persona", "tone", "values")
                                      if k in body})
            elif act == "remember":
                m = soul.memory_add(body.get("what") or "", topic=body.get("topic") or "daily",
                                    feel=body.get("feel") or "", who=body.get("who"),
                                    kind=body.get("kind") or "thing", at=body.get("at") or "",
                                    src="user")
                return self._json({"ok": True, "memory": m, **self._soul_snapshot()})
            elif act == "trait":
                soul.trait_set(body.get("key") or "", body.get("value") or 50,
                               body.get("note") or "")
            elif act == "forget":
                soul.memory_delete(int(body.get("id") or 0))
            elif act == "log":
                soul.log_add("learn", (body.get("text") or "")[:500])
            elif act == "reply_sent":
                soul.reply_mark_sent(int(body.get("id") or 0))
            elif act == "chatter":
                return self._json({"ok": True, "text": embody.chatter(
                    body.get("kind") or "auto")["line"], "body": embody.state()})
            elif act == "unlock":
                pass
            else:
                return self._error(f"没有这个动作：{act}", 400)
        except ValueError as e:
            return self._error(str(e), 400)
        except Exception as e:
            return self._error(f"{type(e).__name__}: {e}")
        return self._json({"ok": True, **self._soul_snapshot()})

    def _soul_reply(self, body: dict):
        if not self._soul_guard(body):
            return self._error("这一页锁着，先解锁", 403)
        try:
            r = soul.draft_reply(body.get("incoming") or "",
                                 to_who=body.get("to_who") or "stranger",
                                 channel=body.get("channel") or "",
                                 settings=config.load_settings(),
                                 tone=body.get("tone") or "")
        except ValueError as e:
            return self._error(str(e), 400)
        except Exception as e:
            return self._error(f"{type(e).__name__}: {e}")
        return self._json({"ok": True, **r, "replies": soul.reply_list(20)})

    def _soul_pass(self, body: dict):
        old = body.get("old") or ""
        new = (body.get("new") or "").strip()
        if soul.locked() and not soul.check_pass(old):
            return self._error("原密码不对", 403)
        if new and len(new) < 4:
            return self._error("密码至少 4 位", 400)
        soul.set_pass(new)
        return self._json({"ok": True, "locked": bool(new), **self._soul_snapshot()})

    def _set_provider(self, body: dict):
        pid = body.get("provider_id")
        if not pid:
            return self._error("provider_id required", 400)
        s = config.load_settings()
        cfg = dict((s.get("providers") or {}).get(pid, {}))
        if "api_key" in body:
            cfg["api_key"] = (body.get("api_key") or "").strip()
        if "api_keys" in body:
            raw = body.get("api_keys")
            if isinstance(raw, str):
                raw = raw.replace("\n", ",").split(",")
            keys = []
            for k in (raw or []):
                k = str(k or "").strip()
                if k and k not in keys and k != cfg.get("api_key"):
                    keys.append(k)
            cfg["api_keys"] = keys
        if "base_url" in body:
            cfg["base_url"] = (body.get("base_url") or "").strip()
        if "models" in body and isinstance(body["models"], list):
            cfg["models"] = body["models"]
        providers_map = dict(s.get("providers") or {})
        providers_map[pid] = cfg
        config.update_settings({"providers": providers_map})
        return self._json({"ok": True, "providers": providers.provider_list(config.load_settings())})

    def _test_provider(self, body: dict):
        s = config.load_settings()
        pid = body.get("provider_id")
        model = (body.get("model") or "").strip()
        try:
            r = providers.complete([{"role": "user", "content": "只回复：OK"}], s,
                                   pid, model, temperature=0, max_tokens=64)
            return self._json({"ok": True, "text": (r.get("text") or "").strip()[:80],
                               "provider": r.get("provider"), "model": r.get("model")})
        except Exception as e:
            msg = str(e)
            # 最常见的一类失败：模型名填错（比如 Agnes 的 agnes-1）。
            # 不甩给用户，自己拉一次真实模型表，按「便宜的 flash 优先」挨个试。
            if "模型名不存在" in msg or "model_not_found" in msg.lower() or "HTTP 404" in msg:
                try:
                    models = providers.list_remote_models(pid, s)
                except Exception as e2:
                    return self._json({"ok": False,
                                       "error": f"{msg}；而且拉取模型列表也失败：{e2}"})
                if models:
                    candidates = self._chat_candidates(models)
                    last = msg
                    for pick in candidates[:4]:
                        try:
                            r = providers.complete([{"role": "user", "content": "只回复：OK"}],
                                                   s, pid, pick, temperature=0, max_tokens=64)
                        except Exception as e3:
                            last = str(e3)
                            continue
                        self._remember_models(pid, models, pick)
                        return self._json({
                            "ok": True, "text": (r.get("text") or "").strip()[:80],
                            "provider": r.get("provider"), "model": pick, "models": models,
                            "note": f"原模型「{model or '默认'}」用不了，已自动换成 {pick}",
                            "providers": providers.provider_list(config.load_settings()),
                        })
                    self._remember_models(pid, models, None)
                    return self._json({"ok": False, "error": last, "models": models,
                                       "providers": providers.provider_list(config.load_settings())})
            return self._json({"ok": False, "error": msg})

    @staticmethod
    def _chat_candidates(models: list[str]) -> list[str]:
        """能聊的模型排前面，flash/免费款再优先，生图生视频垫底。"""
        media = ("image", "video", "embed", "tts", "whisper", "rerank")

        def score(m: str) -> int:
            low = m.lower()
            s = 100 if any(k in low for k in media) else 0
            if "flash" in low or "free" in low or "mini" in low:
                s -= 5
            if "pro" in low or "alpha" in low or "beta" in low or "max" in low:
                s += 5
            return s

        return sorted(models, key=score)

    def _remember_models(self, pid: str, models: list[str], active: str | None):
        """把真实可用的模型表写回设置；必要时把当前模型一起纠正。"""
        s = config.load_settings()
        providers_map = dict(s.get("providers") or {})
        cfg = dict(providers_map.get(pid, {}))
        cfg["models"] = models
        providers_map[pid] = cfg
        patch: dict = {"providers": providers_map}
        if active and s.get("active_provider") == pid:
            patch["active_model"] = active
        config.update_settings(patch)

    def _set_models(self, body: dict):
        pid = body.get("provider_id")
        models = body.get("models") or []
        if not pid:
            return self._error("provider_id required", 400)
        s = config.load_settings()
        providers_map = dict(s.get("providers") or {})
        cfg = dict(providers_map.get(pid, {}))
        cfg["models"] = [m.strip() for m in models if m.strip()]
        providers_map[pid] = cfg
        config.update_settings({"providers": providers_map})
        return self._json({"ok": True, "providers": providers.provider_list(config.load_settings())})

    def _fetch_models(self, body: dict):
        pid = body.get("provider_id")
        if not pid:
            return self._error("provider_id required", 400)
        s = config.load_settings()
        models = providers.list_remote_models(pid, s)
        if not models:
            return self._error("提供商没有返回任何模型", 400)
        models = sorted(dict.fromkeys(models))
        providers_map = dict(s.get("providers") or {})
        cfg = dict(providers_map.get(pid, {}))
        cfg["models"] = models
        providers_map[pid] = cfg
        patch = {"providers": providers_map}
        note = ""
        if s.get("active_provider") == pid and s.get("active_model") not in models:
            patch["active_model"] = models[0]
            note = f"当前模型原本已不在可用列表，已自动切到 {models[0]}"
        config.update_settings(patch)
        return self._json({"ok": True, "models": models, "note": note,
                           "providers": providers.provider_list(config.load_settings())})

    def _add_custom(self, body: dict):
        pid = (body.get("id") or "").strip().lower().replace(" ", "-")
        if not pid:
            return self._error("id required", 400)
        s = config.load_settings()
        cps = [c for c in s.get("custom_providers", []) if c.get("id") != pid]
        cps.append({
            "id": pid,
            "name": body.get("name") or pid,
            "adapter": body.get("adapter") or "openai",
            "base_url": body.get("base_url") or "",
            "models": body.get("models") or [],
            "group": "自定义",
            "docs": body.get("docs") or "",
            "note": body.get("note") or "",
        })
        config.update_settings({"custom_providers": cps})
        return self._json({"ok": True, "providers": providers.provider_list(config.load_settings())})

    def _toggle_skill(self, body: dict):
        sid = body.get("id")
        s = config.load_settings()
        active = list(s.get("active_skills") or [])
        if sid in active:
            active.remove(sid)
        else:
            active.append(sid)
        config.update_settings({"active_skills": active})
        return self._json({"ok": True, "active": active})

    def _save_skill(self, body: dict):
        sk = skills.write_skill(
            body.get("id", ""), body.get("name", ""), body.get("description", ""),
            body.get("body", ""), body.get("tags", ""), body.get("category", "custom"),
        )
        return self._json({"ok": True, "skill": {k: v for k, v in sk.items() if k != "body"}})

    def _upload_attachment(self):
        q = self._query()
        name = urllib.parse.unquote(q.get("name") or "file")
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0:
            return self._error("空文件", 400)
        if n > uploads.MAX_BYTES:
            return self._error(f"文件超过 {uploads.MAX_BYTES // 1024 // 1024}MB", 413)
        data = self.rfile.read(n)
        try:
            rec = uploads.save(name, data)
        except ValueError as e:
            return self._error(str(e), 400)
        return self._json({"ok": True, "attachment": rec})

    def _chat_stream(self):
        body = self._body()
        settings = config.load_settings()
        mode = body.get("mode") or settings.get("mode", "agent")
        sid = body.get("session_id")
        text = (body.get("message") or "").strip()
        att_ids = [str(x) for x in (body.get("attachments") or []) if x]
        recs = uploads.resolve(att_ids)
        if not text and not recs:
            return self._error("message required", 400)
        if not text:
            names = "、".join(r.get("name", "文件") for r in recs)
            text = f"看看这些文件：{names}"

        if not sid or not memory.get_session(sid):
            title = text[:24] + ("…" if len(text) > 24 else "")
            scene = (body.get("scene") or "").strip()
            sid = memory.create_session(title, settings["active_provider"],
                                        settings["active_model"], scene)["id"]
        elif body.get("scene"):
            # 用户中途换了场景：以最新的为准（换场景等于换一套验收标准）
            memory.set_session_meta(sid, scene=str(body["scene"]).strip())

        # 一个会话同时只跑一轮。别的会话不受影响：各自有各自的线程和会话号。
        # 必须在写消息之前登记：抢不到就直接退回，不留下一条重复的用户消息。
        if not agent.begin_run(sid):
            return self._error("这个会话上一轮还在收尾，等一两秒再发。", 409)

        try:
            att_text = "\n\n".join(uploads.full_text(r) for r in recs)
            memory.add_message(sid, "user", text, {
                "mode": mode,
                "attachments": [{"id": r["id"], "name": r["name"], "kind": r["kind"],
                                 "chars": r["chars"], "warning": r.get("warning", "")} for r in recs],
                "attachment_text": att_text,
            })

            history = []
            for m in memory.get_messages(sid):
                if m["role"] not in ("user", "assistant"):
                    continue
                # 历史里的脏标签要洗干净再喂给模型：留着等于教它照着复读
                content = agent.scrub_history(m["content"])
                extra = (m.get("meta") or {}).get("attachment_text")
                if extra:
                    content = content + "\n\n" + extra
                history.append({"role": m["role"], "content": content})

            # vision: re-attach pictures from the most recent message that carried any
            if not recs:
                for m in reversed(memory.get_messages(sid)[-6:]):
                    ids = [a.get("id") for a in (m.get("meta") or {}).get("attachments") or []]
                    if ids:
                        recs = uploads.resolve(ids)
                        break
            images = uploads.images_of(recs) if docs.is_vision_model(settings["active_model"]) else []
            dropped = [r["name"] for r in recs if r.get("kind") == "image"] if not images else []

            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()

        except Exception:
            # 流还没开就出岔子：把运行标记清掉，别让这个会话一直显示「在跑」
            agent.end_run(sid)
            raise

        # 主线程是不是已经放弃推送了。用 list 是为了能跨闭包改：
        # 断开之后「收尾」的责任要交给产事件的线程，否则会话锁永远不释放。
        detached = [False]

        def emit(evt: dict):
            if "session_id" not in evt:
                evt["session_id"] = sid
            data = "data: " + json.dumps(evt, ensure_ascii=False) + "\n\n"
            self.wfile.write(data.encode("utf-8"))
            self.wfile.flush()

        # 具身：它现在「在做这件事」。干完自动回待命 —— 用户打开人格页能看到它在干嘛。
        try:
            embody.start_work(text)
        except Exception:
            pass

        try:
            if recs:
                kinds = {}
                for r in recs:
                    kinds[r.get("kind", "file")] = kinds.get(r.get("kind", "file"), 0) + 1
                summary = "、".join(f"{v} 个{lbl}" for k, v in kinds.items()
                                   for lbl in [{"office": "文档", "pdf": "PDF", "text": "文本",
                                                "image": "图片"}.get(k, "文件")])
                note = f"已读取 {summary}"
                if dropped:
                    note += f"（{settings['active_model']} 看不了图，只传了图片名）"
                emit({"type": "status", "text": note})
            # 模型在算的时候可能是几十秒没有任何事件。以前的写法是同步 for 循环，
            # 这段时间界面完全静止 —— 用户看到的就是「跑完就没反应了」。
            # 改成后台线程产事件 + 主线程带超时取，空转几秒就推一条心跳。
            import queue as _queue
            # 队列要有上限：客户端断开后没人读，事件必须能丢，
            # 否则一个跑半小时的任务会把内存吃干净。
            box: "_queue.Queue" = _queue.Queue(maxsize=4000)

            def _put(evt) -> None:
                try:
                    box.put_nowait(evt)
                except _queue.Full:
                    pass                            # 没人看了，丢事件不影响任务本身

            def _produce():
                try:
                    for evt in agent.run_agent(history, settings, sid, mode, images=images):
                        _put(evt)
                except Exception as e:
                    traceback.print_exc()
                    _put({"type": "error", "message": f"{type(e).__name__}: {e}"})
                finally:
                    _put(None)
                    if detached[0]:
                        # 主线程早就走了，收尾只能由这里负责
                        agent.end_run(sid)
                        try:
                            embody.end_work(ok=True)
                        except Exception:
                            pass

            threading.Thread(target=_produce, daemon=True).start()
            waited = 0
            while True:
                try:
                    evt = box.get(timeout=6)
                except _queue.Empty:
                    waited += 6
                    if waited % 30 == 0:
                        emit({"type": "status",
                              "text": f"模型还在算…（已等 {waited} 秒，没卡住）"})
                    continue
                if evt is None:
                    break
                waited = 0
                emit(evt)
        except (BrokenPipeError, ConnectionResetError):
            # 连接断了 ≠ 用户要停。刷新页面、网络抖动、命令行监工被杀，都会走到这里。
            # 以前这里直接 agent.stop_run()，等于「关掉网页就把正在写的代码扔了」——
            # 任务变成一堆半成品文件，还没有任何提示。
            # 现在只停推送：任务继续在后台跑完，结果照常落进会话。
            # 真要停请调 /api/chat/stop（前端那个停止按钮走的就是它）。
            detached[0] = True
            print(f"[chat] {sid} 客户端断开，任务转入后台继续跑", flush=True)
        except Exception as e:
            traceback.print_exc()
            try:
                emit({"type": "error", "message": f"{type(e).__name__}: {e}"})
            except Exception:
                pass
        finally:
            if not detached[0]:
                # 正常收尾。断开的情况交给产事件的线程，它跑完自己会补上。
                agent.end_run(sid)
                try:
                    embody.end_work(ok=True)
                except Exception:
                    pass

        # after the task is done: if learning-from-work is on and enough new
        # samples piled up, kick off training in the background (never blocks)
        try:
            live = config.load_settings()
            if live.get("auto_evolve") and live.get("auto_train"):
                threading.Thread(target=training.maybe_auto_train, args=(live,),
                                 daemon=True).start()
        except Exception:
            pass
        self.close_connection = True

    # ------------------------------------------------------------------ 群聊
    def _group_stream(self, gid: str, body: dict):
        """圆桌发言：每个成员依次说话，最后主持人收敛成分工。"""
        settings = config.load_settings()
        if not memory.get_group(gid):
            return self._error("群聊不存在", 404)
        text = (body.get("message") or "").strip()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()

        def emit(evt: dict):
            data = "data: " + json.dumps(evt, ensure_ascii=False) + "\n\n"
            try:
                self.wfile.write(data.encode("utf-8"))
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                raise

        try:
            for evt in group.post(gid, text, settings):
                evt.setdefault("group_id", gid)
                emit(evt)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            traceback.print_exc()
            try:
                emit({"type": "error", "message": f"{type(e).__name__}: {e}"})
            except Exception:
                pass
        self.close_connection = True

    # ----------------------------------------------------------------- media
    def _media(self, name: str):
        """只认 data/media 下的文件名：生成好的图 / 视频靠它显示在聊天窗里。
        不带子路径、不做目录穿越。"""
        name = urllib.parse.unquote(name)
        if not name or "/" in name or "\\" in name or name.startswith("."):
            return self._error("forbidden", 403)
        target = (config.DATA_DIR / "media" / name).resolve()
        base = (config.DATA_DIR / "media").resolve()
        if base not in target.parents or not target.is_file():
            return self._error("not found", 404)
        ext = target.suffix.lower()
        ctype = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                 ".webp": "image/webp", ".gif": "image/gif",
                 ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
                 }.get(ext) or "application/octet-stream"
        data = target.read_bytes()
        # 视频要支持拖动进度条，得能按 Range 返回
        rng = self.headers.get("Range") or ""
        m = re.match(r"bytes=(\d*)-(\d*)", rng) if rng else None
        if m and ctype.startswith("video/"):
            total = len(data)
            start = int(m.group(1) or 0)
            end = int(m.group(2) or total - 1)
            end = min(end, total - 1)
            chunk = data[start:end + 1]
            self.send_response(206)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
            self.send_header("Content-Length", str(len(chunk)))
            self.send_header("Cache-Control", "max-age=86400")
            self.end_headers()
            try:
                self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        self._send(200, data, ctype)

    # ----------------------------------------------------------------- files
    def _file_path(self, raw: str, *, write: bool = False) -> Path:
        """把前端/智能体传来的路径变成一个真实的文件路径。

        读：文件真的存在就给 —— 聊天里 AI 说「文件在 C:\\…」，你点一下就能看，
            不管它在桌面、下载、D 盘还是工作区。
        写：工作区 / 上传 / data 随便写；桌面、下载、文档、图片这几个用户目录
            也允许改（人自己点开、自己按保存，属合理操作，写前自动备份）。
            系统目录（Windows、Program Files…）一律拒绝。
        """
        raw = (raw or "").strip().strip('"').strip("'")
        if not raw:
            raise ValueError("缺少 path 参数")
        p = Path(raw).expanduser()
        if not p.is_absolute():
            p = config.get_workspace() / p
        try:
            p = p.resolve()
        except OSError:
            raise ValueError(f"路径不对：{raw}")
        if not p.exists():
            raise ValueError(f"文件不存在：{p.name}")
        if write:
            roots = [config.get_workspace().resolve(), config.UPLOAD_DIR.resolve(),
                     config.DATA_DIR.resolve()]
            if not any(p == r or r in p.parents for r in roots):
                # 桌面/下载/文档/图片：人自己打开、自己保存，允许就地改
                if any(p == r or r in p.parents for r in config.user_dirs()):
                    return p
                raise ValueError("这个位置不能改。可以另存到工作区或者桌面再改。")
        return p

    def _probe_paths(self, body: dict):
        """聊天里点之前先问一句：这路径真的在吗？是文件还是文件夹？

        只回「在不在、是文件还是目录、多大」，不读内容。不存在的不做链接 ——
        正文里随便一串字母都会变成可点的手，那比不能点还烦。
        """
        out, seen = [], set()
        for raw in (body.get("paths") or [])[:40]:
            raw = str(raw or "").strip().strip('"').strip("'")
            if not raw or raw in seen:
                continue
            seen.add(raw)
            p = Path(raw).expanduser()
            if not p.is_absolute():
                p = config.get_workspace() / p
            ok = is_dir = False
            size = 0
            try:
                p = p.resolve()
                ok = p.exists()
                if ok:
                    is_dir = p.is_dir()
                    if not is_dir:
                        size = p.stat().st_size
            except OSError:
                ok, is_dir, size = False, False, 0
            out.append({"path": raw, "exists": bool(ok), "dir": bool(is_dir),
                        "name": p.name if ok else "", "size": size})
        return self._json({"items": out})

    def _is_external(self, p: Path) -> bool:
        roots = [config.get_workspace().resolve(), config.UPLOAD_DIR.resolve(),
                 config.DATA_DIR.resolve()]
        return not any(p == r or r in p.parents for r in roots)

    def _file_raw(self):
        q = self._query()
        try:
            p = self._file_path(q.get("path", ""))
        except ValueError as e:
            return self._error(str(e), 404)
        if not p.is_file():
            return self._error("不是文件", 404)

        part = (q.get("part") or "").strip()
        if part:
            if not part.startswith(("word/", "xl/", "ppt/", "docProps/")) or ".." in part:
                return self._error("forbidden", 403)
            try:
                data, ctype = officedoc.asset(p, part)
            except (KeyError, ValueError):
                return self._error("资源不存在", 404)
            return self._send(200, data, ctype)

        ext = p.suffix.lower()
        if ext == ".pdf":
            ctype = "application/pdf"
        elif ext in officedoc.IMAGE_MIME:
            ctype = officedoc.IMAGE_MIME[ext]
        else:
            ctype = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
        inline = "download" not in q
        return self._send_path(p, ctype, inline, (q.get("name") or "").strip())

    def _send_path(self, p: Path, ctype: str, inline: bool = True, name: str = ""):
        """流式回文件：PDF 几十 MB 也不整个读进内存。"""
        try:
            size = p.stat().st_size
            shown = name or p.name
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(size))
            self.send_header("Accept-Ranges", "none")
            disp = "inline" if inline else "attachment"
            ascii_name = re.sub(r"[^0-9A-Za-z._-]+", "_", shown) or "file"
            self.send_header(
                "Content-Disposition",
                f"{disp}; filename=\"{ascii_name}\"; "
                f"filename*=UTF-8''{urllib.parse.quote(shown)}")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            with p.open("rb") as f:
                while True:
                    chunk = f.read(256 * 1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except OSError:
            pass
        finally:
            self.close_connection = True

    # ----------------------------------------------------------------- static
    def _static(self, rel: str):
        rel = urllib.parse.unquote(rel)
        target = (config.WEB_DIR / rel).resolve()
        if config.WEB_DIR.resolve() not in target.parents and target != config.WEB_DIR.resolve():
            return self._error("forbidden", 403)
        if not target.is_file():
            return self._error("not found", 404)
        ext = target.suffix.lower()
        ctype = MIME.get(ext) or mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        self._send(200, target.read_bytes(), ctype)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, OSError)):
            # 客户端断开 — 打印出来只会吓人，没有任何价值
            return
        super().handle_error(request, client_address)


def serve(port: int = 8765, host: str = "127.0.0.1"):
    # 硬件探测要跑 wmic / nvidia-smi，第一次要几秒。启动时就热一遍，
    # 免得用户点开「训练」面板盯着「加载中」发呆。
    def _warm():
        try:
            hardware.detect()
            training.environment()
        except Exception:
            pass
        # 语言按 IP 定：启动先查一次写进缓存，首屏就不用等了
        try:
            i18n.warm_geo()
        except Exception:
            pass
        try:
            mcp.connect_all()
        except Exception:
            pass
        try:
            soul.ensure()
            embody.ensure()
        except Exception:
            pass
    threading.Thread(target=_warm, daemon=True).start()

    # 单实例：同一份数据只该有一个进程在写。
    # 实测用户双击了 6 次，就同时跑了 6 个实例（8766~8771），各自握着同一个 sqlite，
    # 会话的「正在跑」状态彼此看不见 —— 表现就是「发出去没反应、进度对不上」。
    # 所以这里的顺序是：先看是不是自己已经在跑 → 是就退出，而不是往 8766 漂。
    if (os.environ.get("AISELFAGENT_ALLOW_MULTI") or "").strip() not in ("1", "true", "yes"):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health",
                                        timeout=1.5) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
            if data.get("ok") and data.get("version"):
                print(f"已经有一个在跑了：http://127.0.0.1:{port}（版本 {data['version']}）",
                      flush=True)
                print("不重复启动 —— 两个实例抢同一份数据，会话和任务状态会互相覆盖。\n"
                      "要真的再开一个（比如换端口做测试），设 AISELFAGENT_ALLOW_MULTI=1。",
                      flush=True)
                return
        except Exception:
            pass

    last: OSError | None = None
    for p in range(port, port + 20):
        try:
            httpd = Server((host, p), Handler)
            break
        except OSError as e:
            last = e
            continue
    else:
        raise last or OSError("no free port")
    print(f"AIselfagent running at http://{host}:{p}", flush=True)

    # systemd / docker stop 发的是 SIGTERM，默认会直接死掉；接住它走正常收尾
    def _on_term(signum, frame):  # noqa: ANN001
        raise KeyboardInterrupt

    try:
        signal.signal(signal.SIGTERM, _on_term)
    except Exception:
        pass

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("已停止", flush=True)
    finally:
        httpd.server_close()
        # 内置浏览器的内核是我们起的子进程，走的时候一起收掉，
        # 否则下次启动会因为登录目录被占着而起不来
        try:
            dualbrowser.shutdown()
        except Exception:
            pass
